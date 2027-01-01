//! Local masked-language scoring. No network or generated rewrite.
//!
//! Port of `src/ocr2epub/local_lm.py`. A score is evidence for review only, never an edit.
//! All offsets count characters of the page text, not bytes.

mod accelerate;
mod cache;
mod onnx;
mod softmax;
mod window;

pub(crate) fn hybrid() -> bool {
    std::env::var("OCR2EPUB_ACCEL").as_deref() == Ok("hybrid")
}

pub(crate) const REVIEW_BACKEND: &str = if cfg!(target_os = "macos") {
    "accelerate"
} else {
    "masked"
};

// The hybrid first pass is identical to tiny6. Reuse its raw scores, never the
// final decisions, which depend on this book's OCR disagreements.
pub(crate) fn backend() -> &'static str {
    match std::env::var("OCR2EPUB_ACCEL").as_deref() {
        Ok("tiny4") => "tiny4",
        Ok("tiny6" | "hybrid") => "tiny6",
        Ok("cpu") => "cpu",
        Ok("masked") => "masked",
        #[cfg(target_os = "macos")]
        Ok("ane") => "coreml-ane",
        #[cfg(target_os = "macos")]
        Ok("hardware" | "coreml") => "coreml-fp",
        #[cfg(windows)]
        Ok("hardware" | "directml") => "directml-fp",
        #[cfg(target_os = "macos")]
        _ => "accelerate",
        #[cfg(not(target_os = "macos"))]
        _ => "masked",
    }
}

// QAttention requires unpadded quantized rows.
fn fused_attention(backend: &str) -> bool {
    matches!(backend, "accelerate" | "masked")
        && std::env::var("OCR2EPUB_ENCODER").as_deref() != Ok("standard")
}

use anyhow::{ensure, Context, Result};
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::{
    collections::HashMap,
    path::{Path, PathBuf},
};
use window::Window;

pub(crate) const MODEL_ID: &str = "Xenova/bert-base-chinese";
pub(crate) const REVISION: &str = "18b8e1c8e40928dbaa1f7e7f49a4c64c94f6785b";
pub(crate) struct Model {
    pub id: &'static str,
    pub revision: &'static str,
    file: &'static str,
    digest: &'static str,
    pub compact: bool,
}

pub(crate) fn model(backend: &str) -> Model {
    match backend {
        "tiny4" => Model {
            id: "uer/chinese_roberta_L-4_H-512",
            revision: "f22b50972cc3cf472c6cdfdd71ca2635dfbd434c",
            file: "uer4/model.onnx",
            digest: "6bb2054aaf4b8f5fa45da562a356f03047ca02f51686be4061b80d52078e61d8",
            compact: true,
        },
        "tiny6" => Model {
            id: "uer/chinese_roberta_L-6_H-768",
            revision: "e6dae13fcd4eece031be29472ad85c9b7a95625c",
            file: "uer6/model.onnx",
            digest: "270fe5cd6a3189d76f62bfddeb525ab770fd14f3bdf667c3fc9e06bc329e0e0b",
            compact: true,
        },
        _ => Model {
            id: MODEL_ID,
            revision: REVISION,
            file: "bert-base-chinese/model_quantized.onnx",
            digest: "918f5023c235d9667f543c81fe00f6a324c5c41b8c5e335db2ce7ed6e249b739",
            compact: false,
        },
    }
}

/// Version of the scoring method, part of every cache folder name.
pub(crate) const SCHEMA: u32 = 2;
/// Each row adds up to about 16 MB of raw logits, plus the model's own buffers.
pub(crate) const MAX_BATCH: usize = 4;
const VOCABULARY: usize = 21_128;
const STRIDE: usize = 7;
const WINDOW: usize = 160;
const MARGIN: usize = 16;
const GAP_CONTEXT: usize = 18;

/// What the model expects in place of one character.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub(crate) struct Score {
    /// Distance in logits between the best token and the printed character.
    pub gap: f64,
    pub offset: usize,
    pub prob: f64,
    pub top: String,
}

/// What the model expects if one character is missing at `offset`.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub(crate) struct Gap {
    pub offset: usize,
    pub prob: f64,
    pub top: String,
}

/// `str.isspace` for one character.
pub(crate) fn is_space(c: char) -> bool {
    c.is_whitespace() || ('\u{1c}'..='\u{1f}').contains(&c)
}

pub(crate) fn is_chinese(c: char) -> bool {
    ('\u{3400}'..='\u{9fff}').contains(&c)
}

/// The Chinese character a text consists of, if it is exactly one.
pub(crate) fn single_chinese(text: &str) -> Option<char> {
    let mut chars = text.chars();
    chars
        .next()
        .filter(|c| chars.next().is_none() && is_chinese(*c))
}

/// The network behind the model. Tests replace it.
trait Network {
    /// Run equal-length rows of `width` tokens. `read` receives the logits of every
    /// `(row, column)` cell, in the given order.
    fn infer(
        &mut self,
        ids: Vec<i64>,
        width: usize,
        cells: &[(usize, usize)],
        read: &mut dyn FnMut(&[f32]) -> Result<()>,
    ) -> Result<()>;
}

/// What the model reads for one character.
fn token(c: char) -> String {
    c.to_lowercase().collect()
}

struct Vocabulary {
    tokens: Vec<String>,
    ids: HashMap<String, i64>,
    start: i64,
    end: i64,
    mask: i64,
    unknown: i64,
}

impl Vocabulary {
    fn read(path: &Path) -> Result<Self> {
        // U+2028 is a vocabulary entry, not a separator. Only a newline ends a token.
        let text = std::fs::read_to_string(path).context("Incorrect BERT vocabulary")?;
        let text = text.strip_suffix('\n').unwrap_or(&text);
        let tokens: Vec<String> = text.split('\n').map(str::to_owned).collect();
        ensure!(
            tokens.len() == VOCABULARY && tokens[103] == "[MASK]" && tokens[2769] == "我",
            "Incorrect BERT vocabulary"
        );
        Self::new(tokens)
    }

    fn new(tokens: Vec<String>) -> Result<Self> {
        let ids: HashMap<String, i64> = tokens.iter().cloned().zip(0..).collect();
        let special = |name: &str| ids.get(name).copied().context("Incorrect BERT vocabulary");
        let (start, end) = (special("[CLS]")?, special("[SEP]")?);
        let (mask, unknown) = (special("[MASK]")?, special("[UNK]")?);
        Ok(Self {
            tokens,
            ids,
            start,
            end,
            mask,
            unknown,
        })
    }

    fn id(&self, c: char) -> i64 {
        self.ids.get(&token(c)).copied().unwrap_or(self.unknown)
    }

    /// Return the index and rounded probability of the best token.
    fn best(&self, logits: &[f32]) -> Result<(usize, f64)> {
        ensure!(logits.len() == self.tokens.len(), "Invalid model output");
        softmax::best(logits).context("Invalid model output")
    }
}

/// Decimal rounding of the exact binary value, as in Python.
fn round(value: f64, digits: usize) -> f64 {
    format!("{value:.digits$}")
        .parse()
        .expect("a formatted number")
}

pub(crate) struct ChineseBert {
    vocabulary: Vocabulary,
    network: Box<dyn Network>,
}

impl ChineseBert {
    pub(crate) fn open(resources: &Path) -> Result<Self> {
        Self::open_for(resources, backend())
    }

    pub(crate) fn open_for(resources: &Path, selected: &str) -> Result<Self> {
        let network = onnx::Session::open_for(resources, selected)?;
        Ok(Self {
            vocabulary: Vocabulary::read(&resources.join(onnx::VOCABULARY_FILE))?,
            network: Box::new(network),
        })
    }

    /// Score an OCR-proposed insertion conditional on there being a gap.
    pub(crate) fn predict_gap(&mut self, text: &[char], offset: usize) -> Result<Gap> {
        let score = self.predict_site(text, offset, offset)?;
        Ok(Gap {
            offset,
            top: score.top,
            prob: score.prob,
        })
    }

    /// Mask exactly one OCR dispute. The original character is excluded from context.
    pub(crate) fn predict_site(
        &mut self,
        text: &[char],
        offset: usize,
        end: usize,
    ) -> Result<Score> {
        ensure!(
            offset <= end && end <= text.len() && end - offset <= 1,
            "Invalid OCR site"
        );
        let vocabulary = &self.vocabulary;
        let encode = |part: &[char]| -> Vec<i64> {
            let visible = part.iter().filter(|c| !is_space(**c));
            visible.map(|c| vocabulary.id(*c)).collect()
        };
        let mut ids = vec![vocabulary.start];
        ids.extend(encode(&text[offset.saturating_sub(GAP_CONTEXT)..offset]));
        let column = ids.len();
        ids.push(vocabulary.mask);
        ids.extend(encode(&text[end..text.len().min(end + GAP_CONTEXT)]));
        ids.push(vocabulary.end);

        let width = ids.len();
        let mut found = None;
        self.network
            .infer(ids, width, &[(0, column)], &mut |logits| {
                let (top, prob) = vocabulary.best(logits)?;
                let gap = if offset == end {
                    0.0
                } else {
                    let id = vocabulary.id(text[offset]);
                    if id == vocabulary.unknown {
                        0.0
                    } else {
                        round(f64::from(logits[top] - logits[id as usize]), 3)
                    }
                };
                found = Some(Score {
                    gap,
                    offset,
                    prob,
                    top: vocabulary.tokens[top].clone(),
                });
                Ok(())
            })?;
        found.context("Invalid model output")
    }

    /// Score every Chinese character of a page without any cache.
    pub(crate) fn predict(&mut self, text: &[char], batch: usize) -> Result<Vec<Score>> {
        let mut scores = vec![];
        for window in window::split(text) {
            scores.extend(self.predict_window(&window, batch)?);
        }
        Ok(scores)
    }

    /// Score every Chinese character of a window, in order. Only a batch of 1 gives the
    /// reference scores.
    ///
    /// The quantized model picks one activation scale per tensor, across all rows, so rows that
    /// share a batch change each other's logits.
    fn predict_window(&mut self, window: &Window, batch: usize) -> Result<Vec<Score>> {
        ensure!(
            (1..=MAX_BATCH).contains(&batch),
            "batch must be from 1 to {MAX_BATCH}"
        );
        let vocabulary = &self.vocabulary;
        let mut row = vec![vocabulary.start];
        row.extend(window.chars().map(|c| vocabulary.id(c)));
        row.push(vocabulary.end);
        // Mask every seventh token, so each prediction sees its neighbours as printed.
        let groups: Vec<Vec<usize>> = (0..STRIDE)
            .map(|shift| {
                let sites = (window.core.start + shift..window.core.end).step_by(STRIDE);
                sites.filter(|&site| window.is_scored(site)).collect()
            })
            .filter(|group: &Vec<usize>| !group.is_empty())
            .collect();
        let mut scores = vec![];
        // Batch only within a window: equal lengths, so no padding is needed and the scores
        // of a window depend on nothing but its text and batch size.
        for chunk in groups.chunks(batch) {
            let mut input = row.repeat(chunk.len());
            let mut cells = vec![];
            for (index, group) in chunk.iter().enumerate() {
                for &site in group {
                    let column = site + 1;
                    input[index * row.len() + column] = vocabulary.mask;
                    cells.push((index, column));
                }
            }
            let mut sites = chunk.iter().flatten();
            self.network
                .infer(input, row.len(), &cells, &mut |logits| {
                    let site = *sites.next().context("Invalid model output")?;
                    let (top, prob) = vocabulary.best(logits)?;
                    let printed = logits[row[site + 1] as usize];
                    scores.push(Score {
                        gap: round(f64::from(logits[top] - printed), 3),
                        offset: window.offset(site),
                        prob,
                        top: vocabulary.tokens[top].clone(),
                    });
                    Ok(())
                })?;
            ensure!(sites.next().is_none(), "Invalid model output");
        }
        scores.sort_by_key(|score| score.offset);
        Ok(scores)
    }
}

/// Page scores of one EPUB, kept on disk. A page that misses is put together from windows that
/// all books share. The model is loaded for the first window that misses too.
pub(crate) struct Scorer<'a> {
    folder: PathBuf,
    windows: PathBuf,
    /// The scoring method, part of the key of every window.
    method: String,
    batch: usize,
    load: Box<dyn Fn() -> Result<ChineseBert> + 'a>,
    model: Option<ChineseBert>,
}

impl<'a> Scorer<'a> {
    /// `book` is the SHA-256 of the EPUB. The layout is shared with the Python implementation.
    pub(crate) fn new(resources: &'a Path, cache: &Path, book: &str, batch: usize) -> Result<Self> {
        Self::configured(cache, book, batch, backend(), move || {
            ChineseBert::open(resources)
        })
    }

    pub(crate) fn reviewer(resources: &'a Path, cache: &Path, book: &str) -> Result<Self> {
        Self::configured(cache, book, 1, REVIEW_BACKEND, move || {
            ChineseBert::open_for(resources, REVIEW_BACKEND)
        })
    }

    #[cfg(test)]
    fn with_loader(
        cache: &Path,
        book: &str,
        batch: usize,
        load: impl Fn() -> Result<ChineseBert> + 'a,
    ) -> Result<Self> {
        Self::configured(cache, book, batch, backend(), load)
    }

    fn configured(
        cache: &Path,
        book: &str,
        batch: usize,
        selected: &str,
        load: impl Fn() -> Result<ChineseBert> + 'a,
    ) -> Result<Self> {
        ensure!(
            (1..=MAX_BATCH).contains(&batch),
            "batch must be from 1 to {MAX_BATCH}"
        );
        // Batched scores are approximate: never mix them with exact ones, or across sizes.
        let mode = match batch {
            1 => String::new(),
            _ => format!("batch{batch}-"),
        };
        let platform = match selected {
            "cpu" => String::new(),
            name if fused_attention(name) => format!("{name}-v2-"),
            name => format!("{name}-v1-"),
        };
        let revision = model(selected).revision;
        let folder = cache.join(format!("bert-{SCHEMA}-{platform}{mode}{revision}-{book}"));
        cache::create_folder(&folder)?;
        Ok(Self {
            folder,
            windows: cache.join(window::FOLDER),
            method: window::method(&platform, selected, batch),
            batch,
            load: Box::new(load),
            model: None,
        })
    }

    pub(crate) fn batch(&self) -> usize {
        self.batch
    }

    fn path(&self, number: usize) -> PathBuf {
        self.folder.join(format!("page-{number:06}.json"))
    }

    fn model(&mut self) -> Result<&mut ChineseBert> {
        if self.model.is_none() {
            self.model = Some((self.load)()?);
        }
        self.model.as_mut().context("The local model is not loaded")
    }

    pub(crate) fn page(&mut self, number: usize, text: &[char]) -> Result<Vec<Score>> {
        let (path, key) = (self.path(number), key(text));
        if let Some(scores) = cache::read(&path, &key, text.len()) {
            // Import verified pre-upgrade pages lazily, without loading BERT.
            let mut rest = scores.as_slice();
            for window in window::split(text) {
                let Some((part, tail)) = rest.split_at_checked(window.sites().count()) else {
                    break;
                };
                rest = tail;
                if part.is_empty()
                    || !window
                        .sites()
                        .map(|s| window.offset(s))
                        .eq(part.iter().map(|s| s.offset))
                {
                    continue;
                }
                let digest = window.key(&self.method)?;
                let entry = self
                    .windows
                    .join(&digest[..2])
                    .join(format!("{digest}.json"));
                if !entry.exists() {
                    let _ = window.write(&entry, &digest, part);
                }
            }
            return Ok(scores);
        }
        let mut scores = vec![];
        for window in window::split(text) {
            scores.extend(self.window(&window)?);
        }
        cache::write(&path, &key, &scores)?;
        Ok(scores)
    }

    fn window(&mut self, window: &Window) -> Result<Vec<Score>> {
        if window.is_empty() {
            return Ok(vec![]);
        }
        let key = window.key(&self.method)?;
        let path = self.windows.join(&key[..2]).join(format!("{key}.json"));
        if let Some(scores) = window.read(&path, &key) {
            return Ok(scores);
        }
        let batch = self.batch;
        let scores = self.model()?.predict_window(window, batch)?;
        // Only a shortcut for later runs, and another process may be writing the same entry.
        // A cache that cannot be written at all is reported by the page entry.
        let _ = window.write(&path, &key, &scores);
        Ok(scores)
    }

    /// One-character rescoring uses the printed character for the logit margin.
    /// It must not reuse an insertion score, even at the same page offset.
    pub(crate) fn site(&mut self, text: &[char], start: usize, end: usize) -> Result<Score> {
        ensure!(
            start <= end && end <= text.len() && end - start <= 1,
            "Invalid OCR site"
        );
        let low = start.saturating_sub(GAP_CONTEXT);
        let high = (end + GAP_CONTEXT).min(text.len());
        let key = sha256(&serde_json::to_string(&(
            "site-v1",
            &self.method,
            start - low,
            end - low,
            &text[low..high],
        ))?);
        let path = self
            .windows
            .join("sites")
            .join(&key[..2])
            .join(format!("{key}.json"));
        if let Some(scores) = cache::read(&path, &key, 1) {
            if let [score] = scores.as_slice() {
                return Ok(Score {
                    offset: start,
                    ..score.clone()
                });
            }
        }
        let mut score = self.model()?.predict_site(text, start, end)?;
        score.offset = 0;
        // A read-only optional cache must not invalidate the proof report.
        if cache::create_folder(path.parent().context("Missing site cache folder")?).is_ok() {
            let _ = cache::write(&path, &key, std::slice::from_ref(&score));
        }
        score.offset = start;
        Ok(score)
    }

    /// Store scores as if the model had produced them.
    #[cfg(test)]
    pub(crate) fn seed(&self, number: usize, text: &[char], scores: &[Score]) {
        cache::write(&self.path(number), &key(text), scores).unwrap();
    }

    /// Open at most one insertion cache per page. Decisions about which
    /// predictions are supported by OCR are recomputed for every report.
    pub(crate) fn with_gaps<T>(
        &mut self,
        number: usize,
        text: &[char],
        analyze: impl FnOnce(&mut dyn FnMut(usize) -> Result<Gap>) -> Result<T>,
    ) -> Result<T> {
        let path = self
            .folder
            .join("gaps")
            .join(format!("page-{number:06}.json"));
        let key = format!(
            "gap-v1-{GAP_CONTEXT}-{number}-{}-{}",
            self.folder
                .file_name()
                .unwrap_or_default()
                .to_string_lossy(),
            key(text)
        );
        let mut gaps = cache::read_gaps(&path, &key, text.len()).unwrap_or_default();
        let mut dirty = false;
        let result = analyze(&mut |offset| {
            if let Some(gap) = gaps.get(&offset) {
                return Ok(gap.clone());
            }
            // Key the two sides separately. A moved insertion can reuse its
            // prediction, but only if its exact visible neighbourhood matches.
            ensure!(offset <= text.len(), "Gap outside the page");
            let visible = |chars: &[char]| {
                chars
                    .iter()
                    .copied()
                    .filter(|c| !is_space(*c))
                    .map(token)
                    .collect::<Vec<_>>()
            };
            let left = visible(&text[offset.saturating_sub(GAP_CONTEXT)..offset]);
            let right = visible(&text[offset..text.len().min(offset + GAP_CONTEXT)]);
            let digest = sha256(&serde_json::to_string(&(
                "gap",
                GAP_CONTEXT,
                &self.method,
                left,
                right,
            ))?);
            let entry = self
                .windows
                .join("gaps")
                .join(&digest[..2])
                .join(format!("{digest}.json"));
            let gap = match cache::read_gaps(&entry, &digest, 0).and_then(|mut m| m.remove(&0)) {
                Some(gap) => Gap { offset, ..gap },
                None => {
                    let gap = self.model()?.predict_gap(text, offset)?;
                    let local = Gap {
                        offset: 0,
                        ..gap.clone()
                    };
                    let _ = cache::write_gaps(&entry, &digest, [(0, local)].into());
                    gap
                }
            };
            gaps.insert(offset, gap.clone());
            dirty = true;
            Ok(gap)
        })?;
        if dirty {
            cache::write_gaps(&path, &key, gaps)?;
        }
        Ok(result)
    }
}

fn key(text: &[char]) -> String {
    sha256(&text.iter().collect::<String>())
}

fn sha256(text: &str) -> String {
    hex::encode(Sha256::digest(text.as_bytes()))
}

const LOOKALIKES: [&str; 17] = [
    "己已巳",
    "干千于",
    "为力沩",
    "人入",
    "扪打",
    "竟竞",
    "且旦",
    "未末",
    "土士",
    "侯候",
    "晴睛腈",
    "问间",
    "住往",
    "日曰",
    "贝见",
    "辨辩辦",
    "他地她",
];

/// Conservative review buckets. Never turn a model score into a decision.
pub(crate) fn classify(original: char, score: &Score, alternatives: &[&str]) -> &'static str {
    let (Some(top), true) = (single_chinese(&score.top), is_chinese(original)) else {
        return "uncertain";
    };
    let (prob, gap) = (score.prob, score.gap);
    if top == original {
        return if prob >= 0.8 {
            "supports_original"
        } else {
            "uncertain"
        };
    }
    if alternatives.contains(&score.top.as_str()) && prob >= 0.30 && gap >= 1.0 {
        return "ocr_agrees";
    }
    let similar = LOOKALIKES
        .iter()
        .any(|group| group.contains(original) && group.contains(top));
    if (prob >= 0.97 && gap >= 8.0) || (similar && prob >= 0.55 && gap >= 3.0) {
        return "context_only";
    }
    "uncertain"
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::{cell::RefCell, rc::Rc};

    fn chars(text: &str) -> Vec<char> {
        text.chars().collect()
    }

    type Shapes = Rc<RefCell<Vec<(usize, usize)>>>;

    /// Logits that depend on the token's own row and column only.
    struct Fake {
        shapes: Shapes,
        broken: bool,
    }

    impl Network for Fake {
        fn infer(
            &mut self,
            ids: Vec<i64>,
            width: usize,
            cells: &[(usize, usize)],
            read: &mut dyn FnMut(&[f32]) -> Result<()>,
        ) -> Result<()> {
            assert_eq!(ids.len() % width, 0);
            for row in ids.chunks(width) {
                assert_eq!((row[0], row[width - 1]), (1, 2));
                assert!(row.contains(&3));
            }
            let masked = ids.iter().filter(|id| **id == 3).count();
            assert_eq!(masked, cells.len());
            self.shapes.borrow_mut().push((ids.len() / width, width));
            for (index, &(row, column)) in cells.iter().enumerate() {
                assert_eq!(ids[row * width + column], 3);
                let mut logits = [0.0; 8];
                let before = ids[row * width + column - 1] as usize;
                logits[4 + (column + before) % 4] = 3.0 + column as f32 / 100.0;
                if self.broken && index + 1 == cells.len() {
                    logits[0] = f32::NAN;
                }
                read(&logits)?;
            }
            Ok(())
        }
    }

    fn fake(broken: bool) -> (ChineseBert, Shapes) {
        let shapes = Shapes::default();
        let tokens = ["[UNK]", "[CLS]", "[SEP]", "[MASK]", "甲", "乙", "丙", "丁"];
        let model = ChineseBert {
            vocabulary: Vocabulary::new(tokens.map(str::to_owned).to_vec()).unwrap(),
            network: Box::new(Fake {
                shapes: shapes.clone(),
                broken,
            }),
        };
        (model, shapes)
    }

    #[test]
    fn vocabulary_keeps_the_line_separator_token() {
        let folder = tempfile::tempdir().unwrap();
        let path = folder.path().join("vocab.txt");
        let mut tokens: Vec<String> = (0..VOCABULARY).map(|n| format!("x{n}")).collect();
        for (index, token) in [
            (100, "[UNK]"),
            (101, "[CLS]"),
            (102, "[SEP]"),
            (103, "[MASK]"),
            (343, "\u{2028}"),
            (2769, "我"),
        ] {
            tokens[index] = token.into();
        }
        std::fs::write(&path, tokens.join("\n") + "\n").unwrap();
        let vocabulary = Vocabulary::read(&path).unwrap();
        assert_eq!(vocabulary.tokens, tokens);
        assert_eq!(vocabulary.id('我'), 2769);
        assert_eq!(vocabulary.id('X'), 100);
        std::fs::write(&path, "bad").unwrap();
        assert!(Vocabulary::read(&path).is_err());
    }

    #[test]
    fn every_batch_size_maps_rows_back_to_their_characters() {
        for size in [0, 1, 5, STRIDE, WINDOW, WINDOW + 1, 2 * WINDOW + 37] {
            let source = chars("甲乙 丙1丁\n乙乙甲,");
            let text: Vec<char> = source.into_iter().cycle().take(size).collect();
            let (mut model, exact) = fake(false);
            let expected = model.predict(&text, 1).unwrap();
            let offsets: Vec<_> = (0..size).filter(|&i| is_chinese(text[i])).collect();
            assert_eq!(
                expected.iter().map(|s| s.offset).collect::<Vec<_>>(),
                offsets
            );
            assert!(exact.borrow().iter().all(|(rows, _)| *rows == 1));
            for batch in 2..=MAX_BATCH {
                let (mut model, shapes) = fake(false);
                assert_eq!(model.predict(&text, batch).unwrap(), expected);
                let shapes = shapes.borrow();
                let widest = WINDOW + 2 * MARGIN + 2;
                assert!(shapes.iter().all(|s| s.0 <= batch && s.1 <= widest));
                let rows: usize = shapes.iter().map(|s| s.0).sum();
                assert_eq!(rows, exact.borrow().len());
            }
        }
        for batch in [0, MAX_BATCH + 1] {
            assert!(fake(false).0.predict(&chars("甲"), batch).is_err());
        }
    }

    #[test]
    fn scores_follow_the_logits() {
        // Tokens: [CLS] 甲 [SEP]. The masked column 1 follows token 1, so 丙 (4 + 2) wins.
        let score = fake(false).0.predict(&['甲'], 1).unwrap().remove(0);
        let prob = 1.0 / (1.0 + 7.0 * f64::from(-3.01f32).exp());
        assert_eq!((score.offset, score.top.as_str()), (0, "丙"));
        assert_eq!((score.gap, score.prob), (3.01, round(prob, 6)));
        assert_eq!(round(0.0625, 3), 0.062);
    }

    #[test]
    fn a_gap_uses_visible_neighbours_only() {
        let (mut model, shapes) = fake(false);
        let text = chars("甲 乙\n丙");
        let gap = model.predict_gap(&text, 3).unwrap();
        // [CLS] 甲 乙 [MASK] 丙 [SEP]: column 3 after token 5.
        assert_eq!(shapes.borrow()[0], (1, 6));
        assert_eq!((gap.offset, gap.top.as_str()), (3, "甲"));
        for offset in [0, text.len()] {
            assert_eq!(model.predict_gap(&text, offset).unwrap().offset, offset);
        }
        assert!(model.predict_gap(&text, text.len() + 1).is_err());
        model.predict_gap(&['甲'; 100], 50).unwrap();
        assert_eq!(shapes.borrow().last(), Some(&(1, 2 * GAP_CONTEXT + 3)));
    }

    #[test]
    fn gap_cache_is_lazy_and_bound_to_page_text_and_offsets() {
        let dir = tempfile::tempdir().unwrap();
        let text = chars("甲乙丙");
        let (network, calls) = fake(false);
        let mut s = Scorer::with_loader(dir.path(), "a", 1, || unreachable!()).unwrap();
        s.model = Some(network);
        s.with_gaps(1, &text, |_| Ok(())).unwrap();
        let file = s.folder.join("gaps/page-000001.json");
        assert!(!file.exists());
        let expected = s.with_gaps(1, &text, |get| get(3)).unwrap();
        let mut warm = Scorer::with_loader(dir.path(), "a", 1, || unreachable!()).unwrap();
        assert_eq!(warm.with_gaps(1, &text, |get| get(3)).unwrap(), expected);
        s.with_gaps(1, &text, |get| {
            get(3)?;
            get(1)?;
            get(1)
        })
        .unwrap();
        assert_eq!(calls.borrow().len(), 2);
        s.with_gaps(2, &text, |get| get(1)).unwrap();
        s.with_gaps(1, &chars("甲乙丁"), |get| get(1)).unwrap();
        assert_eq!(calls.borrow().len(), 3);
        let mut invalid: serde_json::Value =
            serde_json::from_slice(&std::fs::read(&file).unwrap()).unwrap();
        invalid["gaps"]["1"]["top"] = serde_json::json!("壞");
        std::fs::write(file, invalid.to_string()).unwrap();
        s.with_gaps(1, &chars("甲乙丁"), |get| get(1)).unwrap();
        // The valid independent entry repairs the damaged page cache.
        assert_eq!(calls.borrow().len(), 3);
        let mut moved = Scorer::with_loader(dir.path(), "b", 1, || unreachable!()).unwrap();
        let shifted = moved.with_gaps(8, &chars(" 甲乙丙"), |get| get(4)).unwrap();
        assert_eq!(
            shifted,
            Gap {
                offset: 4,
                ..expected
            }
        );
    }

    #[test]
    fn existing_page_can_seed_another_edition_without_loading_bert() {
        let dir = tempfile::tempdir().unwrap();
        let text = chars("甲乙丙丁");
        let scores = fake(false).0.predict(&text, 1).unwrap();
        let mut cached = Scorer::with_loader(dir.path(), "a", 1, || unreachable!()).unwrap();
        cached.seed(1, &text, &scores);
        assert_eq!(cached.page(1, &text).unwrap(), scores);
        let mut other = Scorer::with_loader(dir.path(), "b", 1, || unreachable!()).unwrap();
        assert_eq!(other.page(3, &text).unwrap(), scores);
    }

    #[test]
    fn logits_must_cover_the_vocabulary() {
        let vocabulary = fake(false).0.vocabulary;
        assert_eq!(vocabulary.best(&[0.0; 8]).unwrap(), (0, 0.125));
        for size in [0, 7, 9] {
            let error = vocabulary.best(&vec![0.0; size]).unwrap_err();
            assert_eq!(error.to_string(), "Invalid model output");
        }
    }

    #[test]
    fn one_bad_row_rejects_the_whole_batch() {
        let error = fake(true).0.predict(&chars("甲乙丙丁"), 4).unwrap_err();
        assert_eq!(error.to_string(), "Invalid model output");
    }

    #[test]
    fn scores_are_cached_per_page_book_and_batch() {
        let cache = tempfile::tempdir().unwrap();
        let loads = &RefCell::new(0);
        let scorer = |book: &str, batch| {
            Scorer::with_loader(cache.path(), book, batch, move || {
                *loads.borrow_mut() += 1;
                Ok(fake(false).0)
            })
            .unwrap()
        };
        let text = chars("甲乙，丙");
        let expected = scorer("a", 1).page(1, &text).unwrap();
        assert_eq!(expected.len(), 3);
        assert_eq!(scorer("a", 1).page(1, &text).unwrap(), expected);
        assert_eq!(*loads.borrow(), 1);

        // Changed content, a damaged file and an offset outside the page are all misses. The
        // page is put together again from its windows.
        let path = scorer("a", 1).path(1);
        let saved = std::fs::read_to_string(&path).unwrap();
        for (from, to) in [("甲", "乙"), ("{", ""), ("\"offset\": 3", "\"offset\": 9")] {
            assert!(saved.contains(from), "{saved}");
            std::fs::write(&path, saved.replace(from, to)).unwrap();
            assert_eq!(scorer("a", 1).page(1, &text).unwrap(), expected);
        }
        assert_eq!(*loads.borrow(), 1);
        assert_eq!(std::fs::read_to_string(&path).unwrap(), saved);

        scorer("a", 1).page(1, &text[1..]).unwrap();
        scorer("b", 1).page(1, &text).unwrap();
        assert_eq!(*loads.borrow(), 2);
        scorer("a", 2).page(1, &text).unwrap();
        assert_eq!(*loads.borrow(), 3);
        let names: Vec<_> = std::fs::read_dir(cache.path())
            .unwrap()
            .map(|entry| entry.unwrap().file_name().into_string().unwrap())
            .collect();
        assert_eq!(names.len(), 4);
        assert!(names.contains(&window::FOLDER.to_owned()));
        let prefix = if backend() == "cpu" {
            String::new()
        } else if fused_attention(backend()) {
            format!("{}-v2-", backend())
        } else {
            format!("{}-v1-", backend())
        };
        assert!(names.contains(&format!("bert-2-{prefix}{REVISION}-a")));
        assert!(names.contains(&format!("bert-2-{prefix}batch2-{REVISION}-a")));
        assert!(Scorer::with_loader(cache.path(), "c", 5, || unreachable!()).is_err());
    }

    #[test]
    fn signals_are_conservative() {
        let score = |top: &str, prob, gap| Score {
            gap,
            offset: 0,
            prob,
            top: top.into(),
        };
        for (original, top, prob, gap, options, expected) in [
            ('丁', "丁", 0.99, 0.0, vec![], "supports_original"),
            ('丁', "丁", 0.79, 0.0, vec![], "uncertain"),
            ('甲', "丁", 0.99, 10.0, vec![], "context_only"),
            ('乙', "戊", 0.7, 3.0, vec!["戊"], "ocr_agrees"),
            ('乙', "戊", 0.7, 3.0, vec![], "uncertain"),
            ('己', "已", 0.55, 3.0, vec![], "context_only"),
            ('1', "丁", 0.99, 10.0, vec![], "uncertain"),
            ('甲', "##丁", 0.99, 10.0, vec!["##丁"], "uncertain"),
        ] {
            assert_eq!(
                classify(original, &score(top, prob, gap), &options),
                expected
            );
        }
    }

    #[test]
    fn local_scores_are_isolated_and_reusable() {
        let dir = tempfile::tempdir().unwrap();
        let (model, shapes) = fake(false);
        let mut s =
            Scorer::with_loader(dir.path(), "a", 1, || panic!("unexpected reload")).unwrap();
        s.model = Some(model);
        let text = chars("甲乙丙");
        let first = s.site(&text, 1, 2).unwrap();
        assert_eq!(s.site(&text, 1, 2).unwrap(), first);
        s.site(&text, 1, 1).unwrap();
        s.site(&chars("甲丁丙"), 1, 2).unwrap();
        assert!(s.site(&text, 1, 4).is_err());
        assert_eq!(*shapes.borrow(), [(1, 5), (1, 6), (1, 5)]);
        for backend in ["tiny4", "tiny6"] {
            let key = window::method("", backend, 1);
            assert!(key.contains(super::model(backend).revision));
            assert!(!key.contains(REVISION));
        }
    }

    /// Needs the real model and runtime. Point OCR2EPUB_TEST_RESOURCES at the resource folder and
    /// run `cargo test -- --ignored real_model`.
    #[test]
    #[ignore = "needs the local model and ONNX Runtime"]
    fn real_model_matches_the_python_reference() {
        let resources = std::env::var_os("OCR2EPUB_TEST_RESOURCES")
            .expect("set OCR2EPUB_TEST_RESOURCES to the folder with the model and runtime");
        let mut model = ChineseBert::open(Path::new(&resources)).unwrap();
        let golden = &crate::proof::golden()["model"];
        let text = chars(golden["text"].as_str().unwrap());
        // Another build of the runtime may round its kernels differently, so allow a margin.
        let close = |a: f64, b: f64, margin: f64| (a - b).abs() <= margin;
        for (name, batch) in [("batch1", 1), ("batch4", 4)] {
            let expected: Vec<Score> = serde_json::from_value(golden[name].clone()).unwrap();
            let found = model.predict(&text, batch).unwrap();
            assert_eq!(found, model.predict(&text, batch).unwrap());
            assert_eq!(found.len(), expected.len());
            for (a, b) in found.iter().zip(&expected) {
                assert_eq!((a.offset, &a.top), (b.offset, &b.top), "{name}");
                assert!(
                    close(a.prob, b.prob, 0.002) && close(a.gap, b.gap, 0.02),
                    "{a:?} {b:?}"
                );
            }
        }
        for case in golden["gaps"].as_array().unwrap() {
            let expected: Gap = serde_json::from_value(case[1].clone()).unwrap();
            let text = chars(case[0].as_str().unwrap());
            let found = model.predict_gap(&text, expected.offset).unwrap();
            assert_eq!(found.top, expected.top);
            assert!(close(found.prob, expected.prob, 0.002), "{found:?}");
        }
    }
}

//! Inference windows and their scores on disk, shared by every book in one cache folder.
//!
//! The name of an entry is the hash of everything its scores depend on: the scoring method and
//! the characters the model sees. An unchanged window is therefore found again in an edited or
//! renumbered EPUB. Anything that does not verify is a miss and is only ever recomputed.

use super::{cache, is_chinese, is_space, sha256, token, Score};
use super::{MARGIN, SCHEMA, STRIDE, WINDOW};
#[cfg(test)]
use super::{MODEL_ID, REVISION};
use anyhow::{Context, Result};
use serde::{Deserialize, Serialize};
use std::{fs, ops::Range, path::Path};

pub(super) const FOLDER: &str = "bert-windows-v1";

/// Everything but the text that decides a score. `platform` is the versioned name that page
/// folders use; it is empty for the reference backend.
pub(super) fn method(platform: &str, backend: &str, batch: usize) -> String {
    let (os, arch) = (std::env::consts::OS, std::env::consts::ARCH);
    let model = super::model(backend);
    serde_json::json!([
        FOLDER,
        model.id,
        model.revision,
        SCHEMA,
        platform,
        backend,
        os,
        arch,
        batch,
        STRIDE,
        WINDOW,
        MARGIN
    ])
    .to_string()
}

/// Visible characters that share one model input. Only those in `core` are scored.
pub(super) struct Window {
    /// Page offset and printed character, margins included.
    visible: Vec<(usize, char)>,
    pub(super) core: Range<usize>,
}

/// Divide the visible characters of a page. Offsets always refer to the original text.
pub(super) fn split(text: &[char]) -> Vec<Window> {
    let visible: Vec<(usize, char)> = text
        .iter()
        .copied()
        .enumerate()
        .filter(|(_, c)| !is_space(*c))
        .collect();
    (0..visible.len())
        .step_by(WINDOW)
        .map(|base| {
            let low = base.saturating_sub(MARGIN);
            let stop = visible.len().min(base + WINDOW);
            let high = visible.len().min(base + WINDOW + MARGIN);
            Window {
                visible: visible[low..high].to_vec(),
                core: base - low..stop - low,
            }
        })
        .collect()
}

/// Site in the window, gap, probability and best token. No token means the printed character,
/// so an entry does not spell out the text wherever the model agrees with it.
type Cell = (usize, f64, f64, Option<String>);

#[derive(Serialize, Deserialize)]
struct Entry {
    checksum: String,
    scores: Vec<Cell>,
}

impl Entry {
    fn new(key: &str, scores: Vec<Cell>) -> Result<Self> {
        let checksum = sha256(&serde_json::to_string(&(key, &scores))?);
        Ok(Self { checksum, scores })
    }
}

impl Window {
    pub(super) fn chars(&self) -> impl Iterator<Item = char> + '_ {
        self.visible.iter().map(|(_, c)| *c)
    }

    pub(super) fn offset(&self, site: usize) -> usize {
        self.visible[site].0
    }

    /// Punctuation and digits are context, never predicted as edits.
    pub(super) fn is_scored(&self, site: usize) -> bool {
        self.core.contains(&site) && is_chinese(self.visible[site].1)
    }

    pub(super) fn sites(&self) -> impl Iterator<Item = usize> + '_ {
        self.core.clone().filter(|&site| self.is_scored(site))
    }

    pub(super) fn is_empty(&self) -> bool {
        self.sites().next().is_none()
    }

    /// Hash the model's view of the text, so neither whitespace nor the page number matters.
    pub(super) fn key(&self, method: &str) -> Result<String> {
        let tokens: Vec<String> = self.chars().map(token).collect();
        let input = (method, self.core.start, self.core.end, tokens);
        Ok(sha256(&serde_json::to_string(&input)?))
    }

    /// Return verified scores, one for every scored character, at their offsets in this page.
    pub(super) fn read(&self, path: &Path, key: &str) -> Option<Vec<Score>> {
        let entry: Entry = serde_json::from_slice(&fs::read(path).ok()?).ok()?;
        let Entry { checksum, scores } = Entry::new(key, entry.scores).ok()?;
        let valid = checksum == entry.checksum
            && self.sites().eq(scores.iter().map(|cell| cell.0))
            && scores
                .iter()
                .all(|(_, gap, prob, _)| *gap >= 0.0 && (0.0..=1.0).contains(prob));
        let restore = |(site, gap, prob, top): Cell| {
            let (offset, printed) = self.visible[site];
            let top = top.unwrap_or_else(|| printed.to_string());
            Score {
                gap,
                offset,
                prob,
                top,
            }
        };
        valid.then(|| scores.into_iter().map(restore).collect())
    }

    /// Save the scores of this window, which are in the order of its characters.
    pub(super) fn write(&self, path: &Path, key: &str, scores: &[Score]) -> Result<()> {
        let cells = self.sites().zip(scores).map(|(site, score)| {
            let printed = self.visible[site].1.to_string();
            let top = Some(score.top.clone()).filter(|top| *top != printed);
            (site, score.gap, score.prob, top)
        });
        let entry = Entry::new(key, cells.collect())?;
        cache::create_folder(path.parent().context("The score cache has no folder")?)?;
        cache::replace(path, &serde_json::to_vec(&entry)?)
    }
}

#[cfg(test)]
mod tests {
    use super::super::{ChineseBert, Network, Scorer, Vocabulary, MAX_BATCH};
    use super::*;
    use std::{cell::Cell as Counter, path::PathBuf, rc::Rc};

    const TOKENS: [&str; 9] = [
        "[UNK]", "[CLS]", "[SEP]", "[MASK]", "甲", "乙", "丙", "丁", "a",
    ];

    /// Logits that depend on every token of every row, like those of the quantized model. A
    /// score reused for any other input would differ.
    struct Sensitive(Rc<Counter<usize>>);

    impl Network for Sensitive {
        fn infer(
            &mut self,
            ids: Vec<i64>,
            width: usize,
            cells: &[(usize, usize)],
            read: &mut dyn FnMut(&[f32]) -> Result<()>,
        ) -> Result<()> {
            self.0.set(self.0.get() + 1);
            let input = sha256(&format!("{width} {ids:?}"));
            for cell in cells {
                let digest = hex::decode(sha256(&format!("{input} {cell:?}")))?;
                let logits: Vec<f32> = digest[..TOKENS.len()]
                    .iter()
                    .map(|byte| f32::from(*byte) / 16.0)
                    .collect();
                read(&logits)?;
            }
            Ok(())
        }
    }

    fn model(calls: &Rc<Counter<usize>>) -> ChineseBert {
        ChineseBert {
            vocabulary: Vocabulary::new(TOKENS.map(str::to_owned).to_vec()).unwrap(),
            network: Box::new(Sensitive(calls.clone())),
        }
    }

    fn fresh(text: &[char], batch: usize) -> Vec<Score> {
        model(&Rc::default()).predict(text, batch).unwrap()
    }

    /// Score one page of another book. Return the scores and the number of model calls.
    fn page(
        cache: &Path,
        book: &str,
        number: usize,
        text: &[char],
        batch: usize,
    ) -> (Vec<Score>, usize) {
        let calls = Rc::default();
        let mut scorer = Scorer::with_loader(cache, book, batch, || Ok(model(&calls))).unwrap();
        let scores = scorer.page(number, text).unwrap();
        (scores, calls.get())
    }

    /// Score one page that must not need the model.
    fn warm(cache: &Path, book: &str, number: usize, text: &[char], batch: usize) -> Vec<Score> {
        let mut scorer =
            Scorer::with_loader(cache, book, batch, || unreachable!("model loaded")).unwrap();
        scorer.page(number, text).unwrap()
    }

    fn files(cache: &Path) -> Vec<PathBuf> {
        let list = |path: &Path| -> Vec<PathBuf> {
            let entries = fs::read_dir(path).unwrap();
            entries.map(|entry| entry.unwrap().path()).collect()
        };
        let mut files: Vec<_> = list(&cache.join(FOLDER))
            .iter()
            .flat_map(|p| list(p))
            .collect();
        files.sort();
        files
    }

    struct Random(u64);

    impl Random {
        fn below(&mut self, limit: usize) -> usize {
            self.0 = self
                .0
                .wrapping_mul(6_364_136_223_846_793_005)
                .wrapping_add(1_442_695_040_888_963_407);
            (self.0 >> 33) as usize % limit
        }

        fn chinese(&mut self, size: usize) -> Vec<char> {
            (0..size)
                .map(|_| ['甲', '乙', '丙', '丁'][self.below(4)])
                .collect()
        }
    }

    #[test]
    fn a_new_book_hash_and_page_number_reuse_every_window() {
        let text = Random(1).chinese(2 * WINDOW + 37);
        for batch in 1..=MAX_BATCH {
            let dir = tempfile::tempdir().unwrap();
            let (cold, calls) = page(dir.path(), "a", 1, &text, batch);
            assert_eq!(
                (&cold, calls),
                (&fresh(&text, batch), 3 * STRIDE.div_ceil(batch))
            );
            assert_eq!(files(dir.path()).len(), 3);
            assert_eq!(warm(dir.path(), "b", 42, &text, batch), cold);
            // The same text scored with another batch size is another input.
            let other = batch % MAX_BATCH + 1;
            let (scores, calls) = page(dir.path(), "b", 1, &text, other);
            assert_eq!((scores, calls > 0), (fresh(&text, other), true));
        }
    }

    #[test]
    fn whitespace_edits_move_the_offsets_without_the_model() {
        let dir = tempfile::tempdir().unwrap();
        let text = Random(2).chinese(WINDOW + 50);
        let (before, _) = page(dir.path(), "a", 1, &text, 1);
        let mut edited = vec!['\n', '\u{3000}'];
        for (index, c) in text.iter().enumerate() {
            edited.push(*c);
            if index % 9 == 0 {
                edited.push(' ');
            }
        }
        let after = warm(dir.path(), "b", 2, &edited, 1);
        assert_eq!(after, fresh(&edited, 1));
        assert_eq!(after.len(), before.len());
        for (a, b) in after.iter().zip(&before) {
            assert!(a.offset > b.offset && edited[a.offset] == text[b.offset]);
        }
    }

    #[test]
    fn an_edit_recomputes_only_the_windows_that_see_it() {
        let text = Random(3).chinese(4 * WINDOW + 80);
        let dir = tempfile::tempdir().unwrap();
        assert_eq!(page(dir.path(), "a", 1, &text, 1).1, 5 * STRIDE);
        let edge = 2 * WINDOW;
        for (number, (site, windows)) in [
            (edge + MARGIN, 1),
            (edge + WINDOW / 2, 1),
            (edge + WINDOW - MARGIN - 1, 1),
            // In the margin of a neighbour, on either side of the boundary.
            (edge + MARGIN - 1, 2),
            (edge, 2),
            (edge - 1, 2),
            (edge - MARGIN, 2),
            (text.len() - 1, 1),
        ]
        .into_iter()
        .enumerate()
        {
            let mut edited = text.clone();
            // Not in the vocabulary, so never equal to what was there.
            edited[site] = '戊';
            let (scores, calls) = page(dir.path(), "b", number, &edited, 1);
            assert_eq!(
                (scores, calls),
                (fresh(&edited, 1), windows * STRIDE),
                "{site}"
            );
        }
        // A longer page moves the end of its last window only.
        let longer = [&text[..], &['甲']].concat();
        let (scores, calls) = page(dir.path(), "c", 1, &longer, 1);
        assert_eq!((scores, calls), (fresh(&longer, 1), STRIDE));
        // An insertion shifts the grid behind it, so those windows are other inputs.
        let mut shifted = text.clone();
        shifted.insert(edge + WINDOW / 2, '戊');
        let (scores, calls) = page(dir.path(), "d", 1, &shifted, 1);
        assert_eq!((scores, calls), (fresh(&shifted, 1), 3 * STRIDE));
    }

    #[test]
    fn any_sequence_of_edits_gives_the_scores_of_an_empty_cache() {
        let mut random = Random(4);
        for batch in 1..=MAX_BATCH {
            let dir = tempfile::tempdir().unwrap();
            let mut text = random.chinese(2 * WINDOW + 20);
            for round in 0..60 {
                let c = ['甲', '乙', '戊', '，', '7', 'A', 'a', ' ', '\n'][random.below(9)];
                let site = random.below(text.len());
                match random.below(3) {
                    0 => text[site] = c,
                    1 => text.insert(site, c),
                    _ => drop(text.remove(site)),
                }
                let (scores, _) = page(dir.path(), &format!("{round}"), round, &text, batch);
                assert_eq!(scores, fresh(&text, batch), "batch {batch}, round {round}");
            }
        }
    }

    #[test]
    fn an_entry_that_does_not_verify_is_recomputed() {
        let dir = tempfile::tempdir().unwrap();
        let text: Vec<char> = "甲乙，丙丁".chars().collect();
        let (expected, _) = page(dir.path(), "a", 1, &text, 1);
        let path = files(dir.path()).remove(0);
        let saved = fs::read(&path).unwrap();
        let key = path.file_stem().unwrap().to_str().unwrap();
        let cells = || serde_json::from_slice::<Entry>(&saved).unwrap().scores;
        let sealed = |key: &str, change: &dyn Fn(&mut Vec<Cell>)| {
            let mut cells = cells();
            change(&mut cells);
            serde_json::to_vec(&Entry::new(key, cells).unwrap()).unwrap()
        };
        assert_eq!(sealed(key, &|_| ()), saved);
        assert_eq!(
            cells().iter().map(|c| c.0).collect::<Vec<_>>(),
            [0, 1, 3, 4]
        );

        let mut unsealed: Entry = serde_json::from_slice(&saved).unwrap();
        unsealed.scores[0].2 = 0.5;
        let damaged = [
            vec![],
            b"{}".to_vec(),
            saved[..saved.len() / 2].to_vec(),
            serde_json::to_vec(&unsealed).unwrap(),
            // These carry a correct checksum, but for another window or other characters.
            sealed("another key", &|_| ()),
            sealed(key, &|cells| cells.clear()),
            sealed(key, &|cells| drop(cells.pop())),
            sealed(key, &|cells| cells.push(cells[3].clone())),
            sealed(key, &|cells| cells[1].0 = 0),
            sealed(key, &|cells| cells[1].0 = 2),
            sealed(key, &|cells| cells[3].0 = 5),
            sealed(key, &|cells| cells[3].0 = usize::MAX),
            sealed(key, &|cells| cells.swap(0, 1)),
            sealed(key, &|cells| cells[0].1 = -1.0),
            sealed(key, &|cells| cells[0].2 = 1.5),
        ];
        for (number, bytes) in damaged.iter().enumerate() {
            fs::write(&path, bytes).unwrap();
            let (scores, calls) = page(dir.path(), "b", number, &text, 1);
            assert_eq!((&scores, calls), (&expected, 4), "case {number}");
            assert_eq!(fs::read(&path).unwrap(), saved, "case {number}");
        }
    }

    #[test]
    fn the_key_covers_the_method_the_boundaries_and_the_visible_text() {
        let window = |text: &str, core| Window {
            visible: text.chars().enumerate().collect(),
            core,
        };
        let key = |text, core, method: &str| window(text, core).key(method).unwrap();
        let base = method("accelerate-v2-", "accelerate", 1);
        let keys = [
            key("甲乙丙", 0..3, &base),
            key("甲乙丙", 0..2, &base),
            key("甲乙丙", 1..3, &base),
            key("甲乙丁", 0..3, &base),
            key("甲乙", 0..2, &base),
            key("甲乙丙", 0..3, &method("accelerate-v3-", "accelerate", 1)),
            key("甲乙丙", 0..3, &method("accelerate-v2-", "masked", 1)),
            key("甲乙丙", 0..3, &method("accelerate-v2-", "accelerate", 2)),
        ];
        let unique: std::collections::HashSet<_> = keys.iter().collect();
        assert_eq!(unique.len(), keys.len());
        for part in [REVISION, MODEL_ID, "accelerate-v2-"] {
            assert!(base.contains(part));
        }
        // The model reads lower case, and a split never shows it whitespace.
        assert_eq!(key("甲A", 0..2, &base), key("甲a", 0..2, &base));
        let spaced: Vec<char> = " 甲\n乙\u{3000}丙".chars().collect();
        assert_eq!(split(&spaced)[0].key(&base).unwrap(), keys[0]);
    }

    #[test]
    fn entries_do_not_contain_the_page_text() {
        let dir = tempfile::tempdir().unwrap();
        let text: Vec<char> = Random(5)
            .chinese(WINDOW)
            .into_iter()
            .chain("密文，Secret".chars())
            .collect();
        let (scores, _) = page(dir.path(), "a", 1, &text, 1);
        let agrees = |score: &&Score| score.top == text[score.offset].to_string();
        let agreed = scores.iter().filter(agrees).count();
        assert!(0 < agreed && agreed < scores.len());
        let saved: String = files(dir.path())
            .iter()
            .map(|path| fs::read_to_string(path).unwrap())
            .collect();
        assert_eq!(saved.matches("null").count(), agreed);
        for hidden in ["密", "文", "，", "Secret", "secret"] {
            assert!(!saved.contains(hidden), "{hidden}");
        }
        assert_eq!(warm(dir.path(), "b", 1, &text, 1), scores);
    }

    #[test]
    fn pages_without_chinese_need_no_model() {
        let dir = tempfile::tempdir().unwrap();
        for (number, text) in ["", " \n", "Page 12, 2024"].into_iter().enumerate() {
            let text: Vec<char> = text.chars().collect();
            assert!(warm(dir.path(), "a", number, &text, 1).is_empty());
        }
        assert!(!dir.path().join(FOLDER).exists());
    }

    #[test]
    fn an_unusable_window_folder_does_not_stop_the_scoring() {
        let dir = tempfile::tempdir().unwrap();
        fs::write(dir.path().join(FOLDER), "").unwrap();
        let text = Random(6).chinese(20);
        assert_eq!(page(dir.path(), "a", 1, &text, 1).0, fresh(&text, 1));
        // The page entry is independent of it.
        assert_eq!(warm(dir.path(), "a", 1, &text, 1), fresh(&text, 1));
    }
}

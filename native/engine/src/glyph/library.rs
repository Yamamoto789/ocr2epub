//! A bounded, single-document reference set. Nothing here survives the
//! conversion. Index the unedited text once, before scoring any change.
use super::{eligible, shape};
use crate::{ocr::Scanner, progress, Pages};
use image::GrayImage;
use serde_json::{json, Value};
use std::collections::{BTreeMap, BTreeSet};

const PER_CHAR: usize = 16;
const TOTAL: usize = 4096;
const MIN_PAGES: usize = 3;
type Context = [char; 5];

struct Sample {
    page: usize,
    bounds: [u32; 4],
    context: Context,
    ink: GrayImage,
}

#[derive(Default)]
pub(super) struct Library {
    samples: BTreeMap<char, Vec<Sample>>,
    count: usize,
}

fn windows(chars: impl Iterator<Item = char>) -> BTreeMap<Context, Option<usize>> {
    let chars: Vec<_> = chars.filter(|c| !c.is_whitespace()).collect();
    let mut index = BTreeMap::new();
    for (j, w) in chars.windows(5).enumerate() {
        let key: Context = w.try_into().unwrap();
        index
            .entry(key)
            .and_modify(|hit| *hit = None)
            .or_insert(Some(j + 2));
    }
    index
}

fn agreed(
    text: &str,
    readings: &[&str],
    disputed: &BTreeSet<usize>,
    wanted: &BTreeSet<char>,
) -> Vec<Context> {
    if readings.len() < 2 {
        return vec![];
    }
    let offsets: Vec<_> = text
        .chars()
        .enumerate()
        .filter_map(|(i, c)| (!c.is_whitespace()).then_some(i))
        .collect();
    let mut keys: Vec<_> = windows(text.chars())
        .into_iter()
        .filter_map(|(key, pos)| {
            (wanted.contains(&key[2]) && !disputed.contains(&offsets[pos?])).then_some(key)
        })
        .collect();
    for reading in readings {
        if keys.is_empty() {
            break;
        }
        let index = windows(reading.chars());
        keys.retain(|k| matches!(index.get(k), Some(Some(_))));
    }
    keys
}

// The integer edges of a tight crop can displace ink by a pixel on
// the 40x40 grid. Align without wrapping or discarding edge energy.
fn aligned(a: &GrayImage, b: &GrayImage) -> f32 {
    if a.dimensions() != b.dimensions() || a.width() < 2 || a.height() < 2 {
        return 0.;
    }
    let (w, h) = (a.width() as i32, a.height() as i32);
    let energy = |img: &GrayImage| {
        img.as_raw()
            .iter()
            .map(|&x| u64::from(x).pow(2))
            .sum::<u64>()
    };
    let norm = (energy(a) as f64 * energy(b) as f64).sqrt().max(1.);
    let mut best = 0u64;
    for dy in -1i32..=1 {
        for dx in -1i32..=1 {
            let mut dot = 0u64;
            for y in (-dy).max(0)..h - dy.max(0) {
                let n = (w - dx.abs()) as usize;
                let i = (w * y + (-dx).max(0)) as usize;
                let j = (w * (y + dy) + dx.max(0)) as usize;
                for (&x, &z) in a.as_raw()[i..i + n].iter().zip(&b.as_raw()[j..j + n]) {
                    dot += u64::from(x) * u64::from(z);
                }
            }
            best = best.max(dot);
        }
    }
    (best as f64 / norm).min(1.) as f32
}

struct Evidence {
    samples: usize,
    score: Option<f32>,
    references: Vec<Value>,
}

impl Library {
    pub(super) fn learn(
        scanner: &mut Scanner,
        base: &Pages,
        scans: &BTreeMap<String, Pages>,
        issues: &[Value],
    ) -> Self {
        let mut lib = Self::default();
        if base.len() <= MIN_PAGES
            || !scans.contains_key("detail")
            || !scans.contains_key("tesseract")
        {
            return lib;
        }
        let mut wanted: BTreeSet<_> = issues
            .iter()
            .filter_map(eligible)
            .flat_map(|(a, b)| [a, b])
            .collect();
        let mut disputed = BTreeMap::<usize, BTreeSet<usize>>::new();
        for i in issues {
            if let (Some(n), Some(a), Some(b)) =
                (i["page"].as_u64(), i["start"].as_u64(), i["end"].as_u64())
            {
                disputed
                    .entry(n as usize)
                    .or_default()
                    .extend(a as usize..b as usize);
            }
        }
        for (idx, (n, text)) in base.iter().enumerate() {
            if wanted.is_empty() || lib.count >= TOTAL {
                break;
            }
            progress("learnGlyphs", idx + 1, base.len());
            if !text.chars().any(|c| wanted.contains(&c)) {
                continue;
            }
            let readings: Vec<_> = scans
                .values()
                .filter_map(|pages| {
                    pages
                        .binary_search_by_key(n, |p| p.0)
                        .ok()
                        .map(|j| pages[j].1.as_str())
                })
                .collect();
            if readings.len() != scans.len() {
                continue;
            }
            let keys = agreed(text, &readings, disputed.entry(*n).or_default(), &wanted);
            if keys.is_empty() {
                continue;
            }
            let Ok((img, raw)) = scanner.glyph_page(*n) else {
                continue;
            };
            let boxes = shape::symbols(&raw, img.height());
            let index = windows(boxes.iter().map(|b| b.ch));
            for key in keys {
                if lib.count >= TOTAL {
                    break;
                }
                let ch = key[2];
                if !wanted.contains(&ch) {
                    continue;
                }
                let Some(&Some(j)) = index.get(&key) else {
                    continue;
                };
                if let Some(v) = lib.samples.get(&ch) {
                    if v.iter().any(|s| s.context == key)
                        || v.iter().filter(|s| s.page == *n).count() >= 2
                    {
                        continue;
                    }
                }
                let Some(bounds) = super::segment::locate(&img, &boxes, j).bounds else {
                    continue;
                };
                let Some(ink) = shape::scan(&img, bounds) else {
                    continue;
                };
                let v = lib.samples.entry(ch).or_default();
                v.push(Sample {
                    page: *n,
                    bounds,
                    context: key,
                    ink,
                });
                lib.count += 1;
                if v.len() >= PER_CHAR {
                    wanted.remove(&ch);
                }
            }
        }
        lib
    }

    // Each page casts at most one vote. The third best match is a lower
    // bound on the similarity found on three independent reference pages.
    fn score(&self, ch: char, page: usize, ink: &GrayImage) -> Evidence {
        let mut by_page = BTreeMap::<usize, (f32, [u32; 4])>::new();
        let mut count = 0;
        for s in self
            .samples
            .get(&ch)
            .into_iter()
            .flatten()
            .filter(|s| s.page != page)
        {
            count += 1;
            let score = aligned(ink, &s.ink);
            let best = by_page.entry(s.page).or_insert((score, s.bounds));
            if score > best.0 {
                *best = (score, s.bounds);
            }
        }
        let mut votes: Vec<_> = by_page
            .into_iter()
            .map(|(page, (score, bounds))| (score, page, bounds))
            .collect();
        votes.sort_by(|a, b| b.0.total_cmp(&a.0));
        let score = votes.get(MIN_PAGES - 1).map(|v| v.0);
        let references = votes
            .into_iter()
            .take(MIN_PAGES)
            .map(|(score, page, bounds)| json!({"page":page,"box400dpi":bounds,"score":score}))
            .collect();
        Evidence {
            samples: count,
            score,
            references,
        }
    }

    pub(super) fn compare(
        &self,
        page: usize,
        ink: &GrayImage,
        old: char,
        new: char,
        fonts: Option<(f32, f32)>,
    ) -> Value {
        let a = self.score(old, page, ink);
        let b = self.score(new, page, ink);
        json!({
            "originalSamples":a.samples, "candidateSamples":b.samples,
            "originalScore":a.score, "candidateScore":b.score,
            "originalReferences":a.references, "candidateReferences":b.references,
            "decision":decision(a.score,b.score,fonts)
        })
    }

    pub(super) fn summary(&self, issues: &[Value]) -> Value {
        let mut compared = 0;
        let mut applied = 0;
        let mut vetoed = 0;
        for i in issues {
            let g = &i["glyph"];
            let b = &g["book"];
            if b["originalScore"].is_number() || b["candidateScore"].is_number() {
                compared += 1;
            }
            if b["decision"] == "support" && g["status"] == "applied" {
                applied += 1;
            }
            if b["decision"] == "veto" {
                vetoed += 1;
            }
        }
        json!({"samples":self.count,"characters":self.samples.len(),"compared":compared,"applied":applied,"vetoed":vetoed})
    }
}

fn decision(a: Option<f32>, b: Option<f32>, fonts: Option<(f32, f32)>) -> &'static str {
    if a.is_some_and(|x| x >= 0.92 && b.is_none_or(|y| x >= y - 0.025))
        && fonts.is_some_and(|(x, y)| super::decisive(x, y))
    {
        return "veto";
    }
    if fonts.is_some_and(|(x, y)| x >= y + 0.03) {
        return "inconclusive";
    }
    match (a, b) {
        (Some(x), Some(y)) if y >= 0.92 && y - x >= 0.065 => "support",
        // The erroneous character is often absent from the entire book.
        // In its absence require a near-identical match and no font tie.
        (None, Some(y)) if y >= 0.95 && fonts.is_none_or(|(a, b)| b - a >= 0.04) => "support",
        _ => "inconclusive",
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use image::Luma;
    #[test]
    fn require_unique_agreement_and_use_original_unicode_offsets() {
        let wanted = BTreeSet::from(['晴']);
        let text = "🌱天\n晴朗了";
        let clean = "🌱天晴朗了";
        let duplicated = clean.repeat(2);
        let read = |from: &str, scans: &[&str], exclude: &[usize]| {
            agreed(from, scans, &exclude.iter().copied().collect(), &wanted)
        };
        assert_eq!(
            read(text, &[clean, clean], &[]),
            vec![['🌱', '天', '晴', '朗', '了']]
        );
        assert!(read(text, &[clean, clean], &[3]).is_empty());
        assert!(read(text, &[clean], &[]).is_empty());
        assert!(read(text, &[clean, "🌱天睛朗了"], &[]).is_empty());
        assert!(read(text, &[clean, &duplicated], &[]).is_empty());
        assert!(read(&duplicated, &[clean, clean], &[]).is_empty());
    }
    #[test]
    fn small_translation_is_tolerated_but_ink_never_wraps() {
        let line = |col| GrayImage::from_fn(40, 40, |x, _| Luma([if x == col { 255 } else { 0 }]));
        assert_eq!(aligned(&line(21), &line(22)), 1.);
        assert_eq!(aligned(&line(0), &line(39)), 0.);
        assert_eq!(aligned(&line(0), &line(2)), 0.);
    }
    fn strokes(horizontal: bool) -> GrayImage {
        GrayImage::from_fn(40, 40, |x, y| {
            Luma([if (if horizontal { y } else { x }) % 8 < 3 {
                255
            } else {
                0
            }])
        })
    }
    fn sample(page: usize, horizontal: bool) -> Sample {
        Sample {
            page,
            bounds: [0, 0, 40, 40],
            context: ['書', '中', '漢', '字', '形'],
            ink: strokes(horizontal),
        }
    }
    #[test]
    fn exclude_target_and_count_at_most_one_vote_per_page() {
        let mut lib = Library::default();
        lib.samples.insert(
            '甲',
            vec![
                sample(1, true),
                sample(2, true),
                sample(2, true),
                sample(3, true),
            ],
        );
        let result = lib.score('甲', 1, &strokes(true));
        assert_eq!((result.samples, result.score), (3, None));
        assert_eq!(
            result
                .references
                .iter()
                .map(|r| r["page"].as_u64().unwrap())
                .collect::<Vec<_>>(),
            vec![2, 3]
        );
        assert_eq!(lib.score('甲', 4, &strokes(true)).score, Some(1.));
        lib.samples.get_mut(&'甲').unwrap().push(sample(4, false));
        assert!(lib.score('甲', 1, &strokes(true)).score.unwrap() < 0.5);
        assert_eq!(Library::default().score('甲', 1, &strokes(true)).samples, 0);
    }
    #[test]
    fn consensus_can_rescue_a_missing_font_or_block_a_font_edit() {
        let mut lib = Library::default();
        lib.samples
            .insert('甲', (1..=4).map(|p| sample(p, true)).collect());
        lib.samples
            .insert('乙', (1..=4).map(|p| sample(p, false)).collect());
        let compare = |horizontal, fonts| lib.compare(1, &strokes(horizontal), '甲', '乙', fonts);
        assert_eq!(compare(false, None)["decision"], "support");
        assert_eq!(compare(true, Some((0.55, 0.89)))["decision"], "veto");
        assert_eq!(
            compare(false, Some((0.9, 0.55)))["decision"],
            "inconclusive"
        );
        assert_eq!(compare(true, None)["decision"], "inconclusive");
    }
    #[test]
    fn sparse_conflicting_or_ambiguous_evidence_cannot_initiate_a_change() {
        for (a, b, f) in [
            (None, None, None),
            (None, Some(0.94), None),
            (Some(0.89), Some(0.94), None),
            (Some(0.4), Some(0.91), None),
            (None, Some(0.98), Some((0.9, 0.91))),
        ] {
            assert_eq!(decision(a, b, f), "inconclusive");
        }
        assert_eq!(decision(Some(0.96), Some(0.97), Some((0.55, 0.91))), "veto");
    }
}

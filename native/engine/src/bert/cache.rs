//! Page scores on disk, readable by both this engine and `src/ocr2epub/local_lm.py`.
//!
//! An entry carries the hash of its page text and of its own scores. Anything that does not
//! verify is a miss, so a damaged or outdated file is only ever recomputed.

use super::{sha256, Gap, Score};
use anyhow::{Context, Result};
use serde::{Deserialize, Serialize};
use std::collections::BTreeMap;
use std::{fmt::Write as _, fs, io::Write as _, path::Path};

// Fields in alphabetical order, as the Python implementation writes them.
#[derive(Serialize, Deserialize)]
struct Entry<T> {
    hash: String,
    scores: T,
    text_sha256: String,
}

pub(super) fn create_folder(path: &Path) -> Result<()> {
    let mut builder = fs::DirBuilder::new();
    builder.recursive(true);
    #[cfg(unix)]
    std::os::unix::fs::DirBuilderExt::mode(&mut builder, 0o700);
    builder
        .create(path)
        .context("Could not create the score cache")
}

/// Return verified scores for a page text of `length` characters.
pub(super) fn read(path: &Path, key: &str, length: usize) -> Option<Vec<Score>> {
    let entry: Entry<Vec<Score>> = serde_json::from_slice(&fs::read(path).ok()?).ok()?;
    let valid = entry.text_sha256 == key
        && entry.hash == digest(&entry.scores)
        && entry.scores.iter().all(|score| score.offset < length);
    valid.then_some(entry.scores)
}

pub(super) fn write(path: &Path, key: &str, scores: &[Score]) -> Result<()> {
    let entry = Entry {
        hash: digest(scores),
        scores,
        text_sha256: key.to_owned(),
    };
    persist(path, &entry)
}

fn persist(path: &Path, entry: &impl Serialize) -> Result<()> {
    let mut bytes = serde_json::to_vec_pretty(entry)?;
    bytes.push(b'\n');
    replace(path, &bytes)
}

/// Save a complete file or none, whatever other processes read or write meanwhile.
pub(super) fn replace(path: &Path, bytes: &[u8]) -> Result<()> {
    let folder = path.parent().context("The score cache has no folder")?;
    let mut file = tempfile::NamedTempFile::new_in(folder)?;
    file.write_all(bytes)?;
    file.persist(path)
        .context("Could not save the score cache")?;
    Ok(())
}

// Insertion candidates are only known after OCR alignment. Keep their scores
// separate so older page entries remain usable and a partial set can grow.
#[derive(Serialize, Deserialize)]
struct GapEntry {
    checksum: String,
    gaps: BTreeMap<usize, Gap>,
}

fn gap_checksum(key: &str, gaps: &BTreeMap<usize, Gap>) -> Result<String> {
    Ok(sha256(&serde_json::to_string(&(key, gaps))?))
}

pub(super) fn read_gaps(path: &Path, key: &str, length: usize) -> Option<BTreeMap<usize, Gap>> {
    let entry: GapEntry = serde_json::from_slice(&fs::read(path).ok()?).ok()?;
    let valid = entry.gaps.iter().all(|(&offset, gap)| {
        offset == gap.offset && offset <= length && (0.0..=1.0).contains(&gap.prob)
    }) && entry.checksum == gap_checksum(key, &entry.gaps).ok()?;
    valid.then_some(entry.gaps)
}

pub(super) fn write_gaps(path: &Path, key: &str, gaps: BTreeMap<usize, Gap>) -> Result<()> {
    create_folder(path.parent().context("Missing gap cache folder")?)?;
    persist(
        path,
        &GapEntry {
            checksum: gap_checksum(key, &gaps)?,
            gaps,
        },
    )
}

/// Hash the text Python's `json.dumps(scores, sort_keys=True)` produces.
fn digest(scores: &[Score]) -> String {
    let rows: Vec<String> = scores
        .iter()
        .map(|score| {
            let (gap, prob) = (python_float(score.gap), python_float(score.prob));
            let (offset, top) = (score.offset, python_string(&score.top));
            format!(r#"{{"gap": {gap}, "offset": {offset}, "prob": {prob}, "top": {top}}}"#)
        })
        .collect();
    sha256(&format!("[{}]", rows.join(", ")))
}

fn python_float(value: f64) -> String {
    if value == 0.0 || value.abs() >= 1e-4 {
        return format!("{value:?}");
    }
    // Python pads the exponent of small numbers to two digits.
    let text = format!("{value:e}");
    match text.split_once("e-") {
        Some((digits, exponent)) => format!("{digits}e-{exponent:0>2}"),
        None => text,
    }
}

/// No vocabulary entry holds a control character, so those need no short escapes.
fn python_string(text: &str) -> String {
    let mut out = String::from("\"");
    for c in text.chars() {
        match c {
            '"' | '\\' => out.extend(['\\', c]),
            ' '..='~' => out.push(c),
            _ => {
                for unit in c.encode_utf16(&mut [0; 2]) {
                    let _ = write!(out, "\\u{unit:04x}");
                }
            }
        }
    }
    out.push('"');
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn digest_matches_python_json() {
        let score = |offset, top: &str, gap, prob| Score {
            gap,
            offset,
            prob,
            top: top.into(),
        };
        let scores = [
            score(0, "书", 0.0, 0.99),
            score(3, "\"", 12.345, 1e-6),
            score(5, "\\\u{20bb7}", 0.001, 2.5e-5),
        ];
        assert_eq!(
            digest(&scores),
            "4be60f6542b5d7afd091a53df08451ea74773d3c8a0da211479cda81733e7d11"
        );
        // Values survive the file, so a reread entry keeps its hash.
        let text = serde_json::to_string(&scores.to_vec()).unwrap();
        let again: Vec<Score> = serde_json::from_str(&text).unwrap();
        assert_eq!(digest(&again), digest(&scores));
        assert_eq!(python_float(0.0001), "0.0001");
    }
}

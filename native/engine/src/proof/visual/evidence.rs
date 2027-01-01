use super::super::{compact, describe, diff, Finding, Terms};
use anyhow::{ensure, Result};
use serde_json::{json, Value};
use std::collections::BTreeMap;

// A band is an estimate only. It must independently align to unique text on
// both sides before we can use it as evidence. Never infer missing margins.
fn anchor(whole: &[char], part: &[char], reverse: bool) -> Option<(usize, usize)> {
    let n = 8;
    for d in 0..=part.len().saturating_sub(n).min(80) {
        let offset = if reverse {
            part.len().checked_sub(n + d)?
        } else {
            d
        };
        let pattern = part.get(offset..offset + n)?;
        let mut hits = whole.windows(n).enumerate().filter(|(_, w)| *w == pattern);
        let Some((pos, _)) = hits.next() else {
            continue;
        };
        if hits.next().is_none() {
            return Some((pos, offset));
        }
    }
    None
}

fn visible(text: &[char]) -> (Vec<char>, Vec<usize>) {
    text.iter()
        .enumerate()
        .filter(|(_, c)| !c.is_whitespace())
        .map(|(i, c)| (*c, i))
        .unzip()
}

pub fn merge(
    page: usize,
    base: &str,
    reading: &str,
    cropped: bool,
    issues: &mut Vec<Value>,
    scans: &[(&str, Vec<diff::Difference>)],
) -> Result<usize> {
    let text: Vec<_> = base.chars().collect();
    let scan: Vec<_> = reading.chars().collect();

    let (start, end, lo, hi) = if cropped {
        let (a, ai) = visible(&text);
        let (b, bi) = visible(&scan);
        let (x, i) = anchor(&a, &b, false).ok_or_else(|| anyhow::anyhow!("局部影像未能定位"))?;
        let (y, j) = anchor(&a, &b, true).ok_or_else(|| anyhow::anyhow!("局部影像未能定位"))?;
        ensure!(y >= x + 8 && j >= i + 8, "局部影像讀序不符");
        (ai[x], ai[y + 7] + 1, bi[i], bi[j + 7] + 1)
    } else {
        (0, text.len(), 0, scan.len())
    };
    let slice = &text[start..end];
    let other = &scan[lo..hi];
    let mut changes = BTreeMap::new();
    let mut edits = 0;
    for d in diff::compare(slice, other) {
        edits += (d.end - d.start).max(d.other_end - d.other_start);
        changes.insert(
            (d.start + start, d.end + start),
            (
                d.kind,
                other[d.other_start..d.other_end].iter().collect::<String>(),
            ),
        );
    }
    ensure!(
        slice.is_empty() || edits <= 12.max(slice.len().max(other.len()) * 45 / 100),
        "視覺讀法與原頁差異過大，未採用"
    );
    let mut count = 0;
    let mut used = std::collections::BTreeSet::new();
    for issue in issues.iter_mut().filter(|v| v["page"] == page) {
        let s = issue["start"].as_u64().unwrap() as usize;
        let e = issue["end"].as_u64().unwrap() as usize;
        if s < start || e > end || cropped && (s == start || e == end) {
            continue;
        }
        let original = issue["original"].as_str().unwrap_or_default();
        let (value, verdict) = if let Some((_, value)) = changes.get(&(s, e)) {
            used.insert((s, e));
            let verdict = if compact(value.chars())
                == compact(issue["candidate"].as_str().unwrap_or("").chars())
            {
                "candidate"
            } else {
                "other"
            };
            (value.as_str(), verdict)
        } else {
            if changes.keys().any(|&(l, r)| l <= e && r >= s) {
                continue;
            }
            (original, "original")
        };
        let form = compact(value.chars());
        let support = |names: [&str; 2]| {
            if verdict == "original" {
                // The normal report stores only alternatives. Count positive
                // agreement only from a nonempty pass with no overlapping edit.
                return scans.iter().any(|(name, changes)| {
                    names.contains(name) && !changes.iter().any(|d| d.start <= e && d.end >= s)
                });
            }
            names.iter().any(|name| {
                issue["options"][*name]
                    .as_str()
                    .is_some_and(|v| compact(v.chars()) == form)
            })
        };
        let weight = 1
            + usize::from(support(["vision", "zoom"]))
            + usize::from(support(["tesseract", "detail"]));
        issue["visual"] = json!({"reading":value,"verdict":verdict,"weight":weight});
        count += 1;
    }
    let terms = Terms::count(std::iter::once(&text));
    for (range, (kind, value)) in changes {
        if used.contains(&range) {
            continue;
        }
        let mut f = Finding::new(kind);
        f.options.push(("visual", value.clone()));
        let mut item = describe(page, &text, range, f, &terms);
        item["category"] = json!("visual");
        item["visual"] = json!({"reading":value,"verdict":"new","weight":1});
        item["editable"] = json!(false);
        issues.push(item);
        count += 1;
    }
    Ok(count)
}

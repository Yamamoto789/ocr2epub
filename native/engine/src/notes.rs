// Resolve small superscript disputes as review evidence only. Never infer an
// unseen number from the surrounding sequence or send it to the glyph editor.
use crate::{ocr::Scanner, Pages};
use serde_json::{json, Value};
use std::collections::BTreeMap;
#[derive(Debug)]
struct Marker {
    start: usize,
    end: usize,
    number: String,
    left: String,
    right: String,
}
fn markers(text: &str) -> Vec<Marker> {
    let raw: Vec<_> = text.chars().collect();
    let v: Vec<_> = raw
        .iter()
        .copied()
        .enumerate()
        .filter(|(_, c)| !c.is_whitespace())
        .collect();
    let mut result = vec![];
    for i in 4..v.len() {
        if !v[i].1.is_ascii_digit() || !"。！？；」』）】".contains(v[i - 1].1) {
            continue;
        }
        let len = v[i..]
            .iter()
            .take_while(|(_, c)| c.is_ascii_digit())
            .count();
        if len > 3 || i + len + 4 > v.len() || !crate::bert::is_chinese(v[i + len].1) {
            continue;
        }
        let part = |a: usize, b: usize| v[a..b].iter().map(|x| x.1).collect::<String>();
        let right = part(i + len, i + len + 4);
        if right.starts_with(['年', '月', '日', '萬', '万', '億', '亿', '元', '歲', '岁'])
        {
            continue;
        }
        result.push(Marker {
            start: v[i].0,
            end: v[i + len - 1].0 + 1,
            number: part(i, i + len),
            left: part(i - 4, i),
            right,
        });
        if result.len() == 64 {
            break;
        }
    }
    result
}
fn unique<'a>(m: &Marker, all: &'a [Marker]) -> Option<&'a str> {
    let mut hits = all
        .iter()
        .filter(|v| v.left == m.left && v.right == m.right);
    let first = hits.next()?;
    hits.next().is_none().then_some(first.number.as_str())
}
pub fn review(
    scanner: &mut Scanner,
    base: &Pages,
    scans: &BTreeMap<String, Pages>,
    report: &mut Value,
) {
    let apple = scans.contains_key("zoom");
    let Some(large) = scans.get(if apple { "zoom" } else { "detail" }) else {
        return;
    };
    let mut added = vec![];
    let mut retries = 0;
    for (n, text) in base {
        let primary = markers(text);
        if primary.is_empty() {
            continue;
        }
        let Ok(idx) = large.binary_search_by_key(n, |v| v.0) else {
            continue;
        };
        let zoom = markers(&large[idx].1);
        let mut detail = None;
        for m in &primary {
            if unique(m, &primary).is_none() {
                continue;
            }
            let Some(alt) = unique(m, &zoom).filter(|&v| v != m.number) else {
                continue;
            };
            let extra = detail.get_or_insert_with(|| {
                if retries >= 64 {
                    return Vec::new();
                }
                retries += 1;
                scanner
                    .read(*n, if apple { "fine-vision" } else { "fine-detail" })
                    .ok()
                    .map(|r| markers(&r.text))
                    .unwrap_or_default()
            });
            let third = unique(m, extra);
            let chars: Vec<_> = text.chars().collect();
            let range = |a: usize, b: usize| chars[a..b].iter().collect::<String>();
            let mut options = json!({"enlarged":alt});
            if let Some(v) = third {
                options["fine"] = json!(v);
            }
            added.push(json!({"id":format!("note-{n}-{}",m.start),"page":n,"start":m.start,"end":m.end,
    "original":range(m.start,m.end),"candidate":alt,"before":range(m.start.saturating_sub(12),m.start),
    "after":range(m.end,(m.end+12).min(chars.len())),"options":options,"category":"footnote","kind":"replace",
    "editable":false,"box":[],"confirmed":third==Some(alt)}));
        }
    }
    let count = added.len();
    if count > 0 {
        let issues = report["issues"].as_array_mut().unwrap();
        added.append(issues);
        *issues = added;
        report["summary"]["differences"] = json!(issues.len());
        report["summary"]["categories"]["footnote"] = json!(count);
    }
    report["summary"]["footnotes"] = json!({"rereadPages":retries,"review":count});
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn ignores_dates_and_ambiguous_anchors() {
        let a = markers("文中記載。2 1仍可對照。1998年重新整理。10月出版。");
        assert_eq!(a.len(), 1);
        assert_eq!(a[0].number, "21");
        let b = markers("文中記載。2仍可對照");
        assert_eq!(unique(&a[0], &b), Some("2"));
        assert!(unique(&a[0], &markers("文中記載。2仍可對照文中記載。3仍可對照")).is_none());
    }
}

use crate::{
    contents::{key, Entry},
    ocr::Scanner,
    pdf::positions::{Fragment, GRID},
    Pages,
};
use std::collections::{BTreeSet, HashSet};
pub(super) type Hit = (usize, [f32; 4], usize);

// The text layer can store folios separately from the titles. Join only
// fragments whose vertical centres agree, then read from left to right.
fn rows(mut parts: Vec<Fragment>) -> Vec<Fragment> {
    parts.retain(|(s, [x, y, u, v])| {
        !s.is_empty()
            && *x >= 0
            && *y >= 0
            && *u <= GRID
            && *v <= GRID
            && x < u
            && y < v
            && v - y < 800
    });
    // Tesseract can give adjacent glyphs the same left edge. Retain
    // recognition order for ties even after grouping by vertical centre.
    let mut parts: Vec<_> = parts.into_iter().enumerate().collect();
    parts.sort_by_key(|(_, (_, r))| r[1] + r[3]);
    let mut result = vec![];
    while !parts.is_empty() {
        let [_, y, _, b] = parts[0].1 .1;
        let count = parts
            .iter()
            .take_while(|(_, (_, r))| r[1] + r[3] - y - b <= (b - y).max(r[3] - r[1]))
            .count();
        let mut row: Vec<_> = parts.drain(..count).collect();
        row.sort_by_key(|(index, (_, r))| (r[0], *index));
        let mut text = String::new();
        let mut area = [GRID, GRID, 0, 0];
        for (_, (s, [x, y, u, v])) in row {
            text.push_str(&s);
            area = [
                area[0].min(x),
                area[1].min(y),
                area[2].max(u),
                area[3].max(v),
            ];
        }
        result.push((text, area));
    }
    result
}
fn title(s: &str) -> Vec<char> {
    key(s.split("——").next().unwrap_or(s))
        .into_iter()
        .take(120)
        .collect()
}
fn matches(line: &[char], name: &[char]) -> bool {
    if name.len() < 2 || line.len() < name.len() || line.len() > name.len() + 12 {
        return false;
    }
    line.windows(name.len()).enumerate().any(|(i, w)| {
        let pre = &line[..i];
        let post = &line[i + name.len()..];
        // Never stretch a hit across a second column or a sentence.
        let folio = |c: &char| c.is_ascii_digit();
        let roman = |c: &char| "ivxlcdm".contains(*c);
        let prefix =
            pre.is_empty() || (pre.len() <= 6 && (pre.iter().all(folio) || pre.iter().all(roman)));
        if (!post.is_empty() && name.last().is_some_and(folio))
            || !prefix
            || !(post.iter().all(folio)
                || (!pre.is_empty() && post.len() <= 5 && post.iter().all(|c| !c.is_ascii())))
        {
            return false;
        }
        let differences = w.iter().zip(name).filter(|(a, b)| a != b).count();
        differences == 0
            || (name.len() >= 5
                && differences * 5 <= name.len()
                && w.iter().zip(name).all(|(a, b)| {
                    a == b
                        || (!a.is_ascii()
                            && !b.is_ascii()
                            && !a.is_numeric()
                            && !b.is_numeric()
                            && !"一二三四五六七八九十百千〇零".contains(*a)
                            && !"一二三四五六七八九十百千〇零".contains(*b))
                }))
    })
}
// A damaged text layer can substitute a Latin letter for one Han glyph.
// Require a unique target and a printed folio offset corroborated on this page.
fn leading_number(s: &[char]) -> Option<(usize, &[char])> {
    let i = s.iter().take_while(|c| c.is_ascii_digit()).count();
    if !(1..=5).contains(&i) {
        return None;
    }
    Some((s[..i].iter().collect::<String>().parse().ok()?, &s[i..]))
}
fn offset(
    rows: &[(Vec<char>, [i32; 4])],
    titles: &[Vec<char>],
    entries: &[Entry],
) -> Option<usize> {
    let mut votes = std::collections::HashMap::new();
    for (text, _) in rows {
        let Some((n, name)) = leading_number(text) else {
            continue;
        };
        let mut found = titles
            .iter()
            .enumerate()
            .filter(|(_, v)| v.len() >= 4 && v.as_slice() == name);
        if let Some((i, _)) = found.next() {
            if found.next().is_none() {
                if let Some(delta) = entries[i].page.checked_sub(n) {
                    votes.entry(delta).or_insert_with(HashSet::new).insert(n);
                }
            }
        }
    }
    let mut accepted = votes.into_iter().filter(|(_, nums)| nums.len() >= 2);
    let delta = accepted.next()?.0;
    accepted.next().is_none().then_some(delta)
}
fn damaged(line: &[char], name: &[char], page: usize, delta: Option<usize>) -> bool {
    let Some((n, text)) = leading_number(line) else {
        return false;
    };
    if name.len() < 7 || text.len() != name.len() || delta.is_none() || page.checked_sub(n) != delta
    {
        return false;
    }
    let mut diff = text.iter().zip(name).filter(|(a, b)| a != b);
    diff.next()
        .is_some_and(|(a, b)| a.is_ascii_alphabetic() && ('\u{3400}'..='\u{9fff}').contains(b))
        && diff.next().is_none()
}
fn locate(
    parts: Vec<Fragment>,
    titles: &[Vec<char>],
    entries: &[Entry],
    page: usize,
) -> Vec<([i32; 4], usize)> {
    let mut candidates = vec![];
    let mut seen = HashSet::new();
    let mut repeats = HashSet::new();
    let lines: Vec<_> = rows(parts).into_iter().map(|(s, r)| (key(&s), r)).collect();
    let delta = offset(&lines, titles, entries);
    for (line, mut r) in lines {
        let mut possible = titles.iter().enumerate().filter(|(i, name)| {
            entries[*i].page != page
                && (matches(&line, name) || damaged(&line, name, entries[*i].page, delta))
        });
        let Some((i, _)) = possible.next() else {
            continue;
        };
        if possible.next().is_some() {
            continue;
        }
        if !seen.insert(i) {
            repeats.insert(i);
            continue;
        }
        let pad = ((r[3] - r[1]) / 6).clamp(4, 30);
        r = [
            (r[0] - 30).max(0),
            (r[1] - pad).max(0),
            (r[2] + 30).min(GRID),
            (r[3] + pad).min(GRID),
        ];
        candidates.push((r, i));
    }
    candidates.retain(|(_, i)| !repeats.contains(i));
    if candidates.windows(2).any(|w| w[0].1 >= w[1].1) {
        return vec![];
    }
    candidates
}
pub(super) fn find(
    scanner: &Scanner,
    apple: bool,
    pages: &Pages,
    entries: &[Entry],
    listing: &[usize],
) -> Vec<Hit> {
    if entries.len() < 2 || entries.len() > 4000 {
        return vec![];
    }
    let mut sources: BTreeSet<_> = listing.iter().copied().collect();
    let is_toc = |s: &str| {
        matches!(
            key(s).into_iter().collect::<String>().as_str(),
            "目录" | "总目录" | "contents" | "tableofcontents"
        )
    };
    for n in entries
        .iter()
        .filter(|e| is_toc(&e.title))
        .map(|e| e.page)
        .chain(
            pages
                .iter()
                .filter(|(_, s)| s.lines().take(4).any(is_toc))
                .map(|p| p.0),
        )
    {
        let stop = entries
            .iter()
            .filter(|e| e.page > n)
            .map(|e| e.page)
            .min()
            .unwrap_or(n + 2);
        sources.extend(n..stop.min(n + 12).min(scanner.doc.count + 1));
    }
    let titles: Vec<_> = entries.iter().map(|e| title(&e.title)).collect();
    let mut out = vec![];
    for n in sources.into_iter().take(48) {
        let mut hits = locate(
            scanner.doc.fragments(n).unwrap_or_default(),
            &titles,
            entries,
            n,
        );
        if hits.len() < 2 && scanner.doc.scanned(n).unwrap_or(false) {
            if let Ok(parts) = scanner.toc_fragments(n, apple) {
                let ocr = locate(parts, &titles, entries, n);
                if ocr.len() > hits.len() {
                    hits = ocr;
                }
            }
        }
        if hits.len() >= 2 {
            for (r, i) in hits {
                if let Ok(rect) = scanner.doc.page_rect(n, r) {
                    out.push((n, rect, entries[i].page));
                }
            }
        }
    }
    out
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn shared_left_edge_preserves_reading_order() {
        let result = rows(vec![
            ("L".into(), [20, 40, 50, 160]),
            ("i".into(), [20, 40, 80, 125]),
        ]);
        assert_eq!(result[0].0, "Li");
    }
    #[test]
    fn folios_corroborate_one_bad_glyph() {
        let line = key("31道路與城t的變化");
        let name = key("道路與城市的變化");
        assert!(damaged(&line, &name, 41, Some(10)));
        assert!(!damaged(&line, &name, 40, Some(10)));
        assert!(!damaged(&line, &name, 41, None));
        assert!(!damaged(&key("31道路與城t的變a"), &name, 41, Some(10)));
    }
    #[test]
    fn separate_numbers_titles_and_comments() {
        let entries = [
            Entry {
                title: "第一章 初始".into(),
                page: 5,
                level: 1,
            },
            Entry {
                title: "第二章 歸途".into(),
                page: 7,
                level: 1,
            },
        ];
        let titles = entries.iter().map(|e| title(&e.title)).collect::<Vec<_>>();
        let line = |s: &str, x, y| (s.to_string(), [x, y, x + 300, y + 100]);
        let hits = locate(
            vec![
                line("1", 900, 500),
                line("第一章初始", 200, 501),
                line("摘要文字", 200, 700),
                line("第二章歸途", 200, 901),
            ],
            &titles,
            &entries,
            2,
        );
        assert_eq!(hits.len(), 2);
        assert!(hits[0].0[2] >= 1200 && hits[0].0[3] < 700);
        assert!(locate(
            vec![line("第一章初始", 100, 300), line("第一章初始", 100, 600)],
            &titles,
            &entries,
            2
        )
        .is_empty());
        assert!(!matches(&key("Chapter 12"), &key("Chapter 13")));
        assert!(!matches(&key("Chapter 12"), &key("Chapter 1")));
        assert!(!matches(&key("第二章同樣標題"), &key("第三章同樣標題")));
        assert!(!matches(&key("第一章初始第二章歸途"), &titles[0]));
    }
}

// Some scans interleave a synopsis between each pair of contents entries,
// with the page number alone on the next OCR line. Do not join synopsis text.
// Infer an offset only from independent chapter titles at page starts.
use crate::contents::Entry;
use std::collections::BTreeMap;

fn key(s: &str) -> String {
    s.chars().filter(|c| c.is_alphanumeric()).take(80).collect()
}
fn caption(s: &str) -> bool {
    let Some(s) = s.strip_prefix('第') else {
        return matches!(s, "后记" | "後記" | "附錄" | "附录");
    };
    s.split_once('章').is_some_and(|(id, title)| {
        !id.is_empty()
            && id
                .chars()
                .all(|c| c.is_numeric() || "一二三四五六七八九十百零".contains(c))
            && !title.is_empty()
    })
}
fn leader(c: char) -> bool {
    c.is_whitespace() || "⋯…•.．·:：—".contains(c)
}
pub(crate) fn split_numbers(pages: &[(usize, String)]) -> Vec<Entry> {
    let mut printed = vec![];
    let mut last = 0;
    for (n, text) in pages.iter().take(64) {
        let lines: Vec<_> = text
            .lines()
            .map(str::trim)
            .filter(|l| !l.is_empty())
            .collect();
        for pair in lines.windows(2) {
            let title = pair[0].trim_end_matches(leader);
            let Ok(number) = pair[1].trim_matches(leader).parse::<usize>() else {
                continue;
            };
            let k = key(title);
            if title.len() == pair[0].len()
                || !caption(&k)
                || k.chars().count() > 48
                || number <= last
                || number > pages.len()
            {
                continue;
            }
            printed.push((*n, title.to_owned(), k, number));
            last = number;
        }
    }
    if printed.len() < 3 {
        return vec![];
    }
    let end = printed.last().unwrap().0;
    let mut offsets = BTreeMap::new();
    let mut hits = BTreeMap::new();
    for (page, text) in pages.iter().filter(|p| p.0 > end) {
        let head = key(text);
        for (_, _, k, num) in &printed {
            if head.starts_with(k) {
                hits.entry(*num).or_insert_with(Vec::new).push(*page)
            }
        }
    }
    for (&num, v) in &hits {
        if let [page] = v.as_slice() {
            if let Some(offset) = page.checked_sub(num) {
                *offsets.entry(offset).or_insert(0) += 1
            }
        }
    }
    let Some((&offset, &votes)) = offsets.iter().max_by_key(|v| v.1) else {
        return vec![];
    };
    if votes < 2 || votes * 2 <= hits.len() {
        return vec![];
    }
    printed
        .into_iter()
        .filter_map(|(_, title, _, num)| {
            let expected = num + offset;
            let targets = hits.get(&num)?;
            let page = if targets.contains(&expected) {
                expected
            } else if targets.len() == 1 && targets[0].abs_diff(expected) <= 2 {
                targets[0]
            } else {
                return None;
            };
            Some(Entry {
                title,
                page,
                level: 1,
            })
        })
        .collect()
}
#[test]
fn never_invent_a_chapter_from_offset_alone() {
    let mut pages: Vec<_> = (1..=10).map(|n| (n, String::new())).collect();
    pages[0].1 = "第一章 起點…\n• 1\n摘要\n第二章 轉折⋯\n：4\n第三章 終點……\n7".into();
    pages[2].1 = "第一章\n起點".into();
    pages[5].1 = "第二章\n轉折".into();
    let found = split_numbers(&pages);
    assert_eq!(found.iter().map(|e| e.page).collect::<Vec<_>>(), vec![3, 6]);
    pages[7].1 = "第三章 終點".into();
    assert_eq!(split_numbers(&pages)[2].page, 8);
    pages[7].1.clear();
    pages[5].1.clear();
    assert!(split_numbers(&pages).is_empty());
}

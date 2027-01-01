mod annotations;
mod hotspots;
// One ordered destination list for both formats. PDF page numbers stay one-based.
use crate::{
    contents::{self, Entry},
    pdf::Pdf,
    Pages,
};
use anyhow::{ensure, Context, Result};
use lopdf::{Bookmark, Document, IncrementalDocument};
use quick_xml::escape::escape;
use serde_json::{json, Value};
use std::{
    collections::{HashMap, HashSet},
    path::Path,
};

fn numeric(s: &str) -> bool {
    let s = s
        .trim()
        .trim_start_matches("PDF")
        .trim_start_matches('第')
        .trim_end_matches(['頁', '页'])
        .trim();
    !s.is_empty() && s.chars().all(|c| c.is_numeric())
}
// Repair a shifted outline only when independent chapter headings corroborate
// the same displacement. Never extrapolate to unverified entries.
fn realign(existing: &mut [Entry], inferred: &[Entry], pages: &Pages) -> bool {
    if inferred.len() < 2 || existing.len() < 2 {
        return false;
    }
    let key = |s: &str| {
        s.chars()
            .filter(|c| c.is_alphanumeric())
            .flat_map(char::to_lowercase)
            .collect::<String>()
    };
    let mut targets = HashMap::new();
    for e in inferred {
        targets
            .entry(key(&e.title))
            .and_modify(|p| *p = None)
            .or_insert(Some(e.page));
    }
    let heads: HashMap<_, _> = pages
        .iter()
        .map(|(n, text)| (*n, key(&text.chars().take(160).collect::<String>())))
        .collect();
    let mut offsets = HashMap::new();
    let mut changes = Vec::new();
    let mut visited = HashSet::new();
    for (i, e) in existing.iter().enumerate() {
        let title = key(&e.title);
        let Some(&Some(n)) = targets.get(&title) else {
            continue;
        };
        if n == e.page
            || title.chars().count() < 4
            || !visited.insert(title.clone())
            || !heads.get(&n).is_some_and(|s| s.starts_with(&title))
            || heads.get(&e.page).is_some_and(|s| s.starts_with(&title))
        {
            continue;
        }
        let offset = n as i64 - e.page as i64;
        offsets.entry(offset).or_insert_with(HashSet::new).insert(n);
        changes.push((i, n, offset));
    }
    let mut proposed = existing.to_vec();
    for (i, n, offset) in changes {
        if offsets[&offset].len() >= 2 {
            proposed[i].page = n;
        }
    }
    if proposed == existing || proposed.windows(2).any(|p| p[0].page > p[1].page) {
        return false;
    }
    existing.clone_from_slice(&proposed);
    true
}
fn choose(pages: &Pages, original: Vec<Entry>) -> (Vec<Entry>, &'static str, Vec<usize>) {
    let available: HashSet<_> = pages.iter().map(|p| p.0).collect();
    let mut seen = HashSet::new();
    let mut existing: Vec<_> = original
        .into_iter()
        .filter(|e| {
            available.contains(&e.page)
                && !numeric(&e.title)
                && seen.insert((e.page, e.title.clone()))
        })
        .collect();
    let (mut inferred, sources) = contents::detect_with_sources(pages);
    let verified = crate::pdf::printed::split_numbers(pages);
    if !verified.is_empty() && verified.len() >= inferred.len() {
        inferred = verified;
    }
    // Front matter alone is common on scans with one numeric bookmark per page.
    let front = |e: &Entry| {
        matches!(
            e.title.trim(),
            "前言"
                | "封面"
                | "书名"
                | "書名"
                | "目录"
                | "目錄"
                | "版权"
                | "版權"
                | "序"
                | "扉页"
                | "扉頁"
        )
    };
    let substantive = existing.iter().filter(|e| !front(e)).count();
    let source = if !inferred.is_empty() && (substantive == 0 || inferred.len() > substantive * 2) {
        existing.retain(|e| front(e) && e.page < inferred[0].page);
        existing.extend(inferred);
        "matched"
    } else if realign(&mut existing, &inferred, pages) {
        "realigned"
    } else {
        "bookmarks"
    };
    existing.retain(|e| available.contains(&e.page) && !e.title.trim().is_empty());
    existing.sort_by_key(|e| e.page);
    let mut last = 0;
    for e in &mut existing {
        e.level = e.level.clamp(1, (last + 1).min(32));
        last = e.level;
    }
    (existing, source, sources)
}
pub fn links(entries: &[Entry]) -> String {
    let mut out = String::new();
    let mut depth = 0;
    for e in entries {
        let n = e.page;
        if depth > 0 {
            if e.level > depth {
                out.push_str("<ol>")
            } else {
                out.push_str("</li>");
                for _ in e.level..depth {
                    out.push_str("</ol></li>")
                }
            }
        }
        out += &format!(
            r#"<li><a href="pages/page-{n:06}.xhtml#section-{n:06}">{}</a>"#,
            escape(&e.title)
        );
        depth = e.level;
    }
    if depth != 0 {
        out.push_str("</li>");
        for _ in 1..depth {
            out.push_str("</ol></li>")
        }
    }
    out
}
fn write_pdf(
    doc: &Pdf,
    entries: &[Entry],
    dir: &Path,
    root: &Path,
    hits: &[hotspots::Hit],
) -> Result<usize> {
    let prev = Document::load_mem(doc.bytes())?;
    ensure!(
        !prev.is_encrypted()
            && !prev.trailer.has(b"Encrypt")
            && !prev.catalog()?.has(b"Perms")
            && !prev
                .objects
                .values()
                .any(|o| o.as_dict().is_ok_and(|d| d.has(b"ByteRange"))),
        "已簽章或加密"
    );
    let pages = prev.get_pages();
    ensure!(pages.len() == doc.count, "頁數不一致");
    let catalog = prev.trailer.get(b"Root")?.as_reference()?;
    let mut inc = IncrementalDocument::create_from(doc.bytes().to_vec(), prev);
    inc.opt_clone_object_to_new_document(catalog)?;
    let pdf = &mut inc.new_document;
    let mut parents = vec![];
    for e in entries {
        parents.truncate(e.level - 1);
        let page = *pages.get(&(e.page as u32)).context("頁碼超出範圍")?;
        let id = pdf.add_bookmark(
            Bookmark::new(e.title.clone(), [0.; 3], 0, page),
            parents.last().copied(),
        );
        parents.push(id);
    }
    let outline = pdf.build_outline().context("空目錄")?;
    pdf.catalog_mut()?.set("Outlines", outline);
    pdf.catalog_mut()?.set("PageMode", "UseOutlines");
    let mut added = 0;
    for group in hits.chunk_by(|a, b| a.0 == b.0) {
        let Some(&page) = pages.get(&(group[0].0 as u32)) else {
            continue;
        };
        let links: Vec<_> = group
            .iter()
            .filter_map(|(_, r, dest)| pages.get(&(*dest as u32)).map(|id| (*r, *id)))
            .collect();
        if let Ok(count) = annotations::append(&mut inc, page, &links) {
            added += count;
        }
    }
    let mut tmp = tempfile::NamedTempFile::new_in(dir)?;
    inc.save_to(&mut tmp)?;
    drop(inc);
    let verified = Pdf::open(root, std::fs::read(tmp.path())?)?;
    let actual = verified.outline()?;
    ensure!(
        verified.count == doc.count
            && actual.len() == entries.len()
            && actual
                .iter()
                .zip(entries)
                .all(|(a, b)| a.title == b.title && a.page == b.page && a.level == b.level),
        "書籤回讀不一致"
    );
    drop(verified);
    tmp.persist_noclobber(dir.join("indexed.pdf"))?;
    Ok(added)
}
pub fn prepare(
    scanner: &crate::ocr::Scanner,
    apple: bool,
    pages: &Pages,
    dir: &Path,
    root: &Path,
) -> (Vec<Entry>, Value) {
    let doc = scanner.doc;
    let (entries, source, sources) = choose(pages, doc.outline().unwrap_or_default());
    let mut summary = json!({"count":entries.len(),"source":if entries.is_empty(){"pages"}else{source},"pdf":false});
    if pages.len() == doc.count && !entries.is_empty() {
        let hits = hotspots::find(scanner, apple, pages, &entries, &sources);
        match write_pdf(doc, &entries, dir, root, &hits) {
            Ok(count) => {
                summary["pdf"] = json!(true);
                summary["printedLinks"] = json!(count);
            }
            Err(e) => {
                eprintln!("PDF outline: {e}");
                summary["warning"] = json!("無法安全寫入或驗證 PDF 書籤，僅輸出 EPUB 目錄");
            }
        }
    }
    (entries, summary)
}
#[cfg(test)]
mod tests {
    use super::*;
    fn item(n: usize, l: usize, s: &str) -> Entry {
        Entry {
            title: s.into(),
            page: n,
            level: l,
        }
    }
    #[test]
    fn repeated_shift_needs_distinct_headings_and_keeps_hierarchy() {
        let pages = vec![
            (2, "".into()),
            (3, "第一章 開頭".into()),
            (4, "".into()),
            (5, "第二章 終點".into()),
            (6, "".into()),
        ];
        let mut outline = vec![
            item(2, 1, "第一章 開頭"),
            item(4, 2, "第二章 終點"),
            item(6, 1, "附錄"),
        ];
        let targets = vec![item(3, 1, "第一章開頭"), item(5, 1, "第二章 終點")];
        assert!(!realign(&mut outline, &targets[..1], &pages));
        assert!(realign(&mut outline, &targets, &pages));
        assert_eq!(
            outline,
            vec![
                item(3, 1, "第一章 開頭"),
                item(5, 2, "第二章 終點"),
                item(6, 1, "附錄")
            ]
        );
    }
    #[test]
    fn nesting_and_escape() {
        let s = links(&[item(2, 1, "A&B"), item(3, 2, "<x>"), item(5, 1, "C")]);
        assert!(s.contains("A&amp;B</a><ol><li>"));
        assert!(s.contains("&lt;x&gt;</a></li></ol></li><li>"));
        assert!(s.contains("page-000005.xhtml#section-000005"));
    }
    #[test]
    fn partial_and_numeric() {
        let (v, _, _) = choose(
            &vec![(2, "".into()), (3, "".into())],
            vec![item(1, 1, "前言"), item(2, 2, "開頭"), item(3, 1, "PDF 3")],
        );
        assert_eq!(v.len(), 1);
        assert_eq!(v[0].level, 1);
    }
}
#[cfg(test)]
#[test]
#[ignore = "requires packaged PDFium"]
fn nested_unicode_and_original_are_verified() -> Result<()> {
    let root = std::path::PathBuf::from(std::env::var_os("OCR2EPUB_TEST_RESOURCES").unwrap());
    let temp = tempfile::tempdir()?;
    let path = crate::sample(temp.path())?;
    let path = Path::new(crate::field(&path, "path")?);
    let bytes = std::fs::read(path)?;
    let doc = Pdf::open(&root, bytes.clone())?;
    assert!(!doc.scanned(1)?);
    let entries = vec![
        Entry {
            level: 1,
            page: 1,
            title: "第一章 & 導讀".into(),
        },
        Entry {
            level: 2,
            page: 2,
            title: "後記（附錄）".into(),
        },
    ];
    write_pdf(&doc, &entries, temp.path(), &root, &[])?;
    let copy = temp.path().join("indexed.pdf");
    let out = std::fs::read(&copy)?;
    assert!(out.starts_with(&bytes));
    assert!(write_pdf(&doc, &entries, temp.path(), &root, &[]).is_err());
    assert_eq!(std::fs::read(path)?, bytes);
    assert_eq!(std::fs::read(copy)?, out);
    Ok(())
}

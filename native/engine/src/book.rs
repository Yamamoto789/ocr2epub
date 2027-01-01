use anyhow::{ensure, Result};
use quick_xml::escape::escape;
use std::{
    fs::File,
    io::{Read, Write},
    path::Path,
};
use zip::{write::SimpleFileOptions, CompressionMethod, ZipArchive, ZipWriter};

pub fn clean(text: &str) -> String {
    text.chars()
        .filter(|&c| {
            matches!(c, '\t' | '\n' | '\r') || (c >= ' ' && c != '\u{fffe}' && c != '\u{ffff}')
        })
        .collect()
}
/// Some searchable scans position each glyph separately. PDFium synthesizes
/// spaces in the middle of Chinese words. Only compact single horizontal gaps
/// on affected Chinese pages. Keep word boundaries, paragraphs and wider gaps.
pub fn embedded_paragraphs(raw: &str, lang: &str) -> String {
    let text = paragraphs(raw);
    if lang == "en" {
        return text;
    }
    let cjk = |c: char| {
        crate::bert::is_chinese(c) || "。，、；：！？「」『』（）《》〈〉【】…—".contains(c)
    };
    let gap = |c: char| matches!(c, ' ' | '\u{a0}');
    let chars: Vec<char> = text.chars().collect();
    let split = chars
        .windows(3)
        .filter(|w| cjk(w[0]) && gap(w[1]) && cjk(w[2]))
        .count();
    if split < 3 || split * 50 < chars.len() {
        return text;
    }
    let mut out = String::with_capacity(text.len());
    for (i, &c) in chars.iter().enumerate() {
        if gap(c) && i > 0 && i + 1 < chars.len() {
            let (a, b) = (chars[i - 1], chars[i + 1]);
            if (cjk(a) && (cjk(b) || b.is_ascii_digit())) || (a.is_ascii_digit() && cjk(b)) {
                continue;
            }
        }
        out.push(c);
    }
    // Rejoin a four-digit year only with a year marker and a clear left boundary.
    static YEAR: std::sync::OnceLock<regex::Regex> = std::sync::OnceLock::new();
    let year = YEAR.get_or_init(|| {
        regex::Regex::new(r"(^|[^0-9A-Za-z])([12]) ?([0-9]) ?([0-9]) ?([0-9])年").unwrap()
    });
    year.replace_all(&out, "${1}${2}${3}${4}${5}年")
        .into_owned()
}

pub fn paragraphs(raw: &str) -> String {
    let mut out = String::new();
    let mut br = false;
    for line in raw.lines() {
        let line = line.trim();
        if line.is_empty() {
            br = true;
            continue;
        }
        if let Some(last) = out.chars().next_back() {
            if br || "。！？.!?：:」』".contains(last) {
                out.push('\n')
            } else if last.is_ascii_alphanumeric()
                && line.starts_with(|c: char| c.is_ascii_alphanumeric())
            {
                out.push(' ')
            }
        }
        out.push_str(line);
        br = false;
    }
    clean(&out)
}
fn put(w: &mut ZipWriter<File>, name: &str, data: &[u8], store: bool) -> Result<()> {
    w.start_file(
        name,
        SimpleFileOptions::default().compression_method(if store {
            CompressionMethod::Stored
        } else {
            CompressionMethod::Deflated
        }),
    )?;
    w.write_all(data)?;
    Ok(())
}
fn validate(path: &Path, pages: &[(usize, String)]) -> Result<()> {
    let mut zip = ZipArchive::new(File::open(path)?)?;
    ensure!(
        zip.by_index(0)?.name() == "mimetype"
            && zip.by_index(0)?.compression() == CompressionMethod::Stored,
        "EPUB 格式無效"
    );
    for (n, text) in pages {
        zip.by_name(&format!("OEBPS/pages/page-{n:06}.xhtml"))?;
        if text.is_empty() {
            zip.by_name(&format!("OEBPS/images/page-{n:06}.jpg"))?;
        }
    }
    for i in 0..zip.len() {
        let mut entry = zip.by_index(i)?;
        if entry.name().ends_with(".jpg") {
            std::io::copy(&mut entry, &mut std::io::sink())?;
            continue;
        }
        let mut s = String::new();
        entry.read_to_string(&mut s)?;
        if entry.name() == "mimetype" {
            ensure!(s == "application/epub+zip", "EPUB mimetype 無效");
            continue;
        }
        if entry.name().ends_with(".css") {
            continue;
        }
        let mut parser = quick_xml::Reader::from_str(&s);
        while !matches!(parser.read_event()?, quick_xml::events::Event::Eof) {}
    }
    Ok(())
}
pub struct Publication<'a> {
    pub chapters: &'a str,
    pub title: &'a str,
    pub lang: &'a str,
    pub hash: &'a str,
    pub modified: std::time::SystemTime,
    pub pages: &'a [(usize, String)],
    pub embedded: &'a [usize],
}
pub fn write(path: &Path, book: Publication<'_>, doc: &crate::pdf::Pdf) -> Result<()> {
    let Publication {
        chapters,
        title,
        lang,
        hash,
        modified,
        pages,
        embedded,
    } = book;
    let tmp = tempfile::NamedTempFile::new_in(path.parent().unwrap())?;
    let mut w = ZipWriter::new(tmp.reopen()?);
    put(&mut w, "mimetype", b"application/epub+zip", true)?;
    put(&mut w,"META-INF/container.xml",br#"<?xml version="1.0" encoding="UTF-8"?><container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles><rootfile full-path="OEBPS/package.opf" media-type="application/oebps-package+xml"/></rootfiles></container>"#,false)?;
    let title = escape(title);
    let mut manifest =
        String::from(r#"<item id="style" href="styles/page.css" media-type="text/css"/>"#);
    put(&mut w,"OEBPS/styles/page.css",b".page {margin:0 auto} .text-content {user-select:text} figure {margin:0} figure img {max-width:100%;height:auto} p {line-height:1.65;text-indent:1.5em;margin:.35em 0}",false)?;
    let mut spine = String::new();
    let mut links = String::new();
    let header = format!(
        r#"<?xml version="1.0" encoding="utf-8"?><html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops" xml:lang="{lang}"><head><title>{title}</title>"#
    );
    for (n, text) in pages {
        let mut body = format!(
            r#"{header}<link rel="stylesheet" type="text/css" href="../styles/page.css"/></head><body><section class="page" id="section-{n:06}">"#
        );
        if text.is_empty() {
            let img = doc.render(*n, 144)?;
            let mut bytes = vec![];
            image::codecs::jpeg::JpegEncoder::new_with_quality(&mut bytes, 88)
                .encode_image(&img)?;
            put(
                &mut w,
                &format!("OEBPS/images/page-{n:06}.jpg"),
                &bytes,
                true,
            )?;
            manifest += &format!(
                r#"<item id="i{n}" href="images/page-{n:06}.jpg" media-type="image/jpeg"/>"#
            );
            body += &format!(
                r#"<figure class="fallback"><img src="../images/page-{n:06}.jpg" alt="Scanned page {n}"/></figure><div class="text-content" data-source="none">"#
            );
        } else {
            let source = if embedded.contains(n) {
                "embedded"
            } else {
                "ocr"
            };
            body += &format!(r#"<div class="text-content" data-source="{source}">"#);
            for (i, para) in text.lines().enumerate() {
                body += &format!(
                    r#"<p id="content-{n:06}-{:03}">{}</p>"#,
                    i + 1,
                    escape(para)
                )
            }
        }
        body += "</div></section></body></html>";
        put(
            &mut w,
            &format!("OEBPS/pages/page-{n:06}.xhtml"),
            body.as_bytes(),
            false,
        )?;
        manifest += &format!(
            r#"<item id="p{n}" href="pages/page-{n:06}.xhtml" media-type="application/xhtml+xml"/>"#
        );
        spine += &format!(r#"<itemref idref="p{n}"/>"#);
        links +=
            &format!(r#"<li><a href="pages/page-{n:06}.xhtml#section-{n:06}">PDF {n}</a></li>"#);
    }
    let nav = if chapters.is_empty() {
        format!(
            r#"{header}</head><body><nav epub:type="toc"><h1>{title}</h1><ol>{links}</ol></nav></body></html>"#
        )
    } else {
        format!(
            r#"{header}</head><body><nav epub:type="toc"><h1>{title}</h1><ol>{chapters}</ol></nav><nav epub:type="page-list" hidden="hidden"><h2>PDF</h2><ol>{links}</ol></nav></body></html>"#
        )
    };
    put(&mut w, "OEBPS/nav.xhtml", nav.as_bytes(), false)?;
    // Use the source timestamp so retries produce the same EPUB for the same input.
    let modified = time::OffsetDateTime::from(modified)
        .replace_nanosecond(0)?
        .format(&time::format_description::well_known::Rfc3339)?;
    let opf = format!(
        r#"<?xml version="1.0" encoding="UTF-8"?><package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="id"><metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:identifier id="id">urn:sha256:{hash}</dc:identifier><dc:title>{title}</dc:title><dc:language>{lang}</dc:language><meta property="dcterms:modified">{modified}</meta><meta property="rendition:layout">reflowable</meta><meta property="schema:accessMode">visual</meta><meta property="schema:accessMode">textual</meta><meta property="schema:accessibilityFeature">readingOrder</meta><meta property="schema:accessibilitySummary">Text follows PDF page order. Scanned pages may require visual review.</meta></metadata><manifest><item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>{manifest}</manifest><spine>{spine}</spine></package>"#
    );
    put(&mut w, "OEBPS/package.opf", opf.as_bytes(), false)?;
    drop(w.finish()?);
    validate(tmp.path(), pages)?;
    tmp.persist(path)?;
    Ok(())
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn embedded_chinese_spacing() {
        let spaced = "中 文 測 試 ，於 1 9 7 4 年 。\n\nNew York 42 43  甲  乙";
        assert_eq!(
            embedded_paragraphs(spaced, "zh-Hant"),
            "中文測試，於1974年。\nNew York 42 43  甲  乙"
        );
        assert_eq!(embedded_paragraphs("甲 乙 丙", "zh-Hans"), "甲 乙 丙");
        assert_eq!(embedded_paragraphs(spaced, "en"), paragraphs(spaced));
        assert_eq!(
            embedded_paragraphs("简 体 中 文 测 试\n\n保 留 English words", "zh-Hans"),
            "简体中文测试\n保留 English words"
        );
    }
    #[test]
    fn preserve_body() {
        assert_eq!(
            paragraphs("1. 保留\n段落。\r\n\nBook\ntext\0"),
            "1. 保留段落。\nBook text"
        );
    }
}
// Learn only short terminal web marks. A matching string in the body stays intact.
#[derive(Default)]
pub struct Margins(std::collections::HashSet<String>);
impl Margins {
    pub fn learn(pages: &[(usize, String)]) -> Self {
        let mut marks = std::collections::HashMap::new();
        for (_, text) in pages {
            let mut tail = text.lines().rev().map(str::trim).filter(|s| !s.is_empty());
            let Some(last) = tail.next() else { continue };
            if !web_mark(last) {
                continue;
            }
            *marks.entry(last.to_owned()).or_insert(0usize) += 1;
            if let Some(label) = tail
                .next()
                .filter(|s| s.chars().count() <= 8 && !s.is_empty() && s.ends_with(['網', '网']))
            {
                *marks.entry(label.to_owned()).or_insert(0) += 1;
            }
        }
        Self(
            marks
                .into_iter()
                .filter_map(|(s, n)| (n >= 3).then_some(s))
                .collect(),
        )
    }
    pub fn trim<'a>(&self, text: &'a str) -> &'a str {
        let mut s = text.trim_end();
        if let Some(last) = s
            .lines()
            .next_back()
            .map(str::trim)
            .filter(|l| web_mark(l) && self.0.contains(*l))
        {
            s = s[..s.len() - last.len()].trim_end();
            if let Some(label) = s
                .lines()
                .next_back()
                .map(str::trim)
                .filter(|l| self.0.contains(*l) && !web_mark(l))
            {
                s = s[..s.len() - label.len()].trim_end()
            }
        }
        s
    }
}
fn web_mark(s: &str) -> bool {
    let lower = s.to_ascii_lowercase();
    s.chars().count() <= 48
        && (lower.contains("www.") || lower.starts_with("https://") || lower.starts_with("http://"))
}
pub fn preserve_image(text: &str, confidence: i32) -> bool {
    let count = text.chars().filter(|c| c.is_alphanumeric()).count();
    count < 12
        || confidence < 35
        || (confidence < 65 && count < 60)
        || (count < 120 && text.contains("ISBN"))
        || (count < 48 && text.lines().any(web_mark))
}
#[cfg(test)]
mod margin_tests {
    use super::*;
    #[test]
    fn footer_is_not_a_page() {
        assert!(preserve_image("www.example.test", 49));
        let pages = vec![(1, "題記\n書網\nwww.example.test".to_owned()); 4];
        let m = Margins::learn(&pages);
        assert_eq!(m.trim(&pages[0].1), "題記");
        assert_eq!(m.trim("www.example.test\n正文"), "www.example.test\n正文");
        assert_eq!(
            m.trim("資料來源 www.unrelated.test"),
            "資料來源 www.unrelated.test"
        );
        assert!(!preserve_image(&"一般正文段落".repeat(25), 90));
    }
}

//! Optional local verification and a separate, auditable corrected edition.
//! Source offsets and all existing proof/acceptance hashes refer to the original.
mod align;
mod anchor;
mod library;
mod segment;
mod shape;
use crate::{bert::single_chinese, book, field, hash, ocr::Scanner, progress, Pages};
use anyhow::{ensure, Context, Result};
use serde_json::{json, Value};
use std::{collections::BTreeMap, fs, path::Path};

fn eligible(i: &Value) -> Option<(char, char)> {
    let old = single_chinese(i["original"].as_str()?)?;
    let new = single_chinese(i["candidate"].as_str()?)?;
    let lm = &i["lm"];
    if old == new
        || i["editable"] != true
        || !matches!(i["category"].as_str()?, "single" | "priority")
        || i["start"].as_u64()?.checked_add(1)? != i["end"].as_u64()?
        || lm["signal"] != "ocr_agrees"
        || lm["top"] != i["candidate"]
        || lm["prob"].as_f64()? < 0.75
        || lm.get("review").is_some_and(|v| v["top"] != i["candidate"])
        || i.get("visual")
            .is_some_and(|v| v["verdict"] != "candidate" || v["reading"] != i["candidate"])
        || [old, new].iter().any(|&c| {
            "零〇一二三四五六七八九十百千萬万億亿兩两壹貳參肆伍陸柒捌玖拾佰仟".contains(c)
        })
    {
        return None;
    }
    let opts = i["options"].as_object()?;
    if opts.is_empty()
        || !opts.iter().all(|(k, v)| {
            matches!(k.as_str(), "vision" | "zoom" | "detail" | "tesseract") && *v == i["candidate"]
        })
    {
        return None;
    }
    Some((old, new))
}

// A second pass may group two adjacent substitutions into one diff.
// Only accept that overlap when every reading has a one-to-one mapping
// and independently gives the same character at this exact offset.
fn conflict(other: &Value, offset: usize, new: char) -> bool {
    let (Some(start), Some(end)) = (other["start"].as_u64(), other["end"].as_u64()) else {
        return true;
    };
    let (start, end) = (start as usize, end as usize);
    if !(start..end).contains(&offset) {
        return false;
    }
    let agrees = |v: &Value| {
        v.as_str().is_some_and(|s| {
            s.chars().count() == end - start && s.chars().nth(offset - start) == Some(new)
        })
    };
    end - start == 1
        || !other["options"]
            .as_object()
            .is_some_and(|opts| !opts.is_empty() && opts.values().all(agrees))
        || other.get("visual").is_some_and(|v| !agrees(&v["reading"]))
}

fn decisive(original: f32, candidate: f32) -> bool {
    candidate >= 0.85 && candidate - original >= 0.08
}
// Count recognition families, not repeated scales, as independent votes.
// A weak font margin can only be resolved when both engines and both
// locations agree, the crop confirms it and no book sample vetoes it.
fn consensus(i: &Value, g: &Value) -> Option<f64> {
    let anchor = &g["anchors"];
    let read = &g["retry"];
    let opts = i["options"].as_object()?;
    if anchor["engine"] != "Apple Vision"
        || anchor["conflict"] != false
        || !anchor["detail"]["box"].is_array()
        || !anchor["alternate"]["box"].is_array()
        || read["status"] != "confirmed"
        || g["book"]["decision"] == "veto"
        || !["detail", "tesseract", "vision", "zoom"]
            .iter()
            .all(|&k| opts.get(k) == Some(&i["candidate"]))
    {
        return None;
    }
    let font = g["candidateScore"].as_f64()?;
    let margin = font - g["originalScore"].as_f64()?;
    let lm = i["lm"]["prob"].as_f64()?;
    let retry = read["confidence"].as_f64()? / 100.;
    if font < 0.84 || margin < 0.02 || lm < 0.95 || retry < 0.88 {
        return None;
    }
    Some(0.4 * lm + 0.35 * font + 0.25 * retry)
}
fn review_retry(
    glyph: &mut Value,
    read: Option<&crate::ocr::Reading>,
    new: char,
    recovered: bool,
    available: bool,
) -> bool {
    let token = read.and_then(|r| single_chinese(r.text.trim()));
    let agrees = token == Some(new);
    let confidence = read.map(|r| r.confidence);
    let confirmed = agrees && confidence.is_some_and(|score| score >= 80);
    let (status, note) = match token {
        Some(ch) if confirmed => ("confirmed", format!("局部重辨識也讀為「{ch}」")),
        Some(ch) if agrees => ("weak", format!("局部重辨識讀為「{ch}」，信心不足")),
        Some(ch) => ("conflict", format!("局部重辨識讀為「{ch}」，保留人工覆核")),
        None if !available => ("limit", "已達局部重辨識上限".to_owned()),
        None if read.is_none() => ("failed", "局部重辨識失敗".to_owned()),
        None => ("uncertain", "局部重辨識沒有可靠的單字結果".to_owned()),
    };
    glyph["retry"] = json!({"scale":2,"reading":token,"confidence":confidence,"agrees":agrees,"status":status,"recovered":recovered});
    let reason = if recovered && !confirmed {
        "新定位缺少重辨識支持"
    } else {
        glyph["reason"].as_str().unwrap_or_default()
    };
    glyph["reason"] = json!(format!("{reason}。{note}"));
    confirmed
}

pub struct Plan {
    book: Option<Value>,
    checked: usize,
    edits: BTreeMap<usize, Vec<usize>>,
}

pub fn inspect(
    scanner: &mut Scanner,
    base: &Pages,
    report: &mut Value,
    apple: bool,
    scans: Option<&BTreeMap<String, Pages>>,
) -> Plan {
    let issues = report["issues"].as_array_mut().expect("proof issues");
    let mut pages = BTreeMap::<usize, Vec<usize>>::new();
    for (j, i) in issues.iter().enumerate() {
        if let Some(n) = i["page"].as_u64() {
            pages.entry(n as usize).or_default().push(j);
        }
    }
    let mut plan = Plan {
        checked: 0,
        book: None,
        edits: BTreeMap::new(),
    };
    let library = scans.map(|v| library::Library::learn(scanner, base, v, issues));
    let mut fonts = None;
    let mut retries = 0;
    for (idx, (n, text)) in base.iter().enumerate() {
        progress("glyph", idx + 1, base.len());
        let Some(ids) = pages.get(n) else { continue };
        let chars: Vec<_> = text.chars().collect();
        let mut page = None;
        let mut page_retries = 0;
        for &j in ids {
            let i = &issues[j];
            let Some((old, new)) = eligible(i) else {
                continue;
            };
            let offset = i["start"].as_u64().unwrap() as usize;
            if chars.get(offset) != Some(&old)
                || ids
                    .iter()
                    .any(|&k| k != j && conflict(&issues[k], offset, new))
            {
                continue;
            }
            plan.checked += 1;
            let page = page.get_or_insert_with(|| {
                // The text reader can still work without Tesseract's
                // optional box export. Allow Vision to supply the anchor.
                let raster = match scanner.glyph_page(*n) {
                    Ok(pair) => Some(pair),
                    Err(_) if apple => scanner
                        .doc
                        .gray(*n, 400)
                        .ok()
                        .map(|img| (img, String::new())),
                    Err(_) => None,
                };
                raster.map(|(img, raw)| {
                    let boxes = shape::symbols(&raw, img.height());
                    anchor::Page {
                        image: img,
                        tess: boxes,
                        alternate: None,
                        apple,
                    }
                })
            });
            let i = &mut issues[j];
            let mut glyph = json!({"status":"review","originalScore":null,"candidateScore":null,"reason":"無法取得原頁字框"});
            if let Some(page) = page {
                glyph["reason"] = json!("上下文無法唯一定位");
                if let Some(location) = page.locate(&chars, offset, new, &mut glyph, |img| {
                    scanner
                        .alternate_boxes(*n, img, apple)
                        .map(|raw| shape::symbols(&raw, img.height()))
                        .unwrap_or_default()
                }) {
                    let bounds = location.bounds;
                    let img = &page.image;
                    glyph["box400dpi"] = json!(bounds);
                    glyph["reason"] = json!("字框品質不足或缺少可用字型");
                    let scores = fonts
                        .get_or_insert_with(shape::Fonts::load)
                        .compare(img, bounds, old, new);
                    let mut apply = false;
                    if let Some((a, b)) = scores {
                        glyph["originalScore"] = json!(a);
                        glyph["candidateScore"] = json!(b);
                        glyph["reason"] = json!("候選字形未明顯勝出");
                        if decisive(a, b) {
                            apply = true;
                            glyph["reason"] = json!("OCR、語境與原頁字形一致");
                        }
                    }
                    if let Some(lib) = &library {
                        if let Some(ink) = shape::scan(img, bounds) {
                            let evidence = lib.compare(*n, &ink, old, new, scores);
                            if evidence["decision"] == "support" {
                                apply = true;
                                glyph["reason"] = json!("OCR、語境與書內至少三頁的字形一致");
                            } else if evidence["decision"] == "veto" {
                                apply = false;
                                glyph["reason"] = json!("書內樣本也支持原字，保留原文");
                            }
                            glyph["book"] = evidence;
                        }
                    }
                    // Local OCR is a check, never a replacement for the
                    // existing language, font and independent page gates.
                    if location.recovered || !apply {
                        let available = retries < 512 && page_retries < 16;
                        let read = if available {
                            retries += 1;
                            page_retries += 1;
                            scanner.reread(*n, bounds).ok()
                        } else {
                            None
                        };
                        let confirmed = review_retry(
                            &mut glyph,
                            read.as_ref(),
                            new,
                            location.recovered,
                            available,
                        );
                        apply &= confirmed;
                        if !apply && confirmed {
                            if let Some(score) = consensus(i, &glyph) {
                                glyph["consensusScore"] = json!(score);
                                if score >= 0.92 {
                                    apply = true;
                                    glyph["reason"] = json!(
                                        "兩個引擎、兩組定位、局部重讀及語境一致，候選字形領先"
                                    );
                                }
                            }
                        }
                    }
                    if apply {
                        glyph["status"] = json!("applied");
                        plan.edits.entry(*n).or_default().push(j);
                    }
                }
            }
            i["glyph"] = glyph;
        }
    }
    plan.book = library.map(|lib| lib.summary(issues));
    plan
}

fn corrected_pages(base: &Pages, issues: &[Value], plan: &Plan) -> Result<Pages> {
    let mut changed = base.clone();
    for (n, text) in &mut changed {
        if let Some(ids) = plan.edits.get(n) {
            let mut chars: Vec<_> = text.chars().collect();
            for &id in ids {
                let i = &issues[id];
                let at = i["start"].as_u64().context("缺少字元位置")? as usize;
                let dst = chars.get_mut(at).context("字元位置超出範圍")?;
                ensure!(
                    Some(*dst) == single_chinese(field(i, "original")?),
                    "原字不一致"
                );
                *dst = single_chinese(field(i, "candidate")?).context("候選字無效")?;
            }
            *text = chars.into_iter().collect();
        }
    }
    Ok(changed)
}

fn write(
    r: &Value,
    scanner: &Scanner,
    dir: &Path,
    base: &Pages,
    issues: &[Value],
    plan: &Plan,
) -> Result<Value> {
    let out = dir.join("corrected.epub");
    let audit = dir.join("corrections.json");
    let edits: Vec<_> = plan
        .edits
        .values()
        .flatten()
        .map(|&id| &issues[id])
        .collect();
    let mut log = json!({"version":1,"pdfHash":r["pdfHash"],"epubHash":r["epubHash"],"textHash":r["textHash"],
        "checked":plan.checked,"applied":edits.len(),"edits":edits,"correctedHash":null});
    if let Some(book) = &plan.book {
        log["book"] = book.clone();
    }
    let stage = tempfile::tempdir_in(dir)?;
    let copy = stage.path().join("corrected.epub");
    if !edits.is_empty() {
        ensure!(!out.try_exists()?, "校正版檔案已存在");
        let pages = corrected_pages(base, issues, plan)?;
        let acceptance: Value = serde_json::from_slice(&fs::read(dir.join("acceptance.json"))?)?;
        for key in ["textHash", "epubHash", "pdfHash"] {
            ensure!(acceptance[key] == r[key], "原版驗收資料不一致")
        }
        ensure!(acceptance["language"] == scanner.lang, "原版語言不一致");
        let embedded: Vec<usize> = serde_json::from_value(acceptance["embeddedPages"].clone())?;
        let source = Path::new(field(r, "path")?);
        let title = field(&r["options"], "title")?.trim();
        let title = book::clean(if title.is_empty() {
            source
                .file_stem()
                .and_then(|s| s.to_str())
                .unwrap_or("Book")
        } else {
            title
        });
        let text_hash = hash(&serde_json::to_vec(&pages)?);
        // Copy the original verified chapter links verbatim. Proofing a
        // heading cannot move page destinations or change the hierarchy.
        let chapters = if acceptance["navigation"]["count"].as_u64().unwrap_or(0) > 0 {
            use std::io::Read;
            let mut zip = zip::ZipArchive::new(fs::File::open(field(r, "epub")?)?)?;
            let mut nav = String::new();
            zip.by_name("OEBPS/nav.xhtml")?.read_to_string(&mut nav)?;
            nav.split_once("</h1><ol>")
                .and_then(|(_, v)| v.split_once("</ol></nav>"))
                .context("缺少原目錄")?
                .0
                .to_owned()
        } else {
            String::new()
        };
        book::write(
            &copy,
            book::Publication {
                chapters: &chapters,
                title: &title,
                lang: scanner.lang,
                hash: &text_hash,
                modified: source.metadata()?.modified()?,
                pages: &pages,
                embedded: &embedded,
            },
            scanner.doc,
        )?;
        log["correctedHash"] = json!(hash(&fs::read(&copy)?));
        log["correctedTextHash"] = json!(text_hash);
    }
    let mut tmp = tempfile::NamedTempFile::new_in(dir)?;
    serde_json::to_writer_pretty(&mut tmp, &log)?;
    // No existing file is ever replaced, including an original called corrected.epub.
    tmp.persist_noclobber(&audit)?;
    let file = if edits.is_empty() {
        None
    } else {
        if let Err(err) = tempfile::TempPath::try_from_path(&copy)?.persist_noclobber(&out) {
            fs::remove_file(&audit)?;
            return Err(err.into());
        }
        Some(out)
    };
    let mut summary = json!({"checked":plan.checked,"applied":edits.len(),"file":file});
    if let Some(book) = &plan.book {
        summary["book"] = book.clone();
    }
    Ok(summary)
}

pub fn publish(
    r: &Value,
    scanner: &Scanner,
    dir: &Path,
    base: &Pages,
    report: &mut Value,
    plan: Plan,
) -> Value {
    let issues = report["issues"].as_array_mut().expect("proof issues");
    match write(r, scanner, dir, base, issues, &plan) {
        Ok(summary) => summary,
        Err(err) => {
            for &id in plan.edits.values().flatten() {
                issues[id]["glyph"]["status"] = json!("review");
                issues[id]["glyph"]["reason"] = json!("校正版未寫入，請人工覆核");
            }
            json!({"checked":plan.checked,"applied":0,"file":null,"error":format!("校正版輸出失敗。{err}")})
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn retry_requires_one_confident_matching_character() {
        for (text, confidence, status) in [
            ("晴", 80, "confirmed"),
            ("晴", 79, "weak"),
            ("晴明", 99, "uncertain"),
            ("清", 96, "conflict"),
        ] {
            let mut g = json!({});
            let r = crate::ocr::Reading {
                text: text.into(),
                confidence,
            };
            assert_eq!(
                review_retry(&mut g, Some(&r), '晴', true, true),
                status == "confirmed"
            );
            assert_eq!(g["retry"]["status"], status);
        }
        for available in [true, false] {
            let mut g = json!({});
            assert!(!review_retry(&mut g, None, '晴', true, available));
            assert_eq!(
                g["retry"]["status"],
                if available { "failed" } else { "limit" }
            );
        }
    }
    fn item() -> Value {
        json!({"page":1,"start":4,"end":5,"original":"期","candidate":"朗","editable":true,"category":"single","options":{"detail":"朗"},"lm":{"top":"朗","signal":"ocr_agrees","prob":0.97}})
    }
    #[test]
    fn context_alone_or_disagreement_never_changes_a_character() {
        assert!(eligible(&item()).is_some());
        for patch in [
            json!({"options":{"bert":"朗"}}),
            json!({"options":{"detail":"朗","zoom":"晴"}}),
            json!({"original":""}),
            json!({"original":"天氣"}),
            json!({"original":"三"}),
            json!({"end":6}),
            json!({"editable":false}),
            json!({"category":"number"}),
            json!({"lm":{"top":"朗","signal":"context_only","prob":1}}),
            json!({"lm":{"top":"朗","signal":"ocr_agrees","prob":0.1}}),
            json!({"visual":{"reading":"期","verdict":"original"}}),
            json!({"visual":{"reading":"晴","verdict":"other"}}),
        ] {
            let mut i = item();
            i.as_object_mut()
                .unwrap()
                .extend(patch.as_object().unwrap().clone());
            assert!(eligible(&i).is_none(), "{patch}");
        }
        let mut i = item();
        i["visual"] = json!({"reading":"朗","verdict":"candidate"});
        assert!(eligible(&i).is_some());
        assert!(!decisive(0.86, 0.9));
        assert!(!decisive(0.51, 0.7));
    }
    #[test]
    fn longer_alternatives_must_agree_at_same_offset() {
        let mut other = json!({"start":1,"end":3,"options":{"detail":"晴朗","zoom":"清朗"}});
        assert!(!conflict(&other, 2, '朗'));
        assert!(conflict(&other, 1, '晴'));
        other["options"]["detail"] = json!("朗");
        assert!(conflict(&other, 2, '朗'));
    }
    #[test]
    fn edits_use_unicode_scalar_positions_and_never_mutate_original() {
        let base = vec![(1, "🌿天氣晴期去散步".to_string()), (2, String::new())];
        let mut plan = Plan {
            checked: 1,
            book: None,
            edits: BTreeMap::from([(1, vec![0])]),
        };
        let result = corrected_pages(&base, &[item()], &plan).unwrap();
        assert_eq!(result[0].1, "🌿天氣晴朗去散步");
        assert_eq!(base[0].1, "🌿天氣晴期去散步");
        assert_eq!(result[1], base[1]);
        plan.edits.insert(1, vec![0, 0]);
        assert!(corrected_pages(&base, &[item()], &plan).is_err());
    }
}

#[cfg(test)]
mod output_tests {
    use super::*;
    #[test]
    #[ignore = "requires packaged PDFium"]
    fn publish_a_verified_copy_preserve_source_and_reject_overwrites() -> Result<()> {
        let root = std::path::PathBuf::from(std::env::var_os("OCR2EPUB_TEST_RESOURCES").unwrap());
        let tmp = tempfile::tempdir()?;
        let dir = tmp.path();
        let sample = crate::sample(dir)?;
        let pdf = fs::read(field(&sample, "path")?)?;
        let digest = hash(&pdf);
        let doc = crate::pdf::Pdf::open(&root, pdf)?;
        let scanner = Scanner::new(&doc, &root, dir, "zh-Hant", &digest);
        let base = vec![(1, "天氣晴期去散步".into()), (2, "第二頁".into())];
        let text_hash = hash(&serde_json::to_vec(&base)?);
        let src = dir.join("book.epub");
        book::write(
            &src,
            book::Publication {
                chapters: &crate::navigation::links(&[
                    crate::contents::Entry {
                        title: "序章 & 導讀".into(),
                        level: 1,
                        page: 1,
                    },
                    crate::contents::Entry {
                        title: "小節".into(),
                        level: 2,
                        page: 2,
                    },
                ]),
                title: "Book",
                lang: "zh-Hant",
                hash: &text_hash,
                modified: std::time::SystemTime::now(),
                pages: &base,
                embedded: &[],
            },
            &doc,
        )?;
        let data = fs::read(&src)?;
        let r = json!({"options":{"title":"Book"},"path":sample["path"],"epub":src,"epubHash":hash(&data),"textHash":text_hash,"pdfHash":digest,"language":"zh-Hant","embeddedPages":[],"navigation":{"count":2}});
        fs::write(dir.join("acceptance.json"), serde_json::to_vec(&r)?)?;
        let mut report = json!({"issues":[{"page":1,"start":3,"original":"期","candidate":"朗","glyph":{"status":"applied"}}]});
        let plan = || Plan {
            checked: 1,
            book: None,
            edits: BTreeMap::from([(1, vec![0])]),
        };
        let result = publish(&r, &scanner, dir, &base, &mut report, plan());
        assert_eq!(result["applied"], 1, "{result}");
        let copy = fs::read(dir.join("corrected.epub"))?;
        assert_ne!(copy, data);
        let nav = |bytes: &[u8]| -> Result<String> {
            use std::io::{Cursor, Read};
            let mut s = String::new();
            zip::ZipArchive::new(Cursor::new(bytes))?
                .by_name("OEBPS/nav.xhtml")?
                .read_to_string(&mut s)?;
            Ok(s)
        };
        assert!(nav(&copy)?.contains("序章 &amp; 導讀"));
        assert_eq!(nav(&copy)?, nav(&data)?);
        let audit: Value = serde_json::from_slice(&fs::read(dir.join("corrections.json"))?)?;
        assert_eq!(audit["correctedHash"], hash(&copy));
        let retry = publish(&r, &scanner, dir, &base, &mut report, plan());
        assert_eq!(retry["applied"], 0);
        assert!(retry["error"].is_string());
        assert_eq!(report["issues"][0]["glyph"]["status"], "review");
        assert_eq!(fs::read(src)?, data);
        assert_eq!(fs::read(dir.join("corrected.epub"))?, copy);
        Ok(())
    }
}

#[test]
fn consensus_requires_each_independent_gate() {
    let i = json!({"candidate":"明","options":{"detail":"明","tesseract":"明","vision":"明","zoom":"明"},"lm":{"prob":0.999}});
    let g = json!({"anchors":{"engine":"Apple Vision","conflict":false,"detail":{"box":[1,2,3,4]},"alternate":{"box":[1,2,3,4]}},"retry":{"confidence":93,"status":"confirmed"},"originalScore":0.82,"candidateScore":0.86});
    assert!(consensus(&i, &g).unwrap() > 0.92);
    for patch in [
        json!({"book":{"decision":"veto"}}),
        json!({"originalScore":0.87}),
        json!({"retry":{"status":"weak"}}),
        json!({"anchors":{"conflict":true}}),
    ] {
        let mut v = g.clone();
        v.as_object_mut()
            .unwrap()
            .extend(patch.as_object().unwrap().clone());
        assert!(consensus(&i, &v).is_none());
    }
    let mut repeated = i.clone();
    repeated["options"] = json!({"detail":"明","tesseract":"明"});
    assert!(consensus(&repeated, &g).is_none());
}

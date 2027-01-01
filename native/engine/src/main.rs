mod bert;
mod book;
mod contents;
mod glyph;
mod layers;
mod navigation;
mod notes;
mod ocr;
mod pdf;
mod proof;
use anyhow::{ensure, Context, Result};
use base64::Engine;
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{
    collections::{BTreeMap, BTreeSet},
    fs,
    io::Cursor,
    path::{Path, PathBuf},
};

fn emit(v: Value) {
    println!("OCR2EPUB:{v}")
}
fn progress(stage: &str, current: usize, total: usize) {
    emit(json!({"kind":"progress","stage":stage,"current":current,"total":total}))
}
fn hash(bytes: &[u8]) -> String {
    hex::encode(Sha256::digest(bytes))
}
fn field<'a>(v: &'a Value, k: &str) -> Result<&'a str> {
    v[k].as_str().with_context(|| format!("缺少 {k}"))
}
fn selection(expr: &str, total: usize) -> Result<Vec<usize>> {
    if expr.trim() == "all" {
        return Ok((1..=total).collect());
    }
    let mut set = BTreeSet::new();
    for part in expr.split(',') {
        let (a, b) = part.split_once('-').unwrap_or((part, part));
        let (a, b) = (a.trim().parse::<usize>()?, b.trim().parse::<usize>()?);
        ensure!(a > 0 && a <= b && b <= total, "頁碼範圍無效");
        set.extend(a..=b);
    }
    Ok(set.into_iter().collect())
}
fn safe_name(title: &str) -> String {
    let s: String = title
        .chars()
        .take(60)
        .map(|c| {
            if c.is_control() || "<>:\"/\\|?*".contains(c) {
                '_'
            } else {
                c
            }
        })
        .collect();
    let s = s.trim_matches([' ', '.']);
    let first = s.split('.').next().unwrap_or("").to_uppercase();
    if s.is_empty()
        || matches!(first.as_str(), "CON" | "NUL" | "AUX" | "PRN")
        || first.starts_with("COM")
        || first.starts_with("LPT")
    {
        return format!("Book-{s}");
    }
    s.into()
}
fn sample(dir: &Path) -> Result<Value> {
    fs::create_dir_all(dir)?;
    let mut bytes = String::from("%PDF-1.4\n");
    let mut offsets = vec![];
    let mut add = |s: String| {
        offsets.push(bytes.len());
        bytes += &format!("{} 0 obj\n{s}\nendobj\n", offsets.len());
    };
    add("<< /Type /Catalog /Pages 2 0 R >>".into());
    add("<< /Type /Pages /Kids [3 0 R 4 0 R] /Count 2 >>".into());
    for id in [5, 6] {
        add(format!("<< /Type /Page /Parent 2 0 R /MediaBox [0 0 460 300] /Resources << /Font << /F1 7 0 R >> >> /Contents {id} 0 R >>"))
    }
    for title in ["First", "Second"] {
        let content = format!(
            "BT /F1 20 Tf 30 260 Td 40 TL {}ET\n",
            format!("({title} chapter on local reading) Tj T* ").repeat(6)
        );
        add(format!(
            "<< /Length {} >>\nstream\n{content}endstream",
            content.len()
        ));
    }
    add("<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>".into());
    let start = bytes.len();
    bytes += "xref\n0 8\n0000000000 65535 f \n";
    for pos in offsets {
        bytes += &format!("{pos:010} 00000 n \n")
    }
    bytes += &format!("trailer\n<< /Size 8 /Root 1 0 R >>\nstartxref\n{start}\n%%EOF\n");
    let path = dir.join("Sample book.pdf");
    std::io::Write::write_all(&mut fs::File::create_new(&path)?, bytes.as_bytes())?;
    Ok(json!({"path":path}))
}

type Pages = Vec<(usize, String)>;
fn verify(r: &Value, pdf_hash: &str) -> Result<(PathBuf, Pages)> {
    let epub = Path::new(field(r, "epub")?);
    ensure!(
        r["pdfHash"] == pdf_hash && r["epubHash"] == hash(&fs::read(epub)?),
        "校對前檔案已變更"
    );
    let dir = epub.parent().context("找不到輸出")?.to_owned();
    let data = fs::read(dir.join("pages.json"))?;
    ensure!(r["textHash"] == hash(&data), "校對前文字已變更");
    Ok((dir, serde_json::from_slice(&data)?))
}
fn finish(
    r: &Value,
    root: &Path,
    scanner: &mut ocr::Scanner,
    dir: &Path,
    base: &Pages,
) -> Result<Value> {
    let mut scans = BTreeMap::new();
    let mut stages = vec!["tesseract", "detail"];
    if r["options"]["engine"] == "apple-vision" {
        stages.extend(["vision", "zoom"])
    }
    for stage in stages {
        let mut texts = vec![];
        for (idx, (n, text)) in base.iter().enumerate() {
            if !text.is_empty() {
                texts.push((*n, scanner.read(*n, stage)?.text))
            }
            progress(stage, idx + 1, base.len());
        }
        let marks = book::Margins::learn(&texts);
        for (_, s) in &mut texts {
            *s = book::paragraphs(marks.trim(s));
        }
        scans.insert(stage.to_owned(), texts);
    }
    let mut report = proof::run(r, base, &scans, root, &|i, t| progress("compare", i, t))?;
    proof::visual::review(
        &r["options"]["visual"],
        scanner.doc,
        base,
        scanner.cache,
        &scans,
        &mut report,
    );
    if scanner.lang != "en" {
        notes::review(scanner, base, &scans, &mut report);
    }
    let plan = scanner.capture_boxes.then(|| {
        glyph::inspect(
            scanner,
            base,
            &mut report,
            r["options"]["engine"] == "apple-vision",
            (r["options"]["bookGlyphs"].as_bool().unwrap_or(true)).then_some(&scans),
        )
    });
    // Validate the files again after long-running inference, before publishing offsets.
    let final_hash = hash(&fs::read(field(r, "path")?)?);
    verify(r, &final_hash)?;
    let count = report["issues"].as_array().context("缺少校對結果")?.len();
    fs::create_dir_all(dir.join("proof"))?;
    let mut f = tempfile::NamedTempFile::new_in(dir)?;
    if let Some(plan) = plan {
        ensure!(
            !dir.join("proof/proof.json").try_exists()?,
            "校對結果已存在"
        );
        report["summary"]["correction"] = glyph::publish(r, scanner, dir, base, &mut report, plan);
    }
    serde_json::to_writer(&mut f, &report)?;
    f.persist_noclobber(dir.join("proof/proof.json"))?;
    let mut result = json!({"review":count});
    if let Some(summary) = report["summary"].get("correction") {
        result["correction"] = summary.clone();
    }
    if let Some(summary) = report["summary"].get("visual") {
        result["visual"] = summary.clone();
    }
    Ok(result)
}
fn usable(text: &str) -> bool {
    text.chars().filter(|c| c.is_alphanumeric()).count() >= 36 && !text.contains(['\u{fffd}', '\0'])
}
fn run(mut r: Value, root: &Path) -> Result<Value> {
    let action = field(&r, "action")?;
    if action == "sample" {
        return sample(Path::new(field(&r, "folder")?));
    }
    let source = Path::new(field(&r, "path")?);
    let data = fs::read(source)?;
    let bytes = data.len();
    let pdf_hash = hash(&data);
    let doc = pdf::Pdf::open(root, data)?;
    let stem = source
        .file_stem()
        .and_then(|s| s.to_str())
        .unwrap_or("Book");
    if action == "preview" {
        let n = r["page"].as_u64().context("缺少頁碼")? as usize;
        let mut png = Cursor::new(Vec::new());
        doc.render(n, 0)?
            .write_to(&mut png, image::ImageFormat::Png)?;
        return Ok(
            json!({"title":stem,"page":n,"pages":doc.count,"bytes":bytes,"path":source,"image":base64::engine::general_purpose::STANDARD.encode(png.into_inner())}),
        );
    }
    let o = r["options"].clone();
    let lang = field(&o, "language")?;
    ensure!(matches!(lang, "en" | "zh-Hans" | "zh-Hant"), "無效語言");
    let primary = match field(&o, "engine")? {
        "apple-vision" if cfg!(target_os = "macos") => "vision",
        "tesseract" => "primary",
        _ => anyhow::bail!("無效辨識引擎"),
    };
    let pages = selection(field(&o, "pages")?, doc.count)?;
    let proof = o["proof"] == true;
    ensure!(!proof || pages.len() == doc.count, "多輪校對需要完整書籍");
    let cache = PathBuf::from(field(&r, "cache")?);
    let mut scanner = ocr::Scanner::new(&doc, root, &cache, lang, &pdf_hash);
    scanner.capture_boxes = proof && o["autoCorrect"] == true && lang != "en";
    if action == "finish" {
        ensure!(proof, "未開啟校對");
        let (dir, base) = verify(&r, &pdf_hash)?;
        return finish(&r, root, &mut scanner, &dir, &base);
    }
    if action == "prepare" {
        let stage = field(&r, "stage")?;
        let part = r["part"].as_u64().context("缺少分組")? as usize;
        let count = r["count"].as_u64().context("缺少分組數量")? as usize;
        ensure!(part < count && count <= 4, "無效的工作分配");
        let selected = if stage == "primary" {
            ensure!(
                o["force"] == true && primary == "primary",
                "無效的預先辨識設定"
            );
            pages
        } else {
            ensure!(
                proof && (stage != "zoom" || primary == "vision"),
                "無效的校對步驟"
            );
            let (_, base) = verify(&r, &pdf_hash)?;
            if stage == "bert" {
                proof::run(&r, &base, &BTreeMap::new(), root, &|n, t| {
                    progress(stage, n, t)
                })?;
                return Ok(json!({"processed":base.len()}));
            }
            base.into_iter()
                .filter_map(|(n, t)| (!t.is_empty()).then_some(n))
                .collect()
        };
        let work = selected.iter().skip(part).step_by(count);
        let len = work.len();
        for (idx, n) in work.enumerate() {
            scanner.read(*n, stage)?;
            progress(stage, idx + 1, len)
        }
        return Ok(json!({"processed":len,"cacheHits":scanner.hits}));
    }
    ensure!(action == "convert", "未知任務");
    let title = field(&o, "title")?.trim();
    let title = book::clean(if title.is_empty() { stem } else { title });
    ensure!(!title.trim().is_empty(), "請輸入書名");
    let name = safe_name(&title);
    let folder = Path::new(field(&r, "folder")?);
    fs::create_dir_all(folder)?;
    let dir = tempfile::Builder::new()
        .prefix(&format!("{name}-"))
        .tempdir_in(folder)?
        .keep();
    let file = if scanner.capture_boxes && name.eq_ignore_ascii_case("corrected") {
        dir.join(format!("{name}-original.epub"))
    } else {
        dir.join(format!("{name}.epub"))
    };
    let smart = o["force"] != true && lang != "en" && o["smartLayer"] != false;
    let mut choices = vec![];
    let mut switches = 0usize;
    let mut base = vec![];
    let mut confidence = BTreeMap::new();
    let mut images = vec![];
    let mut uncertain = vec![];
    let mut embedded = vec![];
    for (i, &n) in pages.iter().enumerate() {
        let mut text = if o["force"] == true {
            String::new()
        } else {
            doc.text(n)?
        };
        if usable(&text) {
            let pick = smart.then(|| layers::choose(&mut scanner, n, primary, &text));
            if let Some((decision, Some(reading))) = pick {
                choices.push(decision);
                confidence.insert(n, reading.confidence);
                switches += 1;
                text = reading.text;
            } else {
                if let Some((decision, None)) = pick {
                    choices.push(decision)
                }
                embedded.push(n);
            }
        } else {
            let reading = scanner.read(n, primary)?;
            text = reading.text;
            confidence.insert(n, reading.confidence);
        }
        base.push((n, text));
        emit(json!({"kind":"progress","stage":"ocr","current":i+1,"total":pages.len(),"page":n}))
    }
    let navigation = if o["autoToc"] != false {
        let (entries, summary) =
            navigation::prepare(&scanner, primary == "vision", &base, &dir, root);
        fs::write(
            dir.join("contents.json"),
            serde_json::to_vec_pretty(&json!({"entries":entries,"summary":summary}))?,
        )?;
        Some((navigation::links(&entries), summary))
    } else {
        None
    };
    if smart {
        fs::write(
            dir.join("layers.json"),
            serde_json::to_vec_pretty(&choices)?,
        )?;
    }
    let marks = book::Margins::learn(&base);
    for (n, text) in &mut base {
        if let Some(&score) = confidence.get(n) {
            *text = book::paragraphs(marks.trim(text));
            if book::preserve_image(text, score) {
                text.clear();
                images.push(*n);
            } else if score < 70 || text.contains('\u{fffd}') {
                uncertain.push(*n)
            }
        } else {
            *text = book::embedded_paragraphs(text, lang)
        }
    }
    let raw = serde_json::to_vec(&base)?;
    let text_hash = hash(&raw);
    fs::write(dir.join("pages.json"), raw)?;
    book::write(
        &file,
        book::Publication {
            title: &title,
            lang,
            hash: &text_hash,
            modified: source.metadata()?.modified()?,
            chapters: navigation
                .as_ref()
                .map(|pair| pair.0.as_str())
                .unwrap_or(""),
            pages: &base,
            embedded: &embedded,
        },
        &doc,
    )?;
    let epub_hash = hash(&fs::read(&file)?);
    let mut result = json!({"file":file,"folder":dir,"pages":pages.len(),"structural":true,"textOk":images.is_empty()&&uncertain.is_empty(),"imagePages":images,"uncertainPages":uncertain,"embeddedPages":embedded,"cacheHits":scanner.hits,"review":null,"warning":null,"pdfHash":pdf_hash,"epubHash":epub_hash,"textHash":text_hash});
    if let Some((_, summary)) = navigation {
        result["navigation"] = summary;
    }
    result["layerSwitches"] = json!(switches);
    // Conversion acceptance is independent of the optional, possibly deferred proof.
    let mut acceptance = result.clone();
    for key in ["review", "warning", "folder", "file"] {
        acceptance.as_object_mut().unwrap().remove(key);
    }
    acceptance["engine"] = o["engine"].clone();
    acceptance["language"] = o["language"].clone();
    fs::write(
        dir.join("acceptance.json"),
        serde_json::to_vec_pretty(&acceptance)?,
    )?;
    if proof && r["deferProof"] != true {
        r["epubHash"] = json!(epub_hash);
        r["epub"] = json!(file);
        r["pdfHash"] = json!(pdf_hash);
        r["textHash"] = json!(text_hash);
        match finish(&r, root, &mut scanner, &dir, &base) {
            Ok(fields) => result
                .as_object_mut()
                .unwrap()
                .extend(fields.as_object().unwrap().clone()),
            Err(err) => result["warning"] = json!(format!("已輸出 EPUB。額外校對未完成。{err:#}")),
        }
    }
    Ok(result)
}
fn execute(benchmark: bool) -> Result<Value> {
    let exe = std::env::current_exe()?;
    let root = exe.parent().context("引擎位置錯誤")?;
    if benchmark {
        return proof::benchmark(root, std::io::stdin().lock());
    }
    run(serde_json::from_reader(std::io::stdin().lock())?, root)
}
fn main() {
    let benchmark =
        std::env::args_os().nth(1).as_deref() == Some(std::ffi::OsStr::new("--benchmark"));
    match execute(benchmark) {
        Ok(result) if benchmark => println!("{result}"),
        Ok(mut result) => {
            result["kind"] = json!("result");
            emit(result)
        }
        Err(e) if benchmark => {
            eprintln!("{e:#}");
            std::process::exit(1)
        }
        Err(e) => {
            emit(json!({"kind":"error","message":format!("{e:#}")}));
            std::process::exit(1)
        }
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn ranges() {
        assert_eq!(selection("3,1-2,2", 4).unwrap(), vec![1, 2, 3]);
        for bad in ["0", "2-1", "1-5", "-1", "", "1,,2", "1-999999999"] {
            assert!(selection(bad, 4).is_err())
        }
    }
    #[test]
    fn file_names() {
        for bad in ["../AUX", ".", "C:\\tmp\\bad", "NUL.txt", "con"] {
            let s = safe_name(bad);
            assert!(!s.contains(['/', '\\', ':']) && s != bad)
        }
    }
    #[test]
    fn short_text_layer_is_not_body() {
        assert!(!usable("Page 123"));
        assert!(usable(&"閱讀資料".repeat(20)))
    }
}

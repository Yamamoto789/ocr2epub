use crate::pdf::Pdf;
use anyhow::{ensure, Context, Result};
use libloading::Library;
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::{
    ffi::{c_void, CStr, CString},
    fs,
    path::Path,
};

#[derive(Serialize, Deserialize, Default, Clone)]
pub struct Reading {
    pub text: String,
    pub confidence: i32,
}
type Handle = *mut c_void;
type Delete = unsafe extern "C" fn(Handle);
struct Tess {
    api: Handle,
    delete: Delete,
    lib: Library,
}
impl Drop for Tess {
    fn drop(&mut self) {
        unsafe { (self.delete)(self.api) }
    }
}
impl Tess {
    fn new(root: &Path, lang: &str, stage: &str) -> Result<Self> {
        let language = match (lang, stage) {
            ("zh-Hans", "primary") => "chi_sim+eng",
            ("zh-Hant", "primary") => "chi_tra+eng",
            ("zh-Hans", _) => "chi_sim",
            ("zh-Hant", _) => "chi_tra",
            _ => "eng",
        };
        let data = CString::new(
            root.join("tessdata")
                .to_str()
                .context("無效的語言資料路徑")?,
        )?;
        let langs = CString::new(language)?;
        unsafe {
            let lib = Library::new(root.join(if cfg!(windows) {
                "tesseract50.dll"
            } else {
                "libtesseract.dylib"
            }))
            .context("無法載入 Tesseract")?;
            let delete = *lib.get::<Delete>(b"TessBaseAPIDelete")?;
            let api = lib.get::<unsafe extern "C" fn() -> Handle>(b"TessBaseAPICreate")?();
            ensure!(!api.is_null(), "Tesseract 建立失敗");
            let tess = Self { api, delete, lib };
            let init = tess
                .lib
                .get::<unsafe extern "C" fn(Handle, *const i8, *const i8) -> i32>(
                    b"TessBaseAPIInit3",
                )?;
            ensure!(
                init(api, data.as_ptr(), langs.as_ptr()) == 0,
                "無法載入語言包 {language}"
            );
            Ok(tess)
        }
    }
    // GetBoxText uses bottom-left coordinates in the exact raster passed to read.
    fn boxes(&self) -> Result<String> {
        unsafe {
            let free = self
                .lib
                .get::<unsafe extern "C" fn(*mut i8)>(b"TessDeleteText")?;
            let boxes = self
                .lib
                .get::<unsafe extern "C" fn(Handle, i32) -> *mut i8>(b"TessBaseAPIGetBoxText")?;
            let ptr = boxes(self.api, 0);
            ensure!(!ptr.is_null(), "缺少逐字框");
            let text = CStr::from_ptr(ptr).to_string_lossy().into_owned();
            free(ptr);
            Ok(text)
        }
    }
    fn read(&self, img: &image::GrayImage, dpi: u32, psm: i32) -> Result<Reading> {
        let (w, h) = (img.width() as i32, img.height() as i32);
        unsafe {
            type Set = unsafe extern "C" fn(Handle, i32);
            self.lib
                .get::<unsafe extern "C" fn(Handle)>(b"TessBaseAPIClearAdaptiveClassifier")?(
                self.api,
            );
            self.lib
                .get::<unsafe extern "C" fn(Handle, *const u8, i32, i32, i32, i32)>(
                    b"TessBaseAPISetImage",
                )?(self.api, img.as_ptr(), w, h, 1, w);
            self.lib.get::<Set>(b"TessBaseAPISetSourceResolution")?(self.api, dpi as i32);
            self.lib.get::<Set>(b"TessBaseAPISetPageSegMode")?(self.api, psm);
            let free = self
                .lib
                .get::<unsafe extern "C" fn(*mut i8)>(b"TessDeleteText")?;
            let ptr = self
                .lib
                .get::<unsafe extern "C" fn(Handle) -> *mut i8>(b"TessBaseAPIGetUTF8Text")?(
                self.api,
            );
            ensure!(!ptr.is_null(), "Tesseract 辨識失敗");
            let text = CStr::from_ptr(ptr).to_string_lossy().trim().to_owned();
            free(ptr);
            let confidence = self
                .lib
                .get::<unsafe extern "C" fn(Handle) -> i32>(b"TessBaseAPIMeanTextConf")?(
                self.api
            );
            Ok(Reading { text, confidence })
        }
    }
}

#[cfg(target_os = "macos")]
type Line = (String, f64, f64, f64, f64, f64);
#[cfg(target_os = "macos")]
fn vision_data(img: &image::GrayImage, lang: &str, boxes: bool) -> Result<Vec<Line>> {
    extern "C" {
        fn vision_read(data: *const u8, w: i32, h: i32, lang: *const i8, boxes: i32) -> *mut i8;
        fn free(ptr: *mut c_void);
    }
    let lang = CString::new(lang)?;
    unsafe {
        let ptr = vision_read(
            img.as_ptr(),
            img.width() as i32,
            img.height() as i32,
            lang.as_ptr(),
            boxes.into(),
        );
        ensure!(!ptr.is_null(), "Apple Vision 辨識失敗");
        let bytes = CStr::from_ptr(ptr).to_bytes().to_vec();
        free(ptr.cast());
        Ok(serde_json::from_slice(&bytes)?)
    }
}
#[cfg(target_os = "macos")]
fn vision(img: &image::GrayImage, lang: &str) -> Result<Reading> {
    let mut lines = vision_data(img, lang, false)?;
    lines.sort_by(|a, b| a.2.total_cmp(&b.2).then(a.1.total_cmp(&b.1)));
    let confidence =
        (lines.iter().map(|l| l.5).sum::<f64>() * 100. / lines.len().max(1) as f64) as i32;
    let mut text = String::new();
    let left = lines
        .iter()
        .filter(|l| l.3 > 0.4)
        .map(|l| l.1)
        .fold(1., f64::min);
    for (i, line) in lines.iter().enumerate() {
        if i > 0 {
            let prev = &lines[i - 1];
            if line.1 > left + line.4 * 1.5
                || line.2 - prev.2 > 2.3 * prev.4
                || prev.1 + prev.3 < 0.75
            {
                text.push('\n')
            }
            text.push('\n');
        }
        text.push_str(&line.0);
    }
    Ok(Reading { text, confidence })
}
#[cfg(not(target_os = "macos"))]
fn vision(_: &image::GrayImage, _: &str) -> Result<Reading> {
    anyhow::bail!("Apple Vision 僅限 macOS")
}

#[derive(Serialize, Deserialize)]
struct Entry {
    key: String,
    reading: Reading,
    checksum: String,
}
fn checksum(key: &str, reading: &Reading) -> String {
    hex::encode(Sha256::digest(serde_json::to_vec(&(key, reading)).unwrap()))
}
pub struct Scanner<'a> {
    pub doc: &'a Pdf,
    pub root: &'a Path,
    pub cache: &'a Path,
    pub lang: &'a str,
    pub hash: &'a str,
    tess: Option<(String, Tess)>,
    pub hits: usize,
    pub capture_boxes: bool,
}
impl<'a> Scanner<'a> {
    pub fn new(
        doc: &'a Pdf,
        root: &'a Path,
        cache: &'a Path,
        lang: &'a str,
        hash: &'a str,
    ) -> Self {
        Self {
            doc,
            root,
            cache,
            lang,
            hash,
            tess: None,
            hits: 0,
            capture_boxes: false,
        }
    }
    fn box_path(&self, n: usize) -> std::path::PathBuf {
        self.cache
            .join("native-v1")
            .join(self.hash)
            .join(format!("{}-detail-{n}.boxes", self.lang))
    }
    fn save_boxes(&self, n: usize, boxes: &str) -> Result<()> {
        let path = self.box_path(n);
        let dir = path.parent().unwrap();
        fs::create_dir_all(dir)?;
        let mut tmp = tempfile::NamedTempFile::new_in(dir)?;
        let digest = crate::hash(&serde_json::to_vec(&(self.hash, self.lang, n, boxes))?);
        serde_json::to_writer(&mut tmp, &(digest, boxes))?;
        tmp.persist(path)?;
        Ok(())
    }
    pub fn glyph_page(&self, n: usize) -> Result<(image::GrayImage, String)> {
        let img = self.doc.gray(n, 400)?;
        if let Some((digest, boxes)) = fs::read(self.box_path(n))
            .ok()
            .and_then(|v| serde_json::from_slice::<(String, String)>(&v).ok())
        {
            if digest == crate::hash(&serde_json::to_vec(&(self.hash, self.lang, n, &boxes))?) {
                return Ok((img, boxes));
            }
        }
        // Older caches only have text. Re-run just this page on demand.
        let tess = Tess::new(self.root, self.lang, "detail")?;
        tess.read(&img, 400, 6)?;
        let boxes = tess.boxes()?;
        let _ = self.save_boxes(n, &boxes);
        Ok((img, boxes))
    }
    pub fn alternate_boxes(&self, n: usize, img: &image::GrayImage, apple: bool) -> Result<String> {
        let mode = if apple { "vision" } else { "layout" };
        let key = format!(
            "glyph-v1-{}-{}-{mode}-{n}-{}x{}",
            self.hash,
            self.lang,
            img.width(),
            img.height()
        );
        let path = self
            .box_path(n)
            .with_file_name(format!("{}-glyph-v1-{mode}-{n}.boxes", self.lang));
        let checksum = |data: &str| crate::hash(&serde_json::to_vec(&(&key, data)).unwrap());
        if let Some((hash, boxes)) = fs::read(&path)
            .ok()
            .and_then(|bytes| serde_json::from_slice::<(String, String)>(&bytes).ok())
        {
            if !boxes.is_empty() && hash == checksum(&boxes) {
                return Ok(boxes);
            }
        }
        let boxes = self.recognize_boxes(img, apple)?;
        if !boxes.is_empty() {
            // A damaged or read-only cache must not disable glyph comparison.
            if let Ok(mut tmp) = tempfile::NamedTempFile::new_in(path.parent().unwrap()) {
                if serde_json::to_writer(&mut tmp, &(checksum(&boxes), &boxes)).is_ok() {
                    let _ = tmp.persist(path);
                }
            }
        }
        Ok(boxes)
    }
    fn recognize_boxes(&self, img: &image::GrayImage, apple: bool) -> Result<String> {
        if apple {
            #[cfg(target_os = "macos")]
            {
                let chars = vision_data(img, self.lang, true)?;
                let mut out = String::new();
                for (label, x, y, w, h, _) in chars {
                    if let Some([l, t, r, b]) = pixel_edges([x, y, w, h], img.dimensions()) {
                        use std::fmt::Write;
                        if label.chars().count() == 1 && !label.trim().is_empty() {
                            writeln!(
                                out,
                                "{label} {l} {} {r} {} 0",
                                img.height() - b,
                                img.height() - t
                            )?;
                        }
                    }
                }
                return Ok(out);
            }
            #[cfg(not(target_os = "macos"))]
            anyhow::bail!("Apple Vision 僅限 macOS");
        }
        let tess = Tess::new(self.root, self.lang, "detail")?;
        tess.read(img, 400, 3)?;
        tess.boxes()
    }
    pub fn reread(&mut self, n: usize, bounds: [u32; 4]) -> Result<Reading> {
        let tile = self.doc.glyph_tile(n, bounds)?;
        if self.tess.as_ref().is_none_or(|(s, _)| s != "glyph") {
            self.tess = Some(("glyph".into(), Tess::new(self.root, self.lang, "detail")?));
        }
        self.tess.as_ref().unwrap().1.read(&tile, 800, 10)
    }
    pub fn read(&mut self, n: usize, stage: &str) -> Result<Reading> {
        let dpi = match stage {
            "vision" => 288,
            "zoom" => 360,
            "fine-vision" | "fine-detail" => 480,
            "tesseract" | "primary" => 300,
            "detail" => 400,
            _ => anyhow::bail!("未知的辨識階段"),
        };
        let key = format!("native-v1-{}-{}-{stage}-{n}", self.hash, self.lang);
        let dir = self.cache.join("native-v1").join(self.hash);
        let path = dir.join(format!("{}-{stage}-{n}.json", self.lang));
        if let Some(entry) = fs::read(&path)
            .ok()
            .and_then(|b| serde_json::from_slice::<Entry>(&b).ok())
        {
            if entry.key == key && entry.checksum == checksum(&key, &entry.reading) {
                self.hits += 1;
                return Ok(entry.reading);
            }
        }
        let img = self.doc.gray(n, dpi)?;
        let reading = if matches!(stage, "vision" | "zoom" | "fine-vision") {
            vision(&img, self.lang)?
        } else {
            if self.tess.as_ref().is_none_or(|(s, _)| s != stage) {
                self.tess = Some((stage.into(), Tess::new(self.root, self.lang, stage)?));
            }
            let tess = &self.tess.as_ref().unwrap().1;
            let first = tess.read(
                &img,
                dpi,
                if matches!(stage, "detail" | "fine-detail") {
                    6
                } else {
                    3
                },
            )?;
            let result = if first.text.is_empty() {
                tess.read(&img, dpi, 11)?
            } else {
                first
            };
            if self.capture_boxes && stage == "detail" {
                if let Ok(boxes) = tess.boxes() {
                    let _ = self.save_boxes(n, &boxes);
                }
            }
            result
        };
        fs::create_dir_all(&dir)?;
        let mut tmp = tempfile::NamedTempFile::new_in(dir)?;
        let checksum = checksum(&key, &reading);
        serde_json::to_writer(
            &mut tmp,
            &Entry {
                key,
                reading: reading.clone(),
                checksum,
            },
        )?;
        tmp.persist(path)?;
        Ok(reading)
    }
}

#[cfg(any(target_os = "macos", test))]
fn pixel_edges([x, y, w, h]: [f64; 4], (width, height): (u32, u32)) -> Option<[u32; 4]> {
    if ![x, y, w, h].iter().all(|v| v.is_finite()) || w <= 0. || h <= 0. {
        return None;
    }
    let pixel = |v: f64, n: u32| (v.clamp(0., 1.) * n as f64).round() as u32;
    let (l, t, r, b) = (
        pixel(x, width),
        pixel(y, height),
        pixel(x + w, width),
        pixel(y + h, height),
    );
    (l < r && t < b).then_some([l, t, r, b])
}

#[test]
fn normalized_vision_edges_clip_before_conversion() {
    assert_eq!(
        pixel_edges([0.2, 0.1, 0.3, 0.9], (600, 800)),
        Some([120, 80, 300, 800])
    );
    assert_eq!(
        pixel_edges([-0.01, 0.4, 0.1, 0.1], (100, 200)),
        Some([0, 80, 9, 100])
    );
    for x in [1.1, f64::NAN, f64::INFINITY] {
        assert_eq!(pixel_edges([x, 0.1, 0.1, 0.2], (10, 10)), None);
    }
}

#[test]
#[ignore = "requires the packaged Tesseract, language data and PDFium"]
fn alternate_cache_recovers_from_corruption_and_does_not_replace_detail() -> Result<()> {
    let root = std::path::PathBuf::from(std::env::var_os("OCR2EPUB_TEST_RESOURCES").unwrap());
    let temp = tempfile::tempdir()?;
    let sample = crate::sample(temp.path())?;
    let bytes = fs::read(sample["path"].as_str().unwrap())?;
    let hash = crate::hash(&bytes);
    let pdf = Pdf::open(&root, bytes)?;
    let scanner = Scanner::new(&pdf, &root, temp.path(), "en", &hash);
    let (img, detail) = scanner.glyph_page(1)?;
    let path = scanner
        .box_path(1)
        .with_file_name("en-glyph-v1-layout-1.boxes");
    let alt = scanner.alternate_boxes(1, &img, false)?;
    assert!(!alt.is_empty());
    assert_eq!(alt, scanner.alternate_boxes(1, &img, false)?);
    fs::write(&path, br#"["bad","damaged"]"#)?;
    assert_eq!(alt, scanner.alternate_boxes(1, &img, false)?);
    assert_eq!(
        serde_json::from_slice::<(String, String)>(&fs::read(path)?)?.1,
        alt
    );
    assert_eq!(scanner.glyph_page(1)?.1, detail);
    Ok(())
}

impl Scanner<'_> {
    // Reuse the primary OCR mode only on candidate contents pages.
    pub(crate) fn toc_fragments(
        &self,
        n: usize,
        apple: bool,
    ) -> Result<Vec<crate::pdf::positions::Fragment>> {
        use crate::pdf::positions::GRID;
        #[cfg(target_os = "macos")]
        if apple {
            let img = self.doc.gray(n, 288)?;
            let scale = |u: f64| (u * GRID as f64).round() as i32;
            return Ok(vision_data(&img, self.lang, false)?
                .into_iter()
                .map(|(text, x, y, w, h, _)| {
                    (text, [scale(x), scale(y), scale(x + w), scale(y + h)])
                })
                .collect());
        }
        let _ = apple;
        let (img, boxes) = self.glyph_page(n)?;
        let w = img.width() as i32;
        let h = img.height() as i32;
        let mut out = vec![];
        for line in boxes.lines() {
            let mut fields = line.split_whitespace();
            let Some(s) = fields.next() else { continue };
            let Some(v) = fields
                .take(4)
                .map(|z| z.parse::<i32>().ok())
                .collect::<Option<Vec<_>>>()
            else {
                continue;
            };
            if let [l, b, r, t] = v[..] {
                if l >= 0 && b >= 0 && r <= w && t <= h && r > l && t > b {
                    out.push((
                        s.into(),
                        [
                            l * GRID / w,
                            (h - t) * GRID / h,
                            r * GRID / w,
                            (h - b) * GRID / h,
                        ],
                    ));
                }
            }
        }
        Ok(out)
    }
}

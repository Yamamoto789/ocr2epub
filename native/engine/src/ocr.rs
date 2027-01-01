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
fn vision(img: &image::GrayImage, lang: &str) -> Result<Reading> {
    extern "C" {
        fn vision_read(data: *const u8, w: i32, h: i32, lang: *const i8) -> *mut i8;
        fn free(ptr: *mut c_void);
    }
    let lang = CString::new(lang)?;
    type Line = (String, f64, f64, f64, f64, f64);
    let mut lines: Vec<Line> = unsafe {
        let ptr = vision_read(
            img.as_ptr(),
            img.width() as i32,
            img.height() as i32,
            lang.as_ptr(),
        );
        ensure!(!ptr.is_null(), "Apple Vision 辨識失敗");
        let bytes = CStr::from_ptr(ptr).to_bytes().to_vec();
        free(ptr.cast());
        serde_json::from_slice(&bytes)?
    };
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
    pub fn glyph_page(&mut self, n: usize) -> Result<(image::GrayImage, String)> {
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
    pub fn read(&mut self, n: usize, stage: &str) -> Result<Reading> {
        let dpi = match stage {
            "vision" => 288,
            "zoom" => 360,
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
        let reading = if matches!(stage, "vision" | "zoom") {
            vision(&img, self.lang)?
        } else {
            if self.tess.as_ref().is_none_or(|(s, _)| s != stage) {
                self.tess = Some((stage.into(), Tess::new(self.root, self.lang, stage)?));
            }
            let tess = &self.tess.as_ref().unwrap().1;
            let first = tess.read(&img, dpi, if stage == "detail" { 6 } else { 3 })?;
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

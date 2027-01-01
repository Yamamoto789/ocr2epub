// One PDFium instance per worker process. Do not share PDFium handles between threads.
use anyhow::{ensure, Context, Result};
use image::GrayImage;
use libloading::Library;
use std::{ffi::c_void, path::Path};

mod luma;

type Handle = *mut c_void;
type Close = unsafe extern "system" fn(Handle);
struct Owned(Handle, Close);
impl Drop for Owned {
    fn drop(&mut self) {
        unsafe { (self.1)(self.0) }
    }
}
macro_rules! bind {
    ($lib:expr,$name:ident,$ty:ty) => {
        *$lib.get::<$ty>(stringify!($name).as_bytes())?
    };
}
pub struct Pdf {
    // Drop the document before its backing data and the library.
    doc: Owned,
    _data: Vec<u8>,
    lib: Library,
    pub count: usize,
}
impl Pdf {
    pub fn open(root: &Path, data: Vec<u8>) -> Result<Self> {
        unsafe {
            let lib = Library::new(root.join(libloading::library_filename("pdfium")))
                .context("載入 PDFium 失敗")?;
            let init = bind!(lib, FPDF_InitLibrary, unsafe extern "system" fn());
            let load = bind!(
                lib,
                FPDF_LoadMemDocument64,
                unsafe extern "system" fn(*const u8, usize, *const i8) -> Handle
            );
            let close = bind!(lib, FPDF_CloseDocument, Close);
            init();
            let ptr = load(data.as_ptr(), data.len(), std::ptr::null());
            ensure!(!ptr.is_null(), "無法讀取 PDF，請確認檔案未損毀或加密");
            let doc = Owned(ptr, close);
            let count = bind!(
                lib,
                FPDF_GetPageCount,
                unsafe extern "system" fn(Handle) -> i32
            )(ptr);
            ensure!(count > 0, "空白文件");
            Ok(Self {
                doc,
                _data: data,
                lib,
                count: count as usize,
            })
        }
    }
    fn page(&self, n: usize) -> Result<Owned> {
        ensure!((1..=self.count).contains(&n), "頁碼超出範圍");
        unsafe {
            let close = bind!(self.lib, FPDF_ClosePage, Close);
            let p = bind!(
                self.lib,
                FPDF_LoadPage,
                unsafe extern "system" fn(Handle, i32) -> Handle
            )(self.doc.0, (n - 1) as i32);
            ensure!(!p.is_null(), "無法讀取第 {n} 頁");
            Ok(Owned(p, close))
        }
    }
    pub fn text(&self, n: usize) -> Result<String> {
        let page = self.page(n)?;
        unsafe {
            let close = bind!(self.lib, FPDFText_ClosePage, Close);
            let p = bind!(
                self.lib,
                FPDFText_LoadPage,
                unsafe extern "system" fn(Handle) -> Handle
            )(page.0);
            if p.is_null() {
                return Ok(String::new());
            }
            let _text = Owned(p, close);
            let len = bind!(
                self.lib,
                FPDFText_CountChars,
                unsafe extern "system" fn(Handle) -> i32
            )(p);
            if !(1..=1_000_000).contains(&len) {
                return Ok(String::new());
            }
            let mut buf = vec![0u16; len as usize * 2 + 2];
            let written = bind!(
                self.lib,
                FPDFText_GetText,
                unsafe extern "system" fn(Handle, i32, i32, *mut u16) -> i32
            )(p, 0, len, buf.as_mut_ptr());
            ensure!(
                written >= 0 && written as usize <= buf.len(),
                "文字層讀取失敗"
            );
            Ok(String::from_utf16_lossy(&buf[..written as usize])
                .trim_end_matches('\0')
                .to_owned())
        }
    }
    // A private BGRA surface lets PDFium render directly into a bounded Rust buffer.
    fn raster(&self, n: usize, dpi: u32) -> Result<(u32, u32, Vec<u8>)> {
        self.region(n, dpi, None)
    }

    // Render a fresh 2x PDF tile. The 400 DPI reference grid may itself
    // have been capped, so scale that actual grid rather than PDF points.
    pub fn glyph_tile(&self, n: usize, bounds: [u32; 4]) -> Result<GrayImage> {
        let (w, h, bytes) = self.region(n, 400, Some(bounds))?;
        luma::gray(w, h, &bytes).context("局部像素數量不符")
    }
    fn region(&self, n: usize, dpi: u32, tile: Option<[u32; 4]>) -> Result<(u32, u32, Vec<u8>)> {
        let page = self.page(n)?;
        unsafe {
            type Dim = unsafe extern "system" fn(Handle) -> f32;
            let w = bind!(self.lib, FPDF_GetPageWidthF, Dim)(page.0);
            let h = bind!(self.lib, FPDF_GetPageHeightF, Dim)(page.0);
            ensure!(
                w.is_finite() && h.is_finite() && w > 0. && h > 0.,
                "無效的頁面尺寸"
            );
            let ratio = if dpi == 0 {
                1080. / w.max(h)
            } else {
                (dpi as f32 / 72.).min(6400. / w.max(h))
            };
            let (w, h) = ((w * ratio).ceil() as i32, (h * ratio).ceil() as i32);
            ensure!(
                w > 0 && h > 0 && w <= 6401 && h <= 6401 && w * h <= 32_000_000,
                "頁面尺寸過大"
            );
            let (left, top, pw, ph, w, h) = if let Some([x, y, a, b]) = tile {
                ensure!(
                    (12..=256).contains(&a)
                        && (12..=256).contains(&b)
                        && x.checked_add(a).is_some_and(|r| r <= w as u32)
                        && y.checked_add(b).is_some_and(|r| r <= h as u32),
                    "無效局部字框"
                );
                let pad = (a.max(b) / 10).clamp(2, 12) as i32;
                (
                    (pad - x as i32) * 2,
                    (pad - y as i32) * 2,
                    w * 2,
                    h * 2,
                    (a as i32 + 2 * pad) * 2,
                    (b as i32 + 2 * pad) * 2,
                )
            } else {
                (0, 0, w, h, w, h)
            };
            let mut pixels = vec![255u8; (w * h * 4) as usize];
            let close = bind!(self.lib, FPDFBitmap_Destroy, Close);
            let b = bind!(
                self.lib,
                FPDFBitmap_CreateEx,
                unsafe extern "system" fn(i32, i32, i32, *mut u8, i32) -> Handle
            )(w, h, 4, pixels.as_mut_ptr(), w * 4);
            ensure!(!b.is_null(), "無法建立點陣圖");
            let bitmap = Owned(b, close);
            bind!(
                self.lib,
                FPDF_RenderPageBitmap,
                unsafe extern "system" fn(Handle, Handle, i32, i32, i32, i32, i32, i32)
            )(bitmap.0, page.0, left, top, pw, ph, 0, 1);
            drop(bitmap);
            Ok((w as u32, h as u32, pixels))
        }
    }
    pub fn render(&self, n: usize, dpi: u32) -> Result<image::RgbImage> {
        let (w, h, mut pixels) = self.raster(n, dpi)?;
        let count = pixels.len() / 4;
        for i in 0..count {
            let [b, g, r] = [pixels[i * 4], pixels[i * 4 + 1], pixels[i * 4 + 2]];
            pixels[i * 3..i * 3 + 3].copy_from_slice(&[r, g, b]);
        }
        pixels.truncate(count * 3);
        image::RgbImage::from_raw(w, h, pixels).context("像素數量不符")
    }
    pub fn gray(&self, n: usize, dpi: u32) -> Result<GrayImage> {
        let (w, h, pixels) = self.raster(n, dpi)?;
        luma::gray(w, h, &pixels).context("像素數量不符")
    }
}

#[test]
#[ignore = "needs the packaged PDFium library"]
fn local_render_uses_the_full_page_grid_and_checks_edges() -> Result<()> {
    let root = std::path::PathBuf::from(std::env::var_os("OCR2EPUB_TEST_RESOURCES").unwrap());
    let dir = tempfile::tempdir()?;
    let src = crate::sample(dir.path())?;
    let pdf = Pdf::open(&root, std::fs::read(src["path"].as_str().unwrap())?)?;
    // Sample page's first word is near (167, 222) at 400 DPI.
    let ink = pdf.glyph_tile(1, [165, 138, 85, 95])?;
    assert_eq!(ink.dimensions(), (206, 226));
    assert!(ink.as_raw().iter().filter(|&&p| p < 100).count() > 100);
    assert!(pdf
        .glyph_tile(1, [0, 0, 80, 90])?
        .as_raw()
        .iter()
        .all(|&p| p == 255));
    for b in [
        [0, 0, 0, 55],
        [0, 0, 512, 68],
        [u32::MAX, 10, 40, 40],
        [25, 1900, 36, 72],
    ] {
        assert!(pdf.glyph_tile(1, b).is_err());
    }
    Ok(())
}
mod outlines;
pub(crate) mod positions;
pub(crate) mod printed;

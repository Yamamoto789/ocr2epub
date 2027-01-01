// Use the same display grid for text and OCR. PDFium accounts for inherited
// CropBox, page rotation and nonzero page origins in both directions.
use super::*;
pub(crate) type Fragment = (String, [i32; 4]);
pub(crate) const GRID: i32 = 10000;
fn ordered(x: i32, y: i32, u: i32, v: i32) -> [i32; 4] {
    [x.min(u), y.min(v), x.max(u), y.max(v)]
}

impl Pdf {
    pub(crate) fn fragments(&self, n: usize) -> Result<Vec<Fragment>> {
        let page = self.page(n)?;
        unsafe {
            let load = bind!(
                self.lib,
                FPDFText_LoadPage,
                unsafe extern "system" fn(Handle) -> Handle
            );
            let text = load(page.0);
            ensure!(!text.is_null(), "無文字層");
            let text = Owned(text, bind!(self.lib, FPDFText_ClosePage, Close));
            let count = bind!(
                self.lib,
                FPDFText_CountChars,
                unsafe extern "system" fn(Handle) -> i32
            )(text.0);
            ensure!((1..=20000).contains(&count), "目錄文字量超出範圍");
            let code = bind!(
                self.lib,
                FPDFText_GetUnicode,
                unsafe extern "system" fn(Handle, i32) -> u32
            );
            let bounds = bind!(
                self.lib,
                FPDFText_GetCharBox,
                unsafe extern "system" fn(
                    Handle,
                    i32,
                    *mut f64,
                    *mut f64,
                    *mut f64,
                    *mut f64,
                ) -> i32
            );
            let device = bind!(
                self.lib,
                FPDF_PageToDevice,
                unsafe extern "system" fn(
                    Handle,
                    i32,
                    i32,
                    i32,
                    i32,
                    i32,
                    f64,
                    f64,
                    *mut i32,
                    *mut i32,
                ) -> i32
            );
            let mut out = vec![];
            for i in 0..count {
                let Some(ch) = char::from_u32(code(text.0, i)).filter(|c| c.is_alphanumeric())
                else {
                    continue;
                };
                let (mut l, mut r, mut b, mut t) = (0., 0., 0., 0.);
                let (mut x, mut y, mut u, mut v) = (0, 0, 0, 0);
                if bounds(text.0, i, &mut l, &mut r, &mut b, &mut t) != 0
                    && device(page.0, 0, 0, GRID, GRID, 0, l, b, &mut x, &mut y) != 0
                    && device(page.0, 0, 0, GRID, GRID, 0, r, t, &mut u, &mut v) != 0
                {
                    out.push((ch.to_string(), ordered(x, y, u, v)));
                }
            }
            Ok(out)
        }
    }
    pub(crate) fn page_rect(&self, n: usize, rect: [i32; 4]) -> Result<[f32; 4]> {
        let page = self.page(n)?;
        unsafe {
            let convert = bind!(
                self.lib,
                FPDF_DeviceToPage,
                unsafe extern "system" fn(
                    Handle,
                    i32,
                    i32,
                    i32,
                    i32,
                    i32,
                    i32,
                    i32,
                    *mut f64,
                    *mut f64,
                ) -> i32
            );
            let point = |x, y| -> Result<(f32, f32)> {
                let (mut u, mut v) = (0., 0.);
                ensure!(
                    convert(page.0, 0, 0, GRID, GRID, 0, x, y, &mut u, &mut v) != 0
                        && u.is_finite()
                        && v.is_finite(),
                    "無效頁面座標"
                );
                Ok((u as f32, v as f32))
            };
            let (x, y) = point(rect[0], rect[1])?;
            let (u, v) = point(rect[2], rect[3])?;
            Ok([x.min(u), y.min(v), x.max(u), y.max(v)])
        }
    }
}

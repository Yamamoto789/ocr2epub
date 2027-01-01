use super::*;
use crate::contents::Entry;
use std::{collections::HashSet, ffi::c_ulong, ptr::null_mut};

impl Pdf {
    pub fn bytes(&self) -> &[u8] {
        &self._data
    }
    pub fn outline(&self) -> Result<Vec<Entry>> {
        type Pair = unsafe extern "system" fn(Handle, Handle) -> Handle;
        type Single = unsafe extern "system" fn(Handle) -> Handle;
        unsafe {
            let child = bind!(self.lib, FPDFBookmark_GetFirstChild, Pair);
            let next = bind!(self.lib, FPDFBookmark_GetNextSibling, Pair);
            let title = bind!(
                self.lib,
                FPDFBookmark_GetTitle,
                unsafe extern "system" fn(Handle, Handle, c_ulong) -> c_ulong
            );
            let dest = bind!(self.lib, FPDFBookmark_GetDest, Pair);
            let action = bind!(self.lib, FPDFBookmark_GetAction, Single);
            let kind = bind!(
                self.lib,
                FPDFAction_GetType,
                unsafe extern "system" fn(Handle) -> c_ulong
            );
            let target = bind!(self.lib, FPDFAction_GetDest, Pair);
            let index = bind!(
                self.lib,
                FPDFDest_GetDestPageIndex,
                unsafe extern "system" fn(Handle, Handle) -> i32
            );
            let doc = self.doc.0;
            let mut stack = vec![(child(doc, null_mut()), 1usize)];
            let mut visited = HashSet::new();
            let mut entries = vec![];
            while let Some((item, level)) = stack.pop() {
                if item.is_null() || !visited.insert(item) {
                    continue;
                }
                ensure!(visited.len() <= 20000, "PDF 書籤過多");
                stack.push((next(doc, item), level));
                if level < 32 {
                    stack.push((child(doc, item), level + 1));
                }
                let mut d = dest(doc, item);
                if d.is_null() {
                    let a = action(item);
                    if a.is_null() || kind(a) != 1 {
                        continue;
                    }
                    d = target(doc, a);
                }
                if d.is_null() {
                    continue;
                }
                let n = index(doc, d);
                if n < 0 || n as usize >= self.count {
                    continue;
                }
                let len = title(item, null_mut(), 0);
                if !(4..=4096).contains(&len) || len % 2 != 0 {
                    continue;
                }
                let mut buf = vec![0u16; len as usize / 2];
                if title(item, buf.as_mut_ptr().cast(), len) != len {
                    continue;
                }
                let text = crate::book::clean(&String::from_utf16_lossy(&buf));
                if !text.trim().is_empty() {
                    entries.push(Entry {
                        page: n as usize + 1,
                        title: text.trim().to_owned(),
                        level,
                    });
                }
            }
            Ok(entries)
        }
    }
}

impl Pdf {
    /// Only compare hidden text on pages dominated by a scanned image.
    pub fn scanned(&self, n: usize) -> Result<bool> {
        let pg = self.page(n)?;
        unsafe {
            type Count = unsafe extern "system" fn(Handle) -> i32;
            let count = bind!(self.lib, FPDFPage_CountObjects, Count);
            let obj = bind!(
                self.lib,
                FPDFPage_GetObject,
                unsafe extern "system" fn(Handle, i32) -> Handle
            );
            let kind = bind!(self.lib, FPDFPageObj_GetType, Count);
            let bounds = bind!(
                self.lib,
                FPDFPageObj_GetBounds,
                unsafe extern "system" fn(Handle, *mut f32, *mut f32, *mut f32, *mut f32) -> i32
            );
            type Dim = unsafe extern "system" fn(Handle) -> f32;
            let area = bind!(self.lib, FPDF_GetPageWidthF, Dim)(pg.0)
                * bind!(self.lib, FPDF_GetPageHeightF, Dim)(pg.0);
            for j in 0..count(pg.0) {
                let ptr = obj(pg.0, j);
                if ptr.is_null() || kind(ptr) != 3 {
                    continue;
                }
                let (mut l, mut b, mut r, mut t) = (0., 0., 0., 0.);
                if bounds(ptr, &mut l, &mut b, &mut r, &mut t) != 0
                    && (r - l) * (t - b) >= 0.60 * area
                {
                    return Ok(true);
                }
            }
            Ok(false)
        }
    }
}

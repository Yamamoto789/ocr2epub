// Local geometry and reading are separate kinds of evidence. Never use the
// font score to decide which of two places on a page to examine.
use super::{
    align, segment,
    shape::{self, Symbol},
};
use image::GrayImage;
use serde_json::{json, Value};

type Rect = [u32; 4];
struct Hit {
    raw: Rect,
    cell: segment::Segment,
    dynamic: bool,
}
impl Hit {
    fn summary(&self) -> Value {
        json!({"rawBox":self.raw,"box":self.cell.bounds,
               "alignment":if self.dynamic {"line"}else{"context"}})
    }
}

fn find(img: &GrayImage, base: &[char], offset: usize, new: char, boxes: &[Symbol]) -> Option<Hit> {
    let direct = shape::locate(base, offset, boxes, new);
    let j = direct.or_else(|| align::locate(base, offset, boxes, new))?;
    Some(Hit {
        raw: boxes[j].bounds,
        cell: segment::locate(img, boxes, j),
        dynamic: direct.is_none(),
    })
}

fn same_place(a: Rect, b: Rect) -> bool {
    let overlap = |x: u32, w: u32, y: u32, h: u32| (x + w).min(y + h).saturating_sub(x.max(y));
    let inter = overlap(a[0], a[2], b[0], b[2]) * overlap(a[1], a[3], b[1], b[3]);
    let union = a[2] * a[3] + b[2] * b[3] - inter;
    inter * 2 >= union && inter > 0
}

pub(super) struct Location {
    pub bounds: Rect,
    pub recovered: bool,
}
pub(super) struct Page {
    pub image: GrayImage,
    pub tess: Vec<Symbol>,
    pub alternate: Option<Vec<Symbol>>,
    pub apple: bool,
}
impl Page {
    pub fn locate(
        &mut self,
        base: &[char],
        offset: usize,
        new: char,
        g: &mut Value,
        load: impl FnOnce(&GrayImage) -> Vec<Symbol>,
    ) -> Option<Location> {
        let first = find(&self.image, base, offset, new, &self.tess);
        let primary = first.as_ref().and_then(|h| h.cell.bounds);
        // When Vision wasn't requested, pay for a second Tesseract layout
        // pass only on pages where primary positioning fails.
        let secondary = if self.apple || primary.is_none() {
            let boxes = self.alternate.get_or_insert_with(|| load(&self.image));
            find(&self.image, base, offset, new, boxes)
        } else {
            None
        };
        let other = secondary.as_ref().and_then(|h| h.cell.bounds);
        let conflict = matches!((primary,other),(Some(a),Some(b)) if !same_place(a,b));
        let name = if self.apple {
            "Apple Vision"
        } else {
            "Tesseract 自動分區"
        };
        g["anchors"] = json!({"detail":first.as_ref().map(Hit::summary),
            "alternate":secondary.as_ref().map(Hit::summary),"engine":name,"conflict":conflict});
        let (hit, source) = if primary.is_some() || other.is_none() && first.is_some() {
            (first?, "Tesseract")
        } else {
            (secondary?, name)
        };
        let mut report = hit.cell.report(&self.image);
        if conflict {
            report["method"] = json!("uncertain");
            report["reason"] = json!("兩次定位指向不同位置，請核對原頁");
            g["reason"] = report["reason"].clone();
            g["segment"] = report;
            return None;
        }
        let route = if hit.dynamic {
            "整行對齊"
        } else {
            "上下文定位"
        };
        let confirmed = if primary.is_some() && other.is_some() {
            "，兩組字框一致"
        } else {
            ""
        };
        report["reason"] = json!(format!(
            "{source} {route}{confirmed}。{}",
            report["reason"].as_str().unwrap_or_default()
        ));
        g["segment"] = report;
        let Some(bounds) = hit.cell.bounds else {
            g["reason"] = json!("無法可靠分開相鄰筆畫，請對照原頁");
            return None;
        };
        Some(Location {
            bounds,
            recovered: primary.is_none() || hit.dynamic,
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use image::Luma;
    fn example() -> (Page, Vec<char>) {
        let image = GrayImage::from_fn(480, 180, |x, y| {
            Luma([
                if x % 60 < 46 && (y % 90 >= 20 && y % 90 < 68) && (x % 9 < 3 || y % 11 < 4) {
                    0
                } else {
                    255
                },
            ])
        });
        let base = "春夏秋錯天地人".chars().collect();
        (
            Page {
                image,
                tess: line(20),
                alternate: None,
                apple: true,
            },
            base,
        )
    }
    fn line(y: u32) -> Vec<Symbol> {
        "春夏秋冬天地人"
            .chars()
            .enumerate()
            .map(|(i, ch)| Symbol {
                ch,
                bounds: [i as u32 * 60, y, 46, 48],
            })
            .collect()
    }
    #[test]
    fn two_confident_but_different_locations_cannot_vote() {
        let (mut page, base) = example();
        let mut g = json!({});
        assert!(page.locate(&base, 3, '冬', &mut g, |_| line(110)).is_none());
        assert_eq!(g["anchors"]["conflict"], true);
        assert_eq!(g["segment"]["method"], "uncertain");
    }
    #[test]
    fn fallback_is_lazy_and_reuses_one_read_per_page() {
        let (mut page, base) = example();
        let mut g = json!({});
        page.apple = false;
        assert!(
            !page
                .locate(&base, 3, '冬', &mut g, |_| panic!())
                .unwrap()
                .recovered
        );
        page.tess.clear();
        assert!(
            page.locate(&base, 3, '冬', &mut g, |_| line(20))
                .unwrap()
                .recovered
        );
        assert_eq!(
            page.locate(&base, 3, '冬', &mut g, |_| panic!())
                .unwrap()
                .bounds,
            [180, 20, 46, 48]
        );
    }
}

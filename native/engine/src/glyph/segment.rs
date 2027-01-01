//! Refine an OCR anchor using only the local horizontal text line. No
//! candidate is used in locating the ink, so both readings see the same crop.
use super::shape::{self, Symbol};
use image::GrayImage;
use serde_json::{json, Value};

type Rect = [u32; 4]; // x, y, width, height
pub(super) struct Segment {
    raw: Rect,
    pub bounds: Option<Rect>,
    method: &'static str,
    reason: &'static str,
}
impl Segment {
    pub fn report(&self, img: &GrayImage) -> Value {
        json!({"method":self.method,"pageSize":[img.width(),img.height()],
            "rawBox":self.raw,"reason":self.reason})
    }
}
fn valid([x, y, w, h]: Rect, img: &GrayImage) -> bool {
    w > 0
        && h > 0
        && x.checked_add(w).is_some_and(|r| r <= img.width())
        && y.checked_add(h).is_some_and(|b| b <= img.height())
}
fn median(v: &mut [u32]) -> Option<u32> {
    let mid = v.len() / 2;
    if v.is_empty() {
        return None;
    }
    Some(*v.select_nth_unstable(mid).1)
}

// Construct an eight-connected ink mask and discard isolated dust. Flood
// fill is iterative, and the caller bounds the tile independently of the PDF.
fn mask(img: &GrayImage, rect: Rect) -> Option<Vec<u8>> {
    let [x, y, w, h] = rect;
    let mut buf = Vec::with_capacity((w * h) as usize);
    let mut hist = [0usize; 256];
    for row in y..y + h {
        for col in x..x + w {
            let p = img.get_pixel(col, row)[0];
            hist[p as usize] += 1;
            buf.push(p);
        }
    }
    let percentile = |pct| {
        let mut total = 0;
        hist.iter()
            .position(|&n| {
                total += n;
                total * 100 >= buf.len() * pct
            })
            .unwrap() as u32
    };
    let dark = percentile(2usize);
    let paper = percentile(85usize);
    if paper < dark + 64 {
        return None;
    }
    let threshold = (dark + (paper - dark) * 55 / 100).min(192) as u8;
    for v in &mut buf {
        *v = u8::from(*v <= threshold)
    }
    let mut component = Vec::new();
    let width = w as usize;
    let height = h as usize;
    let min_area = (h * h / 4000).clamp(3, 14) as usize;
    for i in 0..buf.len() {
        if buf[i] != 1 {
            continue;
        }
        component.clear();
        component.push(i);
        buf[i] = 2;
        let mut cursor = 0;
        while cursor < component.len() {
            let p = component[cursor];
            cursor += 1;
            let (a, b) = (p % width, p / width);
            for row in b.saturating_sub(1)..=(b + 1).min(height - 1) {
                for col in a.saturating_sub(1)..=(a + 1).min(width - 1) {
                    let k = row * width + col;
                    if buf[k] == 1 {
                        buf[k] = 2;
                        component.push(k)
                    }
                }
            }
        }
        if component.len() < min_area {
            for &k in &component {
                buf[k] = 0
            }
        }
    }
    Some(buf)
}

// Half-open intervals. Merge short gaps between the strokes of one glyph.
fn runs(projection: &[bool], gap: usize) -> Vec<(usize, usize)> {
    let mut out = Vec::new();
    let mut end = 0;
    let mut start = 0;
    for (i, &ink) in projection.iter().enumerate() {
        if !ink {
            continue;
        }
        if end == 0 || i - end > gap {
            if end > 0 {
                out.push((start, end))
            }
            start = i;
        }
        end = i + 1;
    }
    if end > 0 {
        out.push((start, end))
    }
    out
}

enum Fit {
    Cell(Rect),
    NoLine,
    Ambiguous,
}
fn refine(img: &GrayImage, boxes: &[Symbol], j: usize, seed: Rect) -> Fit {
    let [x, y, w, h] = seed;
    let cx = x + w / 2;
    let cy = y + h / 2;
    let mut heights: Vec<_> = boxes[j.saturating_sub(5)..(j + 6).min(boxes.len())]
        .iter()
        .map(|s| s.bounds)
        .filter(|&[_, t, _, v]| (16..=256).contains(&v) && (t + v / 2).abs_diff(cy) < h / 2)
        .map(|b| b[3])
        .collect();
    let em = median(&mut heights).unwrap_or(h).clamp(16, 192);
    let l = cx.saturating_sub(em * 3);
    let r = (cx + em * 3).min(img.width());
    let top = cy.saturating_sub(em);
    let bottom = (cy + em).min(img.height());
    let Some(ink) = mask(img, [l, top, r - l, bottom - top]) else {
        return Fit::Ambiguous;
    };
    let width = (r - l) as usize;
    let rows: Vec<_> = ink
        .chunks_exact(width)
        .map(|row| row.contains(&2))
        .collect();
    let Some((a, b)) = runs(&rows, (em / 10) as usize)
        .into_iter()
        .find(|&(a, b)| (a..b).contains(&((cy - top) as usize)))
    else {
        return Fit::Ambiguous;
    };
    let height = b - a;
    if height < 16 || height * 2 < (em as usize) || height > em as usize * 3 / 2 {
        return Fit::Ambiguous;
    }
    let stripe = &ink[a * width..b * width];
    let cols: Vec<_> = (0..width)
        .map(|col| stripe[col..].iter().step_by(width).any(|&p| p != 0))
        .collect();
    // Tight typesetting can leave less space between printed cells than
    // between radicals. Split a wide run at smaller gaps only if every
    // resulting piece is itself a full-sized cell.
    let mut groups = Vec::new();
    for (start, end) in runs(&cols, (height / 10).max(1)) {
        if end - start > height * 5 / 4 {
            let split = runs(&cols[start..end], (height / 15).max(1));
            if split.len() > 1
                && split
                    .iter()
                    .all(|&(s, e)| (height * 3 / 4..=height * 5 / 4).contains(&(e - s)))
            {
                groups.extend(split.into_iter().map(|(s, e)| (s + start, e + start)));
                continue;
            }
        }
        groups.push((start, end));
    }
    // A joined run touching the anchor cannot be treated as a single cell
    // even if there are too few neighbours to estimate a pitch.
    if groups
        .iter()
        .any(|&(s, e)| (s..e).contains(&((cx - l) as usize)) && e - s > height * 5 / 4)
    {
        return Fit::Ambiguous;
    }
    // Estimate pitch from neighbouring printed cells rather than the OCR
    // widths. An unusual gap or a small punctuation mark is not a cell.
    let centers: Vec<_> = groups
        .iter()
        .filter(|&&(s, e)| (height / 2..=height * 5 / 4).contains(&(e - s)))
        .map(|&(s, e)| ((s + e) / 2) as u32)
        .collect();
    let mut strides: Vec<_> = centers
        .windows(2)
        .map(|w| w[1] - w[0])
        .filter(|d| (height as u32 * 4 / 5..=height as u32 * 3 / 2).contains(d))
        .collect();
    let Some(pitch) = median(&mut strides) else {
        // Missing neighbours cannot justify keeping an OCR rectangle
        // whose edge cuts through a visible run of ink.
        let tolerance = (height / 20).max(1) as u32;
        let intact = groups.iter().any(|&(s, e)| {
            let start = l + s as u32;
            let end = l + e as u32;
            (start..end).contains(&cx)
                && start + tolerance >= x
                && end <= x + w + tolerance
                && (end - start) * 2 >= w
        });
        return if intact { Fit::NoLine } else { Fit::Ambiguous };
    };
    let center = (cx - l) as f32;
    let mut best = None;
    let mut second = f32::INFINITY;
    let pitch = pitch as f32;
    for &(s, e) in &groups {
        if s == 0 || e == width || e - s < height * 2 / 5 || e - s > height * 5 / 4 {
            continue;
        }
        let mid = (s + e) as f32 / 2.;
        let distance = (mid - center).abs() / pitch;
        if distance > 0.65 {
            continue;
        }
        let start = l + s as u32;
        let end = l + e as u32;
        let overlap = (x + w).min(end).saturating_sub(x.max(start));
        let coverage = overlap as f32 / w.min(end - start) as f32;
        if coverage < 0.3 {
            continue;
        }
        let row_has_ink = |row: usize| stripe[row * width + s..row * width + e].contains(&2);
        let Some(t) = (0..height).find(|&i| row_has_ink(i)) else {
            continue;
        };
        let z = (0..height).rfind(|&i| row_has_ink(i)).unwrap() + 1;
        if (z - t) * 3 < height * 2 {
            continue;
        }
        let mut cost = distance + 0.38 * (1. - coverage);
        // Intact adjacent OCR anchors help decide which side of a gutter
        // owns a box spanning two characters. Ignore large or partial boxes.
        for offset in [-1isize, 1] {
            let Some(other) = j.checked_add_signed(offset).and_then(|k| boxes.get(k)) else {
                continue;
            };
            let [ox, oy, ow, oh] = other.bounds;
            if (oy + oh / 2).abs_diff(cy) > em / 3
                || ow < height as u32 / 2
                || ow > height as u32 * 6 / 5
                || oh > height as u32 * 5 / 4
            {
                continue;
            }
            let expected = (ox + ow / 2) as f32 - offset as f32 * pitch;
            let delta = (expected - (mid + l as f32)).abs() / pitch;
            cost += delta.min(0.75) * 0.5;
        }
        let rect = [start, top + (a + t) as u32, end - start, (z - t) as u32];
        if best.is_none_or(|(prev, _)| cost < prev) {
            if let Some((prev, _)) = best {
                second = prev;
            }
            best = Some((cost, rect));
        } else {
            second = second.min(cost);
        }
    }
    match best {
        Some((cost, rect)) if cost <= 1.05 && second - cost >= 0.12 => Fit::Cell(rect),
        _ => Fit::Ambiguous,
    }
}

pub(super) fn locate(img: &GrayImage, boxes: &[Symbol], j: usize) -> Segment {
    let raw = boxes[j].bounds;
    let reject = Segment {
        raw,
        bounds: None,
        method: "uncertain",
        reason: "字框或相鄰字邊界不明確",
    };
    if !valid(raw, img) {
        return reject;
    }
    let Some(seed) = shape::isolate(img, boxes, j).filter(|b| valid(*b, img)) else {
        return reject;
    };
    let [_, _, w, h] = seed;
    if !(12..=256).contains(&w) || !(16..=256).contains(&h) {
        return reject;
    }
    match refine(img, boxes, j, seed) {
        Fit::Cell(bounds) => Segment {
            raw,
            bounds: Some(bounds),
            method: "refined",
            reason: "依文字行、字距與筆畫投影定位",
        },
        Fit::NoLine if 2 * w >= h && w <= h * 5 / 4 => Segment {
            raw,
            bounds: Some(seed),
            method: "fallback",
            reason: "附近缺少可用字距，沿用原辨識定位",
        },
        _ => reject,
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use image::Luma;

    fn line() -> (GrayImage, Vec<Symbol>) {
        let mut img = GrayImage::from_pixel(220, 84, Luma([255]));
        for left in [20, 84, 148] {
            for x in left..left + 52 {
                for y in 16..68 {
                    if (x - left) % 14 < 5 || (y - 16) % 15 < 4 {
                        img.put_pixel(x, y, Luma([0]));
                    }
                }
            }
        }
        let boxes = shape::symbols(
            "春 20 16 72 68 0\n夏 110 16 136 68 0\n秋 148 16 200 68 0",
            84,
        );
        (img, boxes)
    }

    #[test]
    fn clipped_box_and_adjacent_ink() {
        let (mut img, mut boxes) = line();
        img.put_pixel(79, 38, Luma([0]));
        let cell = locate(&img, &boxes, 1);
        assert_eq!(cell.raw, [110, 16, 26, 52]);
        assert_eq!(cell.bounds, Some([84, 16, 52, 52]));
        assert_eq!(cell.method, "refined");
        assert_eq!(cell.report(&img)["pageSize"], json!([220, 84]));
        boxes[1].bounds = [90, 16, 76, 52];
        assert_eq!(locate(&img, &boxes, 1).bounds, cell.bounds);
    }

    #[test]
    fn refuse_joined_glyphs_invalid_bounds_and_blank_paper() {
        let (mut img, mut boxes) = line();
        boxes[1].bounds = [84, 16, 52, 52];
        let blank = GrayImage::from_pixel(220, 84, Luma([245]));
        assert_eq!(locate(&blank, &boxes, 1).method, "uncertain");
        for x in 130..156 {
            img.put_pixel(x, 16, Luma([0]));
        }
        assert!(locate(&img, &boxes, 1).bounds.is_none());
        for b in [[u32::MAX, 1, 40, 48], [20, 42, 40, 50], [10, 10, 0, 0]] {
            boxes[1].bounds = b;
            assert!(locate(&img, &boxes, 1).bounds.is_none());
        }
    }

    #[test]
    fn no_guess_when_two_cells_share_the_anchor_equally() {
        let (img, mut boxes) = line();
        boxes[1].bounds = [52, 16, 52, 52];
        assert_eq!(locate(&img, &boxes[1..2], 0).method, "uncertain");
    }

    #[test]
    fn isolated_cell_can_fall_back_but_not_a_sliver() {
        let (img, mut boxes) = line();
        let single = image::imageops::crop_imm(&img, 74, 0, 72, 84).to_image();
        boxes[1].bounds = [10, 16, 52, 52];
        assert_eq!(locate(&single, &boxes[1..2], 0).method, "fallback");
        boxes[1].bounds = [36, 16, 26, 52];
        assert_eq!(locate(&single, &boxes[1..2], 0).method, "uncertain");
        boxes[1].bounds = [10, 16, 17, 52];
        assert_eq!(locate(&single, &boxes[1..2], 0).method, "uncertain");
    }

    #[test]
    fn known_cells_at_multiple_sizes_pitches_and_ink_levels() {
        for h in [32, 40, 48, 56, 64] {
            for gap in [h / 10, h / 5, h / 4, h / 3] {
                let pitch = h + gap;
                let top = h;
                let left = 2 * pitch;
                for ink in [15, 128] {
                    let img = GrayImage::from_fn(5 * pitch, 3 * h, |x, y| {
                        let row = (top..top + h).contains(&y) || y < h / 3 || y > h * 8 / 3;
                        let col = x % pitch;
                        Luma([if row && col < h && (col % 9 < 3 || y % 11 < 4) {
                            ink
                        } else {
                            239
                        }])
                    });
                    let mut boxes: Vec<_> = (1..=3)
                        .map(|n| Symbol {
                            ch: '田',
                            bounds: [pitch * n, top, h, h],
                        })
                        .collect();
                    for (x, w) in [
                        (left, h),
                        (left + h / 2, h / 2),
                        (left, h / 2),
                        (left, h + gap + h / 5),
                    ] {
                        boxes[1].bounds = [x, top, w, h];
                        let result = locate(&img, &boxes, 1);
                        assert_eq!(
                            result.bounds,
                            Some([left, top, h, h]),
                            "h={h}, gap={gap}, x={x}, w={w}"
                        );
                        assert_eq!(result.method, "refined");
                    }
                }
            }
        }
    }
}

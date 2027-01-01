//! Compare ink, not OCR confidence. Both templates use the same face and
//! preprocessing. Unknown glyphs and ambiguous positions never get a score.
use crate::bert::is_chinese;
use ab_glyph::{Font, FontVec};
use image::{imageops, GrayImage, Luma};

pub struct Symbol {
    pub(super) ch: char,
    pub(super) bounds: [u32; 4],
}
pub fn symbols(data: &str, height: u32) -> Vec<Symbol> {
    data.lines()
        .filter_map(|line| {
            let mut parts = line.split_whitespace();
            let mut label = parts.next()?.chars();
            let ch = label.next()?;
            let mut next = || parts.next()?.parse::<u32>().ok();
            let (left, bottom, right, top) = (next()?, next()?, next()?, next()?);
            if label.next().is_some() || left >= right || bottom >= top || top > height {
                return None;
            }
            Some(Symbol {
                ch,
                bounds: [left, height - top, right - left, top - bottom],
            })
        })
        .collect()
}

// Require unique context in both streams. A longer window can tolerate
// one substitution next to the target, never an insertion or deletion.
pub fn locate(base: &[char], offset: usize, boxes: &[Symbol], candidate: char) -> Option<usize> {
    let visible = |c: &&char| !c.is_whitespace();
    let i = base.get(..offset)?.iter().filter(visible).count();
    let fold = |c: char| match c {
        '（' => '(',
        '）' => ')',
        '，' => ',',
        _ => c,
    };
    let chars: Vec<_> = base.iter().filter(visible).copied().map(fold).collect();
    let labels: Vec<_> = boxes.iter().map(|b| fold(b.ch)).collect();
    let needle = chars.get(i.checked_sub(3)?..i + 4)?;
    let matches = |w: &[char]| w[..3] == needle[..3] && w[4..] == needle[4..];
    if chars.windows(7).filter(|w| matches(w)).count() != 1 {
        return None;
    }
    let mut hits = labels.windows(7).enumerate().filter(|(_, w)| matches(w));
    let j = if let Some((j, _)) = hits.next() {
        if hits.next().is_some() {
            return None;
        }
        j + 3
    } else {
        let needle = chars.get(i.checked_sub(4)?..i + 5)?;
        let similar = |w: &[char]| (0..9).filter(|&k| k != 4 && needle[k] != w[k]).count() <= 1;
        if chars.windows(9).filter(|w| similar(w)).count() != 1 {
            return None;
        }
        let mut hits = labels.windows(9).enumerate().filter(|(_, w)| similar(w));
        let j = hits.next()?.0 + 4;
        if hits.next().is_some() {
            return None;
        }
        j
    };
    (labels[j] == candidate || labels[j] == chars[i]).then_some(j)
}

// Some Tesseract CJK runs put the whole word in the first symbol's
// rectangle, followed by overlapping estimates. Split only at clear
// vertical gutters near the expected boundaries of horizontal type.
pub fn isolate(img: &GrayImage, boxes: &[Symbol], j: usize) -> Option<[u32; 4]> {
    let raw = boxes[j].bounds;
    for first in (j.saturating_sub(9)..=j).rev() {
        let [x, y, w, h] = boxes[first].bounds;
        if !(16..=256).contains(&h)
            || w < h * 3 / 2
            || w > h * 12
            || x.checked_add(w)? > img.width()
            || y.checked_add(h)? > img.height()
        {
            continue;
        }
        let group: Vec<_> = boxes[first..]
            .iter()
            .take(12)
            .take_while(|sym| {
                let [l, t, width, height] = sym.bounds;
                (x..x + w).contains(&(l + width / 2)) && (y..y + h).contains(&(t + height / 2))
            })
            .collect();
        if group.len() <= j - first || group.len() < 2 {
            continue;
        }
        let punct = "。，、；：！？".contains(group.last()?.ch);
        let count = group.len() - usize::from(punct);
        if count <= j - first || !group[..count].iter().all(|sym| is_chinese(sym.ch)) {
            return None;
        }
        let pitch = w as f32 / (count as f32 + if punct { 0.36 } else { 0. });
        if !(0.75..=1.65).contains(&(pitch / h as f32)) {
            return None;
        }
        let boundary = |k: usize| -> Option<u32> {
            if k == 0 {
                return Some(x);
            }
            if k == group.len() {
                return Some(x + w);
            }
            let mid = x + (pitch * k as f32).round() as u32;
            let radius = (pitch * 0.19) as u32;
            (mid.saturating_sub(radius).max(x + 1)..=(mid + radius).min(x + w - 2))
                .filter(|&col| {
                    (y..y + h)
                        .all(|row| (col - 1..=col + 1).all(|a| img.get_pixel(a, row)[0] > 140))
                })
                .min_by_key(|&col| col.abs_diff(mid))
        };
        let left = boundary(j - first)?;
        let right = boundary(j - first + 1)?;
        return Some([left, y, right.checked_sub(left)?, h]);
    }
    Some(raw)
}

pub struct Fonts(Vec<FontVec>);
impl Fonts {
    pub fn load() -> Self {
        #[cfg(windows)]
        let paths = {
            let dir = std::path::PathBuf::from(
                std::env::var_os("WINDIR").unwrap_or_else(|| "C:\\Windows".into()),
            )
            .join("Fonts");
            ["simsun.ttc", "msyh.ttc", "mingliu.ttc", "msjh.ttc"].map(|name| dir.join(name))
        };
        #[cfg(not(windows))]
        let paths = [
            "/System/Library/Fonts/Supplemental/Songti.ttc",
            "/System/Library/Fonts/STHeiti Light.ttc",
            "/usr/share/fonts/opentype/noto/NotoSerifCJK-Regular.ttc",
        ];
        Self(
            paths
                .iter()
                .filter_map(|path| FontVec::try_from_vec(std::fs::read(path).ok()?).ok())
                .collect(),
        )
    }

    pub fn compare(
        &self,
        img: &GrayImage,
        [x, y, w, h]: [u32; 4],
        old: char,
        new: char,
    ) -> Option<(f32, f32)> {
        let source = crop_ink(img, [x, y, w, h])?;
        let scores = |square| {
            let scan = fit(&source, square)?;
            self.0
                .iter()
                .filter_map(|font| {
                    let a = render(font, old, square)?;
                    let b = render(font, new, square)?;
                    Some((similarity(&scan, &a), similarity(&scan, &b)))
                })
                .reduce(|(a, b), (c, d)| (a.max(c), b.max(d)))
        };
        // Scanned type can be condensed relative to the installed fonts.
        // Permit a second fit only for nearly square ink and two nearly
        // square templates. A losing candidate cannot gain a second chance.
        let (a, b) = scores(false)?;
        if b > a {
            if let Some((c, d)) = scores(true) {
                return Some((a.max(c), b.max(d)));
            }
        }
        Some((a, b))
    }
}

fn crop_ink(img: &GrayImage, [x, y, w, h]: [u32; 4]) -> Option<GrayImage> {
    if !(16..=256).contains(&w)
        || !(16..=256).contains(&h)
        || w * 2 < h
        || h * 2 < w
        || x.checked_add(w)? > img.width()
        || y.checked_add(h)? > img.height()
    {
        return None;
    }
    let mut crop = imageops::crop_imm(img, x, y, w, h).to_image();
    imageops::invert(&mut crop);
    Some(crop)
}

// For comparisons between scans, normalize the paper and ink independently
// in each rectangle. A light impression may never reach the font threshold.
// Percentiles exclude isolated specks; reject nearly blank backgrounds.
pub(super) fn scan(img: &GrayImage, bounds: [u32; 4]) -> Option<GrayImage> {
    let mut crop = crop_ink(img, bounds)?;
    let mut hist = [0usize; 256];
    for &v in crop.as_raw() {
        hist[v as usize] += 1;
    }
    let percentile = |pct: usize| {
        let mut count = 0;
        hist.iter()
            .position(|&n| {
                count += n;
                count * 100 >= crop.as_raw().len() * pct
            })
            .unwrap() as u8
    };
    let paper = percentile(15);
    let ink = percentile(99);
    let span = ink - paper;
    if span < 64 {
        return None;
    }
    for v in crop.as_mut() {
        *v = (u16::from(v.saturating_sub(paper)) * 255 / u16::from(span)).min(255) as u8;
    }
    normalize(&crop)
}

fn render(font: &FontVec, ch: char, square: bool) -> Option<GrayImage> {
    let id = font.glyph_id(ch);
    if id.0 == 0 {
        return None;
    }
    let outline = font.outline_glyph(id.with_scale(96.0))?;
    let rect = outline.px_bounds();
    let mut img = GrayImage::new(rect.width() as u32, rect.height() as u32);
    outline.draw(|x, y, v| img.put_pixel(x, y, Luma([(v * 255.) as u8])));
    fit(&img, square)
}
fn normalize(img: &GrayImage) -> Option<GrayImage> {
    fit(img, false)
}
fn fit(img: &GrayImage, square: bool) -> Option<GrayImage> {
    let (mut l, mut t, mut r, mut b) = (img.width(), img.height(), 0, 0);
    let mut ink = 0;
    for (x, y, p) in img.enumerate_pixels() {
        if p[0] >= 128 {
            l = l.min(x);
            t = t.min(y);
            r = r.max(x + 1);
            b = b.max(y + 1);
            ink += 1;
        }
    }
    if ink == 0 || r - l < 12 || b - t < 12 {
        return None;
    }
    let area = (r - l) * (b - t);
    if ink * 100 < area * 6 || ink * 100 > area * 72 {
        return None;
    }
    let crop = imageops::crop_imm(img, l, t, r - l, b - t).to_image();
    // Keep the ink aspect ratio. Stretching both axes independently
    // makes characters such as 曰 and 日 nearly indistinguishable.
    let side = crop.width().max(crop.height());
    if square && crop.width().min(crop.height()) * 5 < side * 4 {
        return None;
    }
    let scale = |n: u32| {
        if square {
            40
        } else {
            (n * 40 + side / 2) / side
        }
    };
    let (w, h) = (scale(crop.width()).max(1), scale(crop.height()).max(1));
    let fitted = imageops::resize(&crop, w, h, imageops::FilterType::Triangle);
    let mut grid = GrayImage::new(40, 40);
    imageops::replace(
        &mut grid,
        &fitted,
        ((40 - w) / 2).into(),
        ((40 - h) / 2).into(),
    );
    Some(imageops::blur(&grid, 0.85))
}
pub(super) fn similarity(a: &GrayImage, b: &GrayImage) -> f32 {
    let (mut aa, mut bb, mut ab) = (0., 0., 0.);
    for (&a, &b) in a.as_raw().iter().zip(b.as_raw()) {
        let (x, y) = (f64::from(a), f64::from(b));
        aa += x * x;
        bb += y * y;
        ab += x * y;
    }
    (ab / (aa * bb).sqrt().max(1.0)).clamp(0., 1.) as f32
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn boxes_require_unique_context_on_both_sides() {
        let base: Vec<_> = "天氣\n晴期去散步".chars().collect();
        let raw: String = "天氣晴朗去散步"
            .chars()
            .map(|c| format!("{c} 15 60 50 90 0\n"))
            .collect();
        let page = symbols(&raw, 100);
        assert_eq!(page[3].bounds, [15, 10, 35, 30]);
        assert_eq!(locate(&base, 4, &page, '朗'), Some(3));
        assert_eq!(locate(&base, 4, &page, '晴'), None);
        assert_eq!(locate(&base.repeat(2), 4, &page, '朗'), None);
        assert_eq!(locate(&base, 4, &symbols(&raw.repeat(2), 100), '朗'), None);
        assert_eq!(locate(&base, 0, &page, '朗'), None);
        assert!(symbols("字 10 10 5 50 0\n字 0 20 10 120 0\n無效 0 0 1 1 0", 100).is_empty());
    }
    #[test]
    fn keep_the_proportions_of_tall_and_wide_glyphs() {
        let frame = |w, h| {
            normalize(&GrayImage::from_fn(w, h, |x, y| {
                Luma([if x < 4 || y < 4 || x >= w - 4 || y >= h - 4 {
                    255
                } else {
                    0
                }])
            }))
            .unwrap()
        };
        let tall = frame(28, 40);
        assert!(fit(&tall, true).is_none());
        assert!(fit(&frame(32, 40), true).is_some());
        assert!(fit(&frame(40, 31), true).is_none());
        let wide = frame(40, 28);
        assert!(similarity(&tall, &wide) < 0.6);
        assert!(tall.get_pixel(0, 20)[0] < 10);
        assert!(wide.get_pixel(20, 0)[0] < 10);
    }
    #[test]
    fn blank_or_invalid_scans_do_not_vote() {
        let blank = GrayImage::new(40, 40);
        assert!(normalize(&blank).is_none());
        let fonts = Fonts(vec![]);
        for rect in [
            [0, 0, 40, 40],
            [0, 0, 4, 4],
            [u32::MAX, 1, 32, 32],
            [0, 0, 41, 40],
        ] {
            assert!(fonts.compare(&blank, rect, '期', '朗').is_none());
        }
    }
    #[test]
    #[ignore = "requires installed CJK fonts"]
    fn local_font_positive_and_negative_controls() {
        let fonts = Fonts::load();
        let mut crop = fonts.0.iter().find_map(|f| render(f, '為', false)).unwrap();
        imageops::invert(&mut crop);
        let (bad, good) = fonts.compare(&crop, [0, 0, 40, 40], '口', '為').unwrap();
        assert!(super::super::decisive(bad, good), "{bad} {good}");
        assert!(!super::super::decisive(good, bad));
        assert!(!super::super::decisive(good, good));
    }
}

#[cfg(test)]
mod segmentation_tests {
    use super::*;
    #[test]
    fn split_shared_boxes_only_at_blank_gutters() {
        let boxes = symbols("春 0 0 90 30 0\n夏 38 0 70 30 0\n秋 70 0 90 30 0", 30);
        let mut img = GrayImage::from_pixel(90, 30, Luma([0]));
        assert_eq!(isolate(&img, &boxes, 1), None);
        for x in [29, 30, 31, 59, 60, 61] {
            for y in 0..30 {
                img.put_pixel(x, y, Luma([255]));
            }
        }
        assert_eq!(isolate(&img, &boxes, 1), Some([30, 0, 30, 30]));
    }
    #[test]
    fn a_single_neighbouring_substitution_needs_longer_anchors() {
        let base: Vec<_> = "甲乙丙丁錯戊己庚辛".chars().collect();
        let raw: String = "甲乙丙丁正午己庚辛"
            .chars()
            .map(|c| format!("{c} 0 0 32 32 0\n"))
            .collect();
        assert_eq!(locate(&base, 4, &symbols(&raw, 32), '正'), Some(4));
        assert_eq!(
            locate(&base, 4, &symbols(&raw.replace('丁', "天"), 32), '正'),
            None
        );
    }
}

#[cfg(test)]
mod contrast_tests {
    use super::*;
    #[test]
    fn normalize_faded_ink_but_reject_specks_and_low_contrast() {
        let glyph = |ink| {
            GrayImage::from_fn(48, 48, |x, y| {
                Luma([if x % 10 < 3 || y % 10 < 3 { ink } else { 245 }])
            })
        };
        let bounds = [0, 0, 48, 48];
        let crisp = scan(&glyph(20), bounds).unwrap();
        let faded = scan(&glyph(150), bounds).unwrap();
        assert!(similarity(&crisp, &faded) > 0.99);
        let mut noisy = glyph(232);
        noisy.put_pixel(30, 20, Luma([0]));
        assert!(scan(&noisy, bounds).is_none());
    }
}

/// A repeatable segmentation diagnostic. Font coverage varies by machine.
/// Print separately how often the algorithm abstains and how often it
/// returns a rectangle with low intersection-over-union (IoU).
#[cfg(test)]
#[test]
#[ignore = "requires installed CJK fonts"]
fn printed_cell_coverage() {
    use super::segment;
    let text = "城市河流道路田野海風水庫公園植物森林草木土地世界歷史著作政治經濟文化數學科學物理研究教育技術人類生活時代閱讀眼睛書籍印刷文字資訊報告標題系統處理時間傳統藝術窗口晴明夜晚太陽星空記憶";
    let mut stats = [[0u32; 3]; 3];
    for font in Fonts::load().0 {
        let letters: Vec<_> = text.chars().filter(|&c| font.glyph_id(c).0 != 0).collect();
        for pitch in [48u32, 72] {
            for n in 0..letters.len() {
                let mut img = GrayImage::from_pixel(5 * pitch, 2 * pitch, Luma([255]));
                let mut boxes = Vec::new();
                for k in 0..5u32 {
                    let ch = letters[(n + k as usize) % letters.len()];
                    let glyph = font
                        .outline_glyph(font.glyph_id(ch).with_scale(pitch as f32))
                        .unwrap();
                    let b = glyph.px_bounds();
                    let l = k * pitch + pitch.saturating_sub(b.width() as u32) / 2;
                    let t = pitch.saturating_sub(b.height() as u32 / 2);
                    let (mut x0, mut y0, mut x1, mut y1) = (img.width(), img.height(), 0, 0);
                    glyph.draw(|x, y, v| {
                        let (x, y) = (x + l, y + t);
                        if x >= img.width() || y >= img.height() {
                            return;
                        }
                        img.put_pixel(x, y, Luma([255 - (v * 255.) as u8]));
                        if v > 0.45 {
                            x0 = x0.min(x);
                            x1 = x1.max(x + 1);
                            y0 = y0.min(y);
                            y1 = y1.max(y + 1);
                        }
                    });
                    assert!(x1 > x0 && y1 > y0);
                    boxes.push(Symbol {
                        ch,
                        bounds: [x0, y0, x1 - x0, y1 - y0],
                    });
                }
                let [l, t, w, h] = boxes[2].bounds;
                let anchors = [
                    [l, t, w, h],
                    [l + w / 2, t, w - w / 2, h],
                    [l, t, w + pitch / 2, h],
                ];
                for (counts, anchor) in stats.iter_mut().zip(anchors) {
                    boxes[2].bounds = anchor;
                    let Some([x, y, a, d]) = segment::locate(&img, &boxes, 2).bounds else {
                        counts[2] += 1;
                        continue;
                    };
                    assert!(x + a <= img.width() && y + d <= img.height());
                    let overlap = (x + a).min(l + w).saturating_sub(x.max(l))
                        * (y + d).min(t + h).saturating_sub(y.max(t));
                    let union = w * h + a * d - overlap;
                    counts[usize::from(10 * overlap < 9 * union)] += 1;
                }
            }
        }
    }
    for (case, counts) in ["intact", "half", "wide"].iter().zip(stats) {
        println!("{case} [IoU >= 0.90, IoU < 0.90, abstained] = {counts:?}");
        assert!(counts[0] > 0);
    }
}

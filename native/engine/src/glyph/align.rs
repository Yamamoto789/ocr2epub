//! Align whole lines when the strict anchors in `shape` find nothing.
//! Punctuation, spaces and line breaks carry no weight, so a position needs
//! support from real characters on both sides of the target. A second
//! position that explains the page almost as well means no answer.
use super::shape::Symbol;

/// Characters compared on each side of the target.
const SPAN: usize = 48;
/// Net missing or extra characters followed on each side.
const BAND: usize = 4;
const MATCH: i32 = 4;
const SUBSTITUTE: i32 = -2;
const SKIP: i32 = -5;
/// Give up on a side once every path is this far below its peak.
const DROP: i32 = 20;
/// Moving the target by one character costs at least 8, even beside a
/// substitution. Repeated passages that differ in one character are only
/// 6 apart, which is not enough to choose between them.
const MARGIN: i32 = 8;
/// Matching characters required on each side, and on both together.
const ANCHORS: usize = 3;
const EVIDENCE: usize = 8;

/// The box of the character at `offset`, if exactly one position fits and
/// OCR read `candidate` there. The work grows linearly with the page.
pub(super) fn locate(
    base: &[char],
    offset: usize,
    boxes: &[Symbol],
    candidate: char,
) -> Option<usize> {
    if !base.get(offset)?.is_alphanumeric() || !candidate.is_alphanumeric() {
        return None;
    }
    let i = base[..offset]
        .iter()
        .filter(|c| c.is_alphanumeric())
        .count();
    let seen: Vec<usize> = (0..boxes.len())
        .filter(|&k| boxes[k].ch.is_alphanumeric())
        .collect();
    let text = Stream::new(base.iter().copied());
    let ocr = Stream::new(boxes.iter().map(|b| b.ch));
    let sides = |i: usize, j: usize| {
        [
            extend(text.before(i), ocr.before(j)),
            extend(text.after(i), ocr.after(j)),
        ]
    };
    let score = |i: usize, j: usize| sides(i, j).iter().map(|p| p.score).sum::<i32>();

    let j = (0..seen.len())
        .filter(|&j| boxes[seen[j]].ch == candidate)
        .max_by_key(|&j| score(i, j))?;
    let paths = sides(i, j);
    let sound = paths
        .iter()
        .zip(same_line(boxes, &seen, j))
        .all(|(p, line)| {
            p.hits >= ANCHORS && p.edits * 3 <= p.hits && p.reach * 3 >= line.min(SPAN) * 2
        });
    if !sound || paths.iter().map(|p| p.hits).sum::<usize>() < EVIDENCE {
        return None;
    }

    // Check both directions. The rival may be another box, whatever OCR
    // read there, or another place in the text that fits this box.
    let total = score(i, j);
    let mut rivals = (0..seen.len())
        .filter(|&k| k != j)
        .map(|k| score(i, k))
        .chain(
            (0..text.forward.len())
                .filter(|&k| k != i)
                .map(|k| score(k, j)),
        );
    (!rivals.any(|rival| rival + MARGIN > total)).then(|| seen[j])
}

/// Letters, digits and ideographs in reading order, and reversed so that
/// both sides of a target can be read outwards.
struct Stream {
    forward: Vec<char>,
    backward: Vec<char>,
}
impl Stream {
    fn new(chars: impl Iterator<Item = char>) -> Self {
        let fold = |c: char| match c {
            '\u{ff01}'..='\u{ff5e}' => char::from_u32(c as u32 - 0xfee0).unwrap_or(c),
            _ => c,
        };
        let forward: Vec<_> = chars.filter(|c| c.is_alphanumeric()).map(fold).collect();
        let backward = forward.iter().rev().copied().collect();
        Self { forward, backward }
    }
    fn before(&self, i: usize) -> &[char] {
        &self.backward[self.backward.len() - i..]
    }
    fn after(&self, i: usize) -> &[char] {
        &self.forward[i + 1..]
    }
}

#[derive(Clone, Copy, Default)]
struct Path {
    score: i32,
    hits: usize,
    edits: usize,
    /// OCR characters used so far.
    reach: usize,
}
impl Path {
    fn pair(self, same: bool) -> Self {
        Self {
            score: self.score + if same { MATCH } else { SUBSTITUTE },
            hits: self.hits + usize::from(same),
            edits: self.edits + usize::from(!same),
            reach: self.reach + 1,
        }
    }
    fn skip(self, symbols: usize) -> Self {
        Self {
            score: self.score + SKIP,
            edits: self.edits + 1,
            reach: self.reach + symbols,
            ..self
        }
    }
}

/// Best alignment that starts beside the target and runs outwards.
fn extend(text: &[char], ocr: &[char]) -> Path {
    let text = &text[..text.len().min(SPAN)];
    // After each row, cell d holds the best path to column row + d - BAND.
    // Updating in place leaves the previous row in d and d + 1.
    let mut cells = [None::<Path>; 2 * BAND + 1];
    cells[BAND] = Some(Path::default());
    for extra in 1..=BAND.min(ocr.len()) {
        cells[BAND + extra] = cells[BAND + extra - 1].map(|p| p.skip(1));
    }
    let (mut peak, mut rows) = (Path::default(), 0);
    for (row, &ch) in text.iter().enumerate() {
        let mut top = i32::MIN;
        for d in 0..cells.len() {
            let column = (row + 1 + d)
                .checked_sub(BAND)
                .filter(|&column| column <= ocr.len());
            cells[d] = column.and_then(|column| {
                let missing = cells.get(d + 1).copied().flatten().map(|p| p.skip(0));
                let extra = d.checked_sub(1).and_then(|k| cells[k]).map(|p| p.skip(1));
                let pair = column
                    .checked_sub(1)
                    .and_then(|k| Some(cells[d]?.pair(ch == ocr[k])));
                // The last of equal paths wins, so prefer a pair.
                [missing, extra, pair]
                    .into_iter()
                    .flatten()
                    .max_by_key(|p| p.score)
            });
            if let Some(path) = cells[d] {
                top = top.max(path.score);
                if path.score > peak.score {
                    (peak, rows) = (path, row + 1);
                }
            }
        }
        if top < peak.score - DROP {
            break;
        }
    }
    // Text cut off by the edge of the page cannot tell two copies of a
    // passage apart. Score the missing part as if it had matched.
    if peak.hits >= ANCHORS && (rows == text.len() || peak.reach == ocr.len()) {
        peak.score += MATCH * (SPAN - rows) as i32;
    }
    peak
}

/// How many characters share a printed line with `seen[j]`, before and
/// after it. A line ends where the next box leaves it sideways or jumps
/// back towards its start. Most steps going down means vertical type.
fn same_line(boxes: &[Symbol], seen: &[usize], j: usize) -> [usize; 2] {
    let at = |k: usize| boxes[seen[k]].bounds.map(i64::from);
    let down = (1..seen.len())
        .filter(|&k| {
            let ([x, y, w, h], [x2, y2, w2, h2]) = (at(k - 1), at(k));
            (2 * (y2 - y) + h2 - h).abs() > (2 * (x2 - x) + w2 - w).abs()
        })
        .count();
    let vertical = down * 2 > seen.len();
    let breaks = |k: usize| {
        let [(start, side, size), (start2, side2, size2)] =
            [at(k - 1), at(k)].map(|[x, y, w, h]| if vertical { (y, x, w) } else { (x, y, h) });
        let overlap = (side + size).min(side2 + size2) - side.max(side2);
        overlap * 2 < size.min(size2) || start2 + size.max(size2) < start
    };
    let first = (1..=j).rev().find(|&k| breaks(k)).unwrap_or(0);
    let end = (j + 1..seen.len())
        .find(|&k| breaks(k))
        .unwrap_or(seen.len());
    [j - first, end - j - 1]
}

#[cfg(test)]
mod tests {
    use super::super::shape;
    use super::*;

    /// Set text in rows of 32 px cells. 錯 marks a target in the base text
    /// and 正 its correct reading in the OCR text.
    fn page(text: &str) -> Vec<Symbol> {
        let mut boxes = Vec::new();
        for (row, line) in text.lines().enumerate() {
            for (col, ch) in line.chars().enumerate() {
                boxes.push(Symbol {
                    ch,
                    bounds: [col as u32 * 32, row as u32 * 48, 30, 30],
                });
            }
        }
        boxes
    }
    fn nth(chars: impl Iterator<Item = char>, ch: char, n: usize) -> usize {
        chars
            .enumerate()
            .filter(|(_, c)| *c == ch)
            .nth(n)
            .unwrap()
            .0
    }
    fn find(base: &str, n: usize, boxes: &[Symbol]) -> Option<usize> {
        let chars: Vec<_> = base.chars().collect();
        locate(&chars, nth(base.chars(), '錯', n), boxes, '正')
    }
    fn strict(base: &str, n: usize, boxes: &[Symbol]) -> Option<usize> {
        let chars: Vec<_> = base.chars().collect();
        shape::locate(&chars, nth(base.chars(), '錯', n), boxes, '正')
    }
    fn target(boxes: &[Symbol], n: usize) -> Option<usize> {
        Some(nth(boxes.iter().map(|b| b.ch), '正', n))
    }

    #[test]
    fn punctuation_and_line_breaks_do_not_move_the_target() {
        let base = "天地玄黃，宇宙洪荒。\n日月盈昃，辰宿列錯，寒來暑往，秋收冬藏。";
        for ocr in [
            "天地玄黃宇宙\n洪荒；日月盈昃辰宿列\n「正」寒來——暑往秋收冬藏",
            "天地玄黃、宇宙洪荒、日月盈昃、辰宿\n列……正\n寒來暑往（秋收）冬藏",
        ] {
            let boxes = page(ocr);
            assert_eq!(strict(base, 0, &boxes), None);
            assert_eq!(find(base, 0, &boxes), target(&boxes, 0));
        }
        let wide = page("ＡＢ１２天地正玄黃宇宙洪荒");
        assert_eq!(find("AB12天地錯玄黃宇宙洪荒", 0, &wide), target(&wide, 0));
    }

    #[test]
    fn substitutions_beside_the_target_need_more_context() {
        let base = "天地玄黃宇宙洪荒日月盈昃錯辰宿列張寒來暑往";
        let boxes = page("天地玄黃宇宙洪荒日月盈仄正晨宿列張寒來暑往");
        assert_eq!(strict(base, 0, &boxes), None);
        assert_eq!(find(base, 0, &boxes), target(&boxes, 0));
        // Too few characters remain on either side.
        assert_eq!(find("月盈昃錯辰宿列", 0, &page("月盈仄正晨宿列")), None);
        // A character lost further away does not matter.
        let boxes = page("天地玄黃宇洪荒日月盈昃正辰宿列張寒來暑往");
        assert_eq!(find(base, 0, &boxes), target(&boxes, 0));
    }

    #[test]
    fn a_gap_beside_the_target_is_ambiguous() {
        let boxes = page("天地玄黃宇宙洪荒甲正日月盈昃辰宿列張");
        assert_eq!(find("天地玄黃宇宙洪荒錯日月盈昃辰宿列張", 0, &boxes), None);
        let boxes = page("天地玄黃宇宙洪荒正日月盈昃辰宿列張");
        for base in [
            "天地玄黃宇宙洪荒錯甲日月盈昃辰宿列張",
            "天地玄黃宇宙洪荒甲錯日月盈昃辰宿列張",
        ] {
            assert_eq!(find(base, 0, &boxes), None);
        }
    }

    #[test]
    fn repeated_text_needs_distinct_surroundings() {
        let (old, new) = ("寒來暑往錯秋收冬藏\n", "寒來暑往正秋收冬藏\n");
        // Copies cannot be told apart, in either stream or in both.
        for (a, b) in [(1, 2), (2, 1), (2, 2), (9, 9)] {
            let boxes = page(&new.repeat(b));
            for n in 0..a {
                assert_eq!(find(&old.repeat(a), n, &boxes), None, "{a} {b} {n}");
            }
        }
        // One differing character could itself be an OCR error.
        let near = |s: &str| format!("天地玄黃{s}宇宙洪荒\n天地玄黑{s}宇宙洪荒\n").repeat(5);
        assert_eq!(find(&near(old), 4, &page(&near(new))), None);
        // Different passages around the copies settle the question.
        let far = |s: &str| format!("天地玄黃宇宙洪荒{s}日月盈昃\n律呂調陽雲騰{s}致雨露結為霜");
        let boxes = page(&far(new));
        for n in 0..2 {
            assert_eq!(strict(&far(old), n, &boxes), None);
            assert_eq!(find(&far(old), n, &boxes), target(&boxes, n));
        }
        // Only the other copy was recognized.
        let boxes = page("律呂調陽雲騰寒來暑往正秋收冬藏致雨露結為霜");
        assert_eq!(find(&far(old), 0, &boxes), None);
        assert_eq!(find(&far(old), 1, &boxes), target(&boxes, 0));
    }

    #[test]
    fn the_aligned_box_must_contain_the_candidate() {
        let base = "天地玄黃宇宙洪荒錯日月盈昃辰宿列張寒來暑往";
        for ocr in [
            "天地玄黃宇宙洪荒錯日月盈昃辰宿列張寒來暑往",
            "天地玄黃宇宙洪荒止日月盈昃辰宿列張寒來正往",
            "天地玄黃宇宙洪荒日月盈昃辰宿列張寒來暑往正",
        ] {
            assert_eq!(find(base, 0, &page(ocr)), None);
        }
    }

    #[test]
    fn page_edges_and_invalid_targets_have_no_answer() {
        let text = "正地玄黃，宇宙洪荒日月盈昃辰宿列張";
        let chars: Vec<_> = text.chars().collect();
        let boxes = page(text);
        let last = chars.len() - 1;
        for (offset, ch) in [
            (0, '正'),
            (2, '玄'),
            (last, '張'),
            (last - 2, '宿'),
            (4, '，'),
            (4, '黃'),
            (last + 1, '張'),
            (usize::MAX, '張'),
        ] {
            assert_eq!(locate(&chars, offset, &boxes, ch), None, "{offset}");
        }
        assert_eq!(locate(&chars, 3, &boxes, '黃'), Some(3));
        assert_eq!(locate(&chars, 3, &[], '黃'), None);
        assert_eq!(locate(&[], 0, &boxes, '黃'), None);
    }

    #[test]
    fn the_rest_of_the_line_must_agree() {
        let base = "天地玄黃宇宙洪荒錯日月盈昃辰宿列張";
        let boxes = page("律呂調陽雲騰致雨露結為宇宙洪荒正日月盈昃辰宿列張");
        assert_eq!(find(base, 0, &boxes), None);
        // The same characters in another line do not count against it.
        let mut boxes = page("律呂調陽雲騰致雨露結為\n宇宙洪荒正日月盈昃辰宿列張");
        assert_eq!(find(base, 0, &boxes), target(&boxes, 0));
        // Vertical type runs down the page in columns from the right.
        for b in &mut boxes {
            let [x, y, w, h] = b.bounds;
            b.bounds = [2000 - y, x, h, w];
        }
        assert_eq!(find(base, 0, &boxes), target(&boxes, 0));
    }

    #[test]
    fn lines_end_at_sideways_moves_and_resets() {
        let split = |bounds: &[[u32; 4]], j| {
            let boxes: Vec<_> = bounds
                .iter()
                .map(|&bounds| Symbol { ch: '字', bounds })
                .collect();
            let seen: Vec<_> = (0..boxes.len()).collect();
            same_line(&boxes, &seen, j)
        };
        // A thin 一 and a slight skew stay on the line. A short line ends
        // without a jump back.
        let rows = [
            [0, 0, 30, 30],
            [32, 14, 30, 3],
            [64, 3, 30, 30],
            [64, 50, 30, 30],
            [96, 50, 30, 30],
        ];
        assert_eq!(split(&rows, 1), [1, 1]);
        assert_eq!(split(&rows, 3), [0, 1]);
        // Same height, but reading starts again on the left. The first box
        // of a run may cover the whole word.
        let reset = [
            [300, 0, 90, 30],
            [330, 0, 30, 30],
            [360, 0, 30, 30],
            [0, 0, 30, 30],
            [32, 0, 30, 30],
        ];
        assert_eq!(split(&reset, 2), [2, 0]);
        assert_eq!(split(&reset, 3), [0, 1]);
        assert_eq!(split(&[[u32::MAX; 4]; 3], 1), [1, 1]);
    }

    #[test]
    fn noisy_pages_never_give_a_wrong_position() {
        // A small alphabet repeats short phrases often. OCR loses, adds or
        // misreads about one character in ten.
        let mut seed = 7u32;
        let mut next = |n: u32| {
            seed = seed.wrapping_mul(1_664_525).wrapping_add(1_013_904_223);
            (seed >> 16) % n
        };
        let han = |n: u32| char::from_u32(0x4e00 + n).unwrap();
        let (mut base, mut boxes, mut truth) = (Vec::new(), Vec::new(), Vec::new());
        for k in 0..900u32 {
            let ch = han(next(150));
            let noise = next(30);
            if noise != 0 {
                let read = if noise == 1 { han(200 + next(50)) } else { ch };
                truth.push((base.len(), boxes.len(), read));
                let n = boxes.len() as u32;
                boxes.push(Symbol {
                    ch: read,
                    bounds: [n % 30 * 32, n / 30 * 48, 30, 30],
                });
            }
            if noise == 2 {
                let n = boxes.len() as u32;
                boxes.push(Symbol {
                    ch: han(next(150)),
                    bounds: [n % 30 * 32, n / 30 * 48, 30, 30],
                });
            }
            base.push(ch);
            if k % 23 == 22 {
                base.extend(['。', '\n']);
            }
        }
        let (mut found, mut tried) = (0, 0);
        for &(offset, index, read) in truth.iter().step_by(7) {
            // The book has the wrong character here and OCR the right one.
            let old = std::mem::replace(&mut base[offset], '錯');
            let hit = locate(&base, offset, &boxes, read);
            base[offset] = old;
            assert!(hit.is_none() || hit == Some(index), "{offset}");
            found += usize::from(hit.is_some());
            tried += 1;
        }
        assert!(found * 4 > tried * 3, "{found} of {tried}");
    }
}

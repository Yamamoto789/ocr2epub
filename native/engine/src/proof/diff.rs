//! Character alignment between two transcripts of the same page, for proofreading.
//!
//! Port of `src/ocr2epub/proof_diff.py`. The comparison only reports where two readings
//! disagree. It never decides which reading is right and never returns altered text.

use super::unicode;
use crate::bert::is_space;
use std::collections::HashMap;

// Invisible formatting characters that carry no glyph: soft hyphen, zero-width space, joiners,
// directional marks, word joiner and byte order mark.
const INVISIBLE: [char; 8] = [
    '\u{ad}', '\u{200b}', '\u{200c}', '\u{200d}', '\u{200e}', '\u{200f}', '\u{2060}', '\u{feff}',
];
const LINE_BREAKS: [char; 10] = [
    '\n', '\r', '\u{b}', '\u{c}', '\u{1c}', '\u{1d}', '\u{1e}', '\u{85}', '\u{2028}', '\u{2029}',
];
// Unicode files these as symbols, but in running text they are dashes, ellipses, rules or quotes.
const PUNCTUATION_SYMBOLS: [char; 10] = [
    '~', '|', '`', '\u{b4}', '\u{2500}', '\u{2501}', '\u{2502}', '\u{2503}', '\u{22ee}', '\u{22ef}',
];
// Unicode files these as punctuation, but losing one changes a value or a name.
const CONTENT_PUNCTUATION: [char; 6] = ['%', '&', '@', '#', '\u{2030}', '\u{2031}'];

// Boundary quality, used only to choose between otherwise equivalent gap positions.
const EDGE_LINE: i64 = 3;
const EDGE_CLAUSE: i64 = 2;
const EDGE_SPACE: i64 = 1;

// Affine-gap costs. One substitution costs as much as extending a gap on both sides, so a gap is
// opened only when that realigns several following characters.
const SUBSTITUTE: i64 = 16;
const SUBSTITUTE_CLASS: i64 = 24;
const GAP_OPEN: i64 = 22;
const GAP_EXTEND: i64 = 8;
const UNREACHABLE: i64 = 1 << 60;

const ANCHOR_LENGTHS: [usize; 3] = [8, 4, 3];
/// A gap this long is an omission of its own, even right beside a substitution.
const LONG_GAP: usize = 8;

/// Sizes that bound memory and time on very long pages.
#[derive(Clone, Copy)]
struct Limits {
    /// Largest region (tokens x tokens) aligned exactly; larger ones are first cut at shared runs.
    exact_cells: usize,
    /// Bits kept for one bit-parallel table; larger inputs are halved first.
    table_bits: usize,
}

const LIMITS: Limits = Limits {
    exact_cells: 160_000,
    table_bits: 1 << 29, // 64 MiB
};

/// Half-open token ranges: (left start, left end, right start, right end).
type Span = (usize, usize, usize, usize);
/// Matching tokens: (left start, right start, length).
type Run = (usize, usize, usize);

/// One disagreement, as half-open character ranges into the two original texts.
///
/// `kind` is `"replace"`, `"missing"` (absent from the primary text, `start == end`), `"extra"`
/// (absent from the other text, `other_start == other_end`) or `"punctuation"` (only punctuation
/// differs; either range may be empty).
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(super) struct Difference {
    pub start: usize,
    pub end: usize,
    pub other_start: usize,
    pub other_end: usize,
    pub kind: &'static str,
}

/// Visible characters of one text, each with its range in the original.
#[derive(Default)]
struct Tokens {
    /// The code point to compare, or a number above every code point for a composed cluster.
    keys: Vec<u32>,
    starts: Vec<usize>,
    ends: Vec<usize>,
    punctuation: Vec<bool>,
    /// Quality of the boundary before each token, plus one for the end.
    edges: Vec<i64>,
}

impl Tokens {
    fn span(&self, first: usize, last: usize) -> (usize, usize) {
        if first < last {
            return (self.starts[first], self.ends[last - 1]);
        }
        let position = if first > 0 { self.ends[first - 1] } else { 0 };
        (position, position)
    }

    /// Tell whether punctuation absent here would leave two digits run together.
    fn inside_number(&self, index: usize) -> bool {
        let decimal = |key: u32| char::from_u32(key).is_some_and(unicode::is_decimal);
        0 < index
            && index < self.keys.len()
            && decimal(self.keys[index - 1])
            && decimal(self.keys[index])
    }
}

/// Return the differences between two readings of a page, in reading order.
///
/// Whitespace, invisible formatting characters and the full-width or half-width form of
/// punctuation are ignored. Everything else, including digit width and variant ideographs, is
/// compared as written. Ranges index the original texts, never overlap, and start and end on
/// visible characters; an empty range sits right after the preceding visible character.
pub(super) fn compare(primary: &[char], other: &[char]) -> Vec<Difference> {
    compare_within(primary, other, LIMITS)
}

fn compare_within(primary: &[char], other: &[char], limits: Limits) -> Vec<Difference> {
    if primary == other {
        return vec![];
    }
    let mut clusters = HashMap::new();
    let left = tokenize(primary, &mut clusters);
    let right = tokenize(other, &mut clusters);
    let spans = settle_gaps(align(&left, &right, limits), &left, &right);
    group(&spans, &left, &right)
        .into_iter()
        .map(|(span, punctuation)| difference(span, punctuation, &left, &right))
        .collect()
}

/// Map full-width and half-width punctuation and symbols to their ordinary form.
fn fold_width(c: char) -> char {
    match c {
        '\u{ff10}'..='\u{ff19}' | '\u{ff21}'..='\u{ff3a}' | '\u{ff41}'..='\u{ff5a}' => c,
        '\u{ff01}'..='\u{ff5e}' => char::from_u32(c as u32 - 0xfee0).unwrap_or(c),
        '\u{ff5f}' => '\u{2985}',
        '\u{ff60}' => '\u{2986}',
        '\u{ff61}' => '\u{3002}',
        '\u{ff62}' => '\u{300c}',
        '\u{ff63}' => '\u{300d}',
        '\u{ff64}' => '\u{3001}',
        '\u{ff65}' => '\u{30fb}',
        '\u{ffe0}' => '\u{a2}',
        '\u{ffe1}' => '\u{a3}',
        '\u{ffe2}' => '\u{ac}',
        '\u{ffe3}' => '\u{af}',
        '\u{ffe4}' => '\u{a6}',
        '\u{ffe5}' => '\u{a5}',
        '\u{ffe6}' => '\u{20a9}',
        '\u{ffe8}' => '\u{2502}',
        '\u{ffe9}'..='\u{ffec}' => char::from_u32(c as u32 - 0xffe9 + 0x2190).unwrap_or(c),
        '\u{ffed}' => '\u{25a0}',
        '\u{ffee}' => '\u{25cb}',
        _ => c,
    }
}

fn tokenize(text: &[char], clusters: &mut HashMap<Vec<char>, u32>) -> Tokens {
    let mut tokens = Tokens::default();
    let mut edge = EDGE_LINE;
    let mut marked: Vec<usize> = vec![];
    for (index, &c) in text.iter().enumerate() {
        if INVISIBLE.contains(&c) {
            continue;
        }
        if is_space(c) {
            edge = edge.max(if LINE_BREAKS.contains(&c) {
                EDGE_LINE
            } else {
                EDGE_SPACE
            });
            continue;
        }
        let key = fold_width(c);
        let category = unicode::category(key);
        if category.mark && tokens.ends.last() == Some(&index) {
            let token = tokens.keys.len() - 1;
            tokens.ends[token] = index + 1;
            if marked.last() != Some(&token) {
                marked.push(token);
            }
            continue;
        }
        let punctuation = PUNCTUATION_SYMBOLS.contains(&key)
            || (category.punctuation && !CONTENT_PUNCTUATION.contains(&key));
        tokens.keys.push(key as u32);
        tokens.starts.push(index);
        tokens.ends.push(index + 1);
        tokens.punctuation.push(punctuation);
        tokens.edges.push(edge);
        edge = if punctuation && !category.opening {
            EDGE_CLAUSE
        } else {
            0
        };
    }
    tokens.edges.push(EDGE_LINE);
    for token in marked {
        let cluster = &text[tokens.starts[token]..tokens.ends[token]];
        tokens.keys[token] = cluster_key(cluster, clusters);
    }
    tokens
}

fn cluster_key(cluster: &[char], clusters: &mut HashMap<Vec<char>, u32>) -> u32 {
    // NFC would also replace compatibility ideographs, whose glyphs may really differ.
    let base = cluster[0];
    let form = if unicode::nfc([base]) == [base] {
        unicode::nfc(cluster.iter().copied())
    } else {
        cluster.to_vec()
    };
    if let [single] = form[..] {
        return single as u32;
    }
    let next = char::MAX as u32 + 1 + clusters.len() as u32;
    *clusters.entry(form).or_insert(next)
}

/// Return ordered non-matching spans; the tokens between them are equal pairwise.
fn align(left: &Tokens, right: &Tokens, limits: Limits) -> Vec<Span> {
    let (a, b) = (left.keys.as_slice(), right.keys.as_slice());
    let prefix = a.iter().zip(b).take_while(|(x, y)| x == y).count();
    let suffix = a[prefix..]
        .iter()
        .rev()
        .zip(b[prefix..].iter().rev())
        .take_while(|(x, y)| x == y)
        .count();
    let (a_end, b_end) = (a.len() - suffix, b.len() - suffix);
    let mut regions: Vec<Span> = vec![(prefix, a_end, prefix, b_end)];
    if cells(regions[0]) > limits.exact_cells {
        let runs: Vec<Run> = common_runs(&a[prefix..a_end], &b[prefix..b_end], limits.table_bits)
            .into_iter()
            .map(|(i, j, length)| (prefix + i, prefix + j, length))
            .collect();
        for minimum in ANCHOR_LENGTHS {
            regions = regions
                .into_iter()
                .flat_map(|region| {
                    if cells(region) > limits.exact_cells {
                        cut(region, &runs, minimum)
                    } else {
                        vec![region]
                    }
                })
                .collect();
        }
    }

    let mut spans = vec![];
    for region in regions {
        if (1..=limits.exact_cells).contains(&cells(region)) {
            spans.extend(align_exactly(region, left, right));
        } else if region.0 < region.1 || region.2 < region.3 {
            // One side is empty, or the two sides share nothing worth aligning.
            spans.push(region);
        }
    }
    spans
}

fn cells(span: Span) -> usize {
    (span.1 - span.0) * (span.3 - span.2)
}

fn cut(region: Span, runs: &[Run], minimum: usize) -> Vec<Span> {
    let (mut i, i_end, mut j, j_end) = region;
    let mut pieces = vec![];
    for &(run_i, run_j, length) in runs {
        let inside = i <= run_i && run_i + length <= i_end && j <= run_j && run_j + length <= j_end;
        if length >= minimum && inside {
            pieces.push((i, run_i, j, run_j));
            (i, j) = (run_i + length, run_j + length);
        }
    }
    pieces.push((i, i_end, j, j_end));
    pieces
}

/// Return the runs of one longest common subsequence.
///
/// The row update is bit-parallel, so the cost depends on the lengths alone and repetitive or
/// unrelated pages are no slower than similar ones.
fn common_runs(a: &[u32], b: &[u32], table_bits: usize) -> Vec<Run> {
    if a.is_empty() || b.is_empty() {
        return vec![];
    }
    if a.len() > 1 && a.len().saturating_mul(b.len()) > table_bits {
        let middle = a.len() / 2;
        let reversed = |keys: &[u32]| keys.iter().rev().copied().collect::<Vec<_>>();
        let head = prefix_scores(&a[..middle], b);
        let tail = prefix_scores(&reversed(&a[middle..]), &reversed(b));
        let (mut cut, mut best) = (0, 0);
        for (position, (score, rest)) in head.iter().zip(tail.iter().rev()).enumerate() {
            if score + rest > best {
                (cut, best) = (position, score + rest);
            }
        }
        let mut runs = common_runs(&a[..middle], &b[..cut], table_bits);
        runs.extend(
            common_runs(&a[middle..], &b[cut..], table_bits)
                .into_iter()
                .map(|(i, j, length)| (i + middle, j + cut, length)),
        );
        return runs;
    }

    let rows = subsequence_rows(a, b, true);
    let mut runs = vec![];
    let (mut i, mut j) = (a.len(), b.len());
    while i > 0 && j > 0 {
        if a[i - 1] == b[j - 1] {
            let mut length = 1;
            while length < i.min(j) && a[i - length - 1] == b[j - length - 1] {
                length += 1;
            }
            i -= length;
            j -= length;
            runs.push((i, j, length));
        } else if bit(&rows[i - 1], j - 1) {
            j -= 1;
        } else {
            i -= 1;
        }
    }
    runs.reverse();
    runs
}

/// Return the common subsequence length of `a` with every prefix of `b`.
fn prefix_scores(a: &[u32], b: &[u32]) -> Vec<usize> {
    let rows = subsequence_rows(a, b, false);
    let mut scores = vec![0];
    let mut total = 0;
    for j in 0..b.len() {
        total += usize::from(!bit(&rows[0], j));
        scores.push(total);
    }
    scores
}

fn bit(row: &[u64], index: usize) -> bool {
    (row[index / 64] >> (index % 64)) & 1 == 1
}

/// Return table rows, or only the last one; a clear bit `j` means the length grows at column `j`.
fn subsequence_rows(a: &[u32], b: &[u32], keep: bool) -> Vec<Vec<u64>> {
    let words = b.len().div_ceil(64);
    let mut positions: HashMap<u32, Vec<u64>> = HashMap::new();
    let mut mask = vec![0u64; words];
    for (j, &key) in b.iter().enumerate() {
        let flag = 1u64 << (j % 64);
        positions.entry(key).or_insert_with(|| vec![0; words])[j / 64] |= flag;
        mask[j / 64] |= flag;
    }
    let mut row = mask.clone();
    let mut rows = vec![];
    for key in a {
        if let Some(found) = positions.get(key) {
            // row = (row + matched) | (row - matched), one 64-bit word at a time.
            let mut carry = false;
            for ((word, found), mask) in row.iter_mut().zip(found).zip(&mask) {
                let (sum, first) = word.overflowing_add(*word & found);
                let (sum, second) = sum.overflowing_add(u64::from(carry));
                carry = first || second;
                *word = (sum | (*word & !found)) & mask;
            }
        }
        if keep {
            rows.push(row.clone());
        }
    }
    if keep {
        rows
    } else {
        vec![row]
    }
}

/// Align one region with affine gaps, preferring gaps that cover whole lines or clauses.
fn align_exactly(region: Span, left: &Tokens, right: &Tokens) -> Vec<Span> {
    let (top, bottom, first, last) = region;
    let (a, b) = (&left.keys[top..bottom], &right.keys[first..last]);
    let b_punctuation = &right.punctuation[first..last];
    let (a_edges, b_edges) = (&left.edges[top..=bottom], &right.edges[first..=last]);
    let width = b.len();
    let start_cost = GAP_OPEN + GAP_EXTEND;

    // Trace flags: 1 = arrive by a right-only gap, 2 = by a left-only gap,
    // 4 and 8 = that gap continues from the previous column or row.
    let mut costs = vec![0; width + 1];
    for j in 1..=width {
        costs[j] = GAP_OPEN - b_edges[0] + GAP_EXTEND * j as i64 - b_edges[j];
    }
    let mut vertical = vec![UNREACHABLE; width + 1];
    let mut trace: Vec<Vec<u8>> = Vec::with_capacity(a.len());
    for i in 1..=a.len() {
        let mut flags = vec![0u8; width + 1];
        let is_punctuation = left.punctuation[top + i - 1];
        let row_start = start_cost - a_edges[i - 1];
        let row_edge = a_edges[i];
        let mut diagonal = costs[0];
        let mut cost = GAP_OPEN - a_edges[0] + GAP_EXTEND * i as i64 - row_edge;
        costs[0] = cost;
        let mut horizontal = UNREACHABLE;
        for j in 1..=width {
            let above = costs[j];
            let mut flag = 0;
            horizontal += GAP_EXTEND;
            let opened = cost + start_cost - b_edges[j - 1];
            if horizontal <= opened {
                flag = 4;
            } else {
                horizontal = opened;
            }
            let mut down = vertical[j] + GAP_EXTEND;
            let opened = above + row_start;
            if down <= opened {
                flag |= 8;
            } else {
                down = opened;
            }
            vertical[j] = down;

            cost = if a[i - 1] == b[j - 1] {
                diagonal
            } else if is_punctuation == b_punctuation[j - 1] {
                diagonal + SUBSTITUTE
            } else {
                diagonal + SUBSTITUTE_CLASS
            };
            let mut arrival = 0;
            if horizontal - b_edges[j] < cost {
                cost = horizontal - b_edges[j];
                arrival = 1;
            }
            if down - row_edge < cost {
                cost = down - row_edge;
                arrival = 2;
            }
            flags[j] = flag | arrival;
            costs[j] = cost;
            diagonal = above;
        }
        trace.push(flags);
    }

    let mut spans = vec![];
    let (mut i, mut j) = (a.len(), width);
    while i > 0 && j > 0 {
        let (i_end, j_end) = (i, j);
        match trace[i - 1][j] & 3 {
            0 => {
                i -= 1;
                j -= 1;
                if a[i] == b[j] {
                    continue;
                }
            }
            1 => {
                while trace[i - 1][j] & 4 != 0 {
                    j -= 1;
                }
                j -= 1;
            }
            _ => {
                while trace[i - 1][j] & 8 != 0 {
                    i -= 1;
                }
                i -= 1;
            }
        }
        spans.push((top + i, top + i_end, first + j, first + j_end));
    }
    if i > 0 || j > 0 {
        spans.push((top, top + i, first, first + j));
    }
    spans.reverse();
    spans
}

/// Join gaps split by a coincidental match and move each to its most natural position.
fn settle_gaps(spans: Vec<Span>, left: &Tokens, right: &Tokens) -> Vec<Span> {
    let mut joined: Vec<Span> = vec![];
    for mut span in spans {
        while let Some(merged) = joined
            .last()
            .and_then(|last| join(*last, span, &left.keys, &right.keys))
        {
            joined.pop();
            span = merged;
        }
        joined.push(span);
    }

    let mut settled: Vec<Span> = vec![];
    for (index, &span) in joined.iter().enumerate() {
        let before = settled.last().copied();
        let after = joined.get(index + 1).copied();
        settled.push(slide(span, before, after, left, right));
    }
    settled
}

fn join(one: Span, two: Span, a: &[u32], b: &[u32]) -> Option<Span> {
    let run = two.0 - one.1;
    if one.0 == one.1 && two.0 == two.1 {
        let between = &b[one.3..two.2];
        if &b[one.2..one.2 + run] == between {
            return Some((two.0, two.1, one.2 + run, two.3));
        }
        if &b[two.3 - run..two.3] == between {
            return Some((one.0, one.1, one.2, two.3 - run));
        }
    } else if one.2 == one.3 && two.2 == two.3 {
        let between = &a[one.1..two.0];
        if &a[one.0..one.0 + run] == between {
            return Some((one.0 + run, two.1, two.2, two.3));
        }
        if &a[two.1 - run..two.1] == between {
            return Some((one.0, two.1 - run, one.2, one.3));
        }
    }
    None
}

/// Shift a gap across equal tokens to the boundary that best fits lines and clauses.
fn slide(
    span: Span,
    before: Option<Span>,
    after: Option<Span>,
    left: &Tokens,
    right: &Tokens,
) -> Span {
    let (i, i_end, j, j_end) = span;
    if i < i_end && j < j_end {
        return span;
    }
    let (side, start, end) = if i == i_end {
        (right, j, j_end)
    } else {
        (left, i, i_end)
    };
    let (keys, edges) = (&side.keys, &side.edges);
    // Stop one token short of a neighbour so that separate differences stay separate.
    let backward = before.map_or(i.min(j), |span| i.saturating_sub(span.1 + 1));
    let forward = after.map_or(
        (left.keys.len() - i_end).min(right.keys.len() - j_end),
        |span| span.0.saturating_sub(i_end + 1),
    );

    let mut best = span;
    let mut best_score = edges[start] + edges[end];
    for shift in 1..=backward {
        if keys[start - shift] != keys[end - shift] {
            break;
        }
        let score = edges[start - shift] + edges[end - shift];
        if score > best_score {
            best = (i - shift, i_end - shift, j - shift, j_end - shift);
            best_score = score;
        }
    }
    for shift in 1..=forward {
        if keys[start + shift - 1] != keys[end + shift - 1] {
            break;
        }
        let score = edges[start + shift] + edges[end + shift];
        if score >= best_score {
            best = (i + shift, i_end + shift, j + shift, j_end + shift);
            best_score = score;
        }
    }
    best
}

/// Merge touching spans of one class; keep punctuation and long omissions separate.
fn group(spans: &[Span], left: &Tokens, right: &Tokens) -> Vec<(Span, bool)> {
    let mut groups: Vec<(Span, bool)> = vec![];
    let mut previous_long = false;
    for &span in spans {
        let (i, i_end, j, j_end) = span;
        let punctuation = left.punctuation[i..i_end].iter().all(|p| *p)
            && right.punctuation[j..j_end].iter().all(|p| *p);
        let is_gap = i == i_end || j == j_end;
        let is_long = is_gap && !punctuation && i_end - i + j_end - j >= LONG_GAP;
        if !is_long && !previous_long {
            if let Some((last, last_punctuation)) = groups.last_mut() {
                if *last_punctuation == punctuation && last.1 == i && last.3 == j {
                    (last.1, last.3) = (i_end, j_end);
                    continue;
                }
            }
        }
        groups.push((span, punctuation));
        previous_long = is_long;
    }
    groups
}

fn difference(span: Span, punctuation: bool, left: &Tokens, right: &Tokens) -> Difference {
    let (i, i_end, j, j_end) = span;
    let (start, end) = left.span(i, i_end);
    let (other_start, other_end) = right.span(j, j_end);
    let joins_digits =
        (i == i_end && left.inside_number(i)) || (j == j_end && right.inside_number(j));
    let kind = if punctuation && !joins_digits {
        "punctuation"
    } else if i == i_end {
        "missing"
    } else if j == j_end {
        "extra"
    } else {
        "replace"
    };
    Difference {
        start,
        end,
        other_start,
        other_end,
        kind,
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::proof::golden;
    use serde_json::json;

    const SMALL: Limits = Limits {
        exact_cells: 12,
        table_bits: 40,
    };

    fn chars(text: &str) -> Vec<char> {
        text.chars().collect()
    }

    /// Compare, then prove the ranges are usable and that nothing outside them differs.
    fn checked(primary: &str, other: &str, limits: Limits) -> Vec<Difference> {
        let (a, b) = (chars(primary), chars(other));
        let found = compare_within(&a, &b, limits);
        let mut clusters = HashMap::new();
        let mut same = |a: &[char], b: &[char]| {
            tokenize(a, &mut clusters).keys == tokenize(b, &mut clusters).keys
        };
        let (mut position, mut other_position) = (0, 0);
        for item in &found {
            assert!(position <= item.start && item.start <= item.end && item.end <= a.len());
            assert!(other_position <= item.other_start && item.other_start <= item.other_end);
            let (left, right) = (item.start < item.end, item.other_start < item.other_end);
            assert!(match item.kind {
                "missing" => !left && right,
                "extra" => left && !right,
                "replace" => left && right,
                "punctuation" => left || right,
                _ => false,
            });
            assert!(
                same(
                    &a[position..item.start],
                    &b[other_position..item.other_start]
                ),
                "{primary:?} {other:?}"
            );
            (position, other_position) = (item.end, item.other_end);
        }
        assert!(same(&a[position..], &b[other_position..]));
        // Callers key differences by their primary range, so no two may share one.
        for pair in found.windows(2) {
            assert_ne!((pair[0].start, pair[0].end), (pair[1].start, pair[1].end));
        }
        found
    }

    fn changes(primary: &str, other: &str) -> Vec<(&'static str, String, String)> {
        let (a, b) = (chars(primary), chars(other));
        checked(primary, other, LIMITS)
            .into_iter()
            .map(|item| {
                (
                    item.kind,
                    a[item.start..item.end].iter().collect(),
                    b[item.other_start..item.other_end].iter().collect(),
                )
            })
            .collect()
    }

    fn assert_changes(primary: &str, other: &str, expected: &[(&str, &str, &str)]) {
        let found = changes(primary, other);
        let found: Vec<_> = found
            .iter()
            .map(|(kind, a, b)| (*kind, a.as_str(), b.as_str()))
            .collect();
        assert_eq!(found, expected, "{primary:?} {other:?}");
    }

    #[test]
    fn layout_and_width_of_punctuation_are_ignored() {
        for (primary, other) in [
            ("", ""),
            (" \n\u{3000}", "\t"),
            ("山路\n很長", "山 路很\u{3000}長\n"),
            ("山路\u{200b}很長", "\u{feff}山路很長"),
            ("好,走!(真的?)", "好，走！（真的？）"),
            ("山。「水」、", "山｡｢水｣､"),
            ("占30%", "占30％"),
            ("cafe\u{301}", "caf\u{e9}"),
        ] {
            assert_changes(primary, other, &[]);
        }
    }

    #[test]
    fn content_differences_are_kept() {
        for (primary, other, kind, left, right) in [
            ("小明往北走", "小朋往北走", "replace", "明", "朋"),
            ("民國87年", "民國81年", "replace", "7", "1"),
            ("第１章", "第1章", "replace", "１", "1"),
            ("台北", "臺北", "replace", "台", "臺"),
            ("\u{f900}", "\u{8c48}", "replace", "\u{f900}", "\u{8c48}"),
            ("葛\u{e0100}", "葛", "replace", "葛\u{e0100}", "葛"),
            ("雙木成林", "雙木成木木", "replace", "林", "木木"),
            ("\u{20bb7}野家", "吉野家", "replace", "\u{20bb7}", "吉"),
            ("好，走", "好。走", "punctuation", "，", "。"),
            ("好走", "好，走", "punctuation", "", "，"),
            ("他想……", "他想…", "punctuation", "…", ""),
            ("山⋯水", "山…水", "punctuation", "⋯", "…"),
            ("3.14", "3,14", "punctuation", ".", ","),
            ("長3.14尺", "長314尺", "extra", ".", ""),
            ("長314尺", "長3.14尺", "missing", "", "."),
            ("占30％", "占30", "extra", "％", ""),
            ("慢慢慢走", "慢慢走", "extra", "慢", ""),
        ] {
            assert_changes(primary, other, &[(kind, left, right)]);
        }
    }

    #[test]
    fn neighbouring_differences_stay_separate() {
        assert_changes(
            "天，地",
            "夫。池",
            &[
                ("replace", "天", "夫"),
                ("punctuation", "，", "。"),
                ("replace", "地", "池"),
            ],
        );
        assert_changes(
            "甲乙丙丁戊己庚",
            "甲丙丁戊辛己庚",
            &[("extra", "乙", ""), ("missing", "", "辛")],
        );
        assert_changes(
            "渡口只有一個人\n風從河面吹過來",
            "渡口只有一個入\n船夫把繩子繞了三圈\n風從河面吹過來",
            &[
                ("replace", "人", "入"),
                ("missing", "", "船夫把繩子繞了三圈"),
            ],
        );
    }

    #[test]
    fn empty_ranges_have_defined_positions() {
        for (primary, other, expected) in [
            ("", " 山水 ", (0, 0, 1, 3, "missing")),
            (" 山水 ", "", (1, 3, 0, 0, "extra")),
            ("山\n水", "山\n河\n水", (1, 1, 2, 3, "missing")),
            ("山水", "山水\n河", (2, 2, 3, 4, "missing")),
            ("水", "山水", (0, 0, 0, 1, "missing")),
        ] {
            let (start, end, other_start, other_end, kind) = expected;
            assert_eq!(
                checked(primary, other, LIMITS),
                [Difference {
                    start,
                    end,
                    other_start,
                    other_end,
                    kind
                }]
            );
        }
    }

    #[test]
    fn a_missing_line_is_one_whole_difference() {
        let lines = [
            "清晨的渡口沒有一個人。",
            "船夫把繩子繞了三圈。",
            "遠處的燈塔還亮著。",
            "他數了數，一共有27隻水鳥。",
            "風從河面吹過來。",
        ];
        for index in 0..lines.len() {
            let mut short = lines.to_vec();
            short.remove(index);
            let (full, short) = (lines.join("\n"), short.join("\n"));
            assert_changes(&short, &full, &[("missing", "", lines[index])]);
            assert_changes(&full, &short, &[("extra", lines[index], "")]);
        }
    }

    #[test]
    fn edits_on_a_long_page_are_located_exactly() {
        let page: Vec<char> = (0..4000)
            .map(|n| char::from_u32(0x4e00 + n).unwrap())
            .collect();
        let mut other = page.clone();
        other.drain(3000..3060);
        other.insert(2500, '，');
        other.remove(1500);
        other[500] = '鿕';
        let found: Vec<_> = compare(&page, &other)
            .into_iter()
            .map(|d| (d.start, d.end, d.other_start, d.other_end, d.kind))
            .collect();
        assert_eq!(
            found,
            [
                (500, 501, 500, 501, "replace"),
                (1500, 1501, 1500, 1500, "extra"),
                (2500, 2500, 2499, 2500, "punctuation"),
                (3000, 3060, 3000, 3000, "extra"),
            ]
        );
    }

    #[test]
    fn matches_the_python_reference() {
        for (name, limits) in [("compare", LIMITS), ("small", SMALL)] {
            for (index, case) in golden()[name].as_array().unwrap().iter().enumerate() {
                let (primary, other) = (case[0].as_str().unwrap(), case[1].as_str().unwrap());
                let found: Vec<_> = checked(primary, other, limits)
                    .into_iter()
                    .map(|d| json!([d.start, d.end, d.other_start, d.other_end, d.kind]))
                    .collect();
                assert_eq!(json!(found), case[2], "{name} {index}");
            }
        }
    }

    #[test]
    fn common_runs_are_a_longest_common_subsequence() {
        // A small deterministic generator; the values only need variety.
        let mut state = 21u32;
        let mut keys = || {
            let mut next = || {
                state = state.wrapping_mul(1_103_515_245).wrapping_add(12_345);
                (state >> 16) as usize
            };
            let length = next() % 90;
            (0..length).map(|_| next() as u32 % 3).collect::<Vec<_>>()
        };
        for _ in 0..200 {
            let (a, b) = (keys(), keys());
            let mut lengths = vec![0; b.len() + 1];
            for key in &a {
                let previous = lengths.clone();
                for column in 1..=b.len() {
                    lengths[column] = if *key == b[column - 1] {
                        previous[column - 1] + 1
                    } else {
                        previous[column].max(lengths[column - 1])
                    };
                }
            }
            for table_bits in [1, 60, 1 << 29] {
                let (mut i, mut j, mut total) = (0, 0, 0);
                for (run_i, run_j, length) in common_runs(&a, &b, table_bits) {
                    assert!(run_i >= i && run_j >= j);
                    assert_eq!(a[run_i..run_i + length], b[run_j..run_j + length]);
                    (i, j) = (run_i + length, run_j + length);
                    total += length;
                }
                assert_eq!(total, lengths[b.len()]);
            }
        }
    }
}

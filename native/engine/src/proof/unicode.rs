//! Unicode normalization and character classes with the behaviour of Python's `unicodedata`.
//!
//! `unicode15.txt` is generated from Unicode 15.0, the version of the Python 3.12 reference. The
//! tests compare a digest over every code point with the reference.

use regex::Regex;
use std::{
    collections::{HashMap, HashSet},
    sync::OnceLock,
};

const HANGUL: u32 = 0xac00;
const LEADING: u32 = 0x1100;
const VOWEL: u32 = 0x1161;
const TRAILING: u32 = 0x11a7;

#[derive(Default)]
struct Tables {
    canonical: HashMap<char, Vec<char>>,
    compatible: HashMap<char, Vec<char>>,
    classes: HashMap<char, u8>,
    pairs: HashMap<(char, char), char>,
}

fn character(code: u32) -> char {
    char::from_u32(code).expect("Unicode table holds valid characters")
}

fn tables() -> &'static Tables {
    static TABLES: OnceLock<Tables> = OnceLock::new();
    TABLES.get_or_init(|| parse(include_str!("unicode15.txt")))
}

fn parse(source: &str) -> Tables {
    let mut tables = Tables::default();
    let mut excluded = HashSet::new();
    for line in source.lines().filter(|line| !line.starts_with('#')) {
        let (kind, rest) = line.split_once(' ').expect("Unicode table row");
        let numbers: Vec<u32> = rest
            .split(' ')
            .map(|field| u32::from_str_radix(field, 16).expect("Unicode table number"))
            .collect();
        let [start, count, values @ ..] = numbers.as_slice() else {
            panic!("Unicode table row is too short");
        };
        for step in 0..*count {
            let c = character(start + step);
            let target = || -> Vec<char> {
                let mut codes = values.to_vec();
                *codes.last_mut().expect("Unicode table target") += step;
                codes.into_iter().map(character).collect()
            };
            match kind {
                "C" => drop(tables.canonical.insert(c, target())),
                "K" => drop(tables.compatible.insert(c, target())),
                "M" => drop(tables.classes.insert(c, values[0] as u8)),
                _ => drop(excluded.insert(c)),
            }
        }
    }
    for (&c, parts) in &tables.canonical {
        if let ([first, second], false) = (parts.as_slice(), excluded.contains(&c)) {
            tables.pairs.insert((*first, *second), c);
        }
    }
    tables
}

fn class(c: char) -> u8 {
    tables().classes.get(&c).copied().unwrap_or(0)
}

fn decompose(c: char, compatible: bool, out: &mut Vec<char>) {
    let code = c as u32;
    if (HANGUL..HANGUL + 11_172).contains(&code) {
        let index = code - HANGUL;
        out.push(character(LEADING + index / 588));
        out.push(character(VOWEL + index % 588 / 28));
        if !index.is_multiple_of(28) {
            out.push(character(TRAILING + index % 28));
        }
        return;
    }
    let tables = tables();
    let mut parts = tables.canonical.get(&c);
    if parts.is_none() && compatible {
        parts = tables.compatible.get(&c);
    }
    match parts {
        Some(parts) => parts
            .iter()
            .for_each(|&part| decompose(part, compatible, out)),
        None => out.push(c),
    }
}

fn pair(first: char, second: char) -> Option<char> {
    let (a, b) = (first as u32, second as u32);
    if (LEADING..LEADING + 19).contains(&a) && (VOWEL..VOWEL + 21).contains(&b) {
        return Some(character(HANGUL + ((a - LEADING) * 21 + b - VOWEL) * 28));
    }
    let syllable = (HANGUL..HANGUL + 11_172).contains(&a) && (a - HANGUL).is_multiple_of(28);
    if syllable && (TRAILING + 1..TRAILING + 28).contains(&b) {
        return Some(character(a + b - TRAILING));
    }
    tables().pairs.get(&(first, second)).copied()
}

fn normalize(text: impl IntoIterator<Item = char>, compatible: bool) -> Vec<char> {
    let mut parts = vec![];
    for c in text {
        decompose(c, compatible, &mut parts);
    }
    // Canonical order: a stable sort of every run of combining marks.
    for run in parts.chunk_by_mut(|a, b| (class(*a) == 0) == (class(*b) == 0)) {
        if class(run[0]) != 0 {
            run.sort_by_key(|c| class(*c));
        }
    }
    let mut out: Vec<char> = Vec::with_capacity(parts.len());
    let mut starter = None;
    let mut last = 0;
    for c in parts {
        let current = class(c);
        if let Some(index) = starter {
            // A mark is blocked by an uncomposed one of the same or a higher class.
            if index + 1 == out.len() || last < current {
                if let Some(composed) = pair(out[index], c) {
                    out[index] = composed;
                    continue;
                }
            }
        }
        if current == 0 {
            starter = Some(out.len());
        }
        last = current;
        out.push(c);
    }
    out
}

pub(super) fn nfkc(text: impl IntoIterator<Item = char>) -> Vec<char> {
    normalize(text, true)
}

pub(super) fn nfc(text: impl IntoIterator<Item = char>) -> Vec<char> {
    normalize(text, false)
}

/// General categories that decide how a character is compared.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(super) struct Category {
    pub punctuation: bool,
    pub mark: bool,
    /// Opening bracket or quote.
    pub opening: bool,
}

pub(super) fn category(c: char) -> Category {
    static CLASSES: OnceLock<[Regex; 3]> = OnceLock::new();
    if ('\u{4e00}'..='\u{9fff}').contains(&c) || c.is_ascii_alphanumeric() {
        return Category {
            punctuation: false,
            mark: false,
            opening: false,
        };
    }
    let classes = CLASSES.get_or_init(|| {
        [r"\p{P}", r"\p{M}", r"[\p{Ps}\p{Pi}]"].map(|class| Regex::new(class).expect("valid class"))
    });
    let mut buffer = [0; 4];
    let text: &str = c.encode_utf8(&mut buffer);
    let [punctuation, mark, opening] = [0, 1, 2].map(|index| classes[index].is_match(text));
    Category {
        punctuation,
        mark,
        opening,
    }
}

/// `str.isdecimal` for one character.
pub(super) fn is_decimal(c: char) -> bool {
    static DECIMAL: OnceLock<Regex> = OnceLock::new();
    if c.is_ascii() {
        return c.is_ascii_digit();
    }
    DECIMAL
        .get_or_init(|| Regex::new(r"\p{Nd}").expect("valid class"))
        .is_match(c.encode_utf8(&mut [0; 4]))
}

/// `str.isdigit` for one character of NFKC text, where superscripts are already plain digits.
pub(super) fn is_digit(c: char) -> bool {
    is_decimal(c)
        || matches!(c,
            '\u{1369}'..='\u{1371}' | '\u{19da}' | '\u{24f5}'..='\u{24fd}' | '\u{24ff}'
            | '\u{2776}'..='\u{277e}' | '\u{2780}'..='\u{2788}' | '\u{278a}'..='\u{2792}'
            | '\u{10a40}'..='\u{10a43}' | '\u{10e60}'..='\u{10e68}' | '\u{11052}'..='\u{1105a}')
}

#[cfg(test)]
mod tests {
    use super::*;
    use sha2::{Digest, Sha256};

    fn digest(normalized: impl Fn(char) -> Vec<char>) -> String {
        let mut hash = Sha256::new();
        for c in '\0'..=char::MAX {
            let text: String = normalized(c).into_iter().collect();
            hash.update(text.as_bytes());
            hash.update([0]);
        }
        hex::encode(hash.finalize())
    }

    #[test]
    fn every_code_point_matches_the_python_reference() {
        assert_eq!(
            digest(|c| nfkc([c])),
            "44308dc11eaed4c167c9c68f9dad7518efac200b740cbdcb2875118c02b7c040"
        );
        assert_eq!(
            digest(|c| nfc([c])),
            "6e0aaa17a82be5b6f410942f1f99ae77832fb630e98780c6eaf6779ab278235d"
        );
        // Decompose, append two marks out of canonical order, then recompose.
        assert_eq!(
            digest(|c| {
                let mut parts = vec![];
                decompose(c, true, &mut parts);
                nfc(parts.into_iter().chain(['\u{301}', '\u{327}']))
            }),
            "8370c1c18c214ebc1c37465e006245ecb37d1fd75cbcf54024126c07c595b300"
        );
    }

    #[test]
    fn classes() {
        assert!(category('。').punctuation && !category('。').opening);
        assert!(category('「').opening && category('“').opening);
        assert!(category('\u{301}').mark);
        assert!(!category('$').punctuation && !category('山').punctuation);
        assert!(is_decimal('１') && !is_decimal('①'));
        assert!(is_digit('❶') && !is_digit('一'));
    }
}

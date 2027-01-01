// Never replace selectable text solely because a language model prefers the OCR.
use crate::{
    bert::is_chinese,
    ocr::{Reading, Scanner},
};
use serde_json::{json, Value};
use std::collections::HashMap;

fn han(s: &str) -> Vec<char> {
    s.chars().filter(|&c| is_chinese(c)).take(16000).collect()
}
fn overlap(a: &[char], b: &[char]) -> usize {
    let mut counts = HashMap::new();
    for pair in a.windows(2) {
        *counts.entry(pair).or_insert(0usize) += 1;
    }
    b.windows(2)
        .filter(|p| {
            counts.get_mut(*p).is_some_and(|n| {
                if *n > 0 {
                    *n -= 1;
                    true
                } else {
                    false
                }
            })
        })
        .count()
}
fn select(text: &str, first: &Reading, second: &Reading) -> bool {
    let a = han(text);
    let b = han(&first.text);
    let c = han(&second.text);
    if a.len() < 40
        || a.len() >= 16000
        || a == b
        || first.confidence < 70
        || second.confidence < 60
        || first.text.contains(['\u{fffd}', '\0'])
    {
        return false;
    }
    // Compare bigrams as multisets so duplicate or missing paragraphs cost coverage.
    let n = b.len().max(a.len());
    if b.len() * 100 < a.len() * 97
        || b.len() * 100 > a.len() * 110
        || overlap(&a, &b) * 100 < n * 84
    {
        return false;
    }
    let common = overlap(&b, &c);
    common * 100 >= b.len().max(c.len()) * 88 && common > overlap(&a, &c)
}
pub fn choose(
    scanner: &mut Scanner,
    n: usize,
    primary: &str,
    text: &str,
) -> (Value, Option<Reading>) {
    let keep = |why: &str| (json!({"page":n,"selected":"embedded","reason":why}), None);
    if !scanner.doc.scanned(n).unwrap_or(false) {
        return keep("digital");
    }
    let Ok(first) = scanner.read(n, primary) else {
        return keep("ocr-unavailable");
    };
    if han(text) == han(&first.text) {
        return keep("same-han");
    }
    let second = if primary == "vision" {
        "zoom"
    } else {
        "detail"
    };
    let Ok(confirm) = scanner.read(n, second) else {
        return keep("verification-unavailable");
    };
    let replace = select(text, &first, &confirm);
    (
        json!({"page":n,"selected":if replace{primary}else{"embedded"},"verification":second,"confidence":first.confidence,"secondConfidence":confirm.confidence,"reason":if replace{"higher-agreement"}else{"insufficient-evidence"}}),
        replace.then_some(first),
    )
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn second_pass_must_improve_coverage() {
        let a = "天氣晴朗長夜繁星明月清風".repeat(8);
        let b = Reading {
            text: a.replacen("繁星", "繁花", 1),
            confidence: 90,
        };
        let orig = Reading {
            text: a.clone(),
            confidence: 95,
        };
        assert!(select(&a, &b, &b));
        assert!(!select(&a, &b, &orig));
        assert!(!select(
            &a,
            &Reading {
                confidence: 55,
                ..b.clone()
            },
            &b
        ));
        let short = Reading {
            text: "天氣晴朗長夜繁星明月清風".repeat(6),
            confidence: 97,
        };
        assert!(!select(&a, &short, &short));
    }
}

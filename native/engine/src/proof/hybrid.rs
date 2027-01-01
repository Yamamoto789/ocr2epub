//! Review a bounded set of OCR conflicts and possible omissions with BERT Base.
//! Decisions are rebuilt from raw scores on every run. No text is edited.
use super::{bert, describe, is_chinese, single_chinese, Finding, Score, Terms};
use anyhow::{Context, Result};
use serde_json::{json, Value};

const MAX_DISPUTES: usize = 24;
const MAX_SAMPLES: usize = 8;

#[derive(Default, serde::Serialize)]
pub(super) struct Stats {
    disputes: usize,
    sampled: usize,
    skipped: usize,
    promoted: usize,
    vetoed: usize,
    new_findings: usize,
}

fn evidence(score: &Score, signal: &str) -> Value {
    json!({"signal":signal,"offset":score.offset,"top":score.top,
        "gap":score.gap,"prob":score.prob,"single_mask":true,"source":"bert12"})
}

// A gap has no printed token to compare. Its probability is conditional on an
// insertion, so it still needs independent OCR support.
fn decision(issue: &Value, score: &Score) -> &'static str {
    let Some(original) = issue["original"].as_str() else {
        return "uncertain";
    };
    let alternatives: Vec<_> = issue["options"]
        .as_object()
        .into_iter()
        .flat_map(|m| m.iter())
        .filter(|(key, _)| key.as_str() != "bert" && key.as_str() != "dash_check")
        .filter_map(|(_, v)| v.as_str())
        .collect();
    let matched = alternatives.contains(&score.top.as_str());
    if original.is_empty() {
        let minimum = if single_chinese(&score.top).is_some() {
            0.5
        } else {
            0.65
        };
        return if matched && score.prob >= minimum {
            "possible_gap"
        } else {
            "uncertain"
        };
    }
    if let Some(c) = single_chinese(original) {
        return bert::classify(c, score, &alternatives);
    }
    if matched && score.prob >= 0.65 && score.gap >= 1.0 {
        "ocr_agrees"
    } else if original == score.top && score.prob >= 0.8 {
        "supports_original"
    } else {
        "uncertain"
    }
}

fn eligible(issue: &Value) -> bool {
    let Some(original) = issue["original"].as_str() else {
        return false;
    };
    let Some(candidate) = issue["candidate"].as_str() else {
        return false;
    };
    let mut chars = candidate.chars();
    let (Some(c), None) = (chars.next(), chars.next()) else {
        return false;
    };
    (is_chinese(c) && (original.is_empty() || single_chinese(original).is_some()))
        || (super::MARKS.contains(c)
            && (original.is_empty()
                || original.chars().count() == 1 && super::MARKS.contains(original)))
}

fn merge(issue: &mut Value, score: &Score, stats: &mut Stats) {
    let next = decision(issue, score);
    let first = &issue["lm"];
    let prev = first["signal"].as_str().unwrap_or("uncertain");
    let promoted = matches!(next, "ocr_agrees" | "possible_gap");
    let veto = next == "supports_original" && matches!(prev, "ocr_agrees" | "context_only");
    let mut review = evidence(score, next);
    // Only change the leading suggestion for positive evidence or a confident
    // veto. Keep the other model's evidence available in the report.
    if promoted || veto || first.is_null() {
        stats.promoted += usize::from(promoted && !matches!(prev, "ocr_agrees" | "possible_gap"));
        stats.vetoed += usize::from(veto);
        review["first_pass"] = first.clone();
        issue["lm"] = review;
    } else {
        issue["lm"]["review"] = review;
    }
}

impl Stats {
    pub(super) fn review(
        &mut self,
        number: usize,
        text: &[char],
        scores: &[Score],
        terms: &Terms,
        issues: &mut Vec<Value>,
        mut predict: impl FnMut(usize, usize) -> Result<Score>,
    ) -> Result<()> {
        let mut disputed: Vec<_> = issues.iter_mut().filter(|v| eligible(v)).collect();
        // Spend the limited budget on unresolved readings before confirmations.
        disputed.sort_by_key(|v| match v["lm"]["signal"].as_str() {
            None | Some("uncertain") => 0,
            Some("supports_original") => 2,
            _ => 1,
        });
        self.skipped += disputed.len().saturating_sub(MAX_DISPUTES);
        for issue in disputed.into_iter().take(MAX_DISPUTES) {
            let a = issue["start"].as_u64().context("Invalid OCR start")? as usize;
            let b = issue["end"].as_u64().context("Invalid OCR end")? as usize;
            let score = predict(a, b)?;
            self.disputes += 1;
            merge(issue, &score, self);
        }
        // Audit one likely overlooked site and one independent sample per
        // 320 scored characters, spread over the page. Never sample inside
        // existing multi-character OCR differences.
        let mut covered = vec![false; text.len()];
        for f in issues.iter() {
            let a = f["start"].as_u64().context("Invalid span")? as usize;
            let b = f["end"].as_u64().context("Invalid span")? as usize;
            covered.get_mut(a..b).context("Invalid span")?.fill(true);
        }
        let chunks = scores.len().div_ceil(320).clamp(1, MAX_SAMPLES / 2);
        for group in scores.chunks(scores.len().div_ceil(chunks).max(1)) {
            let available: Vec<_> = group.iter().filter(|s| !covered[s.offset]).collect();
            if available.is_empty() {
                continue;
            }
            let risk = available
                .iter()
                .copied()
                .filter(|s| s.gap >= 1.0)
                .max_by(|a, b| a.gap.total_cmp(&b.gap));
            let sample = available[(number.wrapping_mul(97) ^ group[0].offset) % available.len()];
            for item in risk.into_iter().chain([sample]) {
                let a = item.offset;
                if covered[a] {
                    continue;
                }
                covered[a] = true;
                let score = predict(a, a + 1)?;
                self.sampled += 1;
                if bert::classify(text[a], &score, &[]) != "context_only" {
                    continue;
                }
                let mut finding = Finding::new("replace");
                finding.options.push(("bert", score.top.clone()));
                finding.lm = Some(evidence(&score, "context_only"));
                issues.push(describe(number, text, (a, a + 1), finding, terms));
                self.new_findings += 1;
            }
        }
        issues.sort_by_key(|f| (f["start"].as_u64(), f["end"].as_u64()));
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn score(offset: usize, top: &str) -> Score {
        Score {
            offset,
            top: top.into(),
            prob: 0.98,
            gap: 9.0,
        }
    }

    fn reading() -> Value {
        json!({"start":0,"end":1,"original":"甲","candidate":"乙",
          "options":{"vision":"乙"},"lm":{"signal":"uncertain","top":"丙"}})
    }

    #[test]
    fn promote_and_veto_without_overwriting_ocr() {
        let mut stats = Stats::default();
        let mut issue = reading();
        merge(&mut issue, &score(0, "乙"), &mut stats);
        assert_eq!(issue["lm"]["signal"], "ocr_agrees");
        assert_eq!(issue["lm"]["first_pass"]["top"], "丙");
        assert_eq!(issue["candidate"], "乙");
        assert_eq!(issue["original"], "甲");
        merge(&mut issue, &score(0, "甲"), &mut stats);
        assert_eq!(issue["lm"]["signal"], "supports_original");
        assert_eq!((stats.promoted, stats.vetoed), (1, 1));
    }

    #[test]
    fn reject_unsupported_insertions_and_non_ocr_votes() {
        let mut issue = reading();
        issue["original"] = json!("");
        assert_eq!(decision(&issue, &score(0, "乙")), "possible_gap");
        assert_eq!(decision(&issue, &score(0, "丙")), "uncertain");
        issue["options"] = json!({"bert":"乙","dash_check":"乙"});
        assert_eq!(decision(&issue, &score(0, "乙")), "uncertain");
        assert!(!eligible(&json!({"original":"3","candidate":"8"})));
        assert!(!eligible(&json!({"original":"甲乙","candidate":"丙"})));
    }

    #[test]
    fn bounded_review_and_deterministic_sampling() {
        let text = vec!['甲'; 1600];
        let terms = Terms::count(std::iter::once(&text));
        let scores: Vec<_> = (0..text.len()).map(|i| score(i, "乙")).collect();
        let trial = || {
            let mut issues: Vec<_> = (0..30)
                .map(|i| {
                    let mut item = reading();
                    item["start"] = json!(i);
                    item["end"] = json!(i + 1);
                    if i == 0 {
                        item["lm"]["signal"] = json!("supports_original");
                    }
                    item
                })
                .collect();
            let mut stats = Stats::default();
            let mut calls = Vec::new();
            stats
                .review(1, &text, &scores, &terms, &mut issues, |a, b| {
                    assert_eq!(a + 1, b);
                    assert!(!calls.contains(&a));
                    calls.push(a);
                    Ok(score(a, "乙"))
                })
                .unwrap();
            assert_eq!(stats.disputes, MAX_DISPUTES);
            assert_eq!(stats.skipped, 6);
            assert!(!calls.contains(&0));
            assert!(stats.sampled > 0 && stats.sampled <= MAX_SAMPLES);
            assert_eq!(stats.sampled, stats.new_findings);
            assert!(calls[MAX_DISPUTES..].iter().all(|i| *i >= 30));
            assert_eq!(issues.last().unwrap()["category"], "model");
            calls
        };
        assert_eq!(trial(), trial());
    }
}

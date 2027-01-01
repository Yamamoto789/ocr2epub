//! Offline benchmark. The engine has no access to labels and writes no cache.
use super::{analyze_page, bert, Terms};
use anyhow::{ensure, Result};
use serde::Deserialize;
use serde_json::{json, Value};
use std::{io::Read, path::Path, time::Instant};

#[derive(Deserialize)]
struct Case {
    text: String,
    offset: usize,
    candidate: char,
    gap: bool,
}

#[derive(Deserialize)]
#[serde(untagged)]
enum Input {
    Cases { cases: Vec<Case> },
    Pages { pages: Vec<String> },
}

impl Case {
    fn readings(&self) -> Result<(Vec<char>, String)> {
        let mut text: Vec<_> = self.text.chars().collect();
        ensure!(
            self.offset < text.len() || self.gap && self.offset == text.len(),
            "Invalid benchmark offset"
        );
        let original = text.clone();
        if self.gap {
            text.insert(self.offset, self.candidate);
        } else {
            ensure!(
                self.candidate != text[self.offset],
                "Identical OCR readings"
            );
            text[self.offset] = self.candidate;
        }
        Ok((original, text.into_iter().collect()))
    }
}

pub(crate) fn benchmark(root: &Path, reader: impl Read) -> Result<Value> {
    let input: Input = serde_json::from_reader(reader)?;
    let mut model = bert::ChineseBert::open(root)?;
    let mut results = vec![];
    let mut scored = 0;
    let start = Instant::now();
    let count = match input {
        Input::Cases { cases } => {
            for case in &cases {
                let (text, alternate) = case.readings()?;
                let scores = model.predict(&text, 1)?;
                scored += scores.len();
                let terms = Terms::count(std::iter::once(&text));
                let mut issues = analyze_page(
                    1,
                    &text,
                    &[("tesseract", &alternate)],
                    &terms,
                    &scores,
                    Some(&mut |pos| model.predict_gap(&text, pos)),
                )?;
                if bert::model(bert::backend()).compact {
                    super::refine(&mut issues, |a, b| model.predict_site(&text, a, b))?;
                }
                results.push(issues.iter().any(|f| {
                    f["start"] == case.offset
                        && f["end"] == case.offset + usize::from(!case.gap)
                        && f["lm"]["top"] == case.candidate.to_string()
                        && matches!(
                            f["lm"]["signal"].as_str(),
                            Some("ocr_agrees" | "possible_gap")
                        )
                }));
            }
            cases.len()
        }
        Input::Pages { pages } => {
            for text in &pages {
                scored += model.predict(&text.chars().collect::<Vec<_>>(), 1)?.len();
            }
            pages.len()
        }
    };
    let elapsed = start.elapsed().as_secs_f64() * 1000.0;
    Ok(
        json!({"model":bert::model(bert::backend()).id,"backend":bert::backend(),
        "elapsed_ms":elapsed,"results":results,"count":count,"scored":scored}),
    )
}

#[test]
fn scalar_offsets_and_insertions() {
    let mut c = Case {
        text: "𠀀\n甲".into(),
        offset: 2,
        candidate: '乙',
        gap: false,
    };
    assert_eq!(c.readings().unwrap().1, "𠀀\n乙");
    c.offset = 3;
    assert!(c.readings().is_err());
    c.gap = true;
    assert_eq!(c.readings().unwrap().1, "𠀀\n甲乙");
    c.offset = 4;
    assert!(c.readings().is_err());
}

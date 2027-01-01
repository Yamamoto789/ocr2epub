//! Offline proofing of a converted book against independent local readings of its pages.
//!
//! Port of `src/ocr2epub/proof.py`. The report lists places worth a look. It never changes the
//! text and never decides which reading is right. All offsets count characters, not bytes.

mod benchmark;
pub(crate) use benchmark::benchmark;
mod diff;
mod hybrid;
mod unicode;
pub(crate) mod visual;

use crate::bert::{self, is_chinese, is_space, single_chinese, Gap, Score, Scorer};
use anyhow::{ensure, Context, Result};
use serde_json::{json, Map, Value};
use std::{
    collections::{BTreeMap, HashMap},
    path::Path,
};

/// Reading name, engine, resolution and page segmentation. The order decides equal votes.
const PASSES: [(&str, &str, u32, u32); 4] = [
    ("vision", "apple-vision", 288, 3),
    ("tesseract", "tesseract", 300, 3),
    ("detail", "tesseract", 400, 6),
    ("zoom", "apple-vision", 360, 3),
];
const CONTEXT: usize = 25;
const FREQUENT_TERMS: usize = 500;

type PredictGap<'a> = &'a mut dyn FnMut(usize) -> Result<Gap>;

/// Compare a book with its scans and return the content of `proof.json`.
///
/// `base` and `scans` hold one-based page numbers with plain text, one paragraph or line per text
/// line. Scan names are those of [`PASSES`]; a page without a reading may be left out. With
/// `action: "prepare"` and `stage: "bert"` only the model scores are computed and cached.
/// `progress` receives finished pages and the total.
pub fn run(
    request: &Value,
    base: &[(usize, String)],
    scans: &BTreeMap<String, Vec<(usize, String)>>,
    resources: &Path,
    progress: &dyn Fn(usize, usize),
) -> Result<Value> {
    let options = &request["options"];
    let language = options["language"].as_str().context("Missing language")?;
    ensure!(
        matches!(language, "zh-Hans" | "zh-Hant" | "en"),
        "Proofreading supports zh-Hans, zh-Hant and en"
    );
    let book = request["epubHash"].as_str().unwrap_or_default();
    // The digest names a cache folder, so accept nothing but a digest.
    ensure!(
        book.len() == 64 && book.bytes().all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f')),
        "Missing EPUB digest"
    );
    let pages: BTreeMap<usize, Vec<char>> = base
        .iter()
        .map(|(number, text)| (*number, text.chars().collect()))
        .collect();
    ensure!(
        pages.len() == base.len() && !pages.contains_key(&0),
        "Page numbers must be unique and start at 1"
    );

    let mut scorer = if language == "en" {
        None
    } else {
        let cache = request["cache"].as_str().context("Missing cache folder")?;
        let batch = match &options["batch"] {
            Value::Null => 1,
            value => value.as_u64().context("Invalid batch size")? as usize,
        };
        Some(Scorer::new(resources, Path::new(cache), book, batch)?)
    };
    if request["action"] == "prepare" {
        ensure!(request["stage"] == "bert", "Unknown preparation stage");
        let scorer = scorer
            .as_mut()
            .context("The local BERT model requires Chinese text")?;
        for (done, (&number, text)) in pages.iter().enumerate() {
            scorer.page(number, text)?;
            progress(done + 1, pages.len());
        }
        return Ok(json!({"processed": pages.len()}));
    }

    let mut reviewer = if scorer.is_some() && bert::hybrid() {
        Some(Scorer::reviewer(
            resources,
            Path::new(request["cache"].as_str().context("Missing cache folder")?),
            book,
        )?)
    } else {
        None
    };
    let mut stats = hybrid::Stats::default();
    ensure!(!scans.is_empty(), "No local reading to compare");
    for name in scans.keys() {
        ensure!(
            PASSES.iter().any(|pass| pass.0 == name),
            "Unknown reading: {name}"
        );
    }
    let passes: Vec<_> = PASSES
        .iter()
        .filter(|pass| scans.contains_key(pass.0))
        .collect();
    let readings: Vec<(&str, HashMap<usize, &str>)> = passes
        .iter()
        .map(|pass| {
            let texts = scans[pass.0].iter().map(|(n, text)| (*n, text.as_str()));
            (pass.0, texts.collect())
        })
        .collect();

    let terms = Terms::count(pages.values());
    let mut issues: Vec<Value> = vec![];
    let mut coverage = vec![];
    let mut missing = Map::new();
    let (mut characters, mut scored_pages) = (0, 0);
    for (done, (&number, text)) in pages.iter().enumerate() {
        let texts: Vec<(&str, &str)> = readings
            .iter()
            .map(|(name, texts)| (*name, texts.get(&number).copied().unwrap_or_default()))
            .collect();
        ensure!(
            matches_a_reading(text, &texts),
            "Page {number} does not match the local OCR reading. Check the PDF and EPUB."
        );
        // The interface sees one step per page, whether its scores were cached or not.
        let (scored, found) = match scorer.as_mut() {
            Some(scorer) => {
                let scores = scorer.page(number, text)?;
                let mut found = scorer.with_gaps(number, text, |gap| {
                    analyze_page(number, text, &texts, &terms, &scores, Some(gap))
                })?;
                if bert::model(bert::backend()).compact {
                    refine(&mut found, |start, end| scorer.site(text, start, end))?;
                }
                if let Some(second) = reviewer.as_mut() {
                    stats.review(number, text, &scores, &terms, &mut found, |a, b| {
                        second.site(text, a, b)
                    })?;
                }
                (scores.len(), found)
            }
            None => (0, analyze_page(number, text, &texts, &terms, &[], None)?),
        };
        characters += scored;
        scored_pages += usize::from(scored > 0);

        let lengths: Vec<(&str, usize)> = texts
            .iter()
            .map(|(name, text)| (*name, compact(text.chars()).len()))
            .collect();
        let empty: Vec<&str> = lengths
            .iter()
            .filter(|(_, length)| *length == 0)
            .map(|(name, _)| *name)
            .collect();
        if !text.is_empty() && !empty.is_empty() {
            missing.insert(number.to_string(), json!(empty));
        }
        coverage.push(json!({
            "page": number,
            "paragraphs": blocks(text).count(),
            "scored": scored,
            "differences": found.len(),
            "readings": object(lengths),
        }));
        issues.extend(found);
        progress(done + 1, pages.len());
    }

    let mut model = match &scorer {
        Some(scorer) => json!({
            "id": bert::model(bert::backend()).id,
            "backend": bert::backend(),
            "revision": bert::model(bert::backend()).revision,
            "scoring_version": bert::SCHEMA,
            "batch_size": scorer.batch(),
            "chinese_characters": characters,
            "pages_scored": scored_pages,
            "signals": tally(issues.iter().filter_map(|issue| issue["lm"]["signal"].as_str())),
        }),
        None => json!({}),
    };
    if reviewer.is_some() {
        model["backend"] = json!("hybrid");
        model["first_backend"] = json!(bert::backend());
        model["reviewer"] = json!({"id":bert::MODEL_ID,"revision":bert::REVISION,
            "backend":bert::REVIEW_BACKEND,"counts":stats});
    }
    let images: Vec<usize> = pages
        .iter()
        .filter(|(_, text)| text.is_empty())
        .map(|(number, _)| *number)
        .collect();
    Ok(json!({
        "schema": 1,
        "pdf_sha256": request["pdfHash"],
        "epub_sha256": book,
        "language": language,
        "passes": object(passes.iter().map(|pass| (pass.0, json!([pass.1, pass.2, pass.3])))),
        "summary": {
            "model": model,
            "missing_readings": missing,
            "pages": pages.len(),
            "image_pages": images,
            "differences": issues.len(),
            "categories": tally(issues.iter().filter_map(|issue| issue["category"].as_str())),
            "scans": object(readings.iter().map(|(name, texts)| (*name, json!({"pages": texts.len()})))),
        },
        "coverage": coverage,
        "issues": issues,
        "frequent_terms": terms.most_common(FREQUENT_TERMS),
    }))
}

fn object<'a, V: Into<Value>>(entries: impl IntoIterator<Item = (&'a str, V)>) -> Value {
    let entries = entries.into_iter();
    Value::Object(
        entries
            .map(|(key, value)| (key.to_owned(), value.into()))
            .collect(),
    )
}

fn tally<'a>(names: impl Iterator<Item = &'a str>) -> Value {
    let mut counts: BTreeMap<&str, usize> = BTreeMap::new();
    for name in names {
        *counts.entry(name).or_default() += 1;
    }
    object(counts)
}

/// Paragraphs of a page. An empty page has none.
fn blocks(text: &[char]) -> impl Iterator<Item = &[char]> {
    text.split(|c| *c == '\n').filter(|_| !text.is_empty())
}

/// NFKC without whitespace: the form in which readings vote and terms are counted.
fn compact(text: impl IntoIterator<Item = char>) -> Vec<char> {
    let mut text = unicode::nfkc(text);
    text.retain(|c| !is_space(*c));
    text
}

/// Runs of two to four characters in this book. Counts, never a probability of correctness.
struct Terms {
    /// Number of uses and order of the first one.
    counts: HashMap<Vec<char>, (usize, usize)>,
}

impl Terms {
    fn count<'a>(pages: impl Iterator<Item = &'a Vec<char>>) -> Self {
        let kind = |c: &char| match c {
            c if is_chinese(*c) => 1,
            c if c.is_ascii_alphabetic() => 2,
            _ => 0,
        };
        let mut counts: HashMap<Vec<char>, (usize, usize)> = HashMap::new();
        for page in pages {
            for block in blocks(page) {
                let block = compact(block.iter().copied());
                let runs = block.chunk_by(|a, b| kind(a) == kind(b));
                for run in runs.filter(|run| kind(&run[0]) != 0) {
                    for term in (2..=4).flat_map(|size| run.windows(size)) {
                        if let Some(entry) = counts.get_mut(term) {
                            entry.0 += 1;
                        } else {
                            counts.insert(term.to_vec(), (1, counts.len()));
                        }
                    }
                }
            }
        }
        Self { counts }
    }

    fn most_common(&self, limit: usize) -> Vec<(String, usize)> {
        let mut terms: Vec<_> = self.counts.iter().collect();
        terms.sort_by_key(|(_, (count, first))| (std::cmp::Reverse(*count), *first));
        terms
            .into_iter()
            .take(limit)
            .map(|(term, (count, _))| (term.iter().collect(), *count))
            .collect()
    }

    /// Count the exact local contexts of a one-character reading in this book.
    fn support(&self, before: &[char], reading: &[char], after: &[char]) -> usize {
        if reading.len() != 1 {
            return 0;
        }
        let before = &before[before.len().saturating_sub(1)..];
        let after = &after[..after.len().min(1)];
        [
            [before, reading].concat(),
            [reading, after].concat(),
            [before, reading, after].concat(),
        ]
        .iter()
        .filter(|term| term.len() > 1)
        .filter_map(|term| self.counts.get(term))
        .map(|(count, _)| count)
        .sum()
    }
}

/// Tell a book that belongs to this PDF from one that does not. Short pages always pass.
fn matches_a_reading(text: &[char], readings: &[(&str, &str)]) -> bool {
    let size = compact(text.iter().copied()).len();
    if size < 40 {
        return true;
    }
    let visible = |text: &[char]| -> Vec<char> {
        let visible = text.iter().copied();
        visible.filter(|c| !is_space(*c)).collect()
    };
    let text = visible(text);
    let enough = |reading: &str| {
        let reading = visible(&reading.chars().collect::<Vec<_>>());
        matched_characters(&text, &reading) * 2 >= size
    };
    match readings.iter().find(|(name, _)| *name == "vision") {
        Some((_, reading)) => enough(reading),
        None => readings.iter().any(|(_, reading)| enough(reading)),
    }
}

/// Characters in the matching blocks of Python's `difflib.SequenceMatcher(autojunk=False)`.
fn matched_characters(a: &[char], b: &[char]) -> usize {
    let mut positions: HashMap<char, Vec<usize>> = HashMap::new();
    for (j, &c) in b.iter().enumerate() {
        positions.entry(c).or_default().push(j);
    }
    let mut total = 0;
    let mut queue = vec![(0, a.len(), 0, b.len())];
    while let Some((a_start, a_end, b_start, b_end)) = queue.pop() {
        // Longest common run in this region, the first one on ties.
        let (mut i, mut j, mut size) = (a_start, b_start, 0);
        // Runs that end at the previous character of `a`: (end in `b`, length), ascending.
        let mut previous: Vec<(usize, usize)> = vec![];
        for (row, c) in a.iter().enumerate().take(a_end).skip(a_start) {
            let mut current = vec![];
            let mut earlier = previous.iter().peekable();
            let found = positions.get(c).map_or(&[][..], Vec::as_slice);
            let first = found.partition_point(|column| *column < b_start);
            for &column in found[first..].iter().take_while(|column| **column < b_end) {
                while earlier.next_if(|run| run.0 + 1 < column).is_some() {}
                let length = match earlier.peek() {
                    Some(run) if run.0 + 1 == column => run.1 + 1,
                    _ => 1,
                };
                if length > size {
                    (i, j, size) = (row + 1 - length, column + 1 - length, length);
                }
                current.push((column, length));
            }
            previous = current;
        }
        if size > 0 {
            total += size;
            queue.push((a_start, i, b_start, j));
            queue.push((i + size, a_end, j + size, b_end));
        }
    }
    total
}

/// One range of the page text and what the readings have in its place.
struct Finding {
    kind: &'static str,
    /// Reading name and its text, in the order of the passes.
    options: Vec<(&'static str, String)>,
    lm: Option<Value>,
}

impl Finding {
    fn new(kind: &'static str) -> Self {
        Self {
            kind,
            options: vec![],
            lm: None,
        }
    }
}

fn pass_name(name: &str) -> &'static str {
    let pass = PASSES.iter().find(|pass| pass.0 == name);
    pass.map_or("other", |pass| pass.0)
}

fn analyze_page(
    number: usize,
    primary: &[char],
    readings: &[(&str, &str)],
    terms: &Terms,
    scores: &[Score],
    mut predict_gap: Option<PredictGap>,
) -> Result<Vec<Value>> {
    if primary.iter().all(|c| is_space(*c)) {
        return Ok(vec![]);
    }
    let mut findings: BTreeMap<(usize, usize), Finding> = BTreeMap::new();
    for (name, reading) in readings {
        let other: Vec<char> = reading.chars().collect();
        if other.iter().all(|c| is_space(*c)) {
            continue;
        }
        for found in diff::compare(primary, &other) {
            let finding = findings
                .entry((found.start, found.end))
                .or_insert_with(|| Finding::new(found.kind));
            let alternative = &other[found.other_start..found.other_end];
            let alternative = alternative.iter().collect();
            finding.options.push((pass_name(name), alternative));
            if finding.kind == "punctuation" {
                finding.kind = found.kind;
            }
        }
    }
    // Flag a single dash beside a visually similar CJK numeral even if all readers agree. A rule
    // is evidence for review only, never an edit.
    for (index, pair) in primary.windows(2).enumerate() {
        let alone =
            (index == 0 || primary[index - 1] != '—') && primary.get(index + 2) != Some(&'—');
        if pair == ['—', '一'] && alone {
            findings
                .entry((index + 1, index + 2))
                .or_insert_with(|| Finding::new("replace"))
                .options
                .push(("dash_check", "—".to_owned()));
        }
    }
    for score in scores {
        let range = (score.offset, score.offset + 1);
        let original = primary[score.offset];
        let options: Vec<&str> = match findings.get(&range) {
            Some(finding) => finding.options.iter().map(|o| o.1.as_str()).collect(),
            None => vec![],
        };
        let signal = bert::classify(original, score, &options);
        if signal != "context_only" && !findings.contains_key(&range) {
            continue;
        }
        let finding = findings.entry(range).or_insert_with(|| Finding {
            options: vec![("bert", score.top.clone())],
            ..Finding::new("replace")
        });
        finding.lm = Some(json!({
            "offset": score.offset,
            "top": score.top,
            "prob": score.prob,
            "gap": score.gap,
            "signal": signal,
        }));
    }

    let mut issues = vec![];
    for ((start, end), mut finding) in findings {
        let inserts = start == end
            && finding
                .options
                .iter()
                .any(|(_, text)| single_chinese(text).is_some());
        if let (Some(predict_gap), true) = (predict_gap.as_mut(), inserts) {
            let gap = predict_gap(start)?;
            let supported = gap.prob >= 0.5
                && single_chinese(&gap.top).is_some()
                && finding.options.iter().any(|(_, text)| *text == gap.top);
            finding.lm = Some(json!({
                "offset": gap.offset,
                "top": gap.top,
                "prob": gap.prob,
                "signal": if supported { "possible_gap" } else { "uncertain" },
            }));
        }
        issues.push(describe(number, primary, (start, end), finding, terms));
    }
    Ok(issues)
}

const MARKS: &str = "，。！？、；：『』「」（）《》〈〉…—,!?;:";

/// Small models miss context when neighbours are also masked. Give disputed
/// readings a second pass with only that site hidden. Bound the cost on noisy scans.
fn refine(
    issues: &mut [Value],
    mut predict: impl FnMut(usize, usize) -> Result<Score>,
) -> Result<()> {
    let mut budget = 24;
    for issue in issues {
        if budget == 0 {
            break;
        }
        if issue["lm"]["signal"]
            .as_str()
            .is_some_and(|s| s != "uncertain")
        {
            continue;
        }
        let candidate = issue["candidate"].as_str().unwrap_or_default();
        let mut chars = candidate.chars();
        let (Some(c), None) = (chars.next(), chars.next()) else {
            continue;
        };
        let original = issue["original"].as_str().unwrap_or_default();
        let gap = original.is_empty();
        let punctuation =
            MARKS.contains(c) && (gap || original.chars().count() == 1 && MARKS.contains(original));
        if !(punctuation || is_chinese(c) && single_chinese(original).is_some()) {
            continue;
        }
        let start = issue["start"].as_u64().context("Missing OCR offset")? as usize;
        let end = issue["end"].as_u64().context("Missing OCR end")? as usize;
        budget -= 1;
        let score = predict(start, end)?;
        if score.top != candidate {
            continue;
        }
        let supported = if punctuation {
            score.prob >= 0.65 && (gap || score.gap >= 1.0)
        } else {
            bert::classify(original.chars().next().unwrap(), &score, &[candidate]) == "ocr_agrees"
        };
        if supported {
            issue["lm"] = json!({"signal":if gap {"possible_gap"} else {"ocr_agrees"},
                "offset":start,"top":score.top,"prob":score.prob,"gap":score.gap,"single_mask":true});
        }
    }
    Ok(())
}

fn describe(
    number: usize,
    primary: &[char],
    (start, end): (usize, usize),
    finding: Finding,
    terms: &Terms,
) -> Value {
    let original = &primary[start..end];
    let before = &primary[start.saturating_sub(CONTEXT)..start];
    let after = &primary[end..primary.len().min(end + CONTEXT)];

    // The most frequent alternative wins; on equal votes the first pass does.
    let mut votes: Vec<(Vec<char>, usize, &str)> = vec![];
    for (_, text) in &finding.options {
        let form = compact(text.chars());
        match votes.iter_mut().find(|vote| vote.0 == form) {
            Some(vote) => vote.1 += 1,
            None => votes.push((form, 1, text)),
        }
    }
    let mut best = 0;
    for (index, vote) in votes.iter().enumerate() {
        if vote.1 > votes[best].1 {
            best = index;
        }
    }
    let (best, agreed, candidate) = &votes[best];

    let value = compact(original.iter().copied());
    let left = compact(before.iter().copied());
    let right = compact(after.iter().copied());
    let support = [
        terms.support(&left, &value, &right),
        terms.support(&left, best, &right),
    ];
    let mut forms = votes.iter().map(|vote| &vote.0).chain([&value]);
    let any = |test: &dyn Fn(char) -> bool| {
        value.iter().any(|c| test(*c)) || votes.iter().any(|v| v.0.iter().any(|c| test(*c)))
    };
    let digit_before = left.last().is_some_and(|c| unicode::is_digit(*c));
    let digit_after = right.first().is_some_and(|c| unicode::is_digit(*c));
    let category = if finding.options.iter().any(|(name, _)| *name == "bert") {
        "model"
    } else if forms.any(|form| form.len() >= 8) {
        "long"
    } else if any(&|c| unicode::is_digit(c) || "%‰千百億亿万萬".contains(c))
        || (digit_before && digit_after)
        || ((digit_before || digit_after) && any(&|c| ".,+-\u{2212}".contains(c)))
    {
        "number"
    } else if finding.kind == "punctuation" {
        "punctuation"
    } else if *agreed >= 2 || support[1] >= support[0] + 4 {
        "priority"
    } else {
        "single"
    };

    let text = |part: &[char]| part.iter().collect::<String>();
    let options = finding.options.iter();
    let mut issue = json!({
        "id": format!("{number}-{start}-{end}"),
        "page": number,
        "start": start,
        "end": end,
        "original": text(original),
        "before": text(before),
        "after": text(after),
        // Plain readings carry no coordinates. An empty box means the position is unknown.
        "box": [],
        "options": object(options.map(|(name, text)| (*name, text.as_str()))),
        "candidate": candidate,
        "kind": finding.kind,
        "category": category,
        "support": support,
        "editable": !original.contains(&'\n'),
    });
    if let Some(lm) = finding.lm {
        issue["lm"] = lm;
    }
    issue
}

/// Expected results of the Python implementation for synthetic text.
#[cfg(test)]
pub(crate) fn golden() -> &'static Value {
    static GOLDEN: std::sync::OnceLock<Value> = std::sync::OnceLock::new();
    GOLDEN.get_or_init(|| serde_json::from_str(include_str!("proof/golden.json")).unwrap())
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::cell::RefCell;

    const BOOK: &str = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa";

    fn chars(text: &str) -> Vec<char> {
        text.chars().collect()
    }

    fn analyze(primary: &str, readings: &[(&str, &str)], scores: &[Score]) -> Vec<Value> {
        let terms = Terms::count(std::iter::empty());
        analyze_page(1, &chars(primary), readings, &terms, scores, None).unwrap()
    }

    fn pages(texts: &[&str]) -> Vec<(usize, String)> {
        (1..)
            .zip(texts.iter().map(|text| text.to_string()))
            .collect()
    }

    fn scans(entries: &[(&str, &[&str])]) -> BTreeMap<String, Vec<(usize, String)>> {
        let entries = entries.iter();
        entries
            .map(|(name, texts)| (name.to_string(), pages(texts)))
            .collect()
    }

    fn english() -> Value {
        json!({"action": "finish", "options": {"language": "en"}, "epubHash": BOOK, "pdfHash": "b"})
    }

    #[test]
    fn agreement_ranks_a_difference_without_correcting_it() {
        let text = "此处有错字";
        let readings = [
            ("vision", text),
            ("detail", "此处有措字"),
            ("tesseract", "此处有措字"),
        ];
        let issues = analyze(text, &readings, &[]);
        assert_eq!(issues.len(), 1);
        let issue = &issues[0];
        assert_eq!(issue["category"], "priority");
        assert_eq!(issue["options"], json!({"detail": "措", "tesseract": "措"}));
        assert_eq!(
            (&issue["original"], &issue["candidate"]),
            (&json!("错"), &json!("措"))
        );
        assert_eq!(
            (&issue["before"], &issue["after"]),
            (&json!("此处有"), &json!("字"))
        );
        assert_eq!((&issue["page"], &issue["id"]), (&json!(1), &json!("1-3-4")));
    }

    #[test]
    fn refinement_checks_only_disputed_single_sites_and_caps_cost() {
        let mark = json!({"start":1,"end":2,"original":"；","candidate":"："});
        let mut found = vec![mark.clone(); 25];
        let mut calls = 0;
        refine(&mut found, |a, b| {
            calls += 1;
            assert_eq!((a, b), (1, 2));
            Ok(Score {
                offset: a,
                top: "：".into(),
                prob: 0.65,
                gap: 2.0,
            })
        })
        .unwrap();
        assert_eq!(calls, 24);
        assert_eq!(found[0]["lm"]["signal"], "ocr_agrees");
        assert_eq!(found[0]["original"], "；");
        assert_eq!(found[24], mark);
        let mut ignored = vec![
            found[0].clone(),
            json!({"original":"甲","candidate":"乙丙"}),
            json!({"original":"3","candidate":"8"}),
        ];
        refine(&mut ignored, |_, _| panic!("must skip")).unwrap();
        let mut inserted = vec![json!({"start":1,"end":1,"original":"","candidate":"。"})];
        refine(&mut inserted, |a, b| {
            assert_eq!(a, b);
            Ok(Score {
                offset: a,
                top: "。".into(),
                prob: 0.91,
                gap: 0.0,
            })
        })
        .unwrap();
        assert_eq!(inserted[0]["lm"]["signal"], "possible_gap");
    }

    #[test]
    fn numeric_changes_have_their_own_category() {
        for (text, other) in [
            ("3.14", "314"),
            ("314", "3.14"),
            ("5%", "5"),
            ("五干", "五千"),
        ] {
            let issues = analyze(text, &[("vision", text), ("detail", other)], &[]);
            assert_eq!(issues[0]["category"], "number", "{text} {other}");
        }
    }

    #[test]
    fn a_lone_dash_is_flagged_even_if_all_readers_agree() {
        let text = "甲—一乙——一";
        let issues = analyze(text, &[("vision", text)], &[]);
        assert_eq!(issues.len(), 1);
        assert_eq!(issues[0]["id"], "1-2-3");
        assert_eq!(issues[0]["options"], json!({"dash_check": "—"}));
    }

    #[test]
    fn model_evidence_does_not_overwrite_the_readings() {
        let score = |offset, top: &str, prob, gap| Score {
            gap,
            offset,
            prob,
            top: top.into(),
        };
        let scores = [score(0, "丁", 0.99, 10.0), score(1, "戊", 0.7, 3.0)];
        let issues = analyze(
            "甲乙丙",
            &[("tesseract", "甲乙丙"), ("detail", "甲戊丙")],
            &scores,
        );
        assert_eq!(issues.len(), 2);
        assert_eq!(issues[0]["lm"]["signal"], "context_only");
        assert_eq!(issues[0]["category"], "model");
        assert_eq!(issues[1]["lm"]["signal"], "ocr_agrees");
        assert_eq!(issues[1]["lm"]["top"], "戊");
        assert_eq!(issues[1]["options"], json!({"detail": "戊"}));
    }

    #[test]
    fn a_gap_prediction_requires_a_reading() {
        let terms = Terms::count(std::iter::empty());
        for (reading, prob, signal) in [
            ("甲丙乙", 0.8, Some("possible_gap")),
            ("甲丙乙", 0.4, Some("uncertain")),
            ("甲乙", 0.8, None),
        ] {
            let mut gap = |offset| {
                Ok(Gap {
                    offset,
                    prob,
                    top: "丙".into(),
                })
            };
            let readings = [("tesseract", "甲乙"), ("detail", reading)];
            let issues =
                analyze_page(1, &['甲', '乙'], &readings, &terms, &[], Some(&mut gap)).unwrap();
            let signals: Vec<_> = issues.iter().map(|i| i["lm"]["signal"].as_str()).collect();
            assert_eq!(signals, signal.map(Some).into_iter().collect::<Vec<_>>());
        }
    }

    #[test]
    fn pages_match_the_python_reference() {
        let cases = golden()["pages"].as_array().unwrap();
        let texts: Vec<Vec<char>> = cases
            .iter()
            .map(|case| chars(case["text"].as_str().unwrap()))
            .collect();
        let terms = Terms::count(texts.iter());
        assert_eq!(json!(terms.most_common(60)), golden()["terms"]);
        for (case, text) in cases.iter().zip(&texts) {
            let readings: Vec<(&str, &str)> = PASSES
                .iter()
                .map(|pass| (pass.0, case["readings"][pass.0].as_str().unwrap()))
                .collect();
            let scores: Vec<Score> = serde_json::from_value(case["scores"].clone()).unwrap();
            let gaps: Vec<Gap> = serde_json::from_value(case["gaps"].clone()).unwrap();
            let mut gaps = gaps.into_iter();
            let mut predict = |offset| {
                let gap = gaps.next().context("One gap too many")?;
                assert_eq!(gap.offset, offset);
                Ok(gap)
            };
            let number = case["page"].as_u64().unwrap() as usize;
            let issues =
                analyze_page(number, text, &readings, &terms, &scores, Some(&mut predict)).unwrap();
            assert!(gaps.next().is_none());
            let expected = case["issues"].as_array().unwrap();
            assert_eq!(issues.len(), expected.len(), "page {number}");
            for (mut issue, expected) in issues.into_iter().zip(expected) {
                assert_eq!(issue["box"], json!([]));
                issue.as_object_mut().unwrap().remove("box");
                assert_eq!(&issue, expected);
            }
        }
    }

    #[test]
    fn matching_blocks_follow_difflib() {
        for case in golden()["matched"].as_array().unwrap() {
            let visible = |value: &Value| -> Vec<char> {
                let text = value.as_str().unwrap().chars();
                text.filter(|c| !is_space(*c)).collect()
            };
            let found = matched_characters(&visible(&case[0]), &visible(&case[1]));
            assert_eq!(json!(found), case[2]);
        }
        assert_eq!(matched_characters(&[], &['a']), 0);
    }

    #[test]
    fn an_english_report_needs_no_model() {
        let base = pages(&[
            "The mill stood by the river.\nIt had 3.5 floors.",
            "",
            "Short",
        ]);
        let mut texts = scans(&[(
            "tesseract",
            &[
                "The mill stood by the riven.\nIt had 35 floors.",
                "",
                "Short",
            ],
        )]);
        // Readings of blank pages may be left out.
        texts.get_mut("tesseract").unwrap().remove(1);
        texts.insert("detail".into(), vec![(1, base[0].1.clone())]);
        let steps = RefCell::new(vec![]);
        let nowhere = Path::new("missing");
        let report = run(&english(), &base, &texts, nowhere, &|done, total| {
            steps.borrow_mut().push((done, total))
        })
        .unwrap();
        assert_eq!(steps.into_inner(), [(1, 3), (2, 3), (3, 3)]);
        let originals: Vec<_> = report["issues"]
            .as_array()
            .unwrap()
            .iter()
            .map(|issue| {
                (
                    issue["original"].as_str().unwrap(),
                    issue["category"].as_str().unwrap(),
                )
            })
            .collect();
        assert_eq!(originals, [("r", "single"), (".", "number")]);
        assert_eq!(report["schema"], 1);
        assert_eq!(report["epub_sha256"], BOOK);
        assert_eq!(report["pdf_sha256"], "b");
        assert_eq!(
            report["passes"],
            json!({"detail": ["tesseract", 400, 6], "tesseract": ["tesseract", 300, 3]})
        );
        let summary = &report["summary"];
        assert_eq!(summary["model"], json!({}));
        assert_eq!(summary["pages"], 3);
        assert_eq!(summary["image_pages"], json!([2]));
        assert_eq!(summary["differences"], 2);
        assert_eq!(summary["missing_readings"], json!({"3": ["detail"]}));
        assert_eq!(summary["categories"], json!({"number": 1, "single": 1}));
        assert_eq!(report["coverage"][0]["paragraphs"], 2);
        assert_eq!(report["coverage"][1]["paragraphs"], 0);
        assert_eq!(
            report["coverage"][2]["readings"],
            json!({"detail": 0, "tesseract": 5})
        );
    }

    #[test]
    fn warm_scores_make_a_chinese_report_without_loading_the_model() {
        let folder = tempfile::tempdir().unwrap();
        let mut request = json!({
            "action": "finish",
            "options": {"language": "zh-Hant", "batch": 2},
            "cache": folder.path(),
            "epubHash": BOOK,
        });
        let base = pages(&["甲乙丙"]);
        let texts = scans(&[("vision", &["甲戊丙"])]);
        let start = |request: &Value| run(request, &base, &texts, folder.path(), &|_, _| {});
        let error = start(&request).unwrap_err();
        assert!(
            format!("{error:#}").contains("Missing model file"),
            "{error:#}"
        );

        let score = Score {
            gap: 3.0,
            offset: 1,
            prob: 0.7,
            top: "戊".into(),
        };
        Scorer::new(folder.path(), folder.path(), BOOK, 2)
            .unwrap()
            .seed(1, &chars("甲乙丙"), &[score]);
        let report = start(&request).unwrap();
        assert_eq!(report["issues"][0]["lm"]["signal"], "ocr_agrees");
        let model = &report["summary"]["model"];
        assert_eq!(model["signals"], json!({"ocr_agrees": 1}));
        assert_eq!(
            (&model["batch_size"], &model["pages_scored"]),
            (&json!(2), &json!(1))
        );
        // The same scores serve the preparation, and never another batch size.
        request["action"] = json!("prepare");
        request["stage"] = json!("bert");
        assert_eq!(start(&request).unwrap(), json!({"processed": 1}));
        request["options"]["batch"] = json!(1);
        assert!(start(&request).is_err());
        request["options"]["batch"] = json!(5);
        assert!(start(&request).unwrap_err().to_string().contains("batch"));
    }

    #[test]
    fn unusable_requests_stop_before_any_result() {
        let base = pages(&["x".repeat(60).as_str()]);
        let same = scans(&[("tesseract", &[base[0].1.as_str()])]);
        let start = |request: &Value,
                     base: &[(usize, String)],
                     texts: &BTreeMap<String, Vec<(usize, String)>>| {
            run(request, base, texts, Path::new("missing"), &|_, _| {})
        };
        assert!(start(&english(), &base, &same).is_ok());
        let other = scans(&[("tesseract", &["y".repeat(60).as_str()])]);
        let error = start(&english(), &base, &other).unwrap_err().to_string();
        assert!(error.contains("does not match"), "{error}");
        assert!(start(&english(), &base, &BTreeMap::new()).is_err());
        assert!(start(&english(), &base, &scans(&[("cloud", &["x"])])).is_err());
        let twice = [base[0].clone(), base[0].clone()];
        assert!(start(&english(), &twice, &same).is_err());
        for (field, value) in [
            ("epubHash", json!("../../elsewhere")),
            ("epubHash", Value::Null),
            ("options", json!({"language": "ja"})),
            ("action", json!("prepare")),
        ] {
            let mut request = english();
            request[field] = value;
            assert!(start(&request, &base, &same).is_err(), "{field}");
        }
    }
}

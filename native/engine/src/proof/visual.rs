//! Optional image review after local OCR and BERT. PDFium stays on the
//! calling thread. Only encoded page images are sent to the bounded workers.
mod client;
mod evidence;
use crate::{hash, pdf::Pdf, progress, Pages};
use anyhow::{ensure, Context, Result};
use client::{Client, Usage};
use serde_json::{json, Value};
use std::{
    collections::BTreeMap,
    fs,
    io::{Cursor, Write},
    path::Path,
};

struct Plan<'a> {
    page: usize,
    text: &'a str,
    risk: usize,
    band: Option<(usize, usize)>,
}

fn plans<'a>(base: &'a Pages, report: &Value, all: bool) -> Vec<Plan<'a>> {
    let mut by_page: BTreeMap<usize, Vec<&Value>> = BTreeMap::new();
    for f in report["issues"].as_array().unwrap() {
        by_page
            .entry(f["page"].as_u64().unwrap() as usize)
            .or_default()
            .push(f);
    }
    let mut plans = vec![];
    for (page, text) in base {
        let items = by_page.remove(page).unwrap_or_default();
        let len = text.chars().count();
        let sparse = len < 36 || text.contains('\u{fffd}') || text.matches('|').count() >= 4;
        let mut risk = if sparse { 50 } else { 0 };
        let (mut low, mut high) = (len, 0);
        for f in &items {
            risk += match (f["lm"]["signal"].as_str(), f["category"].as_str()) {
                (_, Some("long")) | (Some("possible_gap"), _) => 20,
                (Some("context_only" | "ocr_agrees"), _) => 10,
                (_, Some("priority" | "number")) => 4,
                _ => 1,
            };
            low = low.min(f["start"].as_u64().unwrap() as usize);
            high = high.max(f["end"].as_u64().unwrap() as usize);
        }
        if risk == 0 && !all {
            continue;
        }
        let band = (!all && !sparse && len >= 160 && low <= high && high - low < len / 4)
            .then_some((low, high));
        plans.push(Plan {
            page: *page,
            text,
            risk,
            band,
        });
    }
    if !all {
        plans.sort_by_key(|p| std::cmp::Reverse(p.risk));
    }
    plans
}

// Locate horizontal lines by runs of ink. If the layout isn't separable,
// review the whole page. The crop is never used as an offset into the text.
fn band(img: &image::GrayImage, lo: usize, hi: usize, len: usize) -> Option<(u32, u32)> {
    let mut rows: Vec<(u32, u32)> = vec![];
    for (i, row) in img.rows().enumerate() {
        let y = i as u32;
        if row.filter(|p| p[0] < 155).count() < (img.width() / 75).max(3) as usize {
            continue;
        }
        match rows.last_mut() {
            Some((_, end)) if y <= *end + 3 => *end = y,
            _ => rows.push((y, y)),
        }
    }
    rows.retain(|(a, b)| b - a >= 6);
    let n = rows.len();
    if !(10..=100).contains(&n) {
        return None;
    }
    let top = rows[(lo * n / len).saturating_sub(4)].0.saturating_sub(6);
    let bottom = (rows[(hi * n / len + 4).min(n - 1)].1 + 7).min(img.height());
    (bottom - top < img.height() * 4 / 5).then_some((top, bottom))
}

type EncodedPage = (Vec<u8>, Option<(u32, u32)>);

fn image(doc: &Pdf, plan: &Plan, crop: bool) -> Result<EncodedPage> {
    let mut img = doc.gray(plan.page, 200)?;
    let area = if crop {
        plan.band
            .and_then(|(l, h)| band(&img, l, h, plan.text.chars().count()))
    } else {
        None
    };
    if let Some((a, b)) = area {
        img = image::imageops::crop_imm(&img, 0, a, img.width(), b - a).to_image();
    }
    let longest = img.width().max(img.height());
    if longest > 1760 {
        img = image::imageops::resize(
            &img,
            (img.width() * 1760 / longest).max(1),
            (img.height() * 1760 / longest).max(1),
            image::imageops::FilterType::Triangle,
        );
    }
    let mut bytes = Cursor::new(Vec::new());
    img.write_to(&mut bytes, image::ImageFormat::Png)?;
    Ok((bytes.into_inner(), area))
}

fn cached(client: &Client, dir: &Path, png: Vec<u8>, usage: &mut Usage) -> Result<(String, bool)> {
    let digest = hash(&png);
    let key = hash(format!("visual-v1:{}:{digest}", client.fingerprint).as_bytes());
    let file = dir.join(format!("{key}.json"));
    if let Ok(raw) = fs::read(&file) {
        if let Ok((id, text, checksum)) = serde_json::from_slice::<(String, String, String)>(&raw) {
            if id == key
                && hash(text.as_bytes()) == checksum
                && client::clean(&text).as_ref() == Some(&text)
            {
                return Ok((text, true));
            }
        }
    }
    let text = client.read(&png, usage)?;
    let mut tmp = tempfile::NamedTempFile::new_in(dir)?;
    tmp.write_all(&serde_json::to_vec(&(key, &text, hash(text.as_bytes())))?)?;
    tmp.persist(file)?;
    Ok((text, false))
}

fn bounded(v: &Value, k: &str, default: usize, max: usize) -> Result<usize> {
    if v[k].is_null() {
        return Ok(default);
    }
    let n = v[k].as_u64().context("無效的視覺辨識參數")? as usize;
    ensure!((1..=max).contains(&n), "視覺辨識參數超出範圍");
    Ok(n)
}

fn run(
    v: &Value,
    doc: &Pdf,
    base: &Pages,
    cache: &Path,
    scans: &BTreeMap<String, Pages>,
    report: &mut Value,
) -> Result<Value> {
    let client = Client::new(v)?;
    let limit = bounded(v, "limit", 20, 5000)?;
    let workers = bounded(v, "workers", 1, 4)?;
    ensure!(
        v["scope"].is_null() || matches!(v["scope"].as_str(), Some("smart" | "all")),
        "無效的視覺辨識範圍"
    );
    let mut plans = plans(base, report, v["scope"] == "all");
    let skipped = plans.len().saturating_sub(limit);
    plans.truncate(limit);
    let dir = cache.join("visual-v1");
    fs::create_dir_all(&dir).context("無法建立視覺快取")?;
    let mut records = vec![];
    let mut total = Usage::default();
    let (mut completed, mut hits) = (0, 0);
    let mut error = None;
    let issues = report["issues"].as_array_mut().unwrap();
    for group in plans.chunks(workers) {
        std::thread::scope(|scope| {
            let mut jobs = vec![];
            for p in group {
                let input = image(doc, p, v["crop"] == true);
                let (client, dir) = (&client, &dir);
                jobs.push((
                    p,
                    scope.spawn(move || {
                        let mut usage = Usage::default();
                        let result = input.and_then(|(png, area)| {
                            cached(client, dir, png, &mut usage)
                                .map(|(text, hit)| (text, hit, area))
                        });
                        (usage, result)
                    }),
                ));
            }
            for (p, job) in jobs {
                let (u, result) = job
                    .join()
                    .unwrap_or_else(|_| (Usage::default(), Err(anyhow::anyhow!("視覺工作中斷"))));
                total.requests += u.requests;
                total.input = total.input.saturating_add(u.input);
                total.output = total.output.saturating_add(u.output);
                total.unknown += u.unknown;
                let mut record = json!({"page":p.page,"risk":p.risk,"requests":u.requests});
                let r = result.and_then(|(text, hit, area)| {
                    hits += usize::from(hit);
                    record["cached"] = json!(hit);
                    record["cropY200dpi"] = json!(area);
                    let mut originals = Vec::new();
                    let primary: Vec<_> = p.text.chars().collect();
                    for (name, pages) in scans {
                        if let Ok(i) = pages.binary_search_by_key(&p.page, |row| row.0) {
                            let other: Vec<_> = pages[i].1.chars().collect();
                            if !other.is_empty() {
                                originals
                                    .push((name.as_str(), super::diff::compare(&primary, &other)));
                            }
                        }
                    }
                    evidence::merge(p.page, p.text, &text, area.is_some(), issues, &originals)
                });
                match r {
                    Ok(n) => {
                        record["evidence"] = json!(n);
                        completed += 1;
                    }
                    Err(e) => {
                        let message = e.to_string();
                        record["error"] = json!(message);
                        error.get_or_insert(message);
                    }
                }
                records.push(record);
                progress("visual", records.len(), plans.len());
            }
        });
    }
    let mut counts = BTreeMap::new();
    for item in issues.iter() {
        *counts
            .entry(item["page"].as_u64().unwrap())
            .or_insert(0usize) += 1;
    }
    let categories = super::tally(issues.iter().filter_map(|x| x["category"].as_str()));
    let differences = issues.len();
    report["summary"]["differences"] = json!(differences);
    report["summary"]["categories"] = categories;
    for row in report["coverage"].as_array_mut().unwrap() {
        row["differences"] = json!(counts
            .get(&row["page"].as_u64().unwrap())
            .copied()
            .unwrap_or(0));
    }
    report["visualPages"] = json!(records);
    let estimate = if total.requests == 0 {
        Some(0.)
    } else if client.provider == "novita" && total.unknown == 0 {
        Some((total.input as f64 + total.output as f64) * 0.03 / 1_000_000.)
    } else {
        None
    };
    Ok(
        json!({"provider":client.provider,"model":client.model,"remote":client.remote,
       "selected":plans.len(),"completed":completed,"failed":plans.len()-completed,"cached":hits,
       "skipped":skipped,"requests":total.requests,"inputTokens":total.input,"outputTokens":total.output,
       "unknownUsage":total.unknown,"estimatedUsd":estimate,"error":error}),
    )
}

pub(crate) fn review(
    v: &Value,
    doc: &Pdf,
    base: &Pages,
    cache: &Path,
    scans: &BTreeMap<String, Pages>,
    report: &mut Value,
) {
    if v.is_null() || v["provider"] == "off" {
        return;
    }
    let result = run(v, doc, base, cache, scans, report).unwrap_or_else(|e| {
        json!({"error":e.to_string(),
        "selected":0,"completed":0,"failed":0,"cached":0,"skipped":0,"requests":0,
        "inputTokens":0,"outputTokens":0,"unknownUsage":0,"estimatedUsd":null})
    });
    report["summary"]["visual"] = result;
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn local_defaults_and_remote_consent() {
        for provider in ["ollama", "vllm"] {
            let c = Client::new(&json!({"provider":provider})).unwrap();
            assert!(!c.remote);
            assert!(c.model.to_lowercase().contains("deepseek-ocr"));
            assert!(Client::new(&json!({"provider":provider,"endpoint":"https://example.org/chat/completions","consent":true})).is_err());
        }
        let mut v = json!({"provider":"compatible","model":"demo","endpoint":"https://example.org/v1/chat/completions"});
        assert!(Client::new(&v).is_err());
        v["consent"] = json!(true);
        assert!(Client::new(&v).unwrap().remote);
        for url in [
            "http://example.org/chat/completions",
            "http://localhost.example.org/chat/completions",
            "http://localhost@evil.test/chat/completions",
            "https://example.org/chat/completions?token=test",
            "file:///chat/completions",
        ] {
            v["endpoint"] = json!(url);
            assert!(Client::new(&v).is_err());
        }
        assert!(Client::new(&json!({"provider":"novita","apiKey":"dummy"})).is_err());
        assert!(Client::new(&json!({"provider":"ollama","model":"abc:cloud"})).is_err());
    }

    #[test]
    fn smart_ranks_sparse_and_missing_and_skips_clean() {
        let pages = vec![
            (1, "甲".repeat(180)),
            (2, "乙".repeat(220)),
            (3, String::new()),
        ];
        let report =
            json!({"issues":[{"page":2,"start":105,"end":105,"lm":{"signal":"possible_gap"}}]});
        let smart = plans(&pages, &report, false);
        assert_eq!(smart.iter().map(|p| p.page).collect::<Vec<_>>(), [3, 2]);
        assert_eq!(smart[1].band, Some((105, 105)));
        assert_eq!(plans(&pages, &report, true).len(), 3);
        assert!(bounded(&json!({"workers":5}), "workers", 1, 4).is_err());
    }

    #[test]
    fn crop_needs_separated_lines_and_unique_anchors() {
        let mut img = image::GrayImage::from_pixel(600, 800, image::Luma([255]));
        assert!(band(&img, 90, 91, 200).is_none());
        for i in 0..20 {
            for y in i * 40 + 10..i * 40 + 25 {
                for x in 20..550 {
                    img.put_pixel(x, y, image::Luma([0]));
                }
            }
        }
        let (a, b) = band(&img, 100, 101, 200).unwrap();
        assert!(a > 0 && a < 400 && b > 420 && b < 800);
        let mut items = vec![];
        let text = "前文一二三四五六七八錯甲乙丙丁戊己庚辛後文";
        assert!(evidence::merge(1, text, "只見一行", true, &mut items, &[]).is_err());
        assert!(items.is_empty());
        evidence::merge(
            1,
            text,
            "一二三四五六七八正甲乙丙丁戊己庚辛",
            true,
            &mut items,
            &[],
        )
        .unwrap();
        assert_eq!(items.len(), 1);
        assert_eq!(items[0]["start"], 10);
        assert_eq!(items[0]["candidate"], "正");
        assert_eq!(items[0]["visual"]["verdict"], "new");
    }

    #[test]
    fn independent_families_not_passes_or_language_votes() {
        let original = json!({"page":1,"start":1,"end":2,"original":"列","candidate":"烈","options":{"vision":"烈","zoom":"烈","bert":"烈","detail":"烈","tesseract":"烈"}});
        for (scan, verdict, weight) in [
            ("劇烈變化", "candidate", 3),
            ("劇列變化", "original", 1),
            ("劇裂變化", "other", 1),
        ] {
            let mut items = vec![original.clone()];
            evidence::merge(1, "劇列變化", scan, false, &mut items, &[]).unwrap();
            assert_eq!(items.len(), 1);
            assert_eq!(items[0]["visual"]["verdict"], verdict);
            assert_eq!(items[0]["visual"]["weight"], weight);
            assert_eq!(items[0]["candidate"], "烈");
        }
    }

    #[test]
    fn rejects_unrelated_pages_and_chat_loops() {
        for s in [
            "",
            "As an AI I cannot read this.",
            "抱歉，無法辨識",
            "同一句\n同一句\n同一句\n同一句",
        ] {
            assert!(client::clean(s).is_none());
        }
        assert_eq!(client::clean("# 原文\n**文字**").unwrap(), "原文\n文字");
        assert!(evidence::merge(
            1,
            "甲乙丙丁戊己庚辛壬癸甲乙丙丁戊己",
            "This is not a transcript.",
            false,
            &mut vec![],
            &[]
        )
        .is_err());
    }
}

#[cfg(test)]
#[test]
fn original_and_width_votes() {
    let mut issues = vec![
        json!({"page":1,"start":1,"end":2,"original":"乙","candidate":"丁","options":{"detail":"丁"}}),
    ];
    let tess = super::diff::compare(&['甲', '乙', '丙'], &['甲', '丁', '丙']);
    evidence::merge(
        1,
        "甲乙丙",
        "甲乙丙",
        false,
        &mut issues,
        &[("zoom", vec![]), ("vision", vec![]), ("detail", tess)],
    )
    .unwrap();
    assert_eq!(issues[0]["visual"]["weight"], 2);
    issues = vec![
        json!({"page":1,"start":1,"end":2,"original":"。","candidate":"，","options":{"detail":"，"}}),
    ];
    evidence::merge(1, "甲。丙", "甲,丙", false, &mut issues, &[]).unwrap();
    assert_eq!(issues[0]["visual"]["verdict"], "candidate");
}

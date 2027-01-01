//! Infer a table of contents from raw page text, for EPUB and PDF navigation.
//!
//! The printed contents pages are read first. Their page numbers are translated to
//! PDF pages by finding the same headings, and the printed page numbers, in the body.
//! Without usable contents pages, only numbered chapter headings are collected.
//!
//! Guarantees for callers: pages come from the input and never decrease, levels are
//! 1 or 2, and the first entry is always level 1. An empty result means no reliable
//! structure was found.

use regex::{Captures, Regex};
use std::{
    collections::{BTreeMap, HashMap, HashSet},
    sync::OnceLock,
};

#[derive(Clone, Debug, PartialEq, Eq, serde::Serialize)]
pub(crate) struct Entry {
    pub title: String,
    /// One-based PDF page number, as given in the input.
    pub page: usize,
    /// 1 is a chapter, 2 is a subsection.
    pub level: usize,
}

/// `pages` holds one-based PDF page numbers with their raw text, line breaks included.
#[cfg(test)]
fn detect(pages: &[(usize, String)]) -> Vec<Entry> {
    detect_with_sources(pages).0
}
pub(crate) fn detect_with_sources(pages: &[(usize, String)]) -> (Vec<Entry>, Vec<usize>) {
    let pages = prepare(pages);
    // Larger numbers at the end of a line are years or quantities.
    let limit = pages.last().map_or(0, |p| p.number) * 2 + 100;
    let listing = contents_pages(&pages, limit);
    let skip: HashSet<usize> = listing.iter().copied().collect();
    let found = chapters(&pages, &skip);
    let (mut entries, trusted) = resolve(&pages, &listing, &skip, limit);
    let main = |list: &[Placed]| list.iter().filter(|e| e.level == 1).count();
    if entries.is_empty() || (!trusted && main(&found) > main(&entries)) {
        entries = found;
    } else {
        patch(&mut entries, &found);
    }
    if entries.iter().all(|e| e.level != 1) {
        entries.iter_mut().for_each(|e| e.level = 1);
    }
    if let Some(first) = entries.first_mut() {
        first.level = 1;
    }
    let sources = listing.iter().map(|&i| pages[i].number).collect();
    (
        entries
            .into_iter()
            .map(|e| Entry {
                title: e.title,
                page: pages[e.page].number,
                level: e.level,
            })
            .collect(),
        sources,
    )
}

macro_rules! pattern {
    ($name:ident, $text:expr) => {
        fn $name() -> &'static Regex {
            static PATTERN: OnceLock<Regex> = OnceLock::new();
            PATTERN.get_or_init(|| Regex::new($text).expect("valid pattern"))
        }
    };
}

// ---------------------------------------------------------------- text

struct Page {
    number: usize,
    lines: Vec<String>,
}

fn prepare(pages: &[(usize, String)]) -> Vec<Page> {
    let breaks = |c: char| {
        matches!(
            c,
            '\n' | '\r' | '\u{b}' | '\u{c}' | '\u{85}' | '\u{2028}' | '\u{2029}'
        )
    };
    let mut out: Vec<Page> = pages
        .iter()
        .map(|(number, text)| Page {
            number: *number,
            lines: text
                .split(breaks)
                .map(tidy)
                .filter(|line| line.chars().any(char::is_alphanumeric))
                .collect(),
        })
        .collect();
    out.sort_by_key(|p| p.number);
    out.dedup_by_key(|p| p.number);
    out
}

fn han(c: char) -> bool {
    matches!(c, '\u{3400}'..='\u{9fff}' | '\u{f900}'..='\u{faff}' | '〇')
}

/// Normalize one line. A wide gap becomes a tab, since it can stand for a dot leader.
/// Text layers that space out every Chinese glyph are closed up again.
fn tidy(raw: &str) -> String {
    let mut chars: Vec<char> = Vec::new();
    let mut gap = 0;
    for c in raw.chars() {
        if c.is_whitespace() {
            gap += if c == '\t' { 3 } else { 1 };
            continue;
        }
        if c.is_control()
            || matches!(
                c,
                '\u{200b}'..='\u{200f}' | '\u{feff}' | '\u{ad}' | '\u{fffe}' | '\u{ffff}'
            )
        {
            continue;
        }
        if gap > 0 && !chars.is_empty() {
            chars.push(if gap > 2 { '\t' } else { ' ' });
        }
        gap = 0;
        chars.push(match c {
            '\u{ff10}'..='\u{ff19}' | '\u{ff21}'..='\u{ff3a}' | '\u{ff41}'..='\u{ff5a}' => {
                char::from_u32(c as u32 - 0xfee0).unwrap_or(c)
            }
            // Kangxi radicals that some embedded fonts report for common characters.
            '\u{2f00}' => '一',
            '\u{2f06}' => '二',
            '\u{2f0b}' => '八',
            '\u{2f17}' => '十',
            '\u{2f6c}' => '目',
            '\u{2f94}' => '言',
            '笫' => '第',
            c => c,
        });
    }
    let split = chars
        .windows(3)
        .filter(|w| han(w[0]) && w[1] == ' ' && han(w[2]))
        .count();
    let tight = chars.windows(2).filter(|w| han(w[0]) && han(w[1])).count();
    let few = chars.iter().filter(|&&c| han(c)).count() <= 3;
    if !(split >= 2 && split > tight * 2 || split >= 1 && tight == 0 && few) {
        return chars.into_iter().collect();
    }
    let solid = |c: char| han(c) || c.is_ascii_digit() || "，、：；（）《》「」『』".contains(c);
    chars
        .iter()
        .enumerate()
        .filter(|&(i, &c)| {
            let inner = c == ' ' && i > 0 && i + 1 < chars.len();
            !(inner && solid(chars[i - 1]) && solid(chars[i + 1]))
        })
        .map(|(_, &c)| c)
        .collect()
}

/// Fold the traditional forms used in headings, so OCR that mixes scripts still matches.
fn simplify(c: char) -> char {
    const PAIRS: &str = "錄录録录綠绿總总詳详簡简細细續续書书頁页圖图節节講讲課课話话單单編编冊册輯辑\
                         緒绪論论導导讀读後后記记參参獻献謝谢辭辞詞词譯译薦荐終终聲声結结語语說说説说\
                         餘余註注釋释鳴鸣徵征資资料料開开場场歷历國国學学與与為为會会發发現现來来時时\
                         對对關关東东車车長长門门問问題题義义實实體体經经濟济\
                         訂订臺台灣湾叢丛閱阅簡简對对檔档樣样從从無无戰战爭争\
                         內内紀纪創创獨独轉转訓训觀观憲宪肅肃團团紅红軍军敍叙敘叙澤泽勢势間间風风運运動动設设\
                         遺遗產产麼么麽么際际黨党敗败斷断認认識识視视當当躍跃進进權权擴扩張张鋼钢確确饑饥糧粮\
                         災灾貴贵階阶級级異异變变髙高彙汇險险驗验數数態态傳传統统種种業业線线還还\
                         點点價价專专區区劃划畫画類类標标營营應应環环養养構构處处兩两華华機机劉刘孫孙蔣蒋";
    static TABLE: OnceLock<HashMap<char, char>> = OnceLock::new();
    let table = TABLE.get_or_init(|| {
        let chars: Vec<char> = PAIRS.chars().collect();
        chars.chunks_exact(2).map(|p| (p[0], p[1])).collect()
    });
    table.get(&c).copied().unwrap_or(c)
}

/// Only letters and digits count when headings are compared.
pub(crate) fn key(text: &str) -> Vec<char> {
    text.chars()
        .filter(|c| c.is_alphanumeric())
        .flat_map(char::to_lowercase)
        .map(simplify)
        .collect()
}

/// Clean a title for display, without leaders, bullets and repeated spaces.
fn polish(text: &str) -> String {
    let text = text.split_whitespace().collect::<Vec<_>>().join(" ");
    text.trim_matches(|c: char| {
        c.is_whitespace() || ".·•․‥…⋯・‧∙●○■□◆◇_＿-–—―─━~～:：;；,，、/／|｜*＊".contains(c)
    })
    .chars()
    .take(200)
    .collect()
}

#[derive(Clone, Debug, Default)]
struct Word {
    chars: Vec<char>,
    mask: u64,
}
impl Word {
    fn new(text: &str) -> Self {
        let chars = key(text);
        let mask = chars
            .iter()
            .fold(0, |mask, &c| mask | (1u64 << (c as u32 % 61)));
        Self { chars, mask }
    }
}

/// 1 for equal text, less for a few misread characters, otherwise 0.
/// One edit is allowed for every `slack` characters.
fn similar(a: &Word, b: &Word, slack: usize) -> f64 {
    let long = a.chars.len().max(b.chars.len());
    if a.chars.is_empty() || b.chars.is_empty() {
        return 0.0;
    }
    if a.chars == b.chars {
        return 1.0;
    }
    let allowed = long / slack;
    if allowed == 0
        || a.chars.len().abs_diff(b.chars.len()) > allowed
        || (a.mask & !b.mask).count_ones() as usize > allowed
        || (b.mask & !a.mask).count_ones() as usize > allowed
    {
        return 0.0;
    }
    let edits = distance(&a.chars, &b.chars);
    if edits > allowed {
        0.0
    } else {
        1.0 - edits as f64 / long as f64
    }
}

fn distance(a: &[char], b: &[char]) -> usize {
    let mut row: Vec<usize> = (0..=b.len()).collect();
    for (i, x) in a.iter().enumerate() {
        let mut corner = row[0];
        row[0] = i + 1;
        for (j, y) in b.iter().enumerate() {
            let change = corner + usize::from(x != y);
            corner = row[j + 1];
            row[j + 1] = change.min(corner + 1).min(row[j] + 1);
        }
    }
    row[b.len()]
}

// ------------------------------------------------------------- numbers

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Folio {
    Arabic(usize),
    Roman(usize),
}
impl Folio {
    fn value(self) -> usize {
        match self {
            Folio::Arabic(n) | Folio::Roman(n) => n,
        }
    }
}

fn digits(text: &str) -> String {
    text.chars()
        .filter(|c| !c.is_whitespace())
        .map(|c| match c {
            'O' | 'o' => '0',
            'l' | 'I' | '|' => '1',
            c => c,
        })
        .collect()
}

fn arabic(text: &str) -> Option<usize> {
    let text = digits(text);
    if text.len() > 4 || !text.bytes().all(|b| b.is_ascii_digit()) {
        return None;
    }
    text.parse().ok().filter(|&n| n > 0)
}

fn chinese(text: &str) -> Option<usize> {
    let (mut total, mut plain, mut digit, mut scaled) = (0usize, 0usize, None, false);
    for c in text.chars().filter(|c| !c.is_whitespace()) {
        let value = match c {
            '零' | '〇' | '○' => 0,
            // OCR often reads 一 as a dash.
            '一' | '壹' | '—' | '–' | '-' | '－' | 'ー' => 1,
            '二' | '貳' | '贰' | '两' | '兩' => 2,
            '三' | '參' | '叁' => 3,
            '四' | '肆' => 4,
            '五' | '伍' => 5,
            '六' | '陸' | '陆' => 6,
            '七' | '柒' => 7,
            '八' | '捌' => 8,
            '九' | '玖' => 9,
            '十' | '拾' | '百' | '千' | '廿' | '卅' => {
                total += match c {
                    '廿' => 20,
                    '卅' => 30,
                    _ => {
                        let scale = match c {
                            '百' => 100,
                            '千' => 1000,
                            _ => 10,
                        };
                        digit.unwrap_or(1usize).max(1) * scale
                    }
                };
                digit = None;
                scaled = true;
                continue;
            }
            _ => return None,
        };
        plain = plain.checked_mul(10)?.checked_add(value)?;
        digit = Some(value);
    }
    let value = if scaled {
        total + digit.unwrap_or(0)
    } else {
        plain
    };
    (1..=9999).contains(&value).then_some(value)
}

fn roman(text: &str) -> Option<usize> {
    const STEPS: [(usize, &str); 9] = [
        (100, "c"),
        (90, "xc"),
        (50, "l"),
        (40, "xl"),
        (10, "x"),
        (9, "ix"),
        (5, "v"),
        (4, "iv"),
        (1, "i"),
    ];
    let text = text.to_ascii_lowercase();
    let (mut value, mut rest) = (0, text.as_str());
    for (step, sign) in STEPS {
        while let Some(tail) = rest.strip_prefix(sign) {
            value += step;
            rest = tail;
        }
    }
    // Spell the value again. This rejects words made of the same letters.
    let (mut spelled, mut left) = (String::new(), value);
    for (step, sign) in STEPS {
        while left >= step {
            spelled.push_str(sign);
            left -= step;
        }
    }
    (rest.is_empty() && (1..=150).contains(&value) && spelled == text).then_some(value)
}

pattern!(
    pure_pattern,
    r"^[(（\[［\-–—·.\s~]*(?:[pP]{1,2}\.?\s*|第\s*)?([0-9]{1,4}|[ivxlc]{1,7}|[IVXLC]{1,7})\s*[頁页]?[)）\]］\-–—·.\s~]*$"
);
/// A line that holds nothing but a page number.
fn pure(line: &str) -> Option<Folio> {
    let found = pure_pattern().captures(line)?;
    let token = &found[1];
    if token.starts_with(|c: char| c.is_ascii_digit()) {
        arabic(token).map(Folio::Arabic)
    } else {
        roman(token).map(Folio::Roman)
    }
}

// ------------------------------------------------------------ headings

#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
enum Kind {
    Part,
    Chapter,
    Section,
    /// `1 Title`
    Digit,
    /// `一、標題`
    Han,
    /// `壹、標題`
    Formal,
    /// Front and back matter.
    Special,
    Plain,
}

#[derive(Clone, Debug)]
struct Head {
    kind: Kind,
    ord: Option<usize>,
    title: String,
    /// Title without its number.
    rest: String,
    /// The number is followed by a separator or by nothing.
    open: bool,
}

pattern!(
    unit_pattern,
    r"^第\s*([0-9OolI]{1,3}|[0-9](?:\s[0-9]){1,2}|[一二三四五六七八九十百千零〇○廿卅两兩壹貳贰參叁肆伍陸陆柒捌玖拾\s—–\-－ー]{1,9})\s*(部分|單元|单元|章|草|童|回|講|讲|課|课|話|话|篇|部|編|编|卷|冊|册|集|輯|辑|節|节)"
);
pattern!(
    volume_pattern,
    r"^(?:([上中下])\s?[篇卷編编部冊册集]|[卷輯辑]\s?([0-9]{1,3}|[一二三四五六七八九十]{1,4}))"
);
pattern!(
    named_pattern,
    r"(?i)^(chapter|chap\.?|lesson|unit|lecture|part|book|volume|vol\.?|section|§)\s*([0-9]{1,3}(?:\.[0-9]{1,2})*|[ivxlc]{1,8}|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|twenty|(?-i:[A-H]))(?:\b|$)"
);
pattern!(
    dotted_pattern,
    r"^([0-9]{1,2})[.．]([0-9]{1,2})((?:[.．][0-9]{1,2})*)(?:[^0-9]|$)"
);
pattern!(
    nested_pattern,
    r"^[(（]\s*([0-9]{1,2}|[一二三四五六七八九十]{1,3})\s*[)）]"
);
pattern!(
    digit_pattern,
    r"^([0-9]{1,3})(?:\s*[.．、:：)）]\s*|\s+)([^0-9\s].*)$"
);
pattern!(
    han_pattern,
    r"^([一二三四五六七八九十]{1,3})(?:\s*[、.．,，:：]\s*|\s+)(\S.*)$"
);
pattern!(
    formal_pattern,
    r"^([壹貳贰參叁肆伍陸陆柒捌玖拾]{1,3})(?:\s*[、.．,，:：]\s*|\s+)(\S.*)$"
);
// Matched against simplified text.
pattern!(
    special_han,
    r"^(?:(?:推荐|总|自|代|译|译者|原|原著|作者|编者|主编|中文版|中译本|新版|再版|重版|修订版|增订版|初版|第[一二三四五六]版|繁体版|简体版|台湾版|丛书)?序[言文章论曲幕]?|(?:译者|作者|编者|出版者|编辑|再版|新版|修订版|初版|中文版)?(?:前言|引言|导言|后记|弁言|小引)|导论|导读|绪论|绪言|绪章|楔子|引子|凡例|例言|尾声|终章|跋|结语|结论|余论|附录|附表|附图|(?:主要)?参考(?:文献|书目|资料)|征引书目|引用书目|推荐阅读|延伸阅读|(?:人名|名词)?索引|致谢|谢辞|谢词|鸣谢|大事记|(?:大事)?年表|注释|注解|尾注|出版说明|编辑说明|作者简介|译名对照表)(?:$|[\s:：/／|（(《「—–\-·.]|[一二三四五六七八九十0-9a-zA-Z]{1,3}(?:$|[\s:：/／]))"
);
pattern!(
    special_latin,
    r"(?i)^(?:(?:author|translator|editor|publisher)['’]?s?['’]?\s+)?(?:preface|foreword|prologue|epilogue|introduction|conclusions?|afterword|postscript|acknowledge?ments?|appendix|appendices|bibliography|references|works cited|index|notes|endnotes|glossary|dedication|abbreviations|chronology|further reading|about the (?:authors?|editors?)|list of (?:figures|tables|maps|illustrations|plates|contributors)|contributors)(?:$|\s*[:.—–\-/|(]|\s+(?-i:[A-Z0-9]{1,3})(?:$|[\s:.])|\s+to\s+the\b)"
);

fn after<'a>(line: &'a str, found: &Captures<'_>, group: usize) -> &'a str {
    &line[found.get(group).map_or(0, |m| m.end())..]
}

fn head(line: &str) -> Head {
    let line = line.trim();
    let make = |kind: Kind, ord: Option<usize>, rest: &str| Head {
        kind,
        ord,
        title: polish(line),
        rest: polish(rest),
        open: !rest.chars().next().is_some_and(char::is_alphanumeric),
    };
    if let Some(found) = unit_pattern().captures(line) {
        let (number, unit) = (&found[1], &found[2]);
        let latin = number.starts_with(|c: char| c.is_ascii_alphanumeric());
        let ord = if latin {
            arabic(number)
        } else {
            chinese(number)
        };
        let mut out = make(
            match unit {
                "章" | "草" | "童" | "回" | "講" | "讲" | "課" | "课" | "話" | "话" | "單元"
                | "单元" => Kind::Chapter,
                "節" | "节" => Kind::Section,
                _ => Kind::Part,
            },
            ord,
            after(line, &found, 0),
        );
        // 草 and 童 are misread 章, but only as a label of their own.
        let misread = matches!(unit, "草" | "童");
        // Ordinary words that merely start like a label, such as 第一回合.
        let word = [
            "合", "節", "节", "門", "门", "隊", "队", "電影", "电影", "團", "团", "堂", "章",
        ]
        .iter()
        .any(|w| after(line, &found, 0).starts_with(*w));
        if ord.is_some() && !word && (out.open || !misread) {
            let number: String = if latin {
                digits(number)
            } else {
                number
                    .chars()
                    .filter(|c| !c.is_whitespace())
                    .map(|c| {
                        if "—–-－ー".contains(c) {
                            '一'
                        } else {
                            c
                        }
                    })
                    .collect()
            };
            let label = format!("第{number}{}", if misread { "章" } else { unit });
            let rest = after(line, &found, 0).trim_start();
            let tight = rest.starts_with([':', '：', '、', '.', '．', '，', ',']);
            out.title = polish(&if tight {
                format!("{label}{rest}")
            } else {
                format!("{label} {rest}")
            });
            return out;
        }
    }
    if let Some(found) = volume_pattern().captures(line) {
        let ord = match found.get(1).map(|m| m.as_str()) {
            Some("上") => Some(1),
            Some("中") => Some(2),
            Some(_) => Some(3),
            None => {
                let number = found.get(2).map_or("", |m| m.as_str());
                arabic(number).or_else(|| chinese(number))
            }
        };
        let out = make(Kind::Part, ord, after(line, &found, 0));
        if out.open {
            return out;
        }
    }
    if let Some(found) = named_pattern().captures(line) {
        let name = found[1].to_ascii_lowercase();
        let kind = match name.trim_end_matches('.') {
            "section" | "§" => Kind::Section,
            "part" | "book" | "volume" | "vol" => Kind::Part,
            _ => Kind::Chapter,
        };
        if let Some(ord) = name_number(&found[2]) {
            return make(kind, Some(ord), after(line, &found, 2));
        }
    }
    if let Some(found) = dotted_pattern().captures(line) {
        let ord = found[0]
            .split(['.', '．'])
            .filter_map(|n| {
                n.trim_end_matches(|c: char| !c.is_ascii_digit())
                    .parse()
                    .ok()
            })
            .fold(0usize, |sum, n: usize| {
                sum.saturating_mul(100).saturating_add(n)
            });
        return make(Kind::Section, Some(ord), after(line, &found, 3));
    }
    if let Some(found) = nested_pattern().captures(line) {
        let ord = arabic(&found[1]).or_else(|| chinese(&found[1]));
        return make(Kind::Section, ord, after(line, &found, 0));
    }
    if let Some(found) = digit_pattern().captures(line) {
        // 20 世紀 and 30 年 are quantities.
        if !found[2].starts_with(['世', '年', '月', '日', '個', '个', '歲', '岁', '%']) {
            return make(Kind::Digit, arabic(&found[1]), &found[2]);
        }
    }
    if let Some(found) = han_pattern().captures(line) {
        return make(Kind::Han, chinese(&found[1]), &found[2]);
    }
    if let Some(found) = formal_pattern().captures(line) {
        return make(Kind::Formal, chinese(&found[1]), &found[2]);
    }
    let plain: String = line.chars().map(simplify).collect();
    if special_han().is_match(&plain) || special_latin().is_match(&plain) {
        return make(Kind::Special, None, line);
    }
    make(Kind::Plain, None, line)
}

fn name_number(token: &str) -> Option<usize> {
    const WORDS: [&str; 20] = [
        "one",
        "two",
        "three",
        "four",
        "five",
        "six",
        "seven",
        "eight",
        "nine",
        "ten",
        "eleven",
        "twelve",
        "thirteen",
        "fourteen",
        "fifteen",
        "sixteen",
        "seventeen",
        "eighteen",
        "nineteen",
        "twenty",
    ];
    if token.starts_with(|c: char| c.is_ascii_digit()) {
        return token.split('.').try_fold(0usize, |sum, n| {
            Some(sum.saturating_mul(100).saturating_add(n.parse().ok()?))
        });
    }
    if let [letter @ b'A'..=b'H'] = token.as_bytes() {
        return Some(usize::from(letter - b'A') + 1);
    }
    if token == "l" {
        return Some(1);
    }
    let lower = token.to_ascii_lowercase();
    WORDS
        .iter()
        .position(|w| *w == lower)
        .map(|i| i + 1)
        .or_else(|| roman(&lower))
}

fn bare(title: &str) -> bool {
    let head = head(title);
    head.rest.is_empty() && matches!(head.kind, Kind::Part | Kind::Chapter | Kind::Section)
}

/// Running text rather than a heading.
fn prose(line: &str) -> bool {
    let count = line.chars().count();
    line.contains(['。', '；'])
        || line.ends_with(['，', '、'])
        || count > 100
        || (count > 45 && line.chars().any(han))
}

// ------------------------------------------------------ contents lines

pattern!(
    trailing_pattern,
    r#"^(.*?)([\s.·•․‥…⋯・‧∙●○■□◆◇。,，、_＿\-–—―─━~～:：;；'`´"*＊°|｜/／\\]*)([(（\[［〔【<〈]?)\s*(?:[pP]{1,2}\.?\s*|第\s*)?([0-9]{1,4}|[0-9OolI|]{1,4}|[ivxlc]{1,7}|[IVXLC]{1,7}|[一二三四五六七八九十百〇○零廿卅]{1,5})\s*[頁页]?\s*[)）\]］〕】>〉]?[\s.·…。,]*$"#
);
pattern!(
    leading_pattern,
    r"^[(（\[［]?(?:[pP]{1,2}\.?\s*)?([0-9]{1,4})(?:\s*[頁页])?[)）\]］]?(\s*[/／|｜—–_]+\s*|\s+|[.·…]{2,}\s*|)(\S.*)$"
);
// Tesseract reads a dot leader as a mix of dots and round letters.
pattern!(
    noise_pattern,
    r"(?:[.·•․‥…⋯・‧_]\s?){3,}[ceosuanrmCEOS.,·\s'\-~_*]{0,16}$|\s[ceosCEOS.,·]{6,}$"
);
pattern!(
    label_pattern,
    r"(?i)^(?:chapter|chap|part|section|book|appendix|lesson|unit|lecture|volume|vol|no|附[錄录]|卷|第)\.?$"
);
// The next four are matched against `key` text.
pattern!(
    contents_latin,
    r"^(?:[0-9]{1,3}|[ivxlc]{1,5})?(?:brief|detailed|expanded|tableof)?contents(?:inbrief|indetail|continued)?(?:[0-9]{1,3}|[ivxlc]{1,5})?$"
);
pattern!(
    contents_han,
    r"^(?:[0-9]{1,3}|[ivxlc]{1,5}|contents)?(?:本书|全书|总|详细|简明|简|细|正文)?(?:[目日][录绿次]|详目|简目|细目|总目)(?:续|页|contents|tableofcontents)?(?:[0-9]{1,3}|[ivxlc]{1,5})?$"
);
pattern!(contents_loose, r"^.{1,18}[^图表书]目[录次]$");
pattern!(
    figures_pattern,
    r"^(?:.{0,4}[图表]{1,2}.{0,2}目[录次]|listof(?:figures|tables|maps|illustrations|plates|boxes))$"
);
// A second entry on the same line, from two columns or run-in contents.
pattern!(
    second_pattern,
    r"[0-9](?:\s*[)）])?\s+(第\s*[0-9一二三四五六七八九十百]{1,5}\s*[章節节回篇部講讲課课編编卷]|(?:Chapter|CHAPTER|Part|PART)\s+[0-9IVX]+)"
);

#[derive(Clone, Debug)]
struct Tail {
    title: String,
    folio: Folio,
    /// A leader, wide gap, slash or bracket sets the number apart.
    strong: bool,
}

/// `Title ..... 12`
fn tail(line: &str) -> Option<Tail> {
    let found = trailing_pattern().captures(line)?;
    let (mut title, leader, bracket, token) = (&found[1], &found[2], &found[3], &found[4]);
    let weight: usize = leader
        .chars()
        .map(|c| match c {
            '…' | '⋯' | '‥' | '\t' | '/' | '／' | '|' | '｜' => 2,
            ' ' | ',' | '，' | '、' | ':' | '：' | ';' | '；' | '\'' | '`' | '´' | '"' => 0,
            _ => 1,
        })
        .sum();
    let mut strong = weight >= 2 || !bracket.is_empty();
    if let Some(noise) = noise_pattern().find(title) {
        title = &title[..noise.start()];
        strong = true;
    }
    let joined = leader.is_empty() && bracket.is_empty();
    let folio = if token.bytes().all(|b| b.is_ascii_digit()) {
        let closed = |c: char| han(c) || "》」』）】〉？！".contains(c);
        if joined && !title.chars().next_back().is_some_and(closed) {
            return None;
        }
        Folio::Arabic(arabic(token)?)
    } else if token.chars().all(|c| "0123456789OolI|".contains(c))
        && (token.contains(|c: char| c.is_ascii_digit()) || token.starts_with(['l', 'O', 'o', '|']))
    {
        if !strong {
            return None;
        }
        Folio::Arabic(arabic(token)?)
    } else if token.is_ascii() {
        // Louis XIV and World War II are names, not page numbers.
        if joined || (!strong && token.contains(|c: char| c.is_ascii_uppercase())) {
            return None;
        }
        Folio::Roman(roman(token)?)
    } else {
        if !strong {
            return None;
        }
        Folio::Arabic(chinese(token)?)
    };
    let title = polish(title);
    if title.is_empty()
        || (!strong && !title.chars().any(char::is_alphabetic))
        || (!strong && label_pattern().is_match(&title))
    {
        return None;
    }
    Some(Tail {
        title,
        folio,
        strong,
    })
}

/// `012 Title`
fn lead(line: &str) -> Option<Tail> {
    let found = leading_pattern().captures(line)?;
    let first = found[3].chars().next()?;
    if !(first.is_alphabetic() || "「『《〈“\"‘'（(【".contains(first))
        || (found[2].is_empty() && !han(first))
        || "年月日世個个歲岁".contains(first)
    {
        return None;
    }
    Some(Tail {
        title: polish(&found[3]),
        folio: Folio::Arabic(arabic(&found[1])?),
        strong: false,
    })
}

fn rising(values: &[usize]) -> bool {
    let steps = values.len().saturating_sub(1);
    let up = values.windows(2).filter(|w| w[0] <= w[1]).count();
    steps > 0 && up * 5 >= steps * 4 && values.first() < values.last()
}

fn unfold(lines: &[String]) -> Vec<String> {
    let parts: Vec<Vec<String>> = lines
        .iter()
        .map(|line| {
            let mut cuts = vec![0];
            cuts.extend(
                second_pattern()
                    .captures_iter(line)
                    .filter_map(|found| found.get(1))
                    .map(|m| m.start())
                    .filter(|&at| line[..at].chars().any(char::is_alphabetic)),
            );
            cuts.push(line.len());
            cuts.windows(2)
                .map(|w| line[w[0]..w[1]].trim().to_owned())
                .filter(|s| !s.is_empty())
                .collect()
        })
        .collect();
    let deepest = parts.iter().map(Vec::len).max().unwrap_or(0);
    if deepest < 2 {
        return lines.to_vec();
    }
    let drops = |lines: &[String]| {
        let values: Vec<usize> = lines
            .iter()
            .filter_map(|l| tail(l))
            .map(|t| t.folio.value())
            .collect();
        values.windows(2).filter(|w| w[0] > w[1]).count()
    };
    let rows: Vec<String> = parts.iter().flatten().cloned().collect();
    let columns: Vec<String> = (0..deepest)
        .flat_map(|column| parts.iter().filter_map(move |p| p.get(column).cloned()))
        .collect();
    if drops(&columns) < drops(&rows) {
        columns
    } else {
        rows
    }
}

#[derive(Debug)]
enum Row {
    Heading,
    Title(String),
    Tagged(String, Folio),
    Number(Folio),
}

/// What a page looks like when it is read as a contents page.
#[derive(Debug, Default)]
struct Look {
    rows: Vec<Row>,
    heading: bool,
    exact: bool,
    figures: bool,
    rising: bool,
    titles: usize,
    tagged: usize,
    numbers: usize,
    strong: usize,
    marks: usize,
    short: usize,
    prose: usize,
}
impl Look {
    fn total(&self) -> usize {
        self.titles + self.tagged + self.numbers
    }
    fn listed(&self) -> usize {
        self.tagged + self.numbers.min(self.titles)
    }
    fn opens(&self) -> bool {
        let total = self.total();
        self.heading
            && ((self.listed() >= 2 && self.prose * 3 <= total)
                || (self.marks >= 3 && self.prose * 4 <= total)
                || (self.exact && total >= 3 && self.prose == 0 && self.short * 10 >= total * 8))
    }
    /// `loose` applies after a page of contents without page numbers.
    fn continues(&self, loose: bool) -> bool {
        let total = self.total();
        let listed = self.listed();
        ((listed >= 2 || self.strong >= 1) && listed * 10 >= total * 4 && self.prose * 4 <= total)
            || (loose
                && self.marks >= 3
                && self.marks * 10 >= total * 3
                && self.prose == 0
                && self.short * 10 >= total * 8)
    }
    /// Contents whose heading was lost, usually because it is decorated.
    fn dense(&self) -> bool {
        self.tagged >= 5
            && self.tagged * 10 >= self.total() * 6
            && self.prose * 5 <= self.total()
            && self.rising
            && (self.strong * 2 >= self.tagged || self.marks >= 3)
    }
}

fn contents_heading(name: &str) -> bool {
    contents_latin().is_match(name) || contents_han().is_match(name)
}

fn look(page: &Page, limit: usize) -> Look {
    let lines = unfold(&page.lines);
    let fits = |t: &Tail| t.folio.value() <= limit;
    let mut out = Look::default();
    let mut rows: Vec<Row> = Vec::with_capacity(lines.len());
    while rows.len() < lines.len() {
        let index = rows.len();
        let line = &lines[index];
        let name: String = key(line).into_iter().collect();
        if contents_heading(&name) {
            (out.heading, out.exact) = (true, true);
            rows.push(Row::Heading);
            continue;
        }
        let broken = matches!(name.as_str(), "目" | "日")
            && lines
                .get(index + 1)
                .is_some_and(|next| matches!(key(next).as_slice(), ['录' | '次']));
        if broken {
            (out.heading, out.exact) = (true, true);
            rows.extend([Row::Heading, Row::Heading]);
            continue;
        }
        if matches!(
            name.as_str(),
            "页" | "页码" | "页次" | "page" | "pages" | "pageno"
        ) {
            rows.push(Row::Heading);
            continue;
        }
        let tagged = tail(line).filter(fits);
        if index < 4 && tagged.is_none() && contents_loose().is_match(&name) {
            out.heading = true;
            rows.push(Row::Heading);
            continue;
        }
        out.figures |= index < 3 && figures_pattern().is_match(&name);
        rows.push(if let Some(folio) = pure(line) {
            Row::Number(folio)
        } else if let Some(tagged) = tagged {
            out.strong += usize::from(tagged.strong);
            Row::Tagged(tagged.title, tagged.folio)
        } else {
            Row::Title(polish(line))
        });
    }
    out.figures &= !out.exact;
    // Some books print the page number in front of the title.
    let leads: Vec<Option<Tail>> = rows
        .iter()
        .zip(&lines)
        .map(|(row, line)| match row {
            Row::Title(_) | Row::Tagged(..) => lead(line).filter(fits),
            _ => None,
        })
        .collect();
    let values: Vec<usize> = leads.iter().flatten().map(|t| t.folio.value()).collect();
    let tagged = rows.iter().filter(|r| matches!(r, Row::Tagged(..))).count();
    if values.len() >= 3 && values.len() > tagged && rising(&values) {
        let count = values.len();
        let span = values[count - 1].saturating_sub(values[0]);
        let padded = lines
            .iter()
            .zip(&leads)
            .filter(|(line, lead)| lead.is_some() && line.starts_with('0'))
            .count();
        let marked = leads
            .iter()
            .flatten()
            .filter(|t| {
                matches!(
                    head(&t.title).kind,
                    Kind::Part | Kind::Chapter | Kind::Special
                )
            })
            .count();
        // Consecutive numbers count the chapters, they are not pages.
        if (padded * 2 >= count && span >= count) || marked * 2 >= count || span >= count * 3 {
            for (row, lead) in rows.iter_mut().zip(leads) {
                if let Some(lead) = lead {
                    *row = Row::Tagged(lead.title, lead.folio);
                }
            }
        }
    }
    let mut pages = Vec::new();
    for row in &rows {
        let title = match row {
            Row::Heading => continue,
            Row::Number(_) => {
                out.numbers += 1;
                continue;
            }
            Row::Tagged(title, folio) => {
                out.tagged += 1;
                if let Folio::Arabic(n) = folio {
                    pages.push(*n);
                }
                title
            }
            Row::Title(title) => {
                out.titles += 1;
                let most = if title.chars().any(han) { 30 } else { 70 };
                if prose(title) {
                    out.prose += 1;
                } else if title.chars().count() <= most {
                    out.short += 1;
                }
                title
            }
        };
        out.marks += usize::from(!matches!(head(title).kind, Kind::Plain | Kind::Special));
    }
    out.rising = rising(&pages);
    out.rows = rows;
    out
}

fn contents_pages(pages: &[Page], limit: usize) -> Vec<usize> {
    let front = pages.len().min((pages.len() * 35 / 100).max(40));
    let looks: Vec<Look> = pages[..front].iter().map(|p| look(p, limit)).collect();
    let scan = |starts: fn(&Look) -> bool| {
        let mut found: Vec<usize> = Vec::new();
        // While a block is open, whether it lacks page numbers.
        let mut open: Option<bool> = None;
        for (i, look) in looks.iter().enumerate() {
            let continues = move |look: &Look| open.is_some_and(|loose| look.continues(loose));
            // Textbooks repeat a small contents list at the start of every chapter.
            let apart = found.last().is_some_and(|&last: &usize| i - last > 6);
            if look.figures {
                open = None;
            } else if (starts(look) && !apart) || continues(look) {
                found.push(i);
                open = Some(look.listed() < 2);
            } else if !(look.rows.is_empty() && looks.get(i + 1).is_some_and(continues)) {
                open = None;
            }
        }
        found
    };
    let mut found = scan(Look::opens);
    if found.is_empty() {
        found = scan(Look::dense);
    }
    if found.is_empty() {
        // A few books print the contents last. Ask for clear evidence there.
        for (i, page) in pages.iter().enumerate().skip(front) {
            let next = found.last().is_some_and(|&last| last + 1 == i);
            let headed = page
                .lines
                .iter()
                .take(4)
                .any(|l| contents_heading(&key(l).into_iter().collect::<String>()));
            if !(next || found.is_empty() && headed) {
                continue;
            }
            let look = look(page, limit);
            if !look.figures
                && ((headed && look.opens() && look.listed() >= 4)
                    || (next && look.continues(false)))
            {
                found.push(i);
            }
        }
    }
    found
}

// ---------------------------------------------------- contents entries

type Listed = (String, Option<Folio>);

fn gather(looks: &[Look]) -> Vec<Listed> {
    let mut seen: HashMap<Vec<char>, usize> = HashMap::new();
    for look in looks {
        let names: HashSet<Vec<char>> = look
            .rows
            .iter()
            .filter_map(|row| match row {
                Row::Title(title) => Some(key(title)),
                _ => None,
            })
            .collect();
        for name in names {
            *seen.entry(name).or_insert(0) += 1;
        }
    }
    let mut flat = Vec::new();
    for look in looks {
        let rows: Vec<&Row> = look
            .rows
            .iter()
            .filter(|row| match row {
                Row::Heading => false,
                // The book title repeats at the top of every contents page.
                Row::Title(title) => {
                    seen.get(&key(title)).copied().unwrap_or(0) < 2
                        || head(title).kind != Kind::Plain
                }
                _ => true,
            })
            .collect();
        flat.extend(pair(rows));
    }
    merge(flat)
}

/// Give every title its page number when OCR put the numbers on lines of their own.
fn pair(mut rows: Vec<&Row>) -> Vec<Listed> {
    let count = |rows: &[&Row], want: fn(&Row) -> bool| rows.iter().filter(|r| want(r)).count();
    let numbers = count(&rows, |r| matches!(r, Row::Number(_)));
    let titles = count(&rows, |r| matches!(r, Row::Title(_)));
    let tagged = count(&rows, |r| matches!(r, Row::Tagged(..)));
    let starts = matches!(rows.first(), Some(Row::Number(_)));
    let ends = matches!(rows.last(), Some(Row::Number(_)));
    if tagged == 0 && numbers >= 2 && numbers == titles {
        if starts && !ends {
            let folios = rows.iter().filter_map(|r| match r {
                Row::Number(folio) => Some(*folio),
                _ => None,
            });
            let names = rows.iter().filter_map(|r| match r {
                Row::Title(title) => Some(title.clone()),
                _ => None,
            });
            return names.zip(folios.map(Some)).collect();
        }
    } else if numbers < 3 || tagged >= numbers {
        // The page number of the contents page itself.
        if ends {
            rows.pop();
        }
        if starts && !rows.is_empty() {
            rows.remove(0);
        }
    } else if numbers == titles + 1 {
        let values: Vec<Folio> = rows
            .iter()
            .filter_map(|r| match r {
                Row::Number(folio) => Some(*folio),
                _ => None,
            })
            .collect();
        let odd = match (values[numbers - 2], values[numbers - 1]) {
            (Folio::Arabic(a), Folio::Arabic(b)) => b < a,
            (Folio::Roman(_), Folio::Arabic(_)) => false,
            _ => true,
        };
        if starts && !(ends && odd) {
            rows.remove(0);
        } else if ends {
            rows.pop();
        }
    }
    let mut out: Vec<Listed> = Vec::new();
    let mut waiting: Vec<usize> = Vec::new();
    let mut at = 0;
    while let Some(row) = rows.get(at) {
        match row {
            Row::Heading => {}
            Row::Title(title) => {
                waiting.push(out.len());
                out.push((title.clone(), None));
            }
            Row::Tagged(title, folio) => {
                waiting.clear();
                out.push((title.clone(), Some(*folio)));
            }
            Row::Number(_) => {
                let mut run = Vec::new();
                while let Some(Row::Number(folio)) = rows.get(at) {
                    run.push(*folio);
                    at += 1;
                }
                assign(&mut out, &waiting, &run);
                waiting.clear();
                continue;
            }
        }
        at += 1;
    }
    out
}

fn assign(out: &mut [Listed], waiting: &[usize], run: &[Folio]) {
    let owners: Vec<usize> = if run.len() == 1 {
        waiting.last().copied().into_iter().collect()
    } else if run.len() == waiting.len() || run.len() == waiting.len() + 1 {
        waiting.to_vec()
    } else {
        // A label on its own line and a part title usually have no number.
        let owners: Vec<usize> = waiting
            .iter()
            .copied()
            .filter(|&i| !bare(&out[i].0) && head(&out[i].0).kind != Kind::Part)
            .collect();
        if owners.len() != run.len() {
            return;
        }
        owners
    };
    for (owner, folio) in owners.into_iter().zip(run) {
        out[owner].1 = Some(*folio);
    }
}

/// Join titles that were broken over two lines.
fn merge(list: Vec<Listed>) -> Vec<Listed> {
    let mut out: Vec<Listed> = Vec::new();
    let mut pending: Option<String> = None;
    for (mut title, folio) in list {
        if let Some(start) = pending.take() {
            let wide = if start.chars().any(han) { 14 } else { 36 };
            let label = bare(&start);
            let joins = match head(&title).kind {
                Kind::Plain => label || (folio.is_some() && start.chars().count() >= wide),
                Kind::Special => label,
                _ => false,
            };
            if joins {
                let solid = !label
                    && start.chars().next_back().is_some_and(han)
                    && title.chars().next().is_some_and(han);
                title = format!("{start}{}{title}", if solid { "" } else { " " });
            } else {
                out.push((start, None));
            }
        }
        if folio.is_some() {
            out.push((title, folio));
        } else {
            pending = Some(title);
        }
    }
    out.extend(pending.map(|title| (title, None)));
    out
}

#[derive(Clone, Debug)]
struct Item {
    title: String,
    kind: Kind,
    ord: Option<usize>,
    key: Word,
    rest: Word,
    /// Title without the author that follows a slash.
    alias: Option<Word>,
    folio: Option<Folio>,
    /// Separately numbered runs of pages. 0 is Roman.
    space: usize,
    level: usize,
}

fn build(list: Vec<Listed>) -> Vec<Item> {
    let numbered = list.iter().filter(|l| l.1.is_some()).count() * 2 >= list.len();
    let mut items: Vec<Item> = Vec::new();
    for (title, folio) in list {
        let head = head(&title);
        // Between numbered entries, a stray line is an author or a page header.
        if numbered && folio.is_none() && head.kind == Kind::Plain {
            continue;
        }
        let key = Word::new(&head.title);
        if key.chars.is_empty()
            || items
                .last()
                .is_some_and(|i| i.key.chars == key.chars && i.folio == folio)
        {
            continue;
        }
        let alias = head
            .rest
            .split_once(['/', '／'])
            .map(|(name, _)| Word::new(name))
            .filter(|w| w.chars.len() >= 3);
        items.push(Item {
            kind: head.kind,
            ord: head.ord,
            rest: Word::new(&head.rest),
            title: head.title,
            key,
            alias,
            folio,
            space: 0,
            level: 1,
        });
    }
    levels(&mut items);
    spaces(&mut items);
    items
}

fn levels(items: &mut [Item]) {
    let chapter = items.iter().any(|i| i.kind == Kind::Chapter);
    let major = chapter || items.iter().any(|i| i.kind == Kind::Part);
    let plain = items.iter().any(|i| i.kind == Kind::Plain);
    let counted = |k: Kind| matches!(k, Kind::Digit | Kind::Han | Kind::Formal);
    let first = items.iter().map(|i| i.kind).find(|&k| counted(k));
    // Numbers that run through the whole book count chapters, not sections.
    let ords: Vec<usize> = items
        .iter()
        .filter(|i| Some(i.kind) == first)
        .filter_map(|i| i.ord)
        .collect();
    let up = ords.windows(2).filter(|w| w[0] < w[1]).count();
    let through = up * 5 >= ords.len().saturating_sub(1) * 4;
    let mut names: HashMap<Vec<char>, usize> = HashMap::new();
    for item in items.iter() {
        *names.entry(item.key.chars.clone()).or_insert(0) += 1;
    }
    let mut nests = false;
    for item in items.iter_mut() {
        let repeated = names[&item.key.chars] > 1;
        item.level = match item.kind {
            Kind::Part | Kind::Chapter => 1,
            Kind::Section => 2,
            Kind::Digit | Kind::Han | Kind::Formal => {
                let chapters = Some(item.kind) == first && (through || !(major || plain));
                if !chapter && chapters {
                    1
                } else {
                    2
                }
            }
            Kind::Special if repeated && nests => 2,
            Kind::Special => 1,
            Kind::Plain if nests => 2,
            Kind::Plain => 1,
        };
        if item.level == 1 {
            let name: String = item.key.chars.iter().collect();
            let opening = [
                "导论",
                "绪论",
                "导言",
                "结论",
                "序章",
                "终章",
                "introduction",
                "conclusion",
            ];
            nests = match item.kind {
                Kind::Plain => false,
                Kind::Special => major && opening.iter().any(|w| name.starts_with(*w)),
                _ => true,
            };
        }
    }
}

/// Separate page runs that start again at 1, then drop numbers that OCR misread.
fn spaces(items: &mut [Item]) {
    let (mut space, mut last, mut size) = (1, 0, 0);
    for item in items.iter_mut() {
        match item.folio {
            Some(Folio::Arabic(n)) => {
                let opens = item.level == 1 && item.ord == Some(1) && n <= 20;
                if n < last && (opens || (n == 1 && size <= 8 && last <= 80)) {
                    space += 1;
                    size = 0;
                }
                item.space = space;
                last = n;
                size += 1;
            }
            _ => item.space = 0,
        }
    }
    for space in 0..=space {
        let members: Vec<usize> = (0..items.len())
            .filter(|&i| items[i].space == space && items[i].folio.is_some())
            .collect();
        let values: Vec<usize> = members
            .iter()
            .filter_map(|&i| items[i].folio.map(Folio::value))
            .collect();
        for (&member, keep) in members.iter().zip(ascending(&values)) {
            if !keep {
                items[member].folio = None;
            }
        }
    }
}

/// Mark the longest run of values that never decreases.
fn ascending(values: &[usize]) -> Vec<bool> {
    let mut best: Vec<(usize, Option<usize>)> = Vec::new();
    for (i, &value) in values.iter().enumerate() {
        let mut here = (1, None);
        for (j, earlier) in best.iter().enumerate().take(i) {
            if values[j] <= value && earlier.0 + 1 > here.0 {
                here = (earlier.0 + 1, Some(j));
            }
        }
        best.push(here);
    }
    let mut keep = vec![false; values.len()];
    let mut at = (0..values.len()).max_by_key(|&i| best[i].0);
    while let Some(i) = at {
        keep[i] = true;
        at = best[i].1;
    }
    keep
}

// -------------------------------------------------------- destinations

/// A line of the body, or up to three lines that may form one heading.
struct Line {
    page: usize,
    index: usize,
    kind: Kind,
    ord: Option<usize>,
    key: Word,
    rest: Word,
}

fn body_lines(pages: &[Page], skip: &HashSet<usize>) -> Vec<Line> {
    let mut out = Vec::new();
    for (page, content) in pages.iter().enumerate() {
        if skip.contains(&page) {
            continue;
        }
        let texts: Vec<&String> = content.lines.iter().filter(|l| pure(l).is_none()).collect();
        for index in 0..texts.len() {
            let mut joined = String::new();
            for (extra, text) in texts[index..].iter().take(3).enumerate() {
                let count = joined.chars().count();
                if extra > 0 && (index >= 12 && !bare(&joined) || count > 40)
                    || count + text.chars().count() > 120
                {
                    break;
                }
                if extra > 0 {
                    joined.push(' ');
                }
                joined.push_str(text);
                let head = head(&joined);
                out.push(Line {
                    page,
                    index,
                    kind: head.kind,
                    ord: head.ord,
                    key: Word::new(&head.title),
                    rest: Word::new(&head.rest),
                });
            }
        }
    }
    out
}

fn likeness(item: &Item, line: &Line) -> f64 {
    let marked = |k: Kind| matches!(k, Kind::Part | Kind::Chapter | Kind::Section);
    if item.ord.is_some() && line.ord.is_some() {
        let both = marked(item.kind) && marked(line.kind);
        if (both && item.kind != line.kind) || (item.kind == line.kind && item.ord != line.ord) {
            return 0.0;
        }
        if both {
            if item.rest.chars.is_empty() && line.rest.chars.is_empty() {
                return 0.95;
            }
            let alias = item
                .alias
                .as_ref()
                .map_or(0.0, |a| similar(a, &line.rest, 5));
            let same = similar(&item.rest, &line.rest, 3).max(alias);
            return if same > 0.0 {
                0.8 + 0.2 * same
            } else if item.kind == Kind::Section {
                0.0
            } else if line.rest.chars.is_empty() {
                0.75
            } else if line.index < 5 && line.rest.chars.len() <= 30 {
                // The number agrees, the title may be garbled.
                0.55
            } else {
                0.0
            };
        }
    }
    let mut best = similar(&item.key, &line.key, 5);
    // The number is often drawn separately and missing on one side.
    let partial = item.rest.chars.len() < item.key.chars.len()
        || line.rest.chars.len() < line.key.chars.len();
    if partial && item.rest.chars.len() >= 2 {
        let factor = if item.rest.chars.len() < 3 { 0.6 } else { 0.88 };
        best = best.max(similar(&item.rest, &line.rest, 5) * factor);
    }
    if let Some(alias) = &item.alias {
        best = best.max(similar(alias, &line.rest, 5) * 0.88);
    }
    best
}

/// A page where the title of an entry appears.
#[derive(Clone, Copy, Debug)]
struct Sight {
    page: usize,
    score: f64,
    top: bool,
    /// Not a running header that repeats from one or two pages before.
    first: bool,
    echoed: bool,
}

fn sights(item: &Item, lines: &[Line]) -> Vec<Sight> {
    let mut pages: BTreeMap<usize, (f64, bool)> = BTreeMap::new();
    for line in lines {
        let top = line.index < 5;
        // 序 or 跋 alone in the middle of a page proves nothing.
        if item.key.chars.len() <= 2 && !top {
            continue;
        }
        let score = likeness(item, line);
        if score <= 0.0 {
            continue;
        }
        let best = pages.entry(line.page).or_insert((0.0, false));
        if score > best.0 {
            *best = (score, top);
        }
    }
    pages
        .iter()
        .map(|(&page, &(score, top))| {
            let header = |back: usize| {
                page.checked_sub(back)
                    .and_then(|p| pages.get(&p))
                    .is_some_and(|&(s, top)| top && s >= 0.7)
            };
            Sight {
                page,
                score,
                top,
                first: !header(1) && !header(2),
                echoed: pages.range(page + 1..=page + 6).count() >= 2,
            }
        })
        .collect()
}

struct Vote {
    printed: usize,
    page: usize,
    weight: f64,
}

pattern!(edge_pattern, r"^([0-9]{1,4})\s+\D|\D\s+([0-9]{1,4})$");
/// Page numbers printed in the header or footer.
fn folios(page: &Page) -> Vec<(Folio, f64)> {
    let count = page.lines.len();
    let mut out = Vec::new();
    for (i, line) in page.lines.iter().enumerate() {
        if i >= 2 && i + 2 < count {
            continue;
        }
        if let Some(folio) = pure(line) {
            out.push((folio, 0.3));
        } else if (i == 0 || i + 1 == count) && line.chars().count() <= 40 {
            let number = edge_pattern()
                .captures(line)
                .and_then(|found| found.get(1).or(found.get(2)))
                .and_then(|m| arabic(m.as_str()));
            out.extend(number.map(|n| (Folio::Arabic(n), 0.15)));
        }
    }
    out
}

/// Two printed pages on every PDF page.
fn spread(votes: &[Vote]) -> bool {
    let (mut single, mut double) = (HashMap::new(), HashMap::new());
    for vote in votes {
        let (page, printed) = (vote.page as i64, vote.printed as i64);
        *single.entry(page - printed).or_insert(0.0) += vote.weight;
        for side in 0..2 {
            *double.entry(2 * page - printed + side).or_insert(0.0) += vote.weight;
        }
    }
    let peak = |sums: &HashMap<i64, f64>| sums.values().copied().fold(0.0, f64::max);
    peak(&double) >= 3.0 && peak(&double) > 1.6 * peak(&single)
}

/// The PDF page for a printed number and how far to trust it. Nearby evidence counts
/// most, because plates and missing leaves shift the numbering inside a book.
fn predict(votes: &[Vote], printed: usize, double: bool) -> Option<(i64, f64)> {
    let mut sums: BTreeMap<i64, f64> = BTreeMap::new();
    let mut total = 0.0;
    for vote in votes {
        let weight =
            vote.weight * (0.25 + 1.0 / (1.0 + vote.printed.abs_diff(printed) as f64 / 25.0));
        let (page, number) = (vote.page as i64, vote.printed as i64);
        if double {
            for side in 0..2 {
                *sums.entry(2 * page - number + side).or_insert(0.0) += weight;
            }
        } else {
            *sums.entry(page - number).or_insert(0.0) += weight;
        }
        total += weight;
    }
    let mut best: Option<(i64, f64)> = None;
    for (shift, sum) in sums {
        let beaten = best.is_some_and(|b| sum <= b.1 + 1e-9);
        if !beaten {
            best = Some((shift, sum));
        }
    }
    let (shift, sum) = best.filter(|b| b.1 >= 0.5)?;
    let page = printed as i64 + shift;
    Some((
        if double { page.div_euclid(2) } else { page },
        sum / (total + 0.8),
    ))
}

#[derive(Clone, Debug)]
struct Placed {
    title: String,
    /// Index into the prepared pages.
    page: usize,
    level: usize,
    kind: Kind,
    ord: Option<usize>,
}

/// Possible pages for one entry, with scores.
fn options(
    item: &Item,
    seen: &[Sight],
    expected: Option<(i64, f64)>,
    pages: &[Page],
    skip: &HashSet<usize>,
) -> Vec<(usize, f64)> {
    let mut out: Vec<(usize, f64)> = Vec::new();
    for sight in seen.iter().filter(|s| s.first) {
        if item.folio.is_none() && sight.score < 0.7 {
            continue;
        }
        let mut score = sight.score + if sight.top { 0.15 } else { 0.0 };
        if let Some((page, trust)) = expected {
            let gap = pages[sight.page].number as i64 - page;
            score = match gap {
                0 => score + 0.6,
                // The heading page was not read, this is only its running header.
                1 | 2 if sight.echoed && trust > 0.6 => score * 0.5,
                -1 | 1 => score + 0.2,
                -4..=4 => score - 0.3 * trust,
                _ => score * (1.0 - 0.7 * trust),
            };
        }
        out.push((sight.page, score));
    }
    out.sort_by(|a, b| b.1.total_cmp(&a.1).then(a.0.cmp(&b.0)));
    out.truncate(8);
    if let Some((page, trust)) = expected {
        let index = usize::try_from(page)
            .ok()
            .and_then(|n| pages.binary_search_by_key(&n, |p| p.number).ok())
            .filter(|i| !skip.contains(i) && !out.iter().any(|o| o.0 == *i));
        if let Some(index) = index {
            let echo = seen
                .iter()
                .find(|s| s.page == index)
                .map_or(0.0, |s| s.score);
            out.push((index, 0.35 + 0.5 * trust + 0.5 * echo));
        }
    }
    out.retain(|o| o.1 >= 0.45);
    out
}

/// Place the printed contents on PDF pages. The flag tells whether most entries fit.
fn resolve(
    pages: &[Page],
    listing: &[usize],
    skip: &HashSet<usize>,
    limit: usize,
) -> (Vec<Placed>, bool) {
    let looks: Vec<Look> = listing.iter().map(|&i| look(&pages[i], limit)).collect();
    let items = build(gather(&looks));
    if items.len() < 2 {
        return (Vec::new(), false);
    }
    let lines = body_lines(pages, skip);
    let seen: Vec<Vec<Sight>> = items.iter().map(|item| sights(item, &lines)).collect();

    let mut sizes: BTreeMap<usize, usize> = BTreeMap::new();
    let mut votes: HashMap<usize, Vec<Vote>> = HashMap::new();
    for (item, seen) in items.iter().zip(&seen) {
        let Some(folio) = item.folio else { continue };
        if item.space > 0 {
            *sizes.entry(item.space).or_insert(0) += 1;
        }
        let firsts = seen.iter().filter(|s| s.first).count();
        for sight in seen.iter().filter(|s| s.first && firsts <= 6) {
            votes.entry(item.space).or_default().push(Vote {
                printed: folio.value(),
                page: pages[sight.page].number,
                weight: sight.score / firsts as f64,
            });
        }
    }
    // The run with the most entries is the body. Headers and footers speak for it.
    let body = sizes
        .iter()
        .max_by_key(|(_, &size)| size)
        .map_or(1, |(&space, _)| space);
    for (index, page) in pages.iter().enumerate() {
        if skip.contains(&index) {
            continue;
        }
        for (folio, weight) in folios(page) {
            let space = match folio {
                Folio::Arabic(_) => body,
                Folio::Roman(_) => 0,
            };
            votes.entry(space).or_default().push(Vote {
                printed: folio.value(),
                page: page.number,
                weight,
            });
        }
    }
    let double = votes.get(&body).is_some_and(|v| spread(v));

    // Choose one page for as many entries as possible, without ever going back.
    struct Node {
        item: usize,
        page: usize,
        total: f64,
        prev: Option<usize>,
    }
    let mut nodes: Vec<Node> = Vec::new();
    for (i, item) in items.iter().enumerate() {
        let expected = item
            .folio
            .and_then(|f| predict(votes.get(&item.space)?, f.value(), double));
        let weight = if item.level == 1 { 1.25 } else { 1.0 };
        let before = nodes.len();
        for (page, score) in options(item, &seen[i], expected, pages, skip) {
            let (mut total, mut prev) = (0.0, None);
            for (k, node) in nodes[..before].iter().enumerate() {
                let other = &items[node.item];
                let clash = node.page == page
                    && !double
                    && other.space == item.space
                    && other.folio.is_some()
                    && item.folio.is_some()
                    && other.folio != item.folio;
                if node.page <= page && !clash && node.total > total + 1e-9 {
                    total = node.total;
                    prev = Some(k);
                }
            }
            nodes.push(Node {
                item: i,
                page,
                total: total + score * weight,
                prev,
            });
        }
    }
    let mut places: Vec<Option<usize>> = vec![None; items.len()];
    let mut at: Option<usize> = None;
    for (k, node) in nodes.iter().enumerate() {
        let beaten = at.is_some_and(|best: usize| node.total <= nodes[best].total + 1e-9);
        if !beaten {
            at = Some(k);
        }
    }
    while let Some(k) = at {
        places[nodes[k].item] = Some(nodes[k].page);
        at = nodes[k].prev;
    }
    // A part or chapter without a number starts where its first child starts.
    for i in (0..items.len() - 1).rev() {
        let (item, next) = (&items[i], &items[i + 1]);
        let parent = (item.kind == Kind::Part && next.kind != Kind::Part)
            || (item.kind == Kind::Chapter && next.level > item.level);
        if places[i].is_none() && item.folio.is_none() && parent {
            places[i] = places[i + 1];
        }
    }
    let total = items.len();
    let entries: Vec<Placed> = items
        .into_iter()
        .zip(places)
        .filter_map(|(item, page)| {
            Some(Placed {
                title: item.title,
                page: page?,
                level: item.level,
                kind: item.kind,
                ord: item.ord,
            })
        })
        .collect();
    if entries.len() < 2 {
        return (Vec::new(), false);
    }
    let trusted = entries.len() == total || (entries.len() >= 3 && entries.len() * 2 >= total);
    (entries, trusted)
}

// ------------------------------------------------------------ chapters

struct Found {
    kind: Kind,
    ord: usize,
    title: String,
    page: usize,
    index: usize,
    weight: f64,
    bare: bool,
}

/// A chapter heading, not a sentence that mentions a chapter. The flag marks a running
/// header that starts with the page number.
fn opening(line: &str) -> Option<(Head, bool)> {
    let valid = |line: &str| {
        let head = head(line);
        let titled = head.open || (head.kind == Kind::Chapter && line.starts_with('第'));
        let chapter = matches!(head.kind, Kind::Part | Kind::Chapter) && head.ord.is_some();
        (chapter && titled && !mention(line, &head)).then_some(head)
    };
    if let Some(head) = valid(line) {
        return Some((head, false));
    }
    let rest = line.trim_start_matches(|c: char| c.is_ascii_digit());
    if rest.len() == line.len() || !rest.starts_with(char::is_whitespace) {
        return None;
    }
    valid(rest.trim_start()).map(|head| (head, true))
}

fn mention(line: &str, head: &Head) -> bool {
    let rest = head.rest.as_str();
    if rest.is_empty() {
        return line.ends_with(['，', ',', '、', '；', ';', '。']);
    }
    let country = [
        "中國", "中国", "中古", "中日", "中共", "中東", "中东", "中華", "中华", "中西",
    ];
    let verbs = [
        "中", "的", "裡", "里", "將", "将", "所", "曾", "已", "我", "是", "及", "和", "與", "与",
        "也", "就", "則", "则", "主要", "介紹", "介绍", "討論", "讨论", "說明", "说明", "提到",
    ];
    prose(rest)
        || line.ends_with(['。', '，', '、', '；', ',', ';'])
        || rest.matches('，').count() >= 2
        || rest.starts_with(|c: char| c.is_ascii_lowercase())
        || (line.ends_with('.') && rest.split_whitespace().count() > 6)
        || (!head.open
            && verbs.iter().any(|w| rest.starts_with(*w))
            && !country.iter().any(|w| rest.starts_with(*w)))
}

/// Whether the line under a bare `第三章` is its title.
fn subtitle(line: &str, lines: usize, median: usize) -> bool {
    let count = line.chars().count();
    let chinese = line.chars().any(han);
    !prose(line)
        && !line.contains('，')
        && !line.starts_with(['「', '『', '“', '"'])
        && !line.ends_with(['.', ',', ';', '；'])
        && matches!(head(line).kind, Kind::Plain | Kind::Special)
        && count <= if chinese { 24 } else { 70 }
        && !line.starts_with(|c: char| c.is_ascii_lowercase())
        && (lines < 6 || count * 100 <= median * 85)
}

fn chapters(pages: &[Page], skip: &HashSet<usize>) -> Vec<Placed> {
    let mut all: Vec<Found> = Vec::new();
    for (at, page) in pages.iter().enumerate() {
        if skip.contains(&at) {
            continue;
        }
        let lines: Vec<&String> = page.lines.iter().filter(|l| pure(l).is_none()).collect();
        let mut lengths: Vec<usize> = lines.iter().map(|l| l.chars().count()).collect();
        lengths.sort_unstable();
        let median = lengths.get(lengths.len() / 2).copied().unwrap_or(0);
        let start = all.len();
        for (index, line) in lines.iter().enumerate() {
            let Some((head, mut header)) = opening(line) else {
                continue;
            };
            let Some(ord) = head.ord else { continue };
            let mut bare = head.rest.is_empty();
            let mut title = head.title;
            if bare {
                let next = lines
                    .get(index + 1)
                    .filter(|next| subtitle(next, lines.len(), median));
                if let Some(next) = next {
                    title = format!("{title} {}", polish(next));
                    bare = false;
                }
            } else if index == 0 {
                // A running header ends with the page number.
                let folio = tail(&title).filter(
                    |t| matches!(t.folio, Folio::Arabic(n) if n.abs_diff(page.number) <= 80),
                );
                if let Some(folio) = folio {
                    title = folio.title;
                    header = true;
                }
            }
            all.push(Found {
                kind: head.kind,
                ord,
                title,
                page: at,
                index,
                weight: if header {
                    0.5
                } else if index < 4 {
                    1.0
                } else {
                    0.6
                },
                bare,
            });
        }
        // Several chapters on one page are a list, not headings.
        let ords: HashSet<usize> = all[start..]
            .iter()
            .filter(|f| f.kind == Kind::Chapter)
            .map(|f| f.ord)
            .collect();
        if ords.len() >= 3 {
            all.truncate(start);
        }
    }
    // A decorated title is often readable only in the running header that follows.
    let better: Vec<Option<String>> = all
        .iter()
        .map(|f| {
            all.iter()
                .find(|g| {
                    f.bare
                        && !g.bare
                        && (g.kind, g.ord) == (f.kind, f.ord)
                        && (f.page + 1..=f.page + 4).contains(&g.page)
                })
                .map(|g| g.title.clone())
        })
        .collect();
    for (found, title) in all.iter_mut().zip(better) {
        if let Some(title) = title {
            found.title = title;
        }
    }
    let spots: HashSet<(Kind, usize, usize)> =
        all.iter().map(|f| (f.kind, f.ord, f.page)).collect();
    all.retain(|f| {
        !(1..=2).any(|back| {
            f.page
                .checked_sub(back)
                .is_some_and(|page| spots.contains(&(f.kind, f.ord, page)))
        })
    });
    let (parts, chapters): (Vec<Found>, Vec<Found>) =
        all.into_iter().partition(|f| f.kind == Kind::Part);
    let parts = chain(parts, &[]);
    let breaks: Vec<usize> = parts.iter().map(|f| f.page).collect();
    let mut out = chain(chapters, &breaks);
    out.extend(parts);
    out.sort_by_key(|f| (f.page, f.index));
    out.into_iter()
        .map(|f| Placed {
            title: f.title,
            page: f.page,
            level: 1,
            kind: f.kind,
            ord: Some(f.ord),
        })
        .collect()
}

/// Keep the best ascending run of headings. Numbers may start again only in a new part,
/// so the chapter labels in the endnotes are left out.
fn chain(found: Vec<Found>, breaks: &[usize]) -> Vec<Found> {
    let mut best: Vec<(f64, Option<usize>)> = Vec::new();
    for (i, f) in found.iter().enumerate() {
        let mut here = (f.weight + if f.ord == 1 { 0.5 } else { 0.0 }, None);
        for (j, g) in found[..i].iter().enumerate() {
            let step = if f.ord == g.ord + 1 {
                0.5
            } else if f.ord > g.ord && f.ord <= g.ord + 5 {
                -0.1 * (f.ord - g.ord) as f64
            } else if f.ord == 1 && breaks.iter().any(|&b| b > g.page && b <= f.page) {
                0.5
            } else {
                continue;
            };
            let total = best[j].0 + f.weight + step;
            if total > here.0 + 1e-9 {
                here = (total, Some(j));
            }
        }
        best.push(here);
    }
    let mut at: Option<usize> = None;
    for (i, here) in best.iter().enumerate() {
        let beaten = at.is_some_and(|b: usize| here.0 <= best[b].0 + 1e-9);
        if !beaten {
            at = Some(i);
        }
    }
    let mut keep = HashSet::new();
    while let Some(i) = at {
        keep.insert(i);
        at = best[i].1;
    }
    // A single label is too little evidence.
    if keep.len() < 2 {
        return Vec::new();
    }
    found
        .into_iter()
        .enumerate()
        .filter(|(i, _)| keep.contains(i))
        .map(|(_, f)| f)
        .collect()
}

/// Add chapters that the contents lost, when the numbering leaves exactly their place.
fn patch(entries: &mut Vec<Placed>, found: &[Placed]) {
    let spine: Vec<(usize, usize)> = entries
        .iter()
        .filter(|e| e.kind == Kind::Chapter)
        .filter_map(|e| Some((e.ord?, e.page)))
        .collect();
    if spine.is_empty() {
        return;
    }
    // Every gap as the last known number, its page, and the next number and page.
    let mut gaps = vec![(0, None, spine[0].0, spine[0].1)];
    for (i, &(ord, page)) in spine.iter().enumerate() {
        gaps.push(match spine.get(i + 1) {
            Some(&(next, limit)) => (ord, Some(page), next, limit),
            None => {
                let limit = entries
                    .iter()
                    .filter(|e| e.level == 1 && e.page > page)
                    .map(|e| e.page)
                    .min();
                (ord, Some(page), usize::MAX, limit.unwrap_or(usize::MAX))
            }
        });
    }
    let mut extra: Vec<Placed> = Vec::new();
    for (ord, page, next, limit) in gaps {
        let (mut want, mut floor) = (ord + 1, page);
        for chapter in found.iter().filter(|f| f.kind == Kind::Chapter) {
            let before = floor.is_some_and(|page| chapter.page <= page);
            if chapter.ord == Some(want) && want < next && !before && chapter.page < limit {
                extra.push(chapter.clone());
                want += 1;
                floor = Some(chapter.page);
            }
        }
    }
    for chapter in extra {
        if entries
            .iter()
            .any(|e| e.level == 1 && e.page == chapter.page)
        {
            continue;
        }
        let at = entries
            .iter()
            .position(|e| e.page >= chapter.page)
            .unwrap_or(entries.len());
        entries.insert(at, chapter);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const HAN: &str = "山路沿著河岸慢慢延伸，遠處的村落升起炊煙。\n";
    const LATIN: &str = "The road followed the river until the village came into view\n";

    /// Pages of running text, with the given lines on top of some pages.
    fn book(count: usize, text: &str, tops: &[(usize, &str)]) -> Vec<(usize, String)> {
        (1..=count)
            .map(|n| {
                let top: String = tops
                    .iter()
                    .filter(|t| t.0 == n)
                    .map(|t| format!("{}\n", t.1))
                    .collect();
                (n, top + &text.repeat(8))
            })
            .collect()
    }
    fn check(pages: &[(usize, String)], expected: &[(&str, usize, usize)]) {
        let found = detect(pages);
        let shape: Vec<(&str, usize, usize)> = found
            .iter()
            .map(|e| (e.title.as_str(), e.page, e.level))
            .collect();
        assert_eq!(shape, expected);
    }

    #[test]
    fn traditional_contents_with_leaders() {
        let mut pages = book(
            50,
            HAN,
            &[
                (5, "序"),
                (9, "第一章 緒論"),
                (11, "第一節 研究背景"),
                (24, "第二章\n河流與村落"),
                (35, "第三章 結論"),
                (44, "參考文獻"),
            ],
        );
        pages[2].1 = "目錄\n序 ........ 1\n第一章 緒論 ........ 5\n第一節 研究背景…………7\n\
                      第二節 研究方法 · · · · · 12\n第二章 河流與村落 ........ 20\n\
                      第三章 結論 ________ 31\n參考文獻 ........ 40\n"
            .into();
        // The second section has no readable heading, its page follows from the others.
        check(
            &pages,
            &[
                ("序", 5, 1),
                ("第一章 緒論", 9, 1),
                ("第一節 研究背景", 11, 2),
                ("第二節 研究方法", 16, 2),
                ("第二章 河流與村落", 24, 1),
                ("第三章 結論", 35, 1),
                ("參考文獻", 44, 1),
            ],
        );
    }

    #[test]
    fn simplified_slashes_and_running_headers() {
        let mut tops = vec![
            (11, "推荐序"),
            (13, "第一章\n城市的记忆"),
            (38, "第二章\n旧街新路"),
            (70, "后记"),
        ];
        tops.extend((15..38).step_by(2).map(|n| (n, "城市的记忆")));
        tops.extend((40..70).step_by(2).map(|n| (n, "旧街新路")));
        let mut pages = book(80, HAN, &tops);
        pages[3].1 = "目 录\n推荐序 / 001\n第一章\n城市的记忆 / 003\n第二章\n旧街新路 / 028\n\
                      后记 / 060"
            .into();
        check(
            &pages,
            &[
                ("推荐序", 11, 1),
                ("第一章 城市的记忆", 13, 1),
                ("第二章 旧街新路", 38, 1),
                ("后记", 70, 1),
            ],
        );
    }

    #[test]
    fn english_noise_and_roman_front_matter() {
        let mut pages = book(
            80,
            LATIN,
            &[
                (9, "Preface"),
                (15, "Chapter 1\nThe Harbour"),
                (31, "CHAPTER 2\nA Long Winter"),
                (52, "Chapter 3\nReturn"),
                (73, "Index"),
            ],
        );
        pages[4].1 = "CONTENTS\nPreface ........ ix\nChapter 1 The Harbour .....ccceee 3\n\
                      Chapter 2 A Long Winter . . . . . . l9\nChapter 3 Return ...... 4O\n\
                      Index ........ 61\nv"
            .into();
        check(
            &pages,
            &[
                ("Preface", 9, 1),
                ("Chapter 1 The Harbour", 15, 1),
                ("Chapter 2 A Long Winter", 31, 1),
                ("Chapter 3 Return", 52, 1),
                ("Index", 73, 1),
            ],
        );
    }

    #[test]
    fn numbered_sections() {
        let mut pages = book(
            40,
            LATIN,
            &[
                (4, "1 Introduction"),
                (5, "1.1 Scope"),
                (13, "2 Methods"),
                (15, "2.1 Data"),
                (28, "3 Results"),
            ],
        );
        pages[1].1 =
            "Table of Contents\n1 Introduction 1\n1.1 Scope 2\n2 Methods 10\n2.1 Data 12\n3 Results 25"
                .into();
        check(
            &pages,
            &[
                ("1 Introduction", 4, 1),
                ("1.1 Scope", 5, 2),
                ("2 Methods", 13, 1),
                ("2.1 Data", 15, 2),
                ("3 Results", 28, 1),
            ],
        );
    }

    #[test]
    fn contents_without_page_numbers() {
        let mut pages = book(
            40,
            HAN,
            &[
                (4, "前言"),
                (6, "第一章 山"),
                (7, "第一章 山"),
                (20, "第二章 水"),
                (33, "後記"),
            ],
        );
        pages[1].1 = "目錄\n前言\n第一章 山\n第二章 水\n後記".into();
        check(
            &pages,
            &[
                ("前言", 4, 1),
                ("第一章 山", 6, 1),
                ("第二章 水", 20, 1),
                ("後記", 33, 1),
            ],
        );
    }

    #[test]
    fn number_column_and_printed_folios() {
        // No heading is readable in the body, only the page numbers at the bottom.
        let mut pages = book(50, HAN, &[]);
        for (n, text) in pages.iter_mut().skip(6) {
            text.push_str(&format!("{}\n", *n - 6));
        }
        pages[2].1 = "目次\n第一章 春日\n第二章 夏夜\n第三章 秋風\n1\n15\n32".into();
        let expected = [
            ("第一章 春日", 7, 1),
            ("第二章 夏夜", 21, 1),
            ("第三章 秋風", 38, 1),
        ];
        check(&pages, &expected);
        pages[2].1 = "目次\n第一章 春日\n1\n第二章 夏夜\n15\n第三章 秋風\n32".into();
        check(&pages, &expected);
    }

    #[test]
    fn page_numbers_before_titles() {
        let mut pages = book(
            70,
            HAN,
            &[(8, "第一章 晨光"), (26, "第二章 正午"), (50, "第三章 黄昏")],
        );
        pages[1].1 = "目录\n003 第一章 晨光\n021 第二章 正午\n045 第三章 黄昏".into();
        check(
            &pages,
            &[
                ("第一章 晨光", 8, 1),
                ("第二章 正午", 26, 1),
                ("第三章 黄昏", 50, 1),
            ],
        );
    }

    #[test]
    fn front_matter_with_its_own_numbers() {
        let mut pages = book(
            60,
            HAN,
            &[
                (3, "推薦序"),
                (8, "自序"),
                (14, "第一章 河口"),
                (31, "第二章 渡船"),
                (48, "第三章 燈塔"),
            ],
        );
        pages[11].1 = "目錄\n推薦序……1\n自序……6\n第一章 河口……1\n第二章 渡船……18\n\
                       第三章 燈塔……35"
            .into();
        check(
            &pages,
            &[
                ("推薦序", 3, 1),
                ("自序", 8, 1),
                ("第一章 河口", 14, 1),
                ("第二章 渡船", 31, 1),
                ("第三章 燈塔", 48, 1),
            ],
        );
    }

    #[test]
    fn two_printed_pages_on_each_scan() {
        let mut pages = book(40, HAN, &[]);
        for (n, text) in pages.iter_mut().skip(3) {
            *text = format!("{}\n{text}{}\n", *n * 2 - 7, *n * 2 - 6);
        }
        pages[1].1 = "目錄\n第一章 春日……1\n第二章 夏夜……21\n第三章 秋風……42".into();
        check(
            &pages,
            &[
                ("第一章 春日", 4, 1),
                ("第二章 夏夜", 14, 1),
                ("第三章 秋風", 24, 1),
            ],
        );
    }

    #[test]
    fn lost_chapter_is_restored() {
        let mut pages = book(
            50,
            HAN,
            &[(5, "第一章 起點"), (20, "第二章 轉折"), (35, "第三章 歸途")],
        );
        pages[1].1 = "目錄\n第一章 起點……1\n第三章 歸途……31".into();
        check(
            &pages,
            &[
                ("第一章 起點", 5, 1),
                ("第二章 轉折", 20, 1),
                ("第三章 歸途", 35, 1),
            ],
        );
    }

    #[test]
    fn chapters_without_contents() {
        let mut tops = vec![
            (3, "第一章 起點"),
            (7, "第五章將說明這些變化。"),
            (8, "第四章所述的山路"),
            (12, "第二章\n轉折"),
            (20, "第—章\n轉折"),
            (24, "第三章 歸途"),
        ];
        tops.extend((4..12).map(|n| (n, "第一章 起點")));
        tops.extend([(13, "第二章 轉折 13"), (15, "第二章 轉折 15")]);
        check(
            &book(30, HAN, &tops),
            &[
                ("第一章 起點", 3, 1),
                ("第二章 轉折", 12, 1),
                ("第三章 歸途", 24, 1),
            ],
        );
        check(
            &book(
                30,
                LATIN,
                &[
                    (2, "PART ONE"),
                    (3, "CHAPTER I\nThe Harbour"),
                    (9, "Chapter 2 deals with the weather"),
                    (14, "CHAPTER II\nA Long Winter"),
                ],
            ),
            &[
                ("CHAPTER I The Harbour", 3, 1),
                ("CHAPTER II A Long Winter", 14, 1),
            ],
        );
    }

    #[test]
    fn ordinary_pages_have_no_contents() {
        check(&[], &[]);
        check(&book(30, HAN, &[(4, "第一章 起點")]), &[]);
        let mut pages = book(30, HAN, &[(9, "1949 年的第一部電影")]);
        pages[3].1 = "甲 12\n乙 5\n丙 30\n丁 2\n戊 8\n己 1".into();
        check(&pages, &[]);
    }

    #[test]
    fn selected_pages_stay_valid() {
        let mut pages = book(60, HAN, &[(10, "第一章 河口"), (30, "第二章 渡船")]);
        pages[2].1 = "目錄\n第一章 河口……1\n第二章 渡船……21\n第三章 燈塔……41".into();
        let part: Vec<(usize, String)> = pages[..40].to_vec();
        check(&part, &[("第一章 河口", 10, 1), ("第二章 渡船", 30, 1)]);
    }

    #[test]
    fn lines_and_numbers() {
        assert_eq!(tidy("第 一 章 緒 論 . . . . 1 2"), "第一章緒論 . . . . 12");
        assert_eq!(tidy("New  York\u{3000}42"), "New York 42");
        let page = |line: &str| tail(&tidy(line)).map(|t| (t.title, t.folio));
        let arabic = |title: &str, n: usize| Some((title.to_owned(), Folio::Arabic(n)));
        assert_eq!(page("緒論……（12）"), arabic("緒論", 12));
        assert_eq!(page("緒論 …… 一二三"), arabic("緒論", 123));
        assert_eq!(page("緒論      第 7 頁"), arabic("緒論", 7));
        assert_eq!(page("第一章緒論12"), arabic("第一章緒論", 12));
        assert_eq!(page("World War II"), None);
        assert_eq!(page("Chapter 12"), None);
        assert_eq!(page("Historical"), None);
        assert_eq!(chinese("一百零五"), Some(105));
        assert_eq!(chinese("廿三"), Some(23));
        assert_eq!(roman("xiv"), Some(14));
        assert_eq!(roman("civil"), None);
        assert_eq!(head("第—草 起點").title, "第一章 起點");
        assert_eq!(head("第一回合").kind, Kind::Plain);
        assert_eq!(head("Partial results").kind, Kind::Plain);
        assert_eq!(head("附錄一 年表").kind, Kind::Special);
    }
}

#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod scheduler;
mod visual;
use scheduler::{Reply, Runner};
use serde::{de::DeserializeOwned, Deserialize, Deserializer};
use serde_json::{json, Value};
use std::{
    collections::BTreeMap,
    io::BufReader,
    path::{Path, PathBuf},
    process::Command,
    sync::{Arc, Mutex},
};
use tauri::{ipc::Channel, Manager, State};
use visual::Visual;

#[derive(Clone)]
struct Desk {
    runner: Runner,
    home: PathBuf,
    folder: Arc<Mutex<PathBuf>>,
    last_output: Arc<Mutex<Option<Output>>>,
    smoke: bool,
}

/// Paths of the latest conversion. Commands open only these and never take one from the interface.
#[derive(Clone)]
struct Output {
    folder: PathBuf,
    /// The separate copy with automatic corrections, if the engine produced a valid one.
    corrected: Option<PathBuf>,
}

/// Fixed name beside the original book.
const CORRECTED: &str = "corrected.epub";

/// A link could lead outside the output folder, so only the file itself counts.
fn is_regular(path: &Path) -> bool {
    std::fs::symlink_metadata(path).is_ok_and(|data| data.is_file())
}

/// Check the reported paths before any command may use them. The original book is complete
/// without the corrected copy, so a problem with the copy is reported instead of failing.
fn accept(result: &mut Value, parent: &Path) -> Result<Output, String> {
    let folder = PathBuf::from(result["folder"].as_str().ok_or("找不到輸出資料夾")?);
    if folder.parent() != Some(parent) || folder.file_name().is_none() || !folder.is_dir() {
        return Err("輸出資料夾無效".into());
    }
    let path = |value: &Value| value.as_str().map(PathBuf::from);
    let copy = folder.join(CORRECTED);
    // A book titled "Corrected" has the same name on file systems that ignore case.
    let separate = path(&result["file"])
        .as_deref()
        .and_then(Path::file_name)
        .is_some_and(|name| !name.eq_ignore_ascii_case(CORRECTED));
    let correction = &result["correction"];
    let reported = path(&correction["file"]);
    let claimed = !correction["file"].is_null() || correction["applied"].as_u64() > Some(0);
    let valid = separate && reported.as_ref() == Some(&copy) && is_regular(&copy);
    if claimed && !valid {
        let correction = &mut result["correction"];
        correction["file"] = Value::Null;
        correction["applied"] = json!(0);
        if correction["error"].is_null() {
            correction["error"] = json!("校正版檔案無效，沒有套用任何修正。");
        }
    }
    if !valid {
        // Shapes from the book cannot support an edit that no copy contains.
        if let Some(applied) = result.pointer_mut("/correction/book/applied") {
            *applied = json!(0);
        }
    }
    Ok(Output {
        folder,
        corrected: valid.then_some(copy),
    })
}

impl Desk {
    fn new(app: &tauri::App) -> tauri::Result<Self> {
        let smoke = std::env::args().any(|arg| arg == "--self-test");
        let paths = app.path();
        let home = if smoke {
            std::env::temp_dir().join(format!("ocr2epub-test-{}", std::process::id()))
        } else {
            paths.app_local_data_dir()?
        };
        let folder = if smoke {
            home.join("result")
        } else {
            paths
                .document_dir()
                .unwrap_or_else(|_| home.clone())
                .join("OCR2EPUB")
        };
        let engine = if cfg!(debug_assertions) {
            PathBuf::from(env!("CARGO_MANIFEST_DIR"))
                .parent()
                .unwrap()
                .join("runtime")
        } else {
            paths.resource_dir()?.join("engine")
        };
        Ok(Self {
            runner: Runner::new(scheduler::engine_path(&engine)),
            home,
            folder: Arc::new(Mutex::new(folder)),
            last_output: Default::default(),
            smoke,
        })
    }

    fn run(&self, request: Value, progress: Option<Channel<Value>>) -> Reply {
        self.runner.run(request, &|msg| {
            if let Some(channel) = &progress {
                let _ = channel.send(msg);
            }
        })
    }
}
fn err(e: impl std::fmt::Display) -> String {
    e.to_string()
}

#[tauri::command]
async fn boot(desk: State<'_, Desk>) -> Reply {
    let desk = desk.inner().clone();
    tauri::async_runtime::spawn_blocking(move || {
        let sample = if desk.smoke {
            desk.run(
                json!({"action":"sample","folder":desk.home.join("input")}),
                None,
            )?["path"]
                .clone()
        } else {
            Value::Null
        };
        let folder = desk.folder.lock().unwrap().clone();
        Ok(json!({"folder":folder,"mac":cfg!(target_os="macos"),"sample":sample,"capacity":scheduler::capacity(),
            "novitaKey":visual::has_novita_key()}))
    })
    .await
    .map_err(err)?
}

#[tauri::command]
async fn pick_pdf() -> Option<PathBuf> {
    rfd::AsyncFileDialog::new()
        .add_filter("PDF", &["pdf"])
        .pick_file()
        .await
        .map(|file| file.path().to_owned())
}

#[tauri::command]
async fn pick_folder(desk: State<'_, Desk>) -> Result<Option<PathBuf>, String> {
    let Some(folder) = rfd::AsyncFileDialog::new().pick_folder().await else {
        return Ok(None);
    };
    let selected = folder.path().to_owned();
    *desk.folder.lock().unwrap() = selected.clone();
    Ok(Some(selected))
}

#[derive(Deserialize, serde::Serialize, Default)]
#[serde(rename_all = "lowercase")]
enum Acceleration {
    #[default]
    Auto,
    Hardware,
    Tiny4,
    Tiny6,
    Hybrid,
    #[cfg(target_os = "macos")]
    Ane,
    Cpu,
}

#[derive(Deserialize, serde::Serialize)]
#[serde(deny_unknown_fields)]
struct Options {
    language: String,
    engine: String,
    title: String,
    pages: String,
    force: bool,
    #[serde(default = "yes", rename = "smartLayer")]
    smart_layer: bool,
    #[serde(default = "yes", rename = "autoToc")]
    auto_toc: bool,
    proof: bool,
    #[serde(default, rename = "autoCorrect")]
    auto_correct: bool,
    /// Also compare shapes learned from other pages. Only matters together with `auto_correct`.
    #[serde(default = "yes", rename = "bookGlyphs")]
    book_glyphs: bool,
    #[serde(default)]
    workers: u8,
    #[serde(default)]
    acceleration: Acceleration,
    #[serde(default = "single")]
    batch: u8,
    #[serde(default, skip_serializing_if = "Visual::is_off")]
    visual: Visual,
}

fn single() -> u8 {
    1
}

fn yes() -> bool {
    true
}

impl Options {
    /// Apply the rules of the interface again, so the engine never depends on it.
    fn check(self) -> Result<Self, String> {
        let chinese = matches!(self.language.as_str(), "zh-Hant" | "zh-Hans");
        let auto_correct = self.auto_correct && self.proof && chinese;
        Ok(Self {
            auto_correct,
            book_glyphs: self.book_glyphs && auto_correct,
            visual: self.visual.check(self.proof)?,
            ..self
        })
    }
}

#[tauri::command]
async fn preview(path: PathBuf, page: u32, desk: State<'_, Desk>) -> Reply {
    let desk = desk.inner().clone();
    tauri::async_runtime::spawn_blocking(move || {
        desk.run(json!({"action":"preview","path":path,"page":page}), None)
    })
    .await
    .map_err(err)?
}

#[tauri::command]
async fn convert(
    path: PathBuf,
    options: Options,
    progress: Channel<Value>,
    desk: State<'_, Desk>,
) -> Reply {
    let options = options.check()?;
    let desk = desk.inner().clone();
    let folder = desk.folder.lock().unwrap().clone();
    tauri::async_runtime::spawn_blocking(move || {
        let mut result = desk.run(
            json!({"action":"convert","path":path,"options":options,
            "folder":folder,"cache":desk.home.join("cache")}),
            Some(progress),
        )?;
        let output = accept(&mut result, &folder)?;
        *desk.last_output.lock().unwrap() = Some(output);
        Ok(result)
    })
    .await
    .map_err(err)?
}

// Keep text offsets and the full report on disk. The interface only needs the snippets that the
// user can compare to the scan, where a compared character sits, and which reading suggested what.
#[derive(Deserialize, serde::Serialize)]
struct Difference {
    page: u32,
    before: String,
    original: String,
    after: String,
    candidate: String,
    category: String,
    lm: Option<Prediction>,
    /// Text of each differing reading, by the name of the reading.
    #[serde(default)]
    options: BTreeMap<String, String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    visual: Option<Evidence>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    glyph: Option<Glyph>,
}

impl Difference {
    fn priority(&self) -> u8 {
        if self.category == "footnote" {
            return 0;
        }
        let level = match self.lm.as_ref().and_then(|lm| lm.signal.as_deref()) {
            Some("ocr_agrees" | "possible_gap") => 0,
            Some("context_only") => 1,
            _ => 2,
        };
        match self.visual.as_ref().map(|visual| visual.verdict) {
            Some(Verdict::Candidate) => 0,
            // The VLM can invent a prefix or silently change scripts.
            // An unsupported addition belongs after independently observed disputes.
            Some(Verdict::New) => 4,
            Some(Verdict::Other) => level.min(1),
            Some(Verdict::Original) => level + 1,
            None => level,
        }
    }
}

/// What the vision model read at this place. It is evidence for the reader, never an edit.
#[derive(Deserialize, serde::Serialize)]
struct Evidence {
    reading: String,
    verdict: Verdict,
    /// Independent OCR families with this reading, including the vision model.
    weight: u32,
}

#[derive(Clone, Copy, Deserialize, serde::Serialize)]
#[serde(rename_all = "lowercase")]
enum Verdict {
    Candidate,
    Original,
    Other,
    New,
}

/// Comparison of the scanned character with the printed shapes of both readings.
#[derive(Deserialize, serde::Serialize)]
#[serde(rename_all = "camelCase")]
struct Glyph {
    status: GlyphStatus,
    reason: String,
    /// Similarity to the system font from 0 to 1, not a probability of being correct.
    original_score: Option<f64>,
    candidate_score: Option<f64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    book: Option<BookGlyph>,
    /// Final rectangle around the character, if the engine settled on one.
    #[serde(
        default,
        deserialize_with = "if_valid",
        skip_serializing_if = "Option::is_none"
    )]
    box400dpi: Option<Bounds>,
    /// Missing in older reports.
    #[serde(
        default,
        deserialize_with = "if_valid",
        skip_serializing_if = "Option::is_none"
    )]
    segment: Option<Segment>,
}

/// Pixels of the page at 400 DPI from the top left corner: x, y, width, height.
type Bounds = [f64; 4];

/// How the engine separated the character from its neighbours.
#[derive(Deserialize, serde::Serialize)]
#[serde(rename_all = "camelCase")]
struct Segment {
    method: SegmentMethod,
    /// The whole page, in the same pixels as both rectangles.
    page_size: [f64; 2],
    /// Rectangle reported by OCR.
    raw_box: Bounds,
    #[serde(default)]
    reason: String,
}

#[derive(Deserialize, serde::Serialize)]
#[serde(rename_all = "lowercase")]
enum SegmentMethod {
    Refined,
    Fallback,
    Uncertain,
}

/// Positions only help to find a place, so a malformed one must not hide the whole report.
fn if_valid<'de, D: Deserializer<'de>, T: DeserializeOwned>(
    input: D,
) -> Result<Option<T>, D::Error> {
    Ok(serde_json::from_value(Value::deserialize(input)?).ok())
}

impl Segment {
    fn contains(&self, &[x, y, width, height]: &Bounds) -> bool {
        let [page_width, page_height] = self.page_size;
        x >= 0.
            && y >= 0.
            && width > 0.
            && height > 0.
            && x + width <= page_width
            && y + height <= page_height
    }
}

impl Glyph {
    /// Keep only rectangles inside a known page. Any other would mark a wrong place.
    fn check_position(&mut self) {
        self.segment = self
            .segment
            .take()
            .filter(|segment| segment.contains(&segment.raw_box));
        self.box400dpi = self.box400dpi.filter(|bounds| {
            self.segment
                .as_ref()
                .is_some_and(|segment| segment.contains(bounds))
        });
    }
}

/// Comparison with the same characters on other pages of this book.
#[derive(Deserialize, serde::Serialize)]
#[serde(rename_all = "camelCase")]
struct BookGlyph {
    original_samples: u32,
    candidate_samples: u32,
    original_score: Option<f64>,
    candidate_score: Option<f64>,
    decision: BookDecision,
}

#[derive(Deserialize, serde::Serialize)]
#[serde(rename_all = "lowercase")]
enum BookDecision {
    Support,
    Veto,
    Inconclusive,
}

#[derive(PartialEq, Deserialize, serde::Serialize)]
#[serde(rename_all = "lowercase")]
enum GlyphStatus {
    /// Changed in the corrected copy only.
    Applied,
    Review,
}

#[derive(Deserialize, serde::Serialize)]
struct Prediction {
    top: Option<String>,
    signal: Option<String>,
}

#[derive(Deserialize)]
struct Report {
    issues: Vec<Difference>,
}

fn load_differences(output: &Output) -> Result<Vec<Difference>, String> {
    let file = std::fs::File::open(output.folder.join("proof/proof.json")).map_err(err)?;
    let mut report: Report = serde_json::from_reader(BufReader::new(file)).map_err(err)?;
    for glyph in report.issues.iter_mut().filter_map(|i| i.glyph.as_mut()) {
        glyph.check_position();
    }
    if output.corrected.is_none() {
        // Never call a place corrected when there is no copy that contains the correction.
        for glyph in report.issues.iter_mut().filter_map(|i| i.glyph.as_mut()) {
            if glyph.status == GlyphStatus::Applied {
                glyph.status = GlyphStatus::Review;
                glyph.reason = "沒有可用的校正版，這處仍是原文".into();
            }
        }
    }
    // Preserve reading order within each group. Keep the on-disk offsets in page order.
    report.issues.sort_by_key(Difference::priority);
    Ok(report.issues)
}

#[tauri::command]
async fn differences(desk: State<'_, Desk>) -> Result<Vec<Difference>, String> {
    let output = desk
        .last_output
        .lock()
        .unwrap()
        .clone()
        .ok_or("尚未產生檔案")?;
    tauri::async_runtime::spawn_blocking(move || load_differences(&output))
        .await
        .map_err(err)?
}

#[tauri::command]
fn cancel(desk: State<'_, Desk>) -> Result<bool, String> {
    desk.runner.cancel()
}

/// Open a checked output path with the system's default application.
fn launch(path: &Path) -> Result<(), String> {
    #[cfg(windows)]
    let mut command = {
        use std::os::windows::process::CommandExt;
        // Explorer splits an unquoted path at commas, and `arg` only adds quotes for spaces.
        // Windows paths never contain quotes themselves.
        let mut quoted = std::ffi::OsString::from("\"");
        quoted.push(path);
        quoted.push("\"");
        let mut command = Command::new("explorer.exe");
        command.raw_arg(quoted);
        command
    };
    #[cfg(not(windows))]
    let mut command = {
        let mut command = Command::new("/usr/bin/open");
        command.arg(path);
        command
    };
    command.spawn().map_err(err)?;
    Ok(())
}

#[tauri::command]
fn reveal(desk: State<'_, Desk>) -> Result<(), String> {
    let output = desk
        .last_output
        .lock()
        .unwrap()
        .clone()
        .ok_or("尚未產生檔案")?;
    if !output.folder.is_dir() {
        return Err("資料夾已被移動".into());
    }
    launch(&output.folder)
}

#[tauri::command]
fn open_corrected(desk: State<'_, Desk>) -> Result<(), String> {
    let copy = desk
        .last_output
        .lock()
        .unwrap()
        .as_ref()
        .and_then(|output| output.corrected.clone())
        .ok_or("這次轉換沒有校正版")?;
    // The user may have moved or replaced it since the conversion.
    if !is_regular(&copy) {
        return Err("校正版已被移動或取代".into());
    }
    launch(&copy)
}

#[tauri::command]
fn test_done(app: tauri::AppHandle, desk: State<'_, Desk>, ok: bool) {
    if desk.smoke {
        println!("WebView self-test: {ok}, output {}", desk.home.display());
        app.exit(if ok { 0 } else { 1 });
    }
}

fn main() {
    tauri::Builder::default()
        .setup(|app| {
            let desk = Desk::new(app)?;
            app.manage(desk);
            Ok(())
        })
        .on_window_event(|window, event| {
            if matches!(event, tauri::WindowEvent::CloseRequested { .. }) {
                let _ = window.state::<Desk>().runner.cancel();
            }
        })
        .invoke_handler(tauri::generate_handler![
            boot,
            pick_pdf,
            pick_folder,
            preview,
            convert,
            differences,
            cancel,
            reveal,
            open_corrected,
            test_done
        ])
        .run(tauri::generate_context!())
        .expect("OCR2EPUB");
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn distinguish_model_only_suggestions_from_ocr_evidence() {
        let row = |category: &str, signal: &str| {
            serde_json::from_value::<Difference>(json!({
                "page":1,"before":"","original":"甲","after":"","candidate":"乙",
                "category":category,"lm":{"top":"乙","signal":signal}
            }))
            .unwrap()
        };
        let model = row("model", "context_only");
        assert!(model.priority() > row("single", "ocr_agrees").priority());
        assert!(model.priority() > row("single", "possible_gap").priority());
        assert_eq!(serde_json::to_value(model).unwrap()["category"], "model");
    }
    #[test]
    fn visual_evidence_reorders_suggestions_without_hiding_any() {
        let row = |signal: &str, verdict: Option<&str>| {
            let mut value = json!({
                "page":1,"before":"","original":"甲","after":"","candidate":"乙",
                "category":"single","lm":{"signal":signal},"options":{"tesseract":"乙"}
            });
            if let Some(verdict) = verdict {
                value["visual"] = json!({"reading":"乙","verdict":verdict,"weight":2});
            }
            serde_json::from_value::<Difference>(value).unwrap()
        };
        let level = |signal, verdict| row(signal, verdict).priority();
        assert_eq!(level("uncertain", Some("candidate")), 0);
        assert!(level("uncertain", Some("new")) > level("uncertain", None));
        assert!(level("uncertain", Some("other")) < level("uncertain", None));
        assert!(level("uncertain", Some("original")) > level("uncertain", None));
        // Conflicting evidence stays ahead of places without any signal.
        assert!(level("ocr_agrees", Some("original")) < level("uncertain", None));

        let value = serde_json::to_value(row("uncertain", Some("candidate"))).unwrap();
        assert_eq!(
            value["visual"],
            json!({"reading":"乙","verdict":"candidate","weight":2})
        );
        assert_eq!(value["options"]["tesseract"], "乙");
        let plain = serde_json::to_value(row("uncertain", None)).unwrap();
        assert!(plain.get("visual").is_none());
    }
    #[test]
    fn disabled_visual_check_is_not_sent_to_the_engine() {
        let mut value = json!({"language":"en","engine":"tesseract","title":"test","pages":"all",
            "force":false,"proof":true,"visual":{"provider":"off"}});
        let send = |value: &Value| {
            serde_json::to_value(serde_json::from_value::<Options>(value.clone()).unwrap()).unwrap()
        };
        assert!(send(&value).get("visual").is_none());
        value["visual"] = json!({"provider":"vllm","limit":7});
        assert_eq!(send(&value)["visual"]["limit"], 7);
    }
    #[test]
    fn options_disallow_custom_destinations() {
        let options = json!({"language":"en","engine":"tesseract","title":"test","pages":"all","force":false,"proof":false});
        assert!(serde_json::from_value::<Options>(options.clone()).is_ok());
        for mode in [
            "auto", "cpu", "hardware", "ane", "tiny4", "tiny6", "hybrid", "invalid",
        ] {
            let mut value = options.clone();
            value["acceleration"] = json!(mode);
            assert_eq!(
                serde_json::from_value::<Options>(value).is_ok(),
                mode != "invalid" && (mode != "ane" || cfg!(target_os = "macos"))
            );
        }
        let mut extra = options;
        extra["folder"] = json!("/tmp");
        assert!(serde_json::from_value::<Options>(extra).is_err());
    }
    #[test]
    fn corrections_need_a_chinese_proof_and_an_explicit_choice() {
        let sent = |language: &str, proof: bool, choice: Option<bool>| {
            let mut value = json!({"language":language,"engine":"tesseract","title":"test",
                "pages":"all","force":true,"proof":proof});
            if let Some(choice) = choice {
                value["autoCorrect"] = json!(choice);
            }
            let options: Options = serde_json::from_value(value).unwrap();
            serde_json::to_value(options.check().unwrap()).unwrap()["autoCorrect"].clone()
        };
        for language in ["zh-Hant", "zh-Hans"] {
            assert_eq!(sent(language, true, Some(true)), true);
            assert_eq!(sent(language, true, Some(false)), false);
            assert_eq!(sent(language, true, None), false);
            assert_eq!(sent(language, false, Some(true)), false);
        }
        assert_eq!(sent("en", true, Some(true)), false);
    }
    #[test]
    fn book_shapes_are_on_for_corrections_unless_declined() {
        let sent = |correct: bool, choice: Option<bool>| {
            let mut value = json!({"language":"zh-Hant","engine":"tesseract","title":"test",
                "pages":"all","force":true,"proof":true,"autoCorrect":correct});
            if let Some(choice) = choice {
                value["bookGlyphs"] = json!(choice);
            }
            let options: Options = serde_json::from_value(value).unwrap();
            serde_json::to_value(options.check().unwrap()).unwrap()["bookGlyphs"].clone()
        };
        assert_eq!(sent(true, None), true);
        assert_eq!(sent(true, Some(true)), true);
        assert_eq!(sent(true, Some(false)), false);
        for choice in [None, Some(true), Some(false)] {
            assert_eq!(sent(false, choice), false);
        }
    }

    /// A conversion result in a new folder. `book` names the original.
    fn converted(test: &str, book: &str) -> (PathBuf, PathBuf, Value) {
        let parent = std::env::temp_dir().join(format!("correction-{test}-{}", std::process::id()));
        let job = parent.join("書,名-1");
        std::fs::create_dir_all(job.join("proof")).unwrap();
        std::fs::write(job.join(book), "original").unwrap();
        let result = json!({"folder":job,"file":job.join(book),"review":2,
            "correction":{"checked":5,"applied":1,"file":job.join(CORRECTED),
                "book":{"samples":40,"characters":12,"compared":3,"applied":1,"vetoed":1}}});
        (parent, job, result)
    }

    #[test]
    fn only_the_fixed_copy_beside_the_original_is_accepted() {
        let (parent, job, result) = converted("paths", "book.epub");
        let copy = job.join(CORRECTED);
        let refuse = |change: &dyn Fn(&mut Value)| {
            let mut result = result.clone();
            change(&mut result);
            let output = accept(&mut result, &parent).unwrap();
            assert!(output.corrected.is_none() && output.folder == job);
            assert_eq!(result["file"], json!(job.join("book.epub")));
            let correction = &result["correction"];
            assert!(correction["file"].is_null() && correction["applied"] == 0);
            // What was learned stays true. Only the claim about the copy does not.
            assert_eq!(
                correction["book"],
                json!({"samples":40,"characters":12,"compared":3,"applied":0,"vetoed":1})
            );
            correction["error"].as_str().unwrap().to_owned()
        };
        assert!(refuse(&|_| {}).contains("無效"), "missing file");

        std::fs::write(&copy, "corrected").unwrap();
        let mut good = result.clone();
        let output = accept(&mut good, &parent).unwrap();
        assert_eq!(output.corrected.as_deref(), Some(copy.as_path()));
        assert_eq!(good, result);

        let elsewhere = parent.join(CORRECTED);
        std::fs::write(&elsewhere, "other").unwrap();
        for bad in [
            json!(elsewhere),
            json!(job.join("../corrected.epub")),
            json!(job.join("book.epub")),
            json!(CORRECTED),
            json!(""),
            json!(7),
            Value::Null,
        ] {
            refuse(&|result| result["correction"]["file"] = bad.clone());
        }
        // The reason given by the engine is more useful than a general one.
        let message = refuse(&|result| {
            result["correction"]["file"] = Value::Null;
            result["correction"]["error"] = json!("空間不足");
        });
        assert_eq!(message, "空間不足");

        std::fs::remove_file(&copy).unwrap();
        std::fs::create_dir(&copy).unwrap();
        refuse(&|_| {});
        std::fs::remove_dir(&copy).unwrap();
        #[cfg(unix)]
        {
            std::os::unix::fs::symlink(&elsewhere, &copy).unwrap();
            refuse(&|_| {});
        }
        std::fs::remove_dir_all(parent).unwrap();
    }

    #[test]
    fn the_original_is_never_offered_as_the_corrected_copy() {
        for book in ["corrected.epub", "Corrected.epub"] {
            let (parent, _, mut result) = converted(book, book);
            assert!(accept(&mut result, &parent).unwrap().corrected.is_none());
            assert!(result["correction"]["file"].is_null());
            std::fs::remove_dir_all(parent).unwrap();
        }
    }

    #[test]
    fn results_without_corrections_stay_as_they_are() {
        let (parent, job, mut result) = converted("none", "book.epub");
        for correction in [
            None,
            Some(json!({"checked":5,"applied":0,"file":null})),
            Some(json!({"checked":5,"applied":0,"file":null,
                "book":{"samples":0,"characters":0,"compared":0,"applied":0,"vetoed":0}})),
            Some(json!({"checked":0,"applied":0,"file":null,"error":"無法讀取字型"})),
        ] {
            result.as_object_mut().unwrap().remove("correction");
            if let Some(correction) = correction {
                result["correction"] = correction;
            }
            let before = result.clone();
            assert!(accept(&mut result, &parent).unwrap().corrected.is_none());
            assert_eq!(result, before);
        }
        assert!(accept(&mut result, &job).is_err());
        result["folder"] = json!(parent.join(".."));
        assert!(accept(&mut result, &parent).is_err());
        std::fs::remove_dir_all(parent).unwrap();
    }

    #[test]
    fn places_are_only_called_corrected_when_the_copy_exists() {
        let (parent, job, _) = converted("report", "book.epub");
        let row = |glyph: Value| {
            let mut row = json!({"page":1,"before":"","original":"未","after":"","candidate":"末",
                "category":"single","lm":null,"options":{"tesseract":"末"}});
            if !glyph.is_null() {
                row["glyph"] = glyph;
            }
            row
        };
        let applied = json!({"status":"applied","reason":"字形相符","originalScore":0.41,"candidateScore":0.93});
        let review = json!({"status":"review","reason":"差距不足","originalScore":null,"candidateScore":0.5});
        let report = |rows: Vec<Value>| {
            let file = job.join("proof/proof.json");
            std::fs::write(file, json!({"issues":rows}).to_string()).unwrap();
        };
        let load = |corrected: Option<PathBuf>| {
            load_differences(&Output {
                folder: job.clone(),
                corrected,
            })
            .map(|items| serde_json::to_value(items).unwrap())
        };
        report(vec![
            row(applied.clone()),
            row(review.clone()),
            row(Value::Null),
        ]);

        let items = load(Some(job.join(CORRECTED))).unwrap();
        assert_eq!(items[0]["glyph"], applied);
        assert_eq!(items[1]["glyph"], review);
        assert!(items[2].get("glyph").is_none());

        let items = load(None).unwrap();
        assert_eq!(items[0]["glyph"]["status"], "review");
        assert!(items[0]["glyph"]["reason"]
            .as_str()
            .unwrap()
            .contains("原文"));
        assert_eq!(items[0]["glyph"]["candidateScore"], 0.93);
        assert_eq!(items[1]["glyph"], review);

        report(vec![row(json!({"status":"maybe","reason":""}))]);
        assert!(load(None).is_err());

        // Evidence from the book reaches the interface unchanged, including missing samples.
        let with = |glyph: &Value, book: Value| {
            let mut glyph = glyph.clone();
            glyph["book"] = book;
            glyph
        };
        let support = with(
            &applied,
            json!({"originalSamples":7,"candidateSamples":3,"originalScore":0.38,
                "candidateScore":0.96,"decision":"support"}),
        );
        let veto = with(
            &review,
            json!({"originalSamples":7,"candidateSamples":3,"originalScore":0.95,
                "candidateScore":0.52,"decision":"veto"}),
        );
        let incomplete = with(
            &review,
            json!({"originalSamples":1,"candidateSamples":0,"originalScore":0.9,
                "candidateScore":null,"decision":"inconclusive"}),
        );
        report(vec![
            row(support.clone()),
            row(veto.clone()),
            row(incomplete.clone()),
        ]);
        let items = load(Some(job.join(CORRECTED))).unwrap();
        assert_eq!(items[0]["glyph"], support);
        assert_eq!(items[1]["glyph"], veto);
        assert_eq!(items[2]["glyph"], incomplete);
        let items = load(None).unwrap();
        assert_eq!(items[0]["glyph"]["status"], "review");
        assert_eq!(items[0]["glyph"]["book"], support["book"]);

        let mut unknown = support;
        unknown["book"]["decision"] = json!("certain");
        report(vec![row(unknown)]);
        assert!(load(None).is_err());
        std::fs::remove_dir_all(parent).unwrap();
    }

    /// The glyph as the interface gets it.
    fn shown(glyph: Value) -> Value {
        let mut glyph: Glyph = serde_json::from_value(glyph).unwrap();
        glyph.check_position();
        serde_json::to_value(glyph).unwrap()
    }

    fn placed(method: &str) -> Value {
        json!({"status":"review","reason":"差距不足","originalScore":null,"candidateScore":0.5,
            "box400dpi":[1226,1655,58,56],"segment":{"method":method,"pageSize":[2332,3307],
                "rawBox":[1166,1653,180,60],"reason":"依筆畫投影定位"}})
    }

    #[test]
    fn valid_positions_reach_the_interface() {
        for method in ["refined", "fallback", "uncertain"] {
            let glyph = shown(placed(method));
            assert_eq!(glyph["segment"]["method"], method);
            assert_eq!(glyph["segment"]["reason"], "依筆畫投影定位");
            assert_eq!(glyph["segment"]["pageSize"], json!([2332.0, 3307.0]));
            assert_eq!(
                glyph["segment"]["rawBox"],
                json!([1166.0, 1653.0, 180.0, 60.0])
            );
            assert_eq!(glyph["box400dpi"], json!([1226.0, 1655.0, 58.0, 56.0]));
        }
        // The whole page is the largest possible rectangle.
        let mut edge = placed("refined");
        edge["box400dpi"] = json!([0, 0, 2332, 3307]);
        assert!(shown(edge)["box400dpi"].is_array());
        // An uncertain place may only have the rectangle from OCR.
        let mut uncertain = placed("uncertain");
        uncertain.as_object_mut().unwrap().remove("box400dpi");
        let uncertain = shown(uncertain);
        assert!(uncertain.get("box400dpi").is_none() && uncertain["segment"].is_object());
    }

    #[test]
    fn older_and_malformed_positions_keep_the_rest_of_the_place() {
        let plain = json!({"status":"review","reason":"差距不足","originalScore":null,"candidateScore":0.5});
        assert_eq!(shown(plain.clone()), plain);
        for change in [
            ("/segment", Value::Null),
            ("/segment", json!("refined")),
            ("/segment/method", json!("certain")),
            ("/segment/pageSize", json!([0, 0])),
            ("/segment/pageSize", json!([2332])),
            ("/segment/pageSize", json!([1000, 3307])),
            ("/segment/rawBox", json!([-1, 0, 20, 20])),
            ("/segment/rawBox", json!([0, 0, 0, 20])),
            ("/segment/rawBox", json!([2320, 0, 20, 20])),
            ("/segment/rawBox", json!([0, 0, "20", 20])),
        ] {
            let mut glyph = placed("refined");
            *glyph.pointer_mut(change.0).unwrap() = change.1;
            assert_eq!(shown(glyph), plain);
        }
        for bounds in [
            json!([0, 3300, 20, 20]),
            json!([0, 0, 20, -5]),
            json!([0, 0]),
            json!("0,0,20,20"),
            Value::Null,
        ] {
            let mut glyph = placed("refined");
            glyph["box400dpi"] = bounds;
            let glyph = shown(glyph);
            assert!(glyph.get("box400dpi").is_none());
            assert!(glyph["segment"].is_object());
        }
    }

    #[test]
    fn the_loaded_report_only_contains_checked_positions() {
        let (parent, job, _) = converted("position", "book.epub");
        let mut outside = placed("refined");
        outside["segment"]["rawBox"] = json!([2320, 0, 20, 20]);
        let rows: Vec<_> = [placed("refined"), outside]
            .into_iter()
            .map(|glyph| {
                json!({"page":1,"before":"","original":"未","after":"","candidate":"末",
                    "category":"single","lm":null,"glyph":glyph})
            })
            .collect();
        let file = job.join("proof/proof.json");
        std::fs::write(file, json!({"issues":rows}).to_string()).unwrap();
        let items = load_differences(&Output {
            folder: job,
            corrected: None,
        })
        .unwrap();
        let items = serde_json::to_value(items).unwrap();
        assert!(items[0]["glyph"]["segment"].is_object());
        assert!(items[1]["glyph"].get("segment").is_none());
        assert!(items[1]["glyph"].get("box400dpi").is_none());
        assert_eq!(items[1]["glyph"]["candidateScore"], 0.5);
        std::fs::remove_dir_all(parent).unwrap();
    }
}

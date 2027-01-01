#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod scheduler;
mod visual;
use scheduler::{Reply, Runner};
use serde::Deserialize;
use serde_json::{json, Value};
use std::{
    collections::BTreeMap,
    io::BufReader,
    path::PathBuf,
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
    last_output: Arc<Mutex<Option<PathBuf>>>,
    smoke: bool,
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
    proof: bool,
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
    let options = Options {
        visual: options.visual.check(options.proof)?,
        ..options
    };
    let desk = desk.inner().clone();
    let folder = desk.folder.lock().unwrap().clone();
    tauri::async_runtime::spawn_blocking(move || {
        let result = desk.run(
            json!({"action":"convert","path":path,"options":options,
            "folder":folder,"cache":desk.home.join("cache")}),
            Some(progress),
        )?;
        let job = PathBuf::from(result["folder"].as_str().ok_or("找不到輸出資料夾")?);
        if job.parent() != Some(folder.as_path()) || !job.is_dir() {
            return Err("輸出資料夾無效".into());
        }
        *desk.last_output.lock().unwrap() = Some(job);
        Ok(result)
    })
    .await
    .map_err(err)?
}

// Keep coordinates and the full report on disk. The interface only needs the snippets that the
// user can compare to the scan, and which reading suggested what.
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
}

impl Difference {
    fn priority(&self) -> u8 {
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

#[derive(Deserialize, serde::Serialize)]
struct Prediction {
    top: Option<String>,
    signal: Option<String>,
}

#[derive(Deserialize)]
struct Report {
    issues: Vec<Difference>,
}

#[tauri::command]
async fn differences(desk: State<'_, Desk>) -> Result<Vec<Difference>, String> {
    let folder = desk
        .last_output
        .lock()
        .unwrap()
        .clone()
        .ok_or("尚未產生檔案")?;
    tauri::async_runtime::spawn_blocking(move || {
        let file = std::fs::File::open(folder.join("proof/proof.json")).map_err(err)?;
        let mut report: Report = serde_json::from_reader(BufReader::new(file)).map_err(err)?;
        // Preserve reading order within each group. Keep the on-disk offsets in page order.
        report.issues.sort_by_key(Difference::priority);
        Ok(report.issues)
    })
    .await
    .map_err(err)?
}

#[tauri::command]
fn cancel(desk: State<'_, Desk>) -> Result<bool, String> {
    desk.runner.cancel()
}

#[tauri::command]
fn reveal(desk: State<'_, Desk>) -> Result<(), String> {
    let output = desk
        .last_output
        .lock()
        .unwrap()
        .clone()
        .ok_or("尚未產生檔案")?;
    if !output.is_dir() {
        return Err("資料夾已被移動".into());
    }
    let opener = if cfg!(windows) {
        "explorer.exe"
    } else {
        "/usr/bin/open"
    };
    Command::new(opener).arg(output).spawn().map_err(err)?;
    Ok(())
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
}

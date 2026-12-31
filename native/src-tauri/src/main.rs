#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use serde::Deserialize;
use serde_json::{json, Value};
use std::{
    io::{BufRead, BufReader, Write},
    path::{Path, PathBuf},
    process::{Child, Command, Stdio},
    sync::{Arc, Mutex},
};
use tauri::{ipc::Channel, Manager, State};

type Reply = Result<Value, String>;
#[derive(Default)]
struct Running {
    child: Option<Child>,
    cancelled: bool,
}

#[derive(Clone)]
struct Desk {
    python: PathBuf,
    worker: PathBuf,
    bundled: bool,
    home: PathBuf,
    folder: Arc<Mutex<PathBuf>>,
    last_output: Arc<Mutex<Option<PathBuf>>>,
    running: Arc<Mutex<Running>>,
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
        let engine = paths.resource_dir()?.join("engine");
        let mut python = engine.join(if cfg!(windows) {
            "runtime/python.exe"
        } else {
            "runtime/bin/python3.12"
        });
        let mut worker = engine.join("app/worker.py");
        let bundled = python.is_file();
        if cfg!(debug_assertions) && !bundled {
            let project = Path::new(env!("CARGO_MANIFEST_DIR"))
                .parent()
                .unwrap()
                .parent()
                .unwrap();
            python = project.join(if cfg!(windows) {
                ".venv/Scripts/python.exe"
            } else {
                ".venv/bin/python"
            });
            worker = project.join("native/worker.py");
        }
        Ok(Self {
            python,
            worker,
            bundled,
            home,
            folder: Arc::new(Mutex::new(folder)),
            last_output: Default::default(),
            running: Default::default(),
            smoke,
        })
    }

    fn cancel(&self) -> Result<bool, String> {
        let mut state = self.running.lock().unwrap();
        if let Some(child) = state.child.as_mut() {
            if child.try_wait().map_err(err)?.is_none() {
                child.kill().map_err(err)?;
                state.cancelled = true;
                return Ok(true);
            }
        }
        Ok(false)
    }

    // One reader owns stdout. Only short state transitions hold the mutex,
    // so cancel and window close can stop a worker blocked in native OCR.
    fn run(&self, request: Value, progress: Option<Channel<Value>>) -> Reply {
        let mut command = Command::new(&self.python);
        command
            .args(["-I", "-B", "-u", "-X", "utf8"])
            .arg(&self.worker)
            .current_dir(self.worker.parent().ok_or("缺少轉換核心")?)
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .env("OCR2EPUB_DESKTOP", if self.bundled { "1" } else { "0" });
        #[cfg(windows)]
        {
            use std::os::windows::process::CommandExt;
            command.creation_flags(0x08000000);
        }
        let (mut stdin, stdout) = {
            let mut state = self.running.lock().unwrap();
            if state.child.is_some() {
                return Err("另一個任務正在執行".into());
            }
            let mut child = command
                .spawn()
                .map_err(|e| format!("無法啟動本機轉換核心。{e}"))?;
            let pipes = (child.stdin.take().unwrap(), child.stdout.take().unwrap());
            state.child = Some(child);
            state.cancelled = false;
            pipes
        };
        let input = stdin.write_all(request.to_string().as_bytes());
        drop(stdin);
        let mut reply = Err("轉換核心未回傳結果，請檢查安裝檔案。".to_string());
        let mut failed = input.is_err();
        for line in BufReader::new(stdout).lines() {
            let Ok(line) = line else {
                failed = true;
                break;
            };
            if let Some(message) = parse(&line) {
                match message["kind"].as_str() {
                    Some("progress") => {
                        if let Some(channel) = &progress {
                            let _ = channel.send(message);
                        }
                    }
                    Some("result") => reply = Ok(message),
                    Some("error") => {
                        reply = Err(message["message"]
                            .as_str()
                            .unwrap_or("處理失敗")
                            .to_string())
                    }
                    _ => {}
                }
            }
        }
        let mut state = self.running.lock().unwrap();
        let mut child = state.child.take().unwrap();
        if failed {
            let _ = child.kill();
        }
        let status = child.wait().map_err(err)?;
        if state.cancelled {
            return Err("CANCELLED".into());
        }
        if failed || (!status.success() && reply.is_ok()) {
            return Err("轉換程序意外中斷".into());
        }
        reply
    }
}

fn parse(line: &str) -> Option<Value> {
    serde_json::from_str(line.strip_prefix("OCR2EPUB:")?).ok()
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
        Ok(json!({"folder":folder,"mac":cfg!(target_os="macos"),"sample":sample}))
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

#[derive(Deserialize, serde::Serialize)]
#[serde(deny_unknown_fields)]
struct Options {
    language: String,
    engine: String,
    title: String,
    pages: String,
    force: bool,
    proof: bool,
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

// Keep coordinates, model predictions and the full report on disk. The
// interface only needs the snippets that the user can compare to the scan.
#[derive(Deserialize, serde::Serialize)]
struct Difference {
    page: u32,
    before: String,
    original: String,
    after: String,
    candidate: String,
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
        let report: Report = serde_json::from_reader(BufReader::new(file)).map_err(err)?;
        Ok(report.issues)
    })
    .await
    .map_err(err)?
}

#[tauri::command]
fn cancel(desk: State<'_, Desk>) -> Result<bool, String> {
    desk.cancel()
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
                let _ = window.state::<Desk>().cancel();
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
    #[cfg(unix)]
    #[test]
    fn cancel_worker_then_start_another() {
        use std::{fs, thread, time::Duration};
        let home = std::env::temp_dir().join(format!("worker-test-{}", std::process::id()));
        fs::create_dir(&home).unwrap();
        let worker = home.join("stub.py");
        fs::write(
            &worker,
            r#"import json, sys, time
if json.load(sys.stdin)["wait"]:
    time.sleep(10)
print('OCR2EPUB:{"kind":"result"}')
"#,
        )
        .unwrap();
        let desk = Desk {
            python: "python3".into(),
            worker,
            bundled: false,
            home: home.clone(),
            folder: Default::default(),
            last_output: Default::default(),
            running: Default::default(),
            smoke: false,
        };
        let other = desk.clone();
        let task = thread::spawn(move || other.run(json!({"wait":true}), None));
        for _ in 0..200 {
            if desk.running.lock().unwrap().child.is_some() {
                break;
            }
            thread::sleep(Duration::from_millis(10));
        }
        assert_eq!(
            desk.run(json!({"wait":false}), None).unwrap_err(),
            "另一個任務正在執行"
        );
        assert!(desk.cancel().unwrap());
        assert_eq!(task.join().unwrap().unwrap_err(), "CANCELLED");
        assert!(!desk.cancel().unwrap());
        assert_eq!(
            desk.run(json!({"wait":false}), None).unwrap()["kind"],
            "result"
        );
        fs::remove_file(&desk.worker).unwrap();
        fs::remove_dir(home).unwrap();
    }

    #[test]
    fn protocol_ignores_library_output() {
        assert!(parse("diagnostic").is_none());
        assert!(parse("OCR2EPUB:not json").is_none());
        assert_eq!(parse("OCR2EPUB:{\"current\":2}").unwrap()["current"], 2);
    }
    #[test]
    fn options_disallow_custom_destinations() {
        let options = json!({"language":"en","engine":"tesseract","title":"test","pages":"all","force":false,"proof":false});
        assert!(serde_json::from_value::<Options>(options.clone()).is_ok());
        let mut extra = options;
        extra["folder"] = json!("/tmp");
        assert!(serde_json::from_value::<Options>(extra).is_err());
    }
}

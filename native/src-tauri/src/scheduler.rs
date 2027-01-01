//! A single desktop job owns a bounded set of isolated worker processes.
//! Page text never crosses this boundary. Workers exchange validated cache entries.
use serde_json::{json, Value};
use std::{
    collections::HashMap,
    io::{BufRead, BufReader, Write},
    path::PathBuf,
    process::{Child, Command, Stdio},
    sync::{Arc, Mutex},
    thread,
};

pub type Reply = Result<Value, String>;
type Notify<'a> = &'a (dyn Fn(Value) + Sync);
#[derive(Default)]
struct State {
    active: bool,
    children: HashMap<u32, Child>,
    cancelled: bool,
}

#[derive(Clone)]
pub struct Runner {
    worker: PathBuf,
    state: Arc<Mutex<State>>,
}

fn parse(line: &str) -> Option<Value> {
    serde_json::from_str(line.strip_prefix("OCR2EPUB:")?).ok()
}

pub fn engine_path(folder: &std::path::Path) -> PathBuf {
    folder.join(if cfg!(windows) {
        "ocr2epub-engine.exe"
    } else {
        "ocr2epub-engine"
    })
}

pub fn capacity() -> usize {
    thread::available_parallelism().map_or(1, |n| (n.get() / 2).clamp(1, 4))
}

fn proof_tasks(
    options: &Value,
    limit: usize,
    pages: usize,
    embedded: bool,
) -> Vec<(&'static str, usize, usize)> {
    let mut tasks = vec![];
    if options["language"] != "en" {
        tasks.push(("bert", 0, 1));
    }
    if options["engine"] == "apple-vision" {
        tasks.push(("zoom", 0, 1));
        // Embedded text pages have no primary Vision cache entry. Prepare them
        // alongside the other passes instead of blocking the final comparison.
        if embedded {
            tasks.push(("vision", 0, 1));
        }
    }
    let parts = limit.min(pages);
    for part in 0..parts {
        for stage in ["detail", "tesseract"] {
            tasks.push((stage, part, parts));
        }
    }
    tasks
}

impl Runner {
    pub fn new(worker: PathBuf) -> Self {
        Self {
            worker,
            state: Default::default(),
        }
    }
    pub fn cancel(&self) -> Result<bool, String> {
        let mut state = self.state.lock().unwrap();
        if !state.active {
            return Ok(false);
        }
        state.cancelled = true;
        let mut error = None;
        for child in state.children.values_mut() {
            if let Err(e) = child.kill() {
                if !matches!(child.try_wait(), Ok(Some(_))) {
                    error = Some(e.to_string())
                }
            }
        }
        error.map_or(Ok(true), Err)
    }
    pub fn run(&self, request: Value, notify: Notify<'_>) -> Reply {
        {
            let mut state = self.state.lock().unwrap();
            if state.active {
                return Err("另一個任務正在執行".into());
            }
            state.active = true;
            state.cancelled = false;
        }
        let result = self.dispatch(request, notify);
        let mut state = self.state.lock().unwrap();
        state.active = false;
        if state.cancelled {
            return Err("CANCELLED".into());
        }
        result
    }

    fn dispatch(&self, mut request: Value, notify: Notify<'_>) -> Reply {
        if request["action"] != "convert" {
            return self.call(&request, notify);
        }
        let options = &request["options"];
        let limit = options["workers"].as_u64().unwrap_or(0);
        let batch = options["batch"].as_u64().unwrap_or(1);
        if limit > 4 || !(1..=4).contains(&batch) {
            return Err("無效的執行設定".into());
        }
        let limit = if limit == 0 {
            capacity()
        } else {
            limit as usize
        };
        if limit == 1 {
            return self.call(&request, notify);
        }
        let proof = options["proof"] == true;
        let mut events = vec![];
        if options["engine"] == "tesseract" && options["force"] == true {
            let tasks = (0..limit).map(|i| ("primary", i, limit)).collect();
            events.extend(self.pool(&request, tasks, limit, "primary", notify));
        }
        request["deferProof"] = json!(proof);
        let mut result = self.call(&request, notify)?;
        if proof && result["pdfHash"].is_string() {
            let tasks = proof_tasks(
                &request["options"],
                limit,
                result["pages"].as_u64().ok_or("缺少頁數")? as usize,
                result["embeddedPages"]
                    .as_array()
                    .is_some_and(|v| !v.is_empty()),
            );
            request["epub"] = result["file"].clone();
            request["pdfHash"] = result["pdfHash"].clone();
            request["textHash"] = result["textHash"].clone();
            request["epubHash"] = result["epubHash"].clone();
            events.extend(self.pool(&request, tasks, limit, "parallel", notify));
            request["action"] = json!("finish");
            notify(json!({"stage":"validate","current":0,"total":1}));
            match self.call(&request, notify) {
                Ok(summary) => result["review"] = summary["review"].clone(),
                Err(e) => result["warning"] = json!(format!("已輸出 EPUB。額外校對未完成。{e}")),
            }
        }
        result["preparation"] = json!(events);
        Ok(result)
    }

    // A failed preparation is recoverable: conversion and final proofing both
    // validate cached pages and compute misses using the serial implementation.
    fn pool(
        &self,
        request: &Value,
        tasks: Vec<(&str, usize, usize)>,
        limit: usize,
        stage: &str,
        notify: Notify<'_>,
    ) -> Vec<Value> {
        let count = tasks.len();
        let queue = Mutex::new(tasks.into_iter().enumerate());
        let progress = Mutex::new(vec![0usize; count]);
        let results = Mutex::new(vec![]);
        thread::scope(|scope| {
            for _ in 0..limit.min(count) {
                scope.spawn(|| loop {
                    if self.state.lock().unwrap().cancelled {
                        break;
                    }
                    let Some((index, (name, part, parts))) = queue.lock().unwrap().next() else {
                        break;
                    };
                    let mut work = request.clone();
                    work["action"] = json!("prepare");
                    work["stage"] = json!(name);
                    work["part"] = json!(part);
                    work["count"] = json!(parts);
                    let update = |pct: usize| {
                        let mut p = progress.lock().unwrap();
                        if pct <= p[index] {
                            return;
                        }
                        p[index] = pct;
                        let done = p.iter().sum::<usize>();
                        notify(json!({
                            "kind": "progress", "stage": stage, "current": done,
                            "total": count * 1000, "workers": limit, "task":name, "part":part
                        }));
                    };
                    let started = std::time::Instant::now();
                    let result = self.call(&work, &|event| {
                        let current = event["current"].as_u64();
                        let total = event["total"].as_u64();
                        if let (Some(n), Some(t)) = (current, total) {
                            if t > 0 && n <= t {
                                update((1000 * n / t) as usize);
                            }
                        }
                    });
                    update(1000);
                    let mut stats = match result {
                        Ok(v) => v,
                        Err(e) => json!({"retry":e}),
                    };
                    stats["seconds"] = json!(started.elapsed().as_secs_f64());
                    stats["stage"] = json!(name);
                    stats["part"] = json!(part);
                    results.lock().unwrap().push(stats);
                });
            }
        });
        results.into_inner().unwrap()
    }

    fn call(&self, request: &Value, notify: Notify<'_>) -> Reply {
        let mut command = Command::new(&self.worker);
        command
            .current_dir(self.worker.parent().ok_or("缺少轉換核心")?)
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .env_remove("TESSDATA_PREFIX")
            .env("OMP_THREAD_LIMIT", "1");
        match &request["options"]["acceleration"] {
            Value::Null => {} // CLI benchmarks may supply OCR2EPUB_ACCEL directly.
            Value::String(mode)
                if matches!(
                    mode.as_str(),
                    "auto" | "cpu" | "hardware" | "tiny4" | "tiny6" | "hybrid"
                ) || (cfg!(target_os = "macos") && mode == "ane") =>
            {
                command.env("OCR2EPUB_ACCEL", mode);
                #[cfg(target_os = "macos")]
                if mode == "hardware" || mode == "ane" {
                    if let Some(cache) = request["cache"].as_str() {
                        command.env("OCR2EPUB_COREML_CACHE", cache);
                    }
                }
            }
            _ => return Err("無效的硬體加速設定".into()),
        }
        #[cfg(windows)]
        {
            use std::os::windows::process::CommandExt;
            command.creation_flags(0x08000000);
        }
        let (id, mut stdin, stdout) = {
            let mut state = self.state.lock().unwrap();
            if state.cancelled {
                return Err("CANCELLED".into());
            }
            let mut child = command
                .spawn()
                .map_err(|e| format!("無法啟動本機轉換核心。{e}"))?;
            let pipes = (
                child.id(),
                child.stdin.take().unwrap(),
                child.stdout.take().unwrap(),
            );
            state.children.insert(child.id(), child);
            pipes
        };
        let mut failed = stdin.write_all(request.to_string().as_bytes()).is_err();
        drop(stdin);
        let mut reply = Err("轉換核心未回傳結果，請檢查安裝檔案。".to_string());
        for line in BufReader::new(stdout).lines() {
            let Ok(line) = line else {
                failed = true;
                break;
            };
            if let Some(msg) = parse(&line) {
                match msg["kind"].as_str() {
                    Some("progress") => notify(msg),
                    Some("result") => reply = Ok(msg),
                    Some("error") => {
                        reply = Err(msg["message"].as_str().unwrap_or("處理失敗").to_string())
                    }
                    _ => {}
                }
            }
        }
        let mut child = self.state.lock().unwrap().children.remove(&id).unwrap();
        if failed {
            let _ = child.kill();
        }
        let status = child.wait().map_err(|e| e.to_string())?;
        if failed || (!status.success() && reply.is_ok()) {
            return Err("轉換程序意外中斷".into());
        }
        reply
    }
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
        use std::os::unix::fs::PermissionsExt;
        let worker = home.join("stub");
        fs::write(
            &worker,
            r#"#!/bin/sh
request=$(cat)
case "$request" in
  *'"wait":true'*) exec sleep 10 ;;
  *) echo 'OCR2EPUB:{"kind":"result"}' ;;
esac
"#,
        )
        .unwrap();
        fs::set_permissions(&worker, fs::Permissions::from_mode(0o700)).unwrap();
        let desk = Runner::new(worker);
        let other = desk.clone();
        let task = thread::spawn(move || {
            other.run(json!({"wait":true,"action":"convert","options":{"force":true,"engine":"tesseract","workers":3}}), &|_|{})
        });
        for _ in 0..200 {
            if desk.state.lock().unwrap().children.len() == 3 {
                break;
            }
            thread::sleep(Duration::from_millis(10));
        }
        assert_eq!(
            desk.run(json!({"wait":false}), &|_| {}).unwrap_err(),
            "另一個任務正在執行"
        );
        assert_eq!(desk.state.lock().unwrap().children.len(), 3);
        assert!(desk.cancel().unwrap());
        assert_eq!(task.join().unwrap().unwrap_err(), "CANCELLED");
        assert!(!desk.cancel().unwrap());
        assert_eq!(
            desk.run(json!({"wait":false}), &|_| {}).unwrap()["kind"],
            "result"
        );
        let with = |mode| desk.run(json!({"options":{"acceleration":mode}}), &|_| {});
        assert_eq!(with("hybrid").unwrap()["kind"], "result");
        assert_eq!(with("unknown").unwrap_err(), "無效的硬體加速設定");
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
    fn bounded_tasks() {
        let opts = json!({"engine":"apple-vision","language":"zh-Hans"});
        let jobs = proof_tasks(&opts, 4, 250, false);
        assert!(!jobs.contains(&("vision", 0, 1)));
        assert!(proof_tasks(&opts, 4, 250, true).contains(&("vision", 0, 1)));
        for pass in ["tesseract", "detail"] {
            let mut numbers: Vec<_> = jobs
                .iter()
                .filter(|t| t.0 == pass)
                .flat_map(|t| (t.1..250).step_by(t.2))
                .collect();
            numbers.sort();
            assert_eq!(numbers, (0..250).collect::<Vec<_>>());
        }
        assert_eq!(
            proof_tasks(&json!({"engine":"tesseract","language":"en"}), 4, 1, true).len(),
            2
        );
    }
}

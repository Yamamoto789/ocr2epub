//! Measure the same process scheduler as the desktop app, without launching a window.
//! Arguments: trusted packaged engine directory and path to a local JSON request.
#[allow(dead_code)] // Cancellation belongs to the desktop window.
#[path = "../src/scheduler.rs"]
mod scheduler;

use serde_json::{json, Value};
use std::{env, fs, path::PathBuf, time::Instant};

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let mut paths = env::args_os().skip(1);
    let engine = PathBuf::from(paths.next().ok_or("missing engine directory")?).canonicalize()?;
    let request: Value =
        serde_json::from_slice(&fs::read(paths.next().ok_or("missing request")?)?)?;
    if request["action"] != "convert" || !request["options"].is_object() {
        return Err("expected conversion".into());
    }
    let python = engine.join(if cfg!(windows) {
        "runtime/python.exe"
    } else {
        "runtime/bin/python3.12"
    });
    let runner = scheduler::Runner::new(python, engine.join("app/worker.py"), true);
    let start = Instant::now();
    let result = runner.run(request, &|message| {
        println!(
            "{}",
            json!({"elapsed":start.elapsed().as_secs_f64(),"progress":message})
        );
    })?;
    println!(
        "{}",
        json!({"elapsed":start.elapsed().as_secs_f64(),"result":result})
    );
    Ok(())
}

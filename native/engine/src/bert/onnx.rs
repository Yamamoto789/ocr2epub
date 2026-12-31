//! The local model on ONNX Runtime, loaded from the application's own resource folder.

use super::Network;
use anyhow::{anyhow, bail, ensure, Context, Result};
use ort::{session::Session as OrtSession, value::Tensor};
use sha2::{Digest, Sha256};
use std::{
    fs::File,
    panic::{catch_unwind, AssertUnwindSafe},
    path::Path,
};

pub(super) const VOCABULARY_FILE: &str = "bert-base-chinese/vocab.txt";
const MODEL_FILE: &str = "bert-base-chinese/model_quantized.onnx";
const DIGESTS: [(&str, &str); 2] = [
    (
        MODEL_FILE,
        "918f5023c235d9667f543c81fe00f6a324c5c41b8c5e335db2ce7ed6e249b739",
    ),
    (
        VOCABULARY_FILE,
        "45bbac6b341c319adc98a532532882e91a9cefc0329aa57bac9ae761c27b291c",
    ),
];
const LIBRARY: &str = if cfg!(windows) {
    "onnxruntime.dll"
} else if cfg!(target_os = "macos") {
    "libonnxruntime.dylib"
} else {
    "libonnxruntime.so"
};
/// Same as the Python implementation, so both use a comparable share of the processor.
const THREADS: usize = 3;

pub(super) struct Session(OrtSession);

fn failed(error: ort::Error) -> anyhow::Error {
    anyhow!("ONNX Runtime: {error}")
}

fn sha256_file(path: &Path) -> Result<String> {
    let mut file = File::open(path)?;
    let mut hash = Sha256::new();
    std::io::copy(&mut file, &mut hash)?;
    Ok(hex::encode(hash.finalize()))
}

impl Session {
    /// Check the pinned files, then start the runtime and load the model.
    pub(super) fn open(resources: &Path) -> Result<Self> {
        for (name, expected) in DIGESTS {
            let digest = sha256_file(&resources.join(name))
                .with_context(|| format!("Missing model file: {name}"))?;
            ensure!(digest == expected, "Incorrect model file: {name}");
        }
        // An absolute path keeps the loader away from every other copy of the library.
        let library = std::path::absolute(resources.join(LIBRARY))?;
        ensure!(library.is_file(), "Missing runtime library: {LIBRARY}");
        let library = library
            .to_str()
            .context("The resource folder needs a Unicode path")?;
        // `ort` panics if the library is damaged or too old. The report can fail without
        // taking the finished book with it.
        catch_unwind(AssertUnwindSafe(|| {
            start(library, &resources.join(MODEL_FILE))
        }))
        .unwrap_or_else(|_| bail!("Could not load {LIBRARY}"))
        .map(Self)
    }
}

fn start(library: &str, model: &Path) -> Result<OrtSession> {
    // Only the first call in a process takes effect; later ones find the same library.
    ort::init_from(library)
        .with_telemetry(false)
        .commit()
        .map_err(failed)?;
    OrtSession::builder()
        .and_then(|builder| builder.with_intra_threads(THREADS))
        .and_then(|builder| builder.commit_from_file(model))
        .map_err(failed)
}

impl Network for Session {
    fn infer(
        &mut self,
        ids: Vec<i64>,
        width: usize,
        cells: &[(usize, usize)],
        read: &mut dyn FnMut(&[f32]) -> Result<()>,
    ) -> Result<()> {
        let (size, rows) = (ids.len(), ids.len() / width);
        let tensor = |values: Vec<i64>| Tensor::from_array(([rows, width], values)).map_err(failed);
        let (ids, attention) = (tensor(ids)?, tensor(vec![1; size])?);
        let segments = tensor(vec![0; size])?;
        let outputs = self
            .0
            .run(ort::inputs![
                "input_ids" => ids,
                "attention_mask" => attention,
                "token_type_ids" => segments,
            ])
            .map_err(failed)?;
        let logits = outputs.get("logits").context("Invalid model output")?;
        let (shape, logits) = logits.try_extract_tensor::<f32>().map_err(failed)?;
        let vocabulary = match shape[..] {
            [a, b, vocabulary] if a == rows as i64 && b == width as i64 => vocabulary as usize,
            _ => bail!("Invalid model output"),
        };
        for &(row, column) in cells {
            let first = (row * width + column) * vocabulary;
            let cell = logits.get(first..first + vocabulary);
            read(cell.context("Invalid model output")?)?;
        }
        Ok(())
    }
}

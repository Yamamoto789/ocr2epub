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
// On M1 four threads outperformed higher counts for these short windows.
// Cap at available parallelism and keep the prior limit for other targets.
fn threads() -> usize {
    let max = if cfg!(all(target_os = "macos", target_arch = "aarch64"))
        && super::backend() == "accelerate"
    {
        4
    } else {
        3
    };
    std::thread::available_parallelism().map_or(max, |n| n.get().min(max))
}

pub(super) struct Session {
    runtime: OrtSession,
    masked: bool,
    #[cfg(target_os = "macos")]
    decoder: Option<super::accelerate::Decoder>,
}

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
    }
}

fn start(library: &str, model: &Path) -> Result<Session> {
    // Only the first call in a process takes effect; later ones find the same library.
    ort::init_from(library)
        .with_telemetry(false)
        .commit()
        .map_err(failed)?;
    let build = || {
        OrtSession::builder()
            .and_then(|builder| builder.with_intra_threads(threads()))
            .map_err(failed)
    };
    #[cfg(target_os = "macos")]
    if super::backend() == "accelerate" {
        let (bytes, decoder) = super::accelerate::Decoder::split(model)?;
        let runtime = build()?.commit_from_memory(&bytes).map_err(failed)?;
        return Ok(Session {
            runtime,
            masked: false,
            decoder: Some(decoder),
        });
    }
    if super::backend() == "masked" {
        let bytes = super::accelerate::masked_graph(model)?;
        let runtime = build()?.commit_from_memory(&bytes).map_err(failed)?;
        return Ok(Session {
            runtime,
            masked: true,
            #[cfg(target_os = "macos")]
            decoder: None,
        });
    }
    let builder = build()?;
    #[cfg(target_os = "macos")]
    let builder = if super::backend() == "coreml" {
        use ort::execution_providers::CoreMLExecutionProvider;
        builder
            .with_execution_providers([CoreMLExecutionProvider::default()
                .build()
                .error_on_failure()])
            .map_err(failed)?
    } else {
        builder
    };
    #[cfg(windows)]
    let builder = if super::backend() == "directml" {
        use ort::execution_providers::DirectMLExecutionProvider;
        builder
            .with_parallel_execution(false)
            .map_err(failed)?
            .with_memory_pattern(false)
            .map_err(failed)?
            .with_execution_providers([DirectMLExecutionProvider::default()
                .build()
                .error_on_failure()])
            .map_err(failed)?
    } else {
        builder
    };
    Ok(Session {
        masked: false,
        runtime: builder.commit_from_file(model).map_err(failed)?,
        #[cfg(target_os = "macos")]
        decoder: None,
    })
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
        if self.masked {
            ensure!(
                !cells.is_empty() && cells.iter().all(|&(r, c)| r < rows && c < width),
                "Invalid mask positions"
            );
            let pairs: Vec<i64> = cells
                .iter()
                .flat_map(|&(r, c)| [r as i64, c as i64])
                .collect();
            let indices = Tensor::from_array(([cells.len(), 2], pairs)).map_err(failed)?;
            let outputs = self
                .runtime
                .run(ort::inputs![
                    "input_ids" => ids,
                    "attention_mask" => attention,
                    "token_type_ids" => segments,
                    "masked_positions" => indices,
                ])
                .map_err(failed)?;
            let (shape, logits) = outputs[0].try_extract_tensor::<f32>().map_err(failed)?;
            ensure!(
                shape[..] == [cells.len() as i64, super::VOCABULARY as i64],
                "Invalid masked output"
            );
            for row in logits.chunks_exact(super::VOCABULARY) {
                read(row)?;
            }
            return Ok(());
        }
        let outputs = self
            .runtime
            .run(ort::inputs![
                "input_ids" => ids,
                "attention_mask" => attention,
                "token_type_ids" => segments,
            ])
            .map_err(failed)?;
        #[cfg(target_os = "macos")]
        if let Some(decoder) = &mut self.decoder {
            let (shape, hidden) = outputs[0].try_extract_tensor::<f32>().map_err(failed)?;
            ensure!(
                shape[..] == [rows as i64, width as i64, 768],
                "Invalid encoder output"
            );
            return decoder.project(hidden, width, cells, read);
        }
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

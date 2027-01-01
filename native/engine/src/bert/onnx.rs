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
const VOCAB_DIGEST: &str = "45bbac6b341c319adc98a532532882e91a9cefc0329aa57bac9ae761c27b291c";
const LIBRARY: &str = if cfg!(windows) {
    "onnxruntime.dll"
} else if cfg!(target_os = "macos") {
    "libonnxruntime.dylib"
} else {
    "libonnxruntime.so"
};
// On M1 four threads outperformed higher counts for these short windows.
// Cap at available parallelism and keep the prior limit for other targets.
fn threads(backend: &str) -> usize {
    let max = if cfg!(all(target_os = "macos", target_arch = "aarch64"))
        && matches!(backend, "accelerate" | "tiny4" | "tiny6")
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
    fixed: bool,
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
    #[cfg(test)]
    pub(super) fn open(resources: &Path) -> Result<Self> {
        Self::open_for(resources, super::backend())
    }
    pub(super) fn open_for(resources: &Path, backend: &str) -> Result<Self> {
        let selected = super::model(backend);
        for (name, expected) in [
            (selected.file, selected.digest),
            (VOCABULARY_FILE, VOCAB_DIGEST),
        ] {
            let digest = sha256_file(&resources.join(name))
                .with_context(|| format!("Missing model file: {name}"))?;
            ensure!(digest == expected, "Incorrect model file: {name}");
        }
        // An absolute path keeps the loader away from every other copy of the library.
        let filename = if backend == "directml-fp" {
            "onnxruntime-directml.dll"
        } else {
            LIBRARY
        };
        let library = std::path::absolute(resources.join(filename))?;
        ensure!(library.is_file(), "Missing runtime library: {filename}");
        let library = library
            .to_str()
            .context("The resource folder needs a Unicode path")?;
        // `ort` panics if the library is damaged or too old. The report can fail without
        // taking the finished book with it.
        catch_unwind(AssertUnwindSafe(|| {
            start(
                library,
                &resources.join(selected.file),
                backend,
                super::fused_attention(backend),
            )
        }))
        .unwrap_or_else(|_| bail!("Could not load {filename}"))
    }
}

fn start(library: &str, model: &Path, backend: &str, fused: bool) -> Result<Session> {
    // Only the first call in a process takes effect; later ones find the same library.
    ort::init_from(library)
        .with_telemetry(false)
        .commit()
        .map_err(failed)?;
    let fixed = matches!(backend, "coreml-fp" | "coreml-ane" | "directml-fp");
    let mut builder = OrtSession::builder()
        .and_then(|builder| builder.with_intra_threads(threads(backend)))
        .map_err(failed)?;
    if fixed {
        builder = builder
            .with_optimization_level(ort::session::builder::GraphOptimizationLevel::Level1)
            .map_err(failed)?;
        if let Some(profile) = std::env::var_os("OCR2EPUB_ORT_PROFILE") {
            builder = builder
                .with_profiling(Path::new(&profile))
                .map_err(failed)?;
        }
    }
    #[cfg(target_os = "macos")]
    if matches!(backend, "coreml-fp" | "coreml-ane") {
        use ort::execution_providers::coreml::{
            CoreMLComputeUnits, CoreMLExecutionProvider, CoreMLModelFormat,
        };
        let mut ep = CoreMLExecutionProvider::default()
            .with_static_input_shapes(true)
            .with_model_format(CoreMLModelFormat::NeuralNetwork)
            .with_compute_units(if backend == "coreml-ane" {
                CoreMLComputeUnits::CPUAndNeuralEngine
            } else {
                CoreMLComputeUnits::CPUAndGPU
            });
        if let Some(dir) = std::env::var_os("OCR2EPUB_COREML_CACHE") {
            let dir = Path::new(&dir).join(format!("coreml-fp-v1-{}", super::REVISION));
            super::cache::create_folder(&dir)?;
            ep = ep.with_model_cache_dir(dir.to_string_lossy());
        }
        builder = builder
            .with_execution_providers([ep.build().error_on_failure()])
            .map_err(failed)?;
    }
    #[cfg(windows)]
    if backend == "directml-fp" {
        use ort::execution_providers::DirectMLExecutionProvider;
        builder = builder
            .with_parallel_execution(false)
            .map_err(failed)?
            .with_memory_pattern(false)
            .map_err(failed)?
            .with_execution_providers([DirectMLExecutionProvider::default()
                .build()
                .error_on_failure()])
            .map_err(failed)?;
    }
    #[cfg(target_os = "macos")]
    if matches!(backend, "accelerate" | "coreml-fp" | "coreml-ane") {
        let (bytes, decoder) = super::accelerate::Decoder::split(model, fused, fixed)?;
        let runtime = builder.commit_from_memory(&bytes).map_err(failed)?;
        return Ok(Session {
            runtime,
            masked: false,
            fixed,
            decoder: Some(decoder),
        });
    }
    if matches!(backend, "masked" | "directml-fp") {
        let bytes = super::accelerate::masked_graph(model, fused, fixed)?;
        let runtime = builder.commit_from_memory(&bytes).map_err(failed)?;
        return Ok(Session {
            runtime,
            masked: true,
            fixed,
            #[cfg(target_os = "macos")]
            decoder: None,
        });
    }
    Ok(Session {
        fixed,
        masked: super::model(backend).compact,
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
        if !self.fixed {
            return self.run(ids, width, None, cells, read);
        }
        const N: usize = super::accelerate::FIXED_WIDTH;
        ensure!(
            (1..=N).contains(&width) && ids.len().is_multiple_of(width) && !cells.is_empty(),
            "Invalid hardware window"
        );
        // Split equal-length batches without reordering the requested positions.
        for group in cells.chunk_by(|a, b| a.0 == b.0) {
            let r = group[0].0;
            ensure!(
                r < ids.len() / width && group.iter().all(|&(_, c)| c < width),
                "Invalid hardware cell"
            );
            let mut row = vec![0; N];
            row[..width].copy_from_slice(&ids[r * width..(r + 1) * width]);
            let positions: Vec<_> = group.iter().map(|&(_, c)| (0, c)).collect();
            self.run(row, N, Some(width), &positions, read)?;
        }
        Ok(())
    }
}

impl Session {
    fn run(
        &mut self,
        ids: Vec<i64>,
        width: usize,
        valid: Option<usize>,
        cells: &[(usize, usize)],
        read: &mut dyn FnMut(&[f32]) -> Result<()>,
    ) -> Result<()> {
        let (size, rows) = (ids.len(), ids.len() / width);
        let mut mask = vec![1; size];
        if let Some(valid) = valid {
            mask[valid..].fill(0);
        }

        let tensor = |values: Vec<i64>| Tensor::from_array(([rows, width], values)).map_err(failed);
        let (ids, attention) = (tensor(ids)?, tensor(mask)?);
        let segments = tensor(vec![0; size])?;
        if self.masked {
            ensure!(
                !cells.is_empty() && cells.iter().all(|&(r, c)| r < rows && c < width),
                "Invalid mask positions"
            );
            let mut pairs: Vec<i64> = cells
                .iter()
                .flat_map(|&(r, c)| [r as i64, c as i64])
                .collect();
            // DirectML can compile a single shape for all mask groups. The
            // extra gathers read CLS and their independent logits are discarded.
            let count = if self.fixed {
                super::accelerate::MASK_SLOTS
            } else {
                cells.len()
            };
            ensure!(cells.len() <= count, "Too many mask positions");
            pairs.resize(count * 2, 0);
            let indices = Tensor::from_array(([count, 2], pairs)).map_err(failed)?;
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
                shape[..] == [count as i64, super::VOCABULARY as i64],
                "Invalid masked output"
            );
            for row in logits.chunks_exact(super::VOCABULARY).take(cells.len()) {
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

/// Compare the same decoder on either side of fusion, so differences here
/// cannot be hidden by rounding the scores or picking the same top token.
#[test]
#[ignore = "needs the local model and ONNX Runtime"]
fn real_model_attention_parity() -> Result<()> {
    if !matches!(super::backend(), "accelerate" | "masked") {
        return Ok(());
    }
    let resources = std::env::var_os("OCR2EPUB_TEST_RESOURCES").context("Missing resources")?;
    let resources = Path::new(&resources);
    let mut configured = Session::open(resources)?;
    let mut alternate = start(
        std::path::absolute(resources.join(LIBRARY))?
            .to_str()
            .context("Invalid library path")?,
        &resources.join(super::model("cpu").file),
        super::backend(),
        !super::fused_attention(super::backend()),
    )?;
    for (rows, width) in [(1, 3), (1, 39), (1, 194), (2, 178), (3, 67), (4, 194)] {
        let mut ids = (0..rows * width)
            .map(|i| (110 + i * 37 % 7000) as i64)
            .collect::<Vec<_>>();
        let mut cells = vec![];
        for row in 0..rows {
            ids[row * width] = 101;
            ids[(row + 1) * width - 1] = 102;
            for column in (1 + row..width - 1).step_by(7) {
                ids[row * width + column] = 103;
                cells.push((row, column));
            }
        }
        let logits = |session: &mut Session| -> Result<Vec<f32>> {
            let mut result = Vec::new();
            session.infer(ids.clone(), width, &cells, &mut |v| {
                result.extend_from_slice(v);
                Ok(())
            })?;
            ensure!(result.len() == cells.len() * super::VOCABULARY);
            Ok(result)
        };
        let a = logits(&mut configured)?;
        let b = logits(&mut alternate)?;
        if let Some(i) = a.iter().zip(&b).position(|(x, y)| x != y) {
            bail!(
                "Attention mismatch {rows} x {width} at {i}: {} vs {}",
                a[i],
                b[i]
            );
        }
    }
    Ok(())
}

/// Exercise the floating point graph, padded mask and the portable GatherND
/// decoder on the local runtime even when the host has no GPU.
#[test]
#[ignore = "needs the local model and ONNX Runtime"]
fn real_model_fixed_windows() -> Result<()> {
    let dir = std::env::var_os("OCR2EPUB_TEST_RESOURCES").context("Missing model")?;
    let dir = Path::new(&dir);
    let mut session = if matches!(super::backend(), "coreml-fp" | "coreml-ane" | "directml-fp") {
        Session::open(dir)?
    } else {
        let model = dir.join(super::model("cpu").file);
        ensure!(sha256_file(&model)? == super::model("cpu").digest);
        ort::init_from(
            std::path::absolute(dir.join(LIBRARY))?
                .to_string_lossy()
                .into_owned(),
        )
        .with_telemetry(false)
        .commit()
        .map_err(failed)?;
        let bytes = super::accelerate::masked_graph(&model, false, true)?;
        let runtime = OrtSession::builder()
            .and_then(|b| b.with_intra_threads(threads(super::backend())))
            .and_then(|b| b.commit_from_memory(&bytes))
            .map_err(failed)?;
        Session {
            runtime,
            masked: true,
            fixed: true,
            #[cfg(target_os = "macos")]
            decoder: None,
        }
    };
    let mut predictions = vec![];
    let mut read = |v: &[f32]| {
        ensure!(v.len() == super::VOCABULARY && v.iter().all(|f| f.is_finite()));
        predictions.push(super::softmax::best(v).context("Invalid output")?.0);
        Ok(())
    };
    let a = [101, 2769, 103, 102];
    let b = [101, 103, 2769, 102];
    session.infer([a, b].concat(), 4, &[(1, 1), (0, 2)], &mut read)?;
    session.infer(b.to_vec(), 4, &[(0, 1)], &mut read)?;
    session.infer(a.to_vec(), 4, &[(0, 2)], &mut read)?;
    ensure!(session.infer(a.to_vec(), 4, &[(0, 4)], &mut read).is_err());
    ensure!(session
        .infer(vec![1; 195], 195, &[(0, 1)], &mut read)
        .is_err());
    ensure!(predictions.len() == 4 && predictions[..2] == predictions[2..]);
    Ok(())
}

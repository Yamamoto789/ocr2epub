//! Split the pinned ONNX graph immediately before its final vocabulary projection.
//! The transformer and its dynamic quantization still see every input token. Only
//! the requested rows of the last, independent linear layer need scores.
#[cfg(target_os = "macos")]
use anyhow::Context;
use anyhow::{ensure, Result};
use prost::{bytes::Bytes, Message};
use std::path::Path;

mod attention;
mod hardware;
pub(super) const MASK_SLOTS: usize = super::WINDOW.div_ceil(super::STRIDE);
pub(super) use hardware::WIDTH as FIXED_WIDTH;

#[cfg(target_os = "macos")]
const WIDTH: usize = 768;
const VOCAB: usize = super::VOCABULARY;
#[cfg(target_os = "macos")]
const EMB: &str = "bert.embeddings.word_embeddings.weight";
const HIDDEN: &str = "/cls/predictions/transform/LayerNorm/Add_1_output_0";

// Minimal ONNX wire schema for this exact SHA-256-verified graph. Keep the
// retained nodes and initializers opaque so attributes and tensors round-trip.
#[derive(Message)]
struct Model {
    #[prost(int64, tag = "1")]
    ir: i64,
    #[prost(message, required, tag = "7")]
    graph: Graph,
    #[prost(bytes = "bytes", repeated, tag = "8")]
    opset: Vec<Bytes>,
}
#[derive(Message)]
struct Graph {
    #[prost(bytes = "bytes", repeated, tag = "1")]
    nodes: Vec<Bytes>,
    #[prost(string, tag = "2")]
    name: String,
    #[prost(bytes = "bytes", repeated, tag = "5")]
    tensors: Vec<Bytes>,
    #[prost(bytes = "bytes", repeated, tag = "11")]
    inputs: Vec<Bytes>,
    #[prost(message, repeated, tag = "12")]
    outputs: Vec<Value>,
}
#[derive(Message)]
struct Node {
    #[prost(string, repeated, tag = "1")]
    inputs: Vec<String>,
    #[prost(string, repeated, tag = "2")]
    outputs: Vec<String>,
    #[prost(string, tag = "3")]
    name: String,
    #[prost(string, tag = "4")]
    op: String,
    #[prost(bytes = "bytes", repeated, tag = "5")]
    attributes: Vec<Bytes>,
    #[prost(string, tag = "7")]
    domain: String,
}
#[cfg(target_os = "macos")]
#[derive(Message)]
struct Tensor {
    #[prost(float, repeated, tag = "4")]
    floats: Vec<f32>,
    #[prost(int32, repeated, tag = "5")]
    ints: Vec<i32>,
    #[prost(string, tag = "8")]
    name: String,
    #[prost(bytes = "bytes", tag = "9")]
    data: Bytes,
}
#[derive(Message)]
struct Value {
    #[prost(string, tag = "1")]
    name: String,
    #[prost(message, required, tag = "2")]
    ty: Type,
}
#[derive(Message)]
struct Type {
    #[prost(message, required, tag = "1")]
    tensor: TensorType,
}
#[derive(Message)]
struct TensorType {
    #[prost(int32, tag = "1")]
    elem: i32,
    #[prost(message, required, tag = "2")]
    shape: Shape,
}
#[derive(Message)]
struct Shape {
    #[prost(message, repeated, tag = "1")]
    dim: Vec<Dimension>,
}
#[derive(Message)]
struct Dimension {
    #[prost(int64, optional, tag = "1")]
    size: Option<i64>,
    #[prost(string, optional, tag = "2")]
    param: Option<String>,
}

/// Portable masked projection. Add a GatherND before the pinned decoder MatMul so
/// ONNX Runtime projects only the requested [batch, column] pairs. Keep all
/// original vocabulary weights, bias and opset.
pub(super) fn masked_graph(path: &Path, fused: bool, fixed: bool) -> Result<Vec<u8>> {
    let mut model = Model::decode(Bytes::from(std::fs::read(path)?))?;
    if fixed {
        hardware::prepare(&mut model)?;
    } else if fused {
        attention::fuse(&mut model)?;
    }
    let graph = &mut model.graph;
    let mask_dim = || Dimension {
        size: fixed.then_some(MASK_SLOTS as i64),
        param: (!fixed).then(|| "masked_count".to_owned()),
    };
    let fixed = |size| Dimension {
        size: Some(size),
        param: None,
    };
    ensure!(
        graph.outputs.len() == 1 && graph.inputs.len() == 3,
        "Unexpected model interface"
    );
    let output = &mut graph.outputs[0];
    let dims = &mut output.ty.tensor.shape.dim;
    ensure!(
        output.name == "logits" && dims.len() == 3 && dims[2].size == Some(VOCAB as i64),
        "Unknown logits shape"
    );
    *dims = vec![mask_dim(), fixed(VOCAB as i64)];
    let positions = Value {
        name: "masked_positions".into(),
        ty: Type {
            tensor: TensorType {
                elem: 7, // ONNX INT64
                shape: Shape {
                    dim: vec![mask_dim(), fixed(2)],
                },
            },
        },
    };
    graph.inputs.push(positions.encode_to_vec().into());
    for i in 0..graph.nodes.len() {
        let mut node = Node::decode(graph.nodes[i].clone())?;
        if node.name != "/cls/predictions/decoder/MatMul" {
            continue;
        }
        ensure!(
            node.op == "MatMul" && node.inputs.len() == 2 && node.inputs[0] == HIDDEN,
            "Unexpected projection"
        );
        node.inputs[0] = "masked_hidden".into();
        let select = Node {
            inputs: vec![HIDDEN.into(), positions.name],
            outputs: vec![node.inputs[0].clone()],
            name: "SelectMasked".into(),
            op: "GatherND".into(),
            ..Default::default()
        };
        graph.nodes[i] = node.encode_to_vec().into();
        graph.nodes.insert(i, select.encode_to_vec().into());
        return Ok(model.encode_to_vec());
    }
    anyhow::bail!("Missing decoder projection")
}

#[cfg(target_os = "macos")]
pub(super) struct Decoder {
    weights: Vec<f32>,
    bias: Vec<f32>,
    // Reuse the projection buffers across masks, windows and pages. SGEMM
    // overwrites every output element because beta is zero.
    rows: Vec<f32>,
    logits: Vec<f32>,
}
#[cfg(target_os = "macos")]
impl Decoder {
    pub(super) fn split(path: &Path, fused: bool, fixed: bool) -> Result<(Vec<u8>, Self)> {
        let mut model = Model::decode(Bytes::from(std::fs::read(path)?))?;
        if fixed {
            hardware::prepare(&mut model)?;
        } else if fused {
            attention::fuse(&mut model)?;
        }
        let graph = &mut model.graph;
        let mut removed = 0;
        let mut retained = vec![];
        for raw in graph.nodes.drain(..) {
            let node = Node::decode(raw.clone())?;
            match node.name.as_str() {
                "Transpose_1268"
                | "bert.embeddings.word_embeddings.weight_transposed_DequantizeLinear"
                | "/cls/predictions/decoder/MatMul"
                | "/cls/predictions/decoder/Add" => removed += 1,
                _ => retained.push(raw),
            }
        }
        ensure!(
            removed == 4 && graph.outputs.len() == 1,
            "Unexpected decoder graph"
        );
        graph.nodes = retained;
        let output = &mut graph.outputs[0];
        let dims = &mut output.ty.tensor.shape.dim;
        ensure!(
            output.name == "logits" && dims.len() == 3 && dims[2].size == Some(VOCAB as i64),
            "Unknown logits shape"
        );
        output.name = HIDDEN.to_owned();
        dims[2].size = Some(WIDTH as i64);
        let mut weight = Bytes::new();
        let mut scale = None;
        let mut zero = None;
        let mut bias = vec![];
        let mut kept = vec![];
        for raw in graph.tensors.drain(..) {
            let t = Tensor::decode(raw.clone())?;
            if t.name == "cls.predictions.bias" {
                bias = t
                    .data
                    .chunks_exact(4)
                    .map(|c| f32::from_le_bytes(c.try_into().unwrap()))
                    .collect();
                continue;
            }
            match t.name.strip_prefix(EMB) {
                Some("_quantized") => weight = t.data,
                Some("_scale") => scale = t.floats.first().copied(),
                Some("_zero_point") => zero = t.ints.first().copied(),
                _ => {}
            }
            kept.push(raw)
        }
        graph.tensors = kept;
        let s = scale.context("Missing embedding scale")?;
        let z = zero.context("Missing embedding zero point")?;
        ensure!(
            bias.len() == VOCAB && weight.len() == WIDTH * VOCAB && s.is_finite() && s > 0.,
            "Unexpected projection"
        );
        let weights = weight
            .iter()
            .map(|&v| (i32::from(v) - z) as f32 * s)
            .collect();
        Ok((
            model.encode_to_vec(),
            Self {
                weights,
                bias,
                rows: Vec::new(),
                logits: Vec::new(),
            },
        ))
    }

    pub(super) fn project(
        &mut self,
        hidden: &[f32],
        width: usize,
        cells: &[(usize, usize)],
        read: &mut dyn FnMut(&[f32]) -> Result<()>,
    ) -> Result<()> {
        ensure!(
            !cells.is_empty() && cells.len() <= i32::MAX as usize,
            "Invalid cell count"
        );
        let rows = &mut self.rows;
        rows.clear();
        rows.reserve(cells.len() * WIDTH);
        for &(r, c) in cells {
            ensure!(
                r < hidden.len() / WIDTH / width && c < width,
                "Invalid projection cell"
            );
            let start = (r * width + c) * WIDTH;
            rows.extend_from_slice(&hidden[start..start + WIDTH]);
        }
        let out = &mut self.logits;
        out.resize(cells.len() * VOCAB, 0.);
        // Row-major input [masked, 768] times transposed embeddings [21128, 768].
        // All three buffers have checked dimensions and remain live for this synchronous call.
        unsafe {
            cblas_sgemm(
                101,
                111,
                112,
                cells.len() as i32,
                VOCAB as i32,
                WIDTH as i32,
                1.,
                rows.as_ptr(),
                WIDTH as i32,
                self.weights.as_ptr(),
                WIDTH as i32,
                0.,
                out.as_mut_ptr(),
                VOCAB as i32,
            );
        }
        for row in out.chunks_exact_mut(VOCAB) {
            for (v, b) in row.iter_mut().zip(&self.bias) {
                *v += b
            }
            read(row)?;
        }
        Ok(())
    }
}
#[cfg(target_os = "macos")]
#[link(name = "Accelerate", kind = "framework")]
extern "C" {
    fn cblas_sgemm(
        layout: i32,
        trans_a: i32,
        trans_b: i32,
        m: i32,
        n: i32,
        k: i32,
        alpha: f32,
        a: *const f32,
        lda: i32,
        b: *const f32,
        ldb: i32,
        beta: f32,
        c: *mut f32,
        ldc: i32,
    );
}

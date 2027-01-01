//! Split the pinned ONNX graph immediately before its final vocabulary projection.
//! The transformer and its dynamic quantization still see every input token. Only
//! the requested rows of the last, independent linear layer need scores.
use anyhow::{ensure, Context, Result};
use prost::{bytes::Bytes, Message};
use std::path::Path;

const WIDTH: usize = 768;
const VOCAB: usize = 21_128;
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
    #[prost(string, tag = "3")]
    name: String,
}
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

pub(super) struct Decoder {
    weights: Vec<f32>,
    bias: Vec<f32>,
}
impl Decoder {
    pub(super) fn split(path: &Path) -> Result<(Vec<u8>, Self)> {
        let mut model = Model::decode(Bytes::from(std::fs::read(path)?))?;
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
        Ok((model.encode_to_vec(), Self { weights, bias }))
    }

    pub(super) fn project(
        &self,
        hidden: &[f32],
        width: usize,
        cells: &[(usize, usize)],
        read: &mut dyn FnMut(&[f32]) -> Result<()>,
    ) -> Result<()> {
        ensure!(
            !cells.is_empty() && cells.len() <= i32::MAX as usize,
            "Invalid cell count"
        );
        let mut rows = Vec::with_capacity(cells.len() * WIDTH);
        for &(r, c) in cells {
            ensure!(
                r < hidden.len() / WIDTH / width && c < width,
                "Invalid projection cell"
            );
            let start = (r * width + c) * WIDTH;
            rows.extend_from_slice(&hidden[start..start + WIDTH]);
        }
        let mut out = vec![0f32; cells.len() * VOCAB];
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

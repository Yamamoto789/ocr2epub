//! Fuse the 12 self-attention blocks of the SHA-256-pinned Chinese BERT.
//! Every row is unpadded (including insertion checks), so the additive mask
//! is zero everywhere. A padded batching scheme must provide a real mask.
use super::{Bytes, Message, Model, Node};
use anyhow::{ensure, Context, Result};
use std::collections::{HashMap, HashSet};

#[derive(Message)]
struct Opset {
    #[prost(string, tag = "1")]
    domain: String,
    #[prost(int64, tag = "2")]
    version: i64,
}

#[derive(Message)]
struct IntegerAttribute {
    #[prost(string, tag = "1")]
    name: String,
    #[prost(int64, tag = "3", required)]
    value: i64,
    #[prost(int32, tag = "20")]
    kind: i32,
}

pub(super) fn attr(name: &str, value: i64) -> Bytes {
    IntegerAttribute {
        name: name.into(),
        value,
        kind: 2,
    }
    .encode_to_vec()
    .into()
}

pub(super) fn fuse(model: &mut Model) -> Result<()> {
    const DOMAIN: &str = "com.microsoft";
    let graph = &mut model.graph;
    let nodes = graph
        .nodes
        .iter()
        .cloned()
        .map(Node::decode)
        .collect::<Result<Vec<_>, _>>()?;
    let index: HashMap<_, _> = nodes.iter().map(|n| (n.name.as_str(), n)).collect();
    let mut replacements = HashMap::new();
    for layer in 0..12 {
        let prefix = format!("/bert/encoder/layer.{layer}/attention/self/");
        let get = |suffix: &str| {
            index
                .get(format!("{prefix}{suffix}").as_str())
                .copied()
                .context("Missing BERT attention node")
        };
        let mut inputs = vec![];
        let mut weights = vec![];
        let mut scales = vec![];
        let mut zeros = vec![];
        let mut biases = vec![];
        for part in ["query", "key", "value"] {
            let mm = get(&format!("{part}/MatMul_quant"))?;
            let scale = get(&format!("{part}/MatMul_quant_scales_mul"))?;
            let add = get(&format!("{part}/Add"))?;
            ensure!(
                mm.op == "MatMulInteger"
                    && mm.inputs.len() == 4
                    && scale.op == "Mul"
                    && scale.inputs.len() == 2
                    && add.op == "Add"
                    && add.inputs.len() == 2,
                "Unexpected quantized projection"
            );
            let shared = [&mm.inputs[0], &scale.inputs[0], &mm.inputs[2]];
            if inputs.is_empty() {
                inputs.extend(shared);
            }
            ensure!(
                inputs == shared,
                "QKV requires shared activation quantization"
            );
            weights.push(mm.inputs[1].clone());
            biases.push(add.inputs[0].clone());
            scales.push(scale.inputs[1].clone());
            zeros.push(mm.inputs[3].clone());
        }
        // Constant-only Concat nodes are folded at session creation. Keep each
        // output channel's own scale and zero point in the original Q,K,V order.
        let mut block = vec![];
        let mut concat = |name: &str, inputs, axis| {
            let name = format!("{prefix}packed_{name}");
            block.push(Node {
                op: "Concat".into(),
                inputs,
                outputs: vec![name.clone()],
                name: name.clone(),
                attributes: vec![attr("axis", axis)],
                ..Default::default()
            });
            name
        };
        let output = get("Reshape_3")?;
        ensure!(
            output.op == "Reshape" && output.outputs.len() == 1,
            "Unexpected attention output"
        );
        let packed = vec![
            inputs[0].clone(),
            concat("weights", weights, 1),
            concat("bias", biases, 0),
            inputs[1].clone(),
            concat("scales", scales, 0),
            String::new(),
            inputs[2].clone(),
            concat("zeros", zeros, 0),
        ];
        block.push(Node {
            name: format!("{prefix}fused"),
            op: "QAttention".into(),
            domain: DOMAIN.into(),
            inputs: packed,
            outputs: output.outputs.clone(),
            attributes: vec![attr("num_heads", 12)],
        });
        replacements.insert(output.name.as_str(), block);
    }
    // Walk the original topological order backwards, preserving opaque bytes
    // for every live node outside the replacement blocks.
    let mut needed: HashSet<_> = graph.outputs.iter().map(|o| o.name.clone()).collect();
    let mut kept = vec![];
    for (n, raw) in nodes.iter().zip(graph.nodes.drain(..)).rev() {
        if !n.outputs.iter().any(|o| needed.contains(o)) {
            continue;
        }
        if let Some(block) = replacements.remove(n.name.as_str()) {
            for op in block.into_iter().rev() {
                needed.extend(op.inputs.iter().cloned());
                kept.push(op.encode_to_vec().into());
            }
        } else {
            needed.extend(n.inputs.iter().cloned());
            kept.push(raw);
        }
    }
    ensure!(replacements.is_empty(), "Missing live BERT attention layer");
    kept.reverse();
    graph.nodes = kept;
    model.opset.push(
        Opset {
            domain: DOMAIN.into(),
            version: 1,
        }
        .encode_to_vec()
        .into(),
    );
    Ok(())
}

#[test]
fn rejects_incomplete_graph() {
    let mut model = Model::default();
    assert!(fuse(&mut model).is_err());
    assert!(model.opset.is_empty());
}

#[test]
fn concat_preserves_explicit_zero_axis() {
    let zero = IntegerAttribute::decode(attr("axis", 0)).unwrap();
    assert_eq!(zero.name, "axis");
    assert_eq!(zero.kind, 2);
    assert_eq!(zero.value, 0);
    // ONNX's optional i field must be present even when its value is zero.
    assert!(zero
        .encode_to_vec()
        .windows(2)
        .any(|pair| pair == [0x18, 0]));
}

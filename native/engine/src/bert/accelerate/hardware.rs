//! Static, unbatched floating point graph for Core ML and DirectML.
//! This rewrite is only valid for the SHA-256 pinned checkpoint. Its 73 dense
//! weights are symmetric signed INT8 with a separate scale per output column.
//! Let ORT fold Cast + Mul once, before assigning nodes to execution providers.
use super::{attention::attr, Dimension, Message, Model, Node, Value};
use anyhow::{ensure, Context, Result};
use std::collections::HashSet;

pub(crate) const WIDTH: usize = crate::bert::WINDOW + 2 * crate::bert::MARGIN + 2;

pub(super) fn prepare(model: &mut Model) -> Result<()> {
    let graph = &mut model.graph;
    ensure!(
        graph.inputs.len() == 3 && graph.outputs.len() == 1,
        "Unexpected BERT interface"
    );
    for raw in &mut graph.inputs {
        let mut v = Value::decode(raw.clone())?;
        ensure!(
            v.ty.tensor.shape.dim.len() == 2,
            "Unexpected BERT input shape"
        );
        for (dim, size) in v.ty.tensor.shape.dim.iter_mut().zip([1, WIDTH as i64]) {
            *dim = Dimension {
                size: Some(size),
                param: None,
            };
        }
        *raw = v.encode_to_vec().into();
    }
    let dims = &mut graph.outputs[0].ty.tensor.shape.dim;
    ensure!(dims.len() == 3, "Unexpected logits shape");
    for (dim, size) in dims.iter_mut().zip([1, WIDTH as i64]) {
        *dim = Dimension {
            size: Some(size),
            param: None,
        };
    }
    let mut count = 0;
    let mut needed: HashSet<_> = graph.outputs.iter().map(|v| v.name.clone()).collect();
    let mut kept = vec![];
    // The original graph is topologically sorted. Replace the final rescale
    // of each dynamic projection, dropping only now-unreferenced ancestors.
    let nodes = graph
        .nodes
        .iter()
        .cloned()
        .map(Node::decode)
        .collect::<Result<Vec<_>, _>>()?;
    let mm: std::collections::HashMap<_, _> = nodes
        .iter()
        .filter(|n| n.op == "MatMulInteger")
        .map(|n| (n.name.as_str(), n))
        .collect();
    for (node, raw) in nodes.iter().zip(graph.nodes.drain(..)).rev() {
        if !node.outputs.iter().any(|v| needed.contains(v)) {
            continue;
        }
        if let Some(name) = node
            .name
            .strip_suffix("_output_scale_mul")
            .filter(|s| s.ends_with("/MatMul_quant"))
        {
            let proj = mm.get(name).context("Missing INT8 projection")?;
            ensure!(
                node.op == "Mul" && proj.inputs.len() == 4,
                "Unexpected INT8 projection"
            );
            let input = proj.inputs[0]
                .strip_suffix("_quantized")
                .context("Missing activation")?;
            let w = proj.inputs[1]
                .strip_suffix("_quantized")
                .context("Missing weight")?;
            let cast = format!("{w}_fp");
            let weight = format!("{w}_scaled");
            let ops = [
                Node {
                    name: cast.clone(),
                    op: "Cast".into(),
                    inputs: vec![proj.inputs[1].clone()],
                    outputs: vec![cast.clone()],
                    attributes: vec![attr("to", 1)],
                    ..Default::default()
                },
                Node {
                    name: weight.clone(),
                    op: "Mul".into(),
                    inputs: vec![cast, format!("{w}_scale")],
                    outputs: vec![weight.clone()],
                    ..Default::default()
                },
                Node {
                    name: format!("{name}_fp"),
                    op: "MatMul".into(),
                    inputs: vec![input.into(), weight],
                    outputs: node.outputs.clone(),
                    ..Default::default()
                },
            ];
            for op in ops.into_iter().rev() {
                needed.extend(op.inputs.iter().cloned());
                kept.push(op.encode_to_vec().into());
            }
            count += 1;
        } else {
            needed.extend(node.inputs.iter().cloned());
            kept.push(raw);
        }
    }
    ensure!(count == 73, "Unexpected BERT projection count");
    kept.reverse();
    graph.nodes = kept;
    #[derive(Message)]
    struct Name {
        #[prost(string, tag = "8")]
        name: String,
    }
    let mut tensors = vec![];
    for raw in graph.tensors.drain(..) {
        if needed.contains(&Name::decode(raw.clone())?.name) {
            tensors.push(raw)
        }
    }
    graph.tensors = tensors;
    Ok(())
}

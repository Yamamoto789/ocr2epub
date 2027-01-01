"""Build the two pinned, unpadded OCR models offline from UER Flax checkpoints."""
import argparse
import hashlib
from pathlib import Path

import msgpack
import numpy as np
import onnx
from onnx import TensorProto as T, helper as h, numpy_helper

# Upstream revision, LFS object hash. Never unpickle a downloaded checkpoint.
SOURCES = {
    4: ("f22b50972cc3cf472c6cdfdd71ca2635dfbd434c",
        "9abd8fac0e2e3c532f5c937c0d2f515bdbaaca4e124a9bdfee63be0efbd9575b"),
    6: ("e6dae13fcd4eece031be29472ad85c9b7a95625c",
        "7cceabb78291a2e51c57179d169f1397b256d0269be395a1d997b322bb1db50f"),
}
MS = "com.microsoft"


def array(code, data):
    shape, dtype, raw = msgpack.unpackb(data)
    if code != 1 or dtype != "float32":
        raise ValueError("unexpected Flax parameter")
    return np.frombuffer(raw, "<f4").reshape(shape)


def quantize(w):
    # Per output channel. A single tied embedding table is used for both directions.
    scale = np.maximum(np.abs(w).max(axis=0) / 127, np.float32(1e-12))
    return np.rint(w / scale).clip(-127, 127).astype(np.int8), scale


def build(params, depth):
    nodes, weights = [], []

    def constant(value):
        name = f"w{len(weights)}"
        weights.append(numpy_helper.from_array(np.asarray(value), name))
        return name

    def op(kind, *inputs, count=1, **attrs):
        name = f"{kind}_{len(nodes)}"
        outputs = [f"{name}_{i}" for i in range(count)]
        nodes.append(h.make_node(kind, inputs, outputs, name, **attrs))
        return outputs[0] if count == 1 else outputs

    def norm(x, layer):
        p = layer["LayerNorm"]
        return op("LayerNormalization", x, constant(p["scale"]), constant(p["bias"]), epsilon=1e-12)

    def linear(x, w, scale, bias):
        a, s, z = op("DynamicQuantizeLinear", x, count=3)
        product = op("MatMulInteger", a, w, z)
        scaled = op("Mul", op("Cast", product, to=T.FLOAT), op("Mul", s, scale))
        return op("Add", scaled, constant(bias))

    def dense(x, layer):
        w, scale = quantize(layer["kernel"])
        return linear(x, constant(w), constant(scale), layer["bias"])

    def activate(x, layer):
        return op("Gelu", dense(x, layer["dense"]), domain=MS)

    emb = params["bert"]["embeddings"]
    table, scales = quantize(emb["word_embeddings"]["embedding"].T)
    table, scales = constant(table.T), constant(scales)
    ids = "input_ids"
    length = op("Gather", op("Shape", ids), constant(np.int64(1)))
    positions = op("Range", constant(np.int64(0)), length, constant(np.int64(1)))
    words = op("Cast", op("Gather", table, ids), to=T.FLOAT)
    x = op("Mul", words, op("Unsqueeze", op("Gather", scales, ids), constant([2])))
    segments = op("Gather", constant(emb["token_type_embeddings"]["embedding"]), "token_type_ids")
    pos = op("Gather", constant(emb["position_embeddings"]["embedding"]), positions)
    x = norm(op("Add", op("Add", x, segments), pos), emb)
    mask = op("Cast", "attention_mask", to=T.INT32)
    for i in range(depth):
        layer = params["bert"]["encoder"]["layer"][str(i)]
        attention = layer["attention"]
        parts = [attention["self"][key] for key in ("query", "key", "value")]
        w, scale = quantize(np.concatenate([p["kernel"] for p in parts], axis=1))
        bias = np.concatenate([p["bias"] for p in parts])
        a, s, z = op("DynamicQuantizeLinear", x, count=3)
        ctx = op("QAttention", a, constant(w), constant(bias), s, constant(scale),
                 mask, z, constant(np.zeros_like(scale, dtype=np.int8)), domain=MS, num_heads=8 if depth == 4 else 12)
        out = attention["output"]
        x = norm(op("Add", x, dense(ctx, out["dense"])), out)
        ff = activate(x, layer["intermediate"])
        out = layer["output"]
        x = norm(op("Add", x, dense(ff, out["dense"])), out)

    head = params["cls"]["predictions"]
    x = op("GatherND", x, "masked_positions")
    x = norm(activate(x, head["transform"]), head["transform"])
    logits = linear(x, op("Transpose", table, perm=[1, 0]), scales, head["bias"])
    inputs = [h.make_tensor_value_info(name, T.INT64, ["batch", "width"])
              for name in (ids, "attention_mask", "token_type_ids")]
    inputs.append(h.make_tensor_value_info("masked_positions", T.INT64, ["sites", 2]))
    outputs = [h.make_tensor_value_info(logits, T.FLOAT, ["sites", 21128])]
    table_width = 512 if depth == 4 else 768
    graph = h.make_graph(nodes, f"uer/chinese_roberta_L-{depth}_H-{table_width}@{SOURCES[depth][0]}", inputs, outputs, weights)
    model = h.make_model(graph, ir_version=9, opset_imports=[h.make_opsetid("", 17), h.make_opsetid(MS, 1)])
    onnx.checker.check_model(model)
    return model.SerializeToString(deterministic=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("depth", type=int, choices=SOURCES)
    parser.add_argument("checkpoint", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    raw = args.checkpoint.read_bytes()
    if hashlib.sha256(raw).hexdigest() != SOURCES[args.depth][1]:
        parser.error("wrong model or incomplete download")
    params = msgpack.unpackb(raw, ext_hook=array)
    del raw
    data = build(params, args.depth)
    print(hashlib.sha256(data).hexdigest(), args.output)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("xb") as f:
        f.write(data)


if __name__ == "__main__":
    main()

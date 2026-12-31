"""Local CPU masked-language scoring. No provider, network or generated rewrite."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

from .proof import Record, read_pages
from .util import atomic_write_bytes, sha256_file, sha256_text, stable_json_bytes

MODEL_ID = "Xenova/bert-base-chinese"
REVISION = "18b8e1c8e40928dbaa1f7e7f49a4c64c94f6785b"
MODEL_FILES = {
    "model_quantized.onnx": "918f5023c235d9667f543c81fe00f6a324c5c41b8c5e335db2ce7ed6e249b739",
    "vocab.txt": "45bbac6b341c319adc98a532532882e91a9cefc0329aa57bac9ae761c27b291c",
}
SCHEMA = 2
STRIDE = 7
WINDOW = 160
MARGIN = 16


def chinese(c: str) -> bool:
    return len(c) == 1 and "\u3400" <= c <= "\u9fff"


def read_vocab(path: Path) -> list[str]:
    # U+2028 is a vocabulary entry, not a separator. splitlines() shifts later IDs.
    tokens = path.read_bytes().decode("utf-8").removesuffix("\n").split("\n")
    if len(tokens) != 21128 or tokens[103] != "[MASK]" or tokens[2769] != "我":
        raise ValueError("Incorrect BERT vocabulary")
    return tokens


class ChineseBert:
    def __init__(self, directory: Path) -> None:
        for name, digest in MODEL_FILES.items():
            if sha256_file(directory / name) != digest:
                raise ValueError(f"Incorrect model file: {name}")
        try:
            import onnxruntime as ort
        except ImportError as exc:
            raise ValueError("Install ocr2epub[local-lm] to enable local proofreading") from exc

        ort.disable_telemetry_events()
        options = ort.SessionOptions()
        options.intra_op_num_threads = 3
        self.session = ort.InferenceSession(
            str(directory / "model_quantized.onnx"),
            sess_options=options,
            providers=["CPUExecutionProvider"],
        )
        self.tokens = read_vocab(directory / "vocab.txt")
        self.vocab = {token: i for i, token in enumerate(self.tokens)}

    def predict_gap(self, text: str, offset: int) -> Record:
        """Score an OCR-proposed insertion conditional on there being a gap."""
        import numpy as np

        left = [c for c in text[max(0, offset - 18) : offset] if not c.isspace()]
        right = [c for c in text[offset : offset + 18] if not c.isspace()]
        tokens = ["[CLS]", *left, "[MASK]", *right, "[SEP]"]
        ids = [self.vocab.get(c.lower() if len(c) == 1 else c, self.vocab["[UNK]"]) for c in tokens]
        x = np.array([ids], dtype=np.int64)
        logits = self.session.run(
            ["logits"],
            {"input_ids": x, "attention_mask": np.ones_like(x), "token_type_ids": np.zeros_like(x)},
        )[0][0, len(left) + 1]
        if not np.isfinite(logits).all():
            raise ValueError("Invalid model output")
        top = int(logits.argmax())
        return {
            "offset": offset,
            "top": self.tokens[top],
            "prob": round(1 / float(np.exp(logits - logits[top]).sum()), 6),
        }

    def predict(self, text: str) -> list[Record]:
        import numpy as np

        # Character offsets always refer to the original XHTML paragraph text.
        # Keep punctuation and digits as context, never predict them as edits.
        offsets = [i for i, c in enumerate(text) if not c.isspace()]
        ids = [self.vocab.get(text[i].lower(), self.vocab["[UNK]"]) for i in offsets]
        scores = []
        for base in range(0, len(ids), WINDOW):
            lo = max(0, base - MARGIN)
            hi = min(len(ids), base + WINDOW + MARGIN)
            raw = [self.vocab["[CLS]"], *ids[lo:hi], self.vocab["[SEP]"]]
            for k in range(STRIDE):
                sites = [
                    j
                    for j in range(base + k, min(base + WINDOW, len(ids)), STRIDE)
                    if chinese(text[offsets[j]])
                ]
                if not sites:
                    continue
                mask = [j - lo + 1 for j in sites]
                x = np.array([raw], dtype=np.int64)
                x[0, mask] = self.vocab["[MASK]"]
                logits = self.session.run(
                    ["logits"],
                    {
                        "input_ids": x,
                        "attention_mask": np.ones_like(x),
                        "token_type_ids": np.zeros_like(x),
                    },
                )[0][0, mask]
                if not np.isfinite(logits).all():
                    raise ValueError("Invalid model output")
                for j, logit in zip(sites, logits, strict=True):
                    best = int(logit.argmax())
                    prob = 1 / float(np.exp(logit - logit[best]).sum())
                    scores.append(
                        {
                            "offset": offsets[j],
                            "top": self.tokens[best],
                            "prob": round(prob, 6),
                            "gap": round(float(logit[best] - logit[ids[j]]), 3),
                        }
                    )
        return sorted(scores, key=lambda x: x["offset"])


def score_book(
    epub: Path, model_dir: Path, cache: Path, progress: Callable[[int, int], None] | None = None
) -> dict[int, list[Record]]:
    digest = sha256_file(epub)
    pages = read_pages(epub)
    model = ChineseBert(model_dir)
    output = {}
    folder = cache / f"bert-{SCHEMA}-{REVISION}-{digest}"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    for n, blocks in sorted(pages.items()):
        path = folder / f"page-{n:06d}.json"
        text = "\n".join(blocks)
        key = sha256_text(text)
        data: Record = {}
        if path.is_file():
            try:
                data = json.loads(path.read_bytes())
            except ValueError:
                data = {}
        if (
            not isinstance(data, dict)
            or data.get("text_sha256") != key
            or data.get("hash") != sha256_text(json.dumps(data.get("scores"), sort_keys=True))
        ):
            scores = model.predict(text)
            data = {
                "text_sha256": key,
                "scores": scores,
                "hash": sha256_text(json.dumps(scores, sort_keys=True)),
            }
            atomic_write_bytes(path, stable_json_bytes(data))
        output[n] = data["scores"]
        if progress:
            progress(n, len(pages))
    if sha256_file(epub) != digest:
        raise ValueError("EPUB changed during model run")
    return output


def classify(original: str, score: Record, alternatives: list[str]) -> str:
    """Conservative review buckets. Never turn a model score into a decision."""
    top, prob, gap = score["top"], score["prob"], score["gap"]
    if not chinese(original) or not chinese(top):
        return "uncertain"
    if top == original:
        return "supports_original" if prob >= 0.8 else "uncertain"
    if top in alternatives and prob >= 0.30 and gap >= 1:
        return "ocr_agrees"
    similar = any(
        original in group and top in group
        for group in (
            "己已巳",
            "干千于",
            "为力沩",
            "人入",
            "扪打",
            "竟竞",
            "且旦",
            "未末",
            "土士",
            "侯候",
            "晴睛腈",
            "问间",
            "住往",
            "日曰",
            "贝见",
            "辨辩辦",
            "他地她",
        )
    )
    if (prob >= 0.97 and gap >= 8) or (similar and prob >= 0.55 and gap >= 3):
        return "context_only"
    return "uncertain"

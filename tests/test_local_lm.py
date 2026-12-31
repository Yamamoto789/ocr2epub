from __future__ import annotations

from collections import Counter
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import numpy as np
import pytest

from ocr2epub import local_lm, proof_scan
from ocr2epub.local_lm import ChineseBert, classify, read_vocab, score_book
from ocr2epub.models import WordBox
from ocr2epub.proof import analyze_page
from ocr2epub.proof_apply import revise


def test_vocab_preserves_line_separator_token(tmp_path: Path) -> None:
    tokens = ["x"] * 21128
    tokens[103] = "[MASK]"
    tokens[343] = "\u2028"
    tokens[2769] = "我"
    path = tmp_path / "vocab.txt"
    path.write_bytes(("\n".join(tokens) + "\n").encode())
    assert read_vocab(path) == tokens
    assert len(path.read_text().splitlines()) != len(tokens)
    path.write_bytes(b"bad")
    with pytest.raises(ValueError, match="vocabulary"):
        read_vocab(path)


def test_no_execution_with_changed_weights(tmp_path: Path) -> None:
    (tmp_path / "model_quantized.onnx").write_bytes(b"dummy")
    with pytest.raises(ValueError, match="Incorrect model file"):
        ChineseBert(tmp_path)


def test_mask_positions_once_across_windows() -> None:
    model = ChineseBert.__new__(ChineseBert)
    model.tokens = ["[UNK]", "[CLS]", "[SEP]", "[MASK]", "甲", "乙"]
    model.vocab = {v: i for i, v in enumerate(model.tokens)}

    def infer(names: list[str], payload: dict[str, Any]) -> list[Any]:
        ids = payload["input_ids"]
        assert ids[0, 0] == 1 and ids[0, -1] == 2 and (ids == 3).any()
        result = np.zeros((*ids.shape, 6))
        result[ids == 3, 5] = 10
        return [result]

    model.session = Mock()
    model.session.run.side_effect = infer
    text = "甲 12.3\n乙" * 102
    scores = model.predict(text)
    assert [s["offset"] for s in scores] == [i for i, c in enumerate(text) if c in "甲乙"]
    assert all(s["top"] == "乙" for s in scores)


def test_context_evidence_does_not_overwrite_ocr() -> None:
    text = "甲乙丙"
    scores = [
        {"top": "丁", "prob": 0.99, "gap": 10, "offset": 0},
        {"top": "戊", "prob": 0.7, "gap": 3, "offset": 1},
    ]
    findings = analyze_page(
        1,
        [text],
        {"tesseract": (text, [WordBox(text, 1, 2, 3, 4)]), "detail": ("甲戊丙", [])},
        Counter(),
        scores=scores,
    )
    assert [f["lm"]["signal"] for f in findings] == ["context_only", "ocr_agrees"]
    assert findings[0]["box"] == [1, 2, 3, 4]
    assert findings[1]["options"] == {"detail": "戊"}
    assert revise({1: [text]}, {"issues": findings}, {"choices": {}}) == ({1: [text]}, [])
    assert classify("丁", scores[0], []) == "supports_original"
    assert classify("1", scores[0], []) == "uncertain"
    assert classify("乙", scores[1], []) == "uncertain"


@pytest.mark.parametrize("platform", ["win32", "linux", "darwin"])
def test_portable_selection(platform: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("sys.platform", platform)
    assert list(proof_scan.selected_passes("portable")) == ["tesseract", "detail"]
    assert ("vision" in proof_scan.selected_passes("auto")) == (platform == "darwin")
    if platform != "darwin":
        with pytest.raises(ValueError):
            proof_scan.selected_passes("mac")


def test_cache_bound_to_epub_and_integrity(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    epub = tmp_path / "dummy.epub"
    epub.write_bytes(b"abc")
    mock = Mock()
    mock.predict.return_value = [{"offset": 0, "top": "书", "gap": 0, "prob": 0.99}]
    monkeypatch.setattr(local_lm, "read_pages", lambda path: {1: ["书"]})
    monkeypatch.setattr(local_lm, "ChineseBert", lambda path: mock)
    result = score_book(epub, tmp_path, tmp_path)
    assert score_book(epub, tmp_path, tmp_path) == result
    assert mock.predict.call_count == 1
    path = next(tmp_path.glob("bert-*/page-*.json"))
    path.write_text(path.read_text().replace("书", "字"))
    assert score_book(epub, tmp_path, tmp_path) == result
    epub.write_bytes(b"abcd")
    assert score_book(epub, tmp_path, tmp_path) == result
    assert mock.predict.call_count == 3


def test_gap_prediction_requires_ocr_evidence() -> None:
    readings: dict[str, tuple[str, list[WordBox]]] = {
        "tesseract": ("甲乙", []),
        "detail": ("甲丙乙", []),
    }
    items = analyze_page(
        1, ["甲乙"], readings, Counter(), predict_gap=lambda s, i: {"top": "丙", "prob": 0.8}
    )
    assert items[0]["lm"]["signal"] == "possible_gap"
    assert items[0]["original"] == ""
    assert (
        analyze_page(
            1,
            ["甲乙"],
            {"detail": ("甲乙", [])},
            Counter(),
            predict_gap=lambda s, i: {"top": "丙", "prob": 0.8},
        )
        == []
    )


def test_carry_preserves_previous_review_and_rejects_other_pdf(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import json

    from ocr2epub import proof_apply
    from ocr2epub.util import sha256_file

    old, new, other = [tmp_path / name for name in ("before", "new", "other")]
    epub = tmp_path / "source.epub"
    epub.write_bytes(b"test")
    pages = {1: ["甲乙"]}
    monkeypatch.setattr(proof_apply, "read_pages", lambda _: pages)
    for folder in (old, new, other):
        folder.mkdir()
        report: dict[str, Any] = {
            "schema": 1,
            "pdf_sha256": "B" if folder == other else "A",
            "epub_sha256": sha256_file(epub),
            "issues": [],
        }
        (folder / "proof.json").write_text(json.dumps(report))
    initial = proof_apply.load_review(old)[1]
    initial.update(
        {"manual": [proof_apply.manual_flag(pages, 1, 0, 1)], "choices": {"1-0-1": {"text": "丁"}}}
    )
    (old / "decisions.json").write_text(json.dumps(initial))
    assert proof_apply.carry_review(epub, old, new) == 1
    assert proof_apply.load_review(new)[1]["choices"] == initial["choices"]
    with pytest.raises(FileExistsError):
        proof_apply.carry_review(epub, old, new)
    with pytest.raises(ValueError, match="must match"):
        proof_apply.carry_review(epub, old, other)


def test_portable_check_supplies_tesseract_psm(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from ocr2epub import cli

    class FakeBert:
        def __init__(self, path: Path) -> None:
            assert path == tmp_path

        def predict(self, text: str) -> list[str]:
            return list(text)

    seen = []

    def factory(name: str, *, languages: str, psm: int) -> Mock:
        assert name == "tesseract" and psm == 3
        seen.append(languages)
        engine = Mock()
        engine.check.return_value = {"ok": True}
        return engine

    monkeypatch.setattr(local_lm, "ChineseBert", FakeBert)
    monkeypatch.setattr(cli, "create_ocr_backend", factory)
    assert cli.main(["check-local-model", str(tmp_path)]) == 0
    assert seen == ["chi_sim", "chi_tra", "eng"]

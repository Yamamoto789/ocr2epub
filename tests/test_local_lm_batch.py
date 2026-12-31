"""Batched BERT scoring: opt-in, bounded, and never mixed with exact scores."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import Mock

import numpy as np
import pytest

from ocr2epub import local_lm
from ocr2epub.local_lm import (
    BATCH_ENV,
    MARGIN,
    MAX_BATCH,
    STRIDE,
    WINDOW,
    ChineseBert,
    batch_size,
    score_book,
)
from ocr2epub.util import sha256_file

MODEL = Path(__file__).parents[1] / ".models" / "bert-base-chinese"
SYNTHETIC = "春天的早晨,小镇上还没有多少行人。他己经工作了20年,大家都很尊敬这位老帅傅。"


def fake_model(shapes: list[tuple[int, ...]]) -> ChineseBert:
    """A model whose logits depend on the token's own row and column only."""
    model = ChineseBert.__new__(ChineseBert)
    model.tokens = ["[UNK]", "[CLS]", "[SEP]", "[MASK]", *"甲乙丙丁"]
    model.vocab = {token: i for i, token in enumerate(model.tokens)}

    def infer(names: list[str], payload: dict[str, Any]) -> list[Any]:
        ids = payload["input_ids"]
        shapes.append(ids.shape)
        assert names == ["logits"]
        assert all(value.shape == ids.shape for value in payload.values())
        assert payload["attention_mask"].all() and not payload["token_type_ids"].any()
        assert (ids[:, 0] == 1).all() and (ids[:, -1] == 2).all()
        assert (ids == 3).any(axis=1).all()
        result = np.zeros((*ids.shape, len(model.tokens)))
        for row, column in zip(*np.nonzero(ids == 3), strict=True):
            # Distinct per cell and tied to the row's unmasked neighbours.
            result[row, column, 4 + (column + ids[row, column - 1]) % 4] = 3 + column / 100
        return [result]

    model.session = Mock()
    model.session.run.side_effect = infer
    return model


@pytest.fixture(autouse=True)
def no_ambient_setting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(BATCH_ENV, raising=False)


@pytest.mark.parametrize(
    ("value", "expected"), [(None, 1), ("", 1), ("1", 1), ("2", 2), ("3", 3), (" 4 ", 4)]
)
def test_batch_setting(value: str | None, expected: int, monkeypatch: pytest.MonkeyPatch) -> None:
    if value is not None:
        monkeypatch.setenv(BATCH_ENV, value)
    assert batch_size() == expected


@pytest.mark.parametrize("value", ["0", "5", "-1", "1.5", "auto", "02", "²"])
def test_invalid_setting_stops_before_any_work(
    value: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(BATCH_ENV, value)
    with pytest.raises(ValueError, match=BATCH_ENV):
        score_book(tmp_path / "missing.epub", tmp_path, tmp_path / "cache")
    assert not (tmp_path / "cache").exists()


@pytest.mark.parametrize("batch", [0, -1, MAX_BATCH + 1])
def test_predict_rejects_unbounded_batches(batch: int) -> None:
    with pytest.raises(ValueError, match="batch"):
        fake_model([]).predict("甲乙", batch=batch)


@pytest.mark.parametrize("size", [1, 5, STRIDE, WINDOW, WINDOW + 1, 2 * WINDOW + 37])
@pytest.mark.parametrize("batch", [2, 3, 4])
def test_batching_maps_every_row_back_to_its_characters(size: int, batch: int) -> None:
    text = ("甲乙 丙1丁\n乙乙甲," * size)[:size]
    exact: list[tuple[int, ...]] = []
    batched: list[tuple[int, ...]] = []
    expected = fake_model(exact).predict(text)
    assert fake_model(batched).predict(text, batch=batch) == expected
    assert [s["offset"] for s in expected] == [i for i, c in enumerate(text) if c in "甲乙丙丁"]
    assert all(rows == 1 for rows, _ in exact)
    assert all(rows <= batch and width <= WINDOW + 2 * MARGIN + 2 for rows, width in batched)
    assert sum(rows for rows, _ in batched) == len(exact)


def test_environment_does_not_change_direct_predictions(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(BATCH_ENV, "4")
    shapes: list[tuple[int, ...]] = []
    fake_model(shapes).predict("甲乙丙丁" * 10)
    assert {rows for rows, _ in shapes} == {1}


def test_one_bad_row_rejects_the_whole_batch() -> None:
    model = fake_model([])
    infer = model.session.run.side_effect

    def broken(names: list[str], payload: dict[str, Any]) -> list[Any]:
        result = infer(names, payload)
        result[0][-1] = np.nan
        return list(result)

    model.session.run.side_effect = broken
    with pytest.raises(ValueError, match="Invalid model output"):
        model.predict("甲乙丙丁", batch=4)


def test_cache_never_mixes_exact_and_batched_scores(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    epub = tmp_path / "dummy.epub"
    epub.write_bytes(b"abc")
    model = Mock()
    model.predict.side_effect = lambda text, batch: [
        {"offset": 0, "top": "书", "gap": 0, "prob": batch / 10}
    ]
    monkeypatch.setattr(local_lm, "read_pages", lambda path: {1: ["书"]})
    monkeypatch.setattr(local_lm, "ChineseBert", lambda path: model)
    for _ in range(2):
        for value in ("1", "2", "3", "4"):
            monkeypatch.setenv(BATCH_ENV, value)
            assert score_book(epub, tmp_path, tmp_path)[1][0]["prob"] == int(value) / 10
        monkeypatch.delenv(BATCH_ENV)
        assert score_book(epub, tmp_path, tmp_path)[1][0]["prob"] == 0.1
    assert model.predict.call_count == 4
    folders = {path.name for path in tmp_path.glob("bert-*")}
    digest = sha256_file(epub)
    # The exact folder keeps its name, so existing caches stay valid.
    assert f"bert-{local_lm.SCHEMA}-{local_lm.REVISION}-{digest}" in folders
    assert len(folders) == 4


@pytest.mark.integration
@pytest.mark.skipif(not (MODEL / "model_quantized.onnx").is_file(), reason="no local BERT model")
def test_real_model_batches_are_approximate_so_exact_stays_default() -> None:
    model = ChineseBert(MODEL)
    exact = model.predict(SYNTHETIC)
    assert model.predict(SYNTHETIC, batch=1) == exact
    batched = model.predict(SYNTHETIC, batch=4)
    assert model.predict(SYNTHETIC, batch=4) == batched
    assert [s["offset"] for s in batched] == [s["offset"] for s in exact]
    # If this ever fails, the runtime no longer lets rows affect each other and
    # batching could become the default after a new comparison.
    assert batched != exact

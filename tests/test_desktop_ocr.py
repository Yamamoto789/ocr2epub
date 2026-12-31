from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PIL import Image

from ocr2epub.config import ConversionConfig
from ocr2epub.errors import OCRDependencyError, OCRExecutionError
from ocr2epub.ocr.base import create_ocr_backend
from ocr2epub.ocr.bundled import BundledTesseract
from ocr2epub.ocr_cache import cache_fingerprint


def test_desktop_tsv_retry_and_timeout(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    api = Mock()
    api.Recognize.side_effect = [True, True, False]
    api.GetTSVText.side_effect = ["", "5\t1\t1\t1\t1\t1\t0\t1\t30\t10\t96\tbook\n"]
    module = SimpleNamespace(
        PyTessBaseAPI=Mock(return_value=api),
        tesseract_version=lambda: "5.5.4",
        get_languages=lambda _: ("", ["eng"]),
    )
    monkeypatch.setitem(sys.modules, "tesserocr", module)
    monkeypatch.setenv("OCR2EPUB_DESKTOP", "1")
    engine = create_ocr_backend("tesseract", languages="eng", psm=3, timeout_seconds=7)
    assert isinstance(engine, BundledTesseract)
    img = tmp_path / "page.png"
    Image.new("RGB", (100, 100), "white").save(img)
    assert engine.recognize(img, page_width=100, page_height=100).text == "book"
    assert engine.last_diagnostics()["selected_psm"] == 11
    with pytest.raises(OCRExecutionError, match="timed out"):
        engine.recognize(img, page_width=100, page_height=100)
    api.Recognize.assert_called_with(7000)
    assert api.Clear.call_count == 3
    assert module.PyTessBaseAPI.call_count == 1
    with pytest.raises(OCRDependencyError):
        create_ocr_backend("tesseract", languages="missing", psm=3).check()


def test_desktop_cache_separate_from_system(monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = ConversionConfig(ocr_backend="tesseract")
    monkeypatch.delenv("OCR2EPUB_DESKTOP", raising=False)
    ordinary = cache_fingerprint(input_sha256="sample", config=cfg)
    monkeypatch.setenv("OCR2EPUB_DESKTOP", "1")
    monkeypatch.setattr("importlib.metadata.version", lambda _: "2.13.0")
    bundled = cache_fingerprint(input_sha256="sample", config=cfg)
    assert ordinary != bundled
    monkeypatch.setattr("importlib.metadata.version", lambda _: "2.14.0")
    assert bundled != cache_fingerprint(input_sha256="sample", config=cfg)

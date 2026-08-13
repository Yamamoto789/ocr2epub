from __future__ import annotations

import json
from pathlib import Path

import pytest

import ocr2epub.converter as converter
from ocr2epub.config import ConversionConfig
from ocr2epub.models import PageText, WordBox
from ocr2epub.ocr.base import OCRBackend
from ocr2epub.ocr.llm import text_to_word_boxes
from ocr2epub.ocr_cache import OCRResultCache, cache_fingerprint


def _sample_page_text() -> PageText:
    words = (
        WordBox(text="你", x0=10.0, y0=20.0, x1=30.0, y1=40.0, block=1, line=1, order=1),
        WordBox(
            text="world",
            x0=32.0,
            y0=20.0,
            x1=90.0,
            y1=40.0,
            confidence=88.5,
            block=1,
            line=1,
            order=2,
        ),
    )
    return PageText(text="你 world", words=words, source="ocr", mean_confidence=None)


def test_cache_round_trip_preserves_page_text(tmp_path: Path) -> None:
    cache = OCRResultCache(tmp_path, fingerprint="abc123")
    assert cache.get(5) is None
    original = _sample_page_text()
    cache.put(5, original)
    restored = cache.get(5)
    assert restored == original
    assert cache.stats() == {"fingerprint": "abc123", "hits": 1, "misses": 1}


def test_cache_ignores_corrupt_entries(tmp_path: Path) -> None:
    cache = OCRResultCache(tmp_path, fingerprint="abc123")
    (cache.directory / "page-000007.json").write_text("{not json", encoding="utf-8")
    assert cache.get(7) is None


def test_fingerprint_changes_with_input_and_ocr_settings() -> None:
    base = ConversionConfig(ocr_backend="tesseract")
    same = cache_fingerprint(input_sha256="AA", config=base)
    assert same == cache_fingerprint(input_sha256="AA", config=base)
    assert same != cache_fingerprint(input_sha256="BB", config=base)
    assert same != cache_fingerprint(
        input_sha256="AA", config=ConversionConfig(ocr_backend="tesseract", ocr_dpi=400)
    )
    assert same != cache_fingerprint(
        input_sha256="AA",
        config=ConversionConfig(ocr_backend="tesseract", ocr_llm_model="deepseek-ocr:3b"),
    )
    # Fields that cannot change recognized text do not invalidate the cache.
    assert same == cache_fingerprint(
        input_sha256="AA", config=ConversionConfig(ocr_backend="tesseract", output_profile="mobile")
    )


class _CountingBackend(OCRBackend):
    calls = 0

    @property
    def name(self) -> str:
        return "counting-stub"

    def version(self) -> str:
        return "counting-stub:1"

    def check(self) -> dict[str, object]:
        return {"backend": self.name, "version": self.version()}

    def recognize(
        self, image_path: Path, *, page_width: float, page_height: float
    ) -> PageText:
        type(self).calls += 1
        text = "LOCAL OCR 2026\nIMAGE ONLY PAGE"
        words = text_to_word_boxes(text, page_width=page_width, page_height=page_height)
        return PageText(text=text, words=words, source="ocr")


def test_convert_resumes_from_cache_without_calling_backend(
    tmp_path: Path, image_only_pdf: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(converter, "create_ocr_backend", lambda *a, **k: _CountingBackend())
    cache_dir = tmp_path / "ocr-cache"
    config = ConversionConfig(
        force_ocr=True,
        overwrite=True,
        ocr_cache_dir=str(cache_dir),
    )
    _CountingBackend.calls = 0
    first_epub = tmp_path / "first.epub"
    converter.convert_pdf(image_only_pdf, first_epub, config=config)
    assert _CountingBackend.calls == 1

    second_epub = tmp_path / "second.epub"
    converter.convert_pdf(image_only_pdf, second_epub, config=config)
    assert _CountingBackend.calls == 1  # cache hit: backend never invoked again
    assert first_epub.read_bytes() == second_epub.read_bytes()


class _HallucinatingBackend(_CountingBackend):
    """Backend whose diagnostics report that the hallucination guard fired."""

    def recognize(
        self, image_path: Path, *, page_width: float, page_height: float
    ) -> PageText:
        page_text = super().recognize(image_path, page_width=page_width, page_height=page_height)
        self._diagnostics = {"chat_hallucination": "recovered_on_retry"}
        return page_text

    def last_diagnostics(self) -> dict[str, object]:
        return dict(getattr(self, "_diagnostics", {}))


def test_hallucination_guard_is_recorded_in_qa(
    tmp_path: Path, image_only_pdf: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(converter, "create_ocr_backend", lambda *a, **k: _HallucinatingBackend())
    epub = tmp_path / "guarded.epub"
    qa = tmp_path / "guarded.qa.json"
    converter.convert_pdf(
        image_only_pdf,
        epub,
        config=ConversionConfig(force_ocr=True, overwrite=True),
        qa_report_path=qa,
    )
    payload = json.loads(qa.read_text(encoding="utf-8"))
    anomalies = [a for page in payload["pages"] for a in page["anomalies"]]
    assert "llm_chat_hallucination_recovered_on_retry" in anomalies

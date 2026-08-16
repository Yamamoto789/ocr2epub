"""Re-rendering a derailed page at another resolution instead of surrendering it.

DeepSeek-OCR garbles some pages at one render resolution and reads the very same
page cleanly at another, so repeating an identical request is close to useless
while re-rendering genuinely recovers pages.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import ocr2epub.converter as converter
from ocr2epub.config import ConfigurationError, ConversionConfig
from ocr2epub.models import PageText
from ocr2epub.ocr.base import OCRBackend
from ocr2epub.ocr.llm import text_to_word_boxes


class _DerailingBackend(OCRBackend):
    """Derails until the caller re-renders the page at ``clean_from`` pixels wide.

    The stub keys off the rendered image's width because that is the only signal a
    real backend gets: it never learns which DPI the converter chose.
    """

    def __init__(self, clean_after: int) -> None:
        self.clean_after = clean_after
        self.widths: list[int] = []
        self._diagnostics: dict[str, object] = {}

    @property
    def name(self) -> str:
        return "derailing-stub"

    def version(self) -> str:
        return "derailing-stub:1"

    def check(self) -> dict[str, object]:
        return {"backend": self.name, "version": self.version()}

    def recognize(
        self, image_path: Path, *, page_width: float, page_height: float
    ) -> PageText:
        from PIL import Image

        with Image.open(image_path) as handle:
            self.widths.append(handle.width)

        if len(self.widths) <= self.clean_after:
            self._diagnostics = {"chat_hallucination": "unrecovered"}
            return PageText(text="", words=(), source="ocr")

        self._diagnostics = {}
        text = "CLEAN PAGE TEXT\nSECOND LINE"
        words = text_to_word_boxes(text, page_width=page_width, page_height=page_height)
        return PageText(text=text, words=words, source="ocr")

    def last_diagnostics(self) -> dict[str, object]:
        return dict(self._diagnostics)


def test_derailed_page_is_recovered_by_re_rendering(
    tmp_path: Path, image_only_pdf: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    backend = _DerailingBackend(clean_after=1)
    monkeypatch.setattr(converter, "create_ocr_backend", lambda *a, **k: backend)
    epub = tmp_path / "recovered.epub"
    qa = tmp_path / "recovered.qa.json"

    converter.convert_pdf(
        image_only_pdf,
        epub,
        config=ConversionConfig(
            force_ocr=True, overwrite=True, ocr_dpi=300, ocr_retry_dpis="400,500"
        ),
        qa_report_path=qa,
    )

    # Second attempt succeeded, so the third resolution was never rendered.
    assert len(backend.widths) == 2
    assert backend.widths[0] < backend.widths[1]  # genuinely re-rendered, not resent

    payload = json.loads(qa.read_text(encoding="utf-8"))
    anomalies = [a for page in payload["pages"] for a in page["anomalies"]]
    assert "ocr_rerendered_at_400dpi" in anomalies
    assert "ocr_returned_no_words" not in anomalies


def test_clean_first_read_is_never_retried(
    tmp_path: Path, image_only_pdf: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    backend = _DerailingBackend(clean_after=0)
    monkeypatch.setattr(converter, "create_ocr_backend", lambda *a, **k: backend)

    converter.convert_pdf(
        image_only_pdf,
        tmp_path / "clean.epub",
        config=ConversionConfig(force_ocr=True, overwrite=True, ocr_retry_dpis="400,500"),
    )

    assert len(backend.widths) == 1


def test_page_that_derails_at_every_resolution_keeps_its_scan(
    tmp_path: Path, image_only_pdf: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    backend = _DerailingBackend(clean_after=99)
    monkeypatch.setattr(converter, "create_ocr_backend", lambda *a, **k: backend)
    qa = tmp_path / "refused.qa.json"

    converter.convert_pdf(
        image_only_pdf,
        tmp_path / "refused.epub",
        config=ConversionConfig(
            force_ocr=True, overwrite=True, ocr_dpi=300, ocr_retry_dpis="400,500"
        ),
        qa_report_path=qa,
    )

    assert len(backend.widths) == 3  # primary plus both fallbacks, then surrender
    payload = json.loads(qa.read_text(encoding="utf-8"))
    anomalies = [a for page in payload["pages"] for a in page["anomalies"]]
    assert "ocr_returned_no_words" in anomalies


def test_retry_dpis_parsing_skips_blanks_duplicates_and_the_primary() -> None:
    config = ConversionConfig(ocr_dpi=300, ocr_retry_dpis=" 400 , ,300, 500,400 ")
    assert config.retry_dpis() == (400, 500)


def test_retry_dpis_can_be_disabled() -> None:
    assert ConversionConfig(ocr_retry_dpis="").retry_dpis() == ()


def test_invalid_retry_dpis_are_rejected() -> None:
    with pytest.raises(ConfigurationError):
        ConversionConfig(ocr_retry_dpis="400,abc").validate()
    with pytest.raises(ConfigurationError):
        ConversionConfig(ocr_retry_dpis="400,900").validate()

from __future__ import annotations

import json
import zipfile
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import pymupdf
import pytest
from defusedxml import ElementTree as ET
from PIL import Image, ImageDraw

from ocr2epub import converter
from ocr2epub.config import ConversionConfig
from ocr2epub.epub import _text_paragraphs
from ocr2epub.errors import OCRExecutionError
from ocr2epub.layout import LayoutRegion
from ocr2epub.models import PageText, WordBox
from ocr2epub.ocr.columns import column_bounds, recognize_columns
from ocr2epub.ocr.llm import LLMOCRResult, OpenAICompatibleProvider, text_to_word_boxes
from ocr2epub.ocr.tesseract import TesseractBackend
from ocr2epub.ocr_cache import OCRResultCache, cache_fingerprint
from ocr2epub.transcript import _literal, export_transcript, transcript
from ocr2epub.ui_workflow import run_conversion_workflow
from ocr2epub.util import sha256_text


def sample(text: str) -> PageText:
    return PageText(text, text_to_word_boxes(text, page_width=600, page_height=800), "ocr")


def test_layout_removes_only_words_inside_header() -> None:
    page = sample("HEADER\nBody line\nSecond paragraph")
    filtered, count = converter._remove_running_region_words(
        page, regions=(LayoutRegion("header", 0, 0, 600, 215, 1),)
    )
    assert count == 1
    assert filtered.text == "Body line\nSecond paragraph"


def test_cache_binds_settings_page_and_integrity(tmp_path: Path) -> None:
    base = ConversionConfig()
    key = cache_fingerprint(input_sha256="AA", config=base)
    for variant in (
        replace(base, vertical_text_mode="on"),
        replace(base, vertical_text_mode="columns"),
        replace(base, ocr_retry_dpis=""),
        replace(base, ocr_llm_max_output_tokens=8192),
        replace(base, ocr_llm_confidence=78),
    ):
        assert key != cache_fingerprint(input_sha256="AA", config=variant)
    cache = OCRResultCache(tmp_path, fingerprint=key)
    cache.put(1, sample("First"), diagnostics={"selected_psm": 5, "secret": "omit"})
    path = cache.directory / "page-000001.json"
    assert "omit" not in path.read_text()
    assert cache.get(1) == sample("First")
    assert cache.last_diagnostics == {"selected_psm": 5}
    path.rename(cache.directory / "page-000002.json")
    assert cache.get(2) is None
    cache.put(1, sample("First"))
    path.write_text(path.read_text().replace("First", "Other"))
    assert cache.get(1) is None
    cache.put(3, sample(""))
    assert cache.get(3) is None


def test_vertical_tsv_order_survives_reflow() -> None:
    words = tuple(
        WordBox(ch, x, y, x + 20, y + 20, block=block, line=line, order=1)
        for ch, x, y, block, line in [
            ("春", 200, 18, 1, 1),
            ("夏", 140, 12, 1, 2),
            ("秋", 80, 11, 2, 1),
        ]
    )
    page = PageText("春夏秋", words, "ocr", vertical_order=True)
    assert _text_paragraphs(page) == ["春夏", "秋"]


def bars() -> Image.Image:
    image = Image.new("L", (600, 800), 255)
    draw = ImageDraw.Draw(image)
    for i in range(8):
        x = 50 + i * 65
        draw.rectangle((x, 50 + 3 * i, x + 36, 750), fill=30 + i * 10)
    return image


@pytest.mark.parametrize("case", ["tier", "note", "title", "blank", "horizontal"])
def test_ambiguous_layout_abstains(case: str) -> None:
    image = bars()
    draw = ImageDraw.Draw(image)
    if case == "tier":
        draw.rectangle((0, 330, 600, 470), fill=255)
    elif case == "note":
        draw.rectangle((94, 80, 103, 610), fill=0)
    elif case == "title":
        draw.rectangle((48, 10, 560, 44), fill=0)
    elif case == "blank":
        draw.rectangle((0, 0, 600, 800), fill=255)
    else:
        image = image.transpose(Image.Transpose.ROTATE_90)
    assert column_bounds(image) == []


@pytest.mark.parametrize("case", ["one_stroke_column", "gloss", "folio"])
def test_print_below_profile_threshold_abstains(case: str) -> None:
    """Each mark is too small for the page-wide profiles but is still print."""
    image = bars()
    draw = ImageDraw.Draw(image)
    if case == "one_stroke_column":  # a last column holding only a thin "一"
        draw.rectangle((45, 0, 95, 800), fill=255)
        draw.rectangle((52, 60, 84, 61), fill=0)
    elif case == "gloss":
        draw.rectangle((94, 300, 106, 303), fill=0)
    else:
        draw.rectangle((0, 690, 600, 800), fill=255)
        draw.rectangle((66, 770, 68, 783), fill=0)
    assert column_bounds(image) == []


@pytest.mark.parametrize("case", ["clean", "dust", "raised_column"])
def test_regular_page_is_kept(case: str) -> None:
    image = bars()
    draw = ImageDraw.Draw(image)
    if case == "dust":
        for i in range(60):
            x, y = 20 + i * 97 % 560, 5 + i * 61 % 790
            draw.rectangle((x, y, x + 1, y + 1), fill=0)
    elif case == "raised_column":
        draw.rectangle((245, 5, 281, 100), fill=0)
    assert len(column_bounds(image)) == 8


class ColumnReader(TesseractBackend):
    def __init__(self, fail: bool = False, text: str = "") -> None:
        super().__init__(languages="chi_tra_vert", psm=5)
        self.calls = 0
        self.fail = fail
        self.text = text

    def check(self) -> dict[str, object]:
        return {"backend": "test", "version": "0"}

    def recognize(self, image_path: Path, *, page_width: float, page_height: float) -> PageText:
        self.calls += 1
        with Image.open(image_path) as image:
            marker = image.convert("L").getextrema()[0]
        # Each bar is about 19 glyphs tall, so a shorter stub would itself be a fragment.
        text = self.text or f"Line{marker}" + "x" * 12
        if self.fail and self.calls == 2:
            text = ""
        return PageText(
            text, text_to_word_boxes(text, page_width=page_width, page_height=page_height), "ocr"
        )


def test_failed_column_never_publishes_prefix(tmp_path: Path) -> None:
    path = tmp_path / "columns.png"
    bars().save(path)
    result, evidence = recognize_columns(ColumnReader(True), path, page_width=600, page_height=800)
    assert not result.words and not result.text
    assert evidence["column_failure"] == "unreadable_column"
    assert list(tmp_path.iterdir()) == [path]


@pytest.mark.parametrize(
    ("length", "failure"), [(9, "incomplete_column"), (18, None), (40, "overlong_column")]
)
def test_reading_must_fit_the_inked_column(
    tmp_path: Path, length: int, failure: str | None
) -> None:
    path = tmp_path / "columns.png"
    bars().save(path)
    backend = ColumnReader(text="字" * length)
    result, evidence = recognize_columns(backend, path, page_width=600, page_height=800)
    assert evidence.get("column_failure") == failure
    assert result.text == ("" if failure else "\n".join(["字" * length] * 8))
    assert bool(result.words) is (failure is None)


def test_crops_neither_overwrite_nor_outlive_the_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "columns.png"
    bars().save(path)
    sibling = path.with_suffix(".column.png")
    sibling.write_bytes(b"unrelated")

    def crash(*args: object, **kwargs: object) -> PageText:
        raise OCRExecutionError("synthetic")

    backend = ColumnReader()
    monkeypatch.setattr(backend, "recognize", crash)
    with pytest.raises(OCRExecutionError):
        recognize_columns(backend, path, page_width=600, page_height=800)
    assert sibling.read_bytes() == b"unrelated"
    assert sorted(tmp_path.iterdir()) == [sibling, path]


@pytest.fixture
def column_pdf(tmp_path: Path) -> Path:
    image = tmp_path / "source.png"
    bars().save(image)
    pdf = tmp_path / "source.pdf"
    with pymupdf.open() as document:
        page = document.new_page(width=216, height=288)
        page.insert_image(page.rect, filename=str(image))
        document.save(pdf)
    return pdf


@pytest.mark.parametrize(
    ("bad_calls", "expected_calls", "anomaly", "review"),
    [
        ({2}, 9, "llm_chat_hallucination_recovered_on_retry", False),
        ({2, 3}, 11, "ocr_rerendered_at_300dpi", False),
        ({1, 2, 3, 4}, 4, "llm_chat_hallucination_unrecovered", True),
    ],
)
def test_column_vision_retry(
    column_pdf: Path,
    tmp_path: Path,
    bad_calls: set[int],
    expected_calls: int,
    anomaly: str,
    review: bool,
) -> None:
    config = ConversionConfig(
        force_ocr=True,
        vertical_text_mode="columns",
        ocr_dpi=200,
        ocr_retry_dpis="300",
        ocr_backend="llm-vision",
        ocr_llm_endpoint="http://127.0.0.1:8000/v1",
        ocr_llm_model="test",
        ocr_llm_api_key_env="MOCK_OCR_KEY",
    )
    replies = [
        LLMOCRResult(
            "您好,很高兴为您提供帮助。您的问题是关于OCR识别文字的问题"
            if n in bad_calls
            else "山河風雨明月清晨花草樹木森林星辰大海",
            "openai",
            "test",
        )
        for n in range(1, expected_calls + 1)
    ]
    with patch.object(OpenAICompatibleProvider, "transcribe", side_effect=replies) as provider:
        qa = converter.convert_pdf(column_pdf, tmp_path / "test.epub", config=config).qa_report
    assert provider.call_count == qa["summary"]["ocr_llm_requests"] == expected_calls
    assert anomaly in qa["pages"][0]["anomalies"]
    assert qa["summary"]["vertical_review_pages"] == ([1] if review else [])


def test_column_order_through_epub_cache_and_markdown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, column_pdf: Path
) -> None:
    backend = ColumnReader()
    monkeypatch.setattr(converter, "create_ocr_backend", lambda *a, **k: backend)
    config = ConversionConfig(
        vertical_text_mode="columns",
        ocr_dpi=200,
        force_ocr=True,
        ocr_cache_dir=str(tmp_path / "cache"),
    )
    assert config.resolved().tesseract_psm == 5
    expected = [f"Line{i}" + "x" * 12 for i in range(100, 29, -10)]
    for i in range(2):
        epub = tmp_path / f"{i}.epub"
        result = converter.convert_pdf(column_pdf, epub, config=config)
        with zipfile.ZipFile(epub) as archive:
            root = ET.fromstring(archive.read("OEBPS/pages/page-000001.xhtml"))
            assert [p.text for p in root.iter("{http://www.w3.org/1999/xhtml}p")] == expected
        assert backend.calls == 8
        qa = result.qa_report
        assert qa["summary"]["ocr_cache"]["hits"] == i
        assert [c["column"] for c in qa["pages"][0]["ocr_columns"]] == list(range(1, 9))
        output = tmp_path / f"transcript{i}"
        export_transcript(epub, output)
        md = (output / "book.md").read_text()
        assert md.strip().split("\n\n") == expected
        manifest = json.loads((output / "manifest.json").read_text())
        assert manifest["markdown_sha256"] == sha256_text(md)
        assert manifest["pages"][0]["block_count"] == 8
        with pytest.raises(FileExistsError):
            export_transcript(epub, output)


def test_failed_split_requires_review_in_ui(
    tmp_path: Path, image_only_pdf: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    backend = ColumnReader()
    monkeypatch.setattr(converter, "create_ocr_backend", lambda *a, **k: backend)
    result = run_conversion_workflow(
        input_pdf=image_only_pdf,
        job_directory=tmp_path / "job",
        output_stem="sample",
        config=ConversionConfig(force_ocr=True, vertical_text_mode="columns"),
    )
    assert not result.acceptance["passed"]
    assert result.acceptance["conversion_summary"]["vertical_review_pages"] == [1]
    assert not backend.calls
    markdown, manifest = transcript(result.final_epub)
    assert not markdown.strip()
    assert manifest["pages"][0]["empty"]


def test_transcript_escapes_embedded_markup() -> None:
    text = _literal("![figure](file:///example) <script> input")
    assert "![" not in text and "<script>" not in text and "](" not in text

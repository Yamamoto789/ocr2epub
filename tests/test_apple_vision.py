from __future__ import annotations

import io
import sys
import zipfile
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import MagicMock, patch
from xml.etree.ElementTree import Element

import pymupdf
import pytest
from defusedxml import ElementTree as ET
from PIL import Image, ImageDraw

from ocr2epub.config import ConversionConfig
from ocr2epub.converter import convert_pdf
from ocr2epub.errors import OCRDependencyError, OCRExecutionError
from ocr2epub.models import PageText, WordBox
from ocr2epub.ocr import create_ocr_backend
from ocr2epub.ocr.apple_vision import AppleVisionBackend
from ocr2epub.ocr.tesseract import TesseractBackend
from ocr2epub.refine import _should_remove_footer
from ocr2epub.ui_workflow import run_conversion_workflow


def test_native_bridge_converts_coordinates_and_languages(tmp_path: Path) -> None:
    backend = create_ocr_backend("apple-vision", languages="chi_tra+chi_sim+eng", psm=3)
    objc, vision, url = MagicMock(), MagicMock(), MagicMock()
    objc.autorelease_pool.side_effect = nullcontext
    req = vision.VNRecognizeTextRequest.alloc().init()
    req.supportedRecognitionLanguagesAndReturnError_.return_value = (
        ["zh-Hant", "zh-Hans", "en-US"],
        None,
    )
    handler = vision.VNImageRequestHandler.alloc().initWithURL_options_.return_value
    handler.performRequests_error_.return_value = (True, None)
    boxes = []
    for text, y in [("Second", 0.4), ("First", 0.7)]:
        box = MagicMock()
        candidate = MagicMock()
        candidate.string.return_value = text
        candidate.confidence.return_value = 0.89
        box.topCandidates_.return_value = [candidate]
        box.boundingBox.return_value = ((0.1, y), (0.8, 0.1))
        boxes.append(box)
    req.results.return_value = boxes
    with patch.object(AppleVisionBackend, "_frameworks", return_value=(objc, vision, url)):
        assert backend.check()["languages"] == ["zh-Hant", "zh-Hans", "en-US"]
        result = backend.recognize(tmp_path / "page.png", page_width=400, page_height=600)
        assert result.text == "First\nSecond"
        assert result.mean_confidence == pytest.approx(89)
        assert result.words[0].x0 == pytest.approx(40)
        assert result.words[0].y0 == pytest.approx(120)
        assert result.words[0].y1 == pytest.approx(180)
        handler.performRequests_error_.return_value = (False, None)
        with pytest.raises(OCRExecutionError):
            backend.recognize(tmp_path / "page.png", page_width=400, page_height=600)


def test_unavailable_vision_does_not_use_network(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    with pytest.raises(OCRDependencyError, match="macOS"):
        AppleVisionBackend(languages="eng").check()


def scan(tmp_path: Path, *, footer: bool) -> Path:
    raster = Image.new("L", (800, 1200), 255)
    draw = ImageDraw.Draw(raster)
    for i in range(10):
        draw.ellipse((50 + i * 25, 200 + i * 25, 750 - i * 25, 900 - i * 25), outline=0, width=8)
    buf = io.BytesIO()
    raster.save(buf, format="PNG")
    path = tmp_path / "synthetic.pdf"
    with pymupdf.open() as doc:
        for _ in range(4):
            page = doc.new_page(width=400, height=600)
            page.insert_image(page.rect, stream=buf.getvalue())
            if footer:
                page.insert_text((120, 586), "www.example.test", fontsize=12)
        doc.save(path)
    return path


@pytest.mark.parametrize("pages", ["2", "2-4"])
def test_footer_only_embedded_layer_triggers_ocr_even_on_cache_hit(
    tmp_path: Path, pages: str
) -> None:
    path = scan(tmp_path, footer=True)
    body = "Synthetic body " * 10
    text = PageText(
        body + "\nwww.example.test",
        (
            WordBox(body, 40, 70, 360, 100, 90, 1, 1, 1),
            WordBox("www.example.test", 120, 574, 220, 586, 95, 2, 2, 1),
        ),
        "ocr",
        92,
    )
    cfg = ConversionConfig(
        ocr_backend="apple-vision", page_expression=pages, ocr_cache_dir=str(tmp_path / "cache")
    )
    with (
        patch.object(AppleVisionBackend, "check", return_value={}),
        patch.object(AppleVisionBackend, "recognize", return_value=text) as read,
    ):
        for i in range(2):
            r = convert_pdf(path, tmp_path / f"test{i}.epub", config=cfg)
            count = 1 if pages == "2" else 3
            assert read.call_count == count
            assert r.qa_report["summary"]["ocr_cache"]["hits"] == i * count
            assert len(r.qa_report["summary"]["embedded_margin_pages"]) == count
            for page in r.qa_report["pages"]:
                assert page["attempted_ocr"] and page["selected_source"] == "ocr"
                assert "Synthetic body" in page["sample"]
                assert "example.test" not in page["sample"]


@pytest.mark.parametrize(
    ("text", "y", "why"),
    [("www.example.test", 574, "ocr_margin_only"), ("5.", 180, "ocr_unexplained_image")],
)
def test_illustration_preserved_with_unreliable_ocr(
    tmp_path: Path, text: str, y: int, why: str
) -> None:
    path = scan(tmp_path, footer=False)
    reading = PageText(text, (WordBox(text, 120, y, 220, y + 12, 49),), "ocr", 49)
    with (
        patch.object(TesseractBackend, "check", return_value={}),
        patch.object(TesseractBackend, "recognize", return_value=reading),
    ):
        result = run_conversion_workflow(
            input_pdf=path,
            job_directory=tmp_path / "job",
            output_stem="sample",
            config=ConversionConfig(page_expression="2", force_ocr=True),
        )
    summary = result.acceptance["conversion_summary"]
    assert summary["scan_review_pages"] == [2]
    assert summary["anomaly_counts"][why] == 1
    assert result.acceptance["structural_passed"] and not result.acceptance["passed"]
    with zipfile.ZipFile(result.final_epub) as z:
        root = ET.fromstring(z.read("OEBPS/pages/page-000002.xhtml"))
        image = root.find(".//{http://www.w3.org/1999/xhtml}img")
        assert image is not None
        src = image.attrib["src"]
        assert src.startswith("../images/page-000002.")
        with Image.open(io.BytesIO(z.read("OEBPS/" + src.removeprefix("../")))) as restored:
            assert restored.size == (800, 1200)
            pixel = restored.convert("L").getpixel((400, 200))
            assert isinstance(pixel, (int, float)) and pixel < 50


def test_disabled_ocr_keeps_scan_instead_of_footer(tmp_path: Path) -> None:
    result = convert_pdf(
        scan(tmp_path, footer=True),
        tmp_path / "out.epub",
        config=ConversionConfig(page_expression="2-4", disable_ocr=True),
    )
    assert result.qa_report["summary"]["scan_review_pages"] == [2, 3, 4]
    assert result.qa_report["summary"]["ocr_attempted_pages"] == 0


@pytest.mark.parametrize(
    ("text", "remove"),
    [
        ("In 2000 we began recording rainfall.", False),
        ("2021年5月", False),
        ("Name", False),
        ("Title 12", True),
        ("12", True),
    ],
)
def test_refinement_requires_footer_evidence(text: str, remove: bool) -> None:
    last = Element("p")
    last.text = text
    assert (
        _should_remove_footer(
            page_number=2,
            paragraphs=[Element("p"), last],
            bookmarks=[],
            identities=("Title", "Name"),
        )
        is remove
    )


def test_workflow_retains_publication_metadata_and_dated_text(tmp_path: Path) -> None:
    pdf = tmp_path / "source.pdf"
    with pymupdf.open() as doc:
        page = doc.new_page()
        page.insert_text((40, 200), "This is a test page with two paragraphs.")
        page.insert_text((40, 300), "In 2000 we began recording rainfall.")
        doc.set_metadata({"title": "Scanner", "author": "Scanner Author"})
        doc.save(pdf)
    r = run_conversion_workflow(
        input_pdf=pdf,
        job_directory=tmp_path / "job",
        output_stem="test",
        config=ConversionConfig(title="Chosen Title", author="Chosen Author", disable_ocr=True),
    )
    with zipfile.ZipFile(r.final_epub) as z:
        opf = z.read("OEBPS/package.opf")
        assert b"Chosen Title" in opf and b"Chosen Author" in opf
        assert b"In 2000 we began recording rainfall." in z.read("OEBPS/pages/page-000001.xhtml")

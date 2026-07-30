from __future__ import annotations

import io
import json
import shutil
import zipfile
from pathlib import Path
from typing import cast

import pymupdf
import pytest
from defusedxml import ElementTree as ET
from PIL import Image

from ocr2epub.checks import check_epub
from ocr2epub.config import ConversionConfig
from ocr2epub.converter import convert_pdf
from ocr2epub.errors import OCRDependencyError
from ocr2epub.util import sha256_file


def test_embedded_text_pdf_e2e(embedded_pdf: Path, tmp_path: Path) -> None:
    output = tmp_path / "embedded.epub"
    result = convert_pdf(
        embedded_pdf,
        output,
        config=ConversionConfig(
            disable_ocr=True,
            image_dpi=96,
            page_expression="all",
        ),
    )
    page = result.qa_report["pages"][0]
    assert page["selected_source"] == "embedded"
    assert page["selected_words"] >= 4
    assert page["attempted_ocr"] is False
    assert check_epub(output)["valid"]
    with zipfile.ZipFile(output) as archive:
        xhtml = archive.read("OEBPS/pages/page-000001.xhtml").decode("utf-8")
    assert "Embedded" in xhtml
    assert '<p id="content-000001-001">Embedded searchable text 2026</p>' in xhtml
    assert "left:" not in xhtml and "top:" not in xhtml
    assert "Synthetic chapter" in zipfile.ZipFile(output).read("OEBPS/nav.xhtml").decode("utf-8")


def test_body_text_page_is_not_packaged_as_a_full_page_image(tmp_path: Path) -> None:
    pdf = tmp_path / "two-pages.pdf"
    document = pymupdf.open()
    cover = document.new_page(width=360, height=480)
    cover.insert_text((80, 220), "Book cover", fontsize=30)
    body = document.new_page(width=360, height=480)
    body.insert_text((45, 100), "This body page must remain real text.", fontsize=16)
    document.save(pdf)
    document.close()

    output = tmp_path / "two-pages.epub"
    result = convert_pdf(
        pdf,
        output,
        config=ConversionConfig(disable_ocr=True, image_dpi=96),
    )

    assert result.qa_report["pages"][0]["retained_image_roles"] == ["cover"]
    assert result.qa_report["pages"][1]["retained_image_count"] == 0
    with zipfile.ZipFile(output) as archive:
        body_xhtml = archive.read("OEBPS/pages/page-000002.xhtml").decode("utf-8")
        packaged_images = [name for name in archive.namelist() if name.startswith("OEBPS/images/")]
    assert "This body page must remain real text." in body_xhtml
    assert "<img " not in body_xhtml
    assert len(packaged_images) == 1


@pytest.mark.integration
def test_image_only_pdf_real_tesseract_e2e(image_only_pdf: Path, tmp_path: Path) -> None:
    if shutil.which("tesseract") is None:
        pytest.skip("Tesseract is not installed")
    output = tmp_path / "ocr.epub"
    result = convert_pdf(
        image_only_pdf,
        output,
        config=ConversionConfig(
            ocr_languages="eng",
            ocr_dpi=220,
            image_dpi=96,
            minimum_text_characters=5,
        ),
    )
    with pymupdf.open(image_only_pdf) as source:
        assert source[0].get_text("text").strip() == ""
    page = result.qa_report["pages"][0]
    assert page["attempted_ocr"] is True
    assert page["selected_source"] == "ocr"
    assert page["ocr_mean_confidence"] is not None
    assert page["image_strategy"] == "embedded"
    sample = page["sample"].upper()
    assert "LOCAL" in sample and "2026" in sample
    assert check_epub(output)["valid"]


@pytest.mark.integration
def test_missing_ocr_language_preserves_existing_outputs(
    image_only_pdf: Path, tmp_path: Path
) -> None:
    output = tmp_path / "existing.epub"
    qa = tmp_path / "existing.qa.json"
    output.write_bytes(b"OLD EPUB")
    qa.write_bytes(b"OLD QA")
    with pytest.raises(OCRDependencyError):
        convert_pdf(
            image_only_pdf,
            output,
            qa_report_path=qa,
            config=ConversionConfig(
                overwrite=True,
                ocr_languages="definitely_missing_language_12345",
                minimum_text_characters=5,
            ),
        )
    assert output.read_bytes() == b"OLD EPUB"
    assert qa.read_bytes() == b"OLD QA"
    assert not list(tmp_path.glob("*.partial"))
    assert not list(tmp_path.glob("*.rollback"))


def test_qa_is_machine_readable_json(embedded_pdf: Path, tmp_path: Path) -> None:
    output = tmp_path / "book.epub"
    result = convert_pdf(
        embedded_pdf,
        output,
        config=ConversionConfig(disable_ocr=True, image_dpi=96),
    )
    loaded = json.loads(result.qa_report_path.read_text(encoding="utf-8"))
    assert loaded["schema_version"] == "1.2"
    assert loaded["summary"]["epub_contract"]["valid"] is True
    assert loaded["pages"][0]["image_sha256"]


def test_visual_blank_page_is_valid_and_skips_ocr(blank_pdf: Path, tmp_path: Path) -> None:
    output = tmp_path / "blank.epub"
    result = convert_pdf(
        blank_pdf,
        output,
        config=ConversionConfig(image_dpi=96),
    )
    page = result.qa_report["pages"][0]
    assert page["selected_source"] == "none"
    assert page["selected_acceptable"] is True
    assert page["selected_score"] == 1.0
    assert page["attempted_ocr"] is False
    assert page["anomalies"] == ["visual_blank"]
    assert page["selected_metrics"]["intentionally_blank"] is True
    assert result.qa_report["summary"]["pages_below_quality_threshold"] == 0
    assert check_epub(output)["valid"]


def test_disabled_ocr_image_only_page_remains_a_valid_flagged_epub(
    image_only_pdf: Path, tmp_path: Path
) -> None:
    output = tmp_path / "image-without-ocr.epub"
    result = convert_pdf(
        image_only_pdf,
        output,
        config=ConversionConfig(disable_ocr=True, image_dpi=96),
    )
    page = result.qa_report["pages"][0]
    assert page["selected_source"] == "none"
    assert page["selected_acceptable"] is False
    assert page["attempted_ocr"] is False
    assert page["fallback_reason"] == "ocr_disabled"
    assert "ocr_disabled_for_unacceptable_text" in page["anomalies"]
    contract = check_epub(output)
    assert contract["valid"]
    assert page["retained_image_roles"] == ["cover"]


def test_embedded_words_are_emitted_as_reflowable_characters(
    embedded_pdf: Path, tmp_path: Path
) -> None:
    output = tmp_path / "reflowable.epub"
    convert_pdf(
        embedded_pdf,
        output,
        config=ConversionConfig(disable_ocr=True, image_dpi=144, image_format="png"),
    )
    with zipfile.ZipFile(output) as archive:
        root = ET.fromstring(archive.read("OEBPS/pages/page-000001.xhtml"))
    paragraphs = root.findall(".//{http://www.w3.org/1999/xhtml}p")
    assert ["".join(item.itertext()) for item in paragraphs] == [
        "Embedded searchable text 2026",
        "Second line for coordinates",
    ]
    assert all("style" not in item.attrib for item in paragraphs)


def test_complex_page_renders_all_illustrations(complex_visual_pdf: Path, tmp_path: Path) -> None:
    output = tmp_path / "visual.epub"
    result = convert_pdf(
        complex_visual_pdf,
        output,
        config=ConversionConfig(
            disable_ocr=True,
            image_dpi=72,
            image_format="png",
            image_source="auto",
        ),
    )
    page = result.qa_report["pages"][1]
    assert page["image_strategy"] == "rendered"
    assert page["retained_image_count"] == 2
    assert page["retained_image_roles"] == ["illustration", "illustration"]
    with zipfile.ZipFile(output) as archive:
        image_names = sorted(name for name in archive.namelist() if "illustration-" in name)
        colors = []
        for image_name in image_names:
            with Image.open(io.BytesIO(archive.read(image_name))) as rendered:
                colors.append(
                    cast(
                        tuple[int, int, int],
                        rendered.convert("RGB").getpixel(
                            (rendered.width // 2, rendered.height // 2)
                        ),
                    )
                )
    assert len(colors) == 2
    assert colors[0][0] > 180 and colors[0][1] < 80 and colors[0][2] < 80
    assert colors[1][2] > 180 and colors[1][0] < 80 and colors[1][1] < 100


def test_converter_output_is_reproducible(embedded_pdf: Path, tmp_path: Path) -> None:
    config = ConversionConfig(disable_ocr=True, image_dpi=96, image_format="png")
    first = tmp_path / "first.epub"
    second = tmp_path / "second.epub"
    first_result = convert_pdf(embedded_pdf, first, config=config)
    second_result = convert_pdf(embedded_pdf, second, config=config)
    assert sha256_file(first) == sha256_file(second)
    assert first_result.qa_report_path.read_bytes() == second_result.qa_report_path.read_bytes()


@pytest.mark.integration
def test_first_time_ocr_failure_leaves_no_success_named_files(
    image_only_pdf: Path, tmp_path: Path
) -> None:
    output = tmp_path / "never-created.epub"
    qa = tmp_path / "never-created.qa.json"
    with pytest.raises(OCRDependencyError):
        convert_pdf(
            image_only_pdf,
            output,
            qa_report_path=qa,
            config=ConversionConfig(
                ocr_languages="definitely_missing_language_12345",
                minimum_text_characters=5,
            ),
        )
    assert not output.exists()
    assert not qa.exists()
    assert not list(tmp_path.glob("*.partial"))
    assert not list(tmp_path.glob("*.rollback"))

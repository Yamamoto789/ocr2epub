from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pymupdf
import pytest
from PIL import Image

from ocr2epub.config import ConversionConfig, OutputProfile
from ocr2epub.converter import convert_pdf
from ocr2epub.errors import ConfigurationError
from ocr2epub.util import sha256_file


@pytest.mark.parametrize(
    ("profile", "dpi", "quality"),
    [
        ("archive", 180, 92),
        ("standard", 144, 85),
        ("mobile", 110, 78),
    ],
)
def test_output_profiles_resolve_to_explicit_retained_image_settings(
    profile: OutputProfile,
    dpi: int,
    quality: int,
) -> None:
    resolved = ConversionConfig(output_profile=profile).resolved()
    assert resolved.image_dpi == dpi
    assert resolved.jpeg_quality == quality
    assert resolved.image_format == "jpeg"
    assert resolved.image_source == "render"


def test_debug_evidence_is_opt_in_and_does_not_change_epub_bytes(
    embedded_pdf: Path,
    tmp_path: Path,
) -> None:
    baseline = tmp_path / "baseline.epub"
    debugged = tmp_path / "debugged.epub"
    debug_directory = tmp_path / "diagnostics"
    convert_pdf(
        embedded_pdf,
        baseline,
        config=ConversionConfig(disable_ocr=True, image_dpi=96, toc_mode="bookmarks"),
    )
    result = convert_pdf(
        embedded_pdf,
        debugged,
        config=ConversionConfig(
            disable_ocr=True,
            image_dpi=96,
            toc_mode="bookmarks",
            debug_directory=str(debug_directory),
        ),
    )

    assert sha256_file(baseline) == sha256_file(debugged)
    assert result.qa_report["debug"]["enabled"] is True
    assert (debug_directory / "manifest.json").is_file()
    assert list((debug_directory / "inspect").glob("*.json"))
    assert list((debug_directory / "selected").glob("*.json"))
    assert list((debug_directory / "rendered").glob("*.jpg"))
    packaged = json.loads(
        (debug_directory / "packaged" / "result.json").read_text(encoding="utf-8")
    )
    assert packaged["epub_sha256"] == sha256_file(debugged)


def test_debug_directory_must_be_new(embedded_pdf: Path, tmp_path: Path) -> None:
    debug_directory = tmp_path / "existing"
    debug_directory.mkdir()
    with pytest.raises(ConfigurationError, match="must not already exist"):
        convert_pdf(
            embedded_pdf,
            tmp_path / "book.epub",
            config=ConversionConfig(
                disable_ocr=True,
                debug_directory=str(debug_directory),
            ),
        )


def test_accessibility_metadata_and_page_semantics_are_packaged(
    embedded_pdf: Path,
    tmp_path: Path,
) -> None:
    output = tmp_path / "book.epub"
    result = convert_pdf(
        embedded_pdf,
        output,
        config=ConversionConfig(disable_ocr=True, image_dpi=96),
    )
    with zipfile.ZipFile(output) as archive:
        opf = archive.read("OEBPS/package.opf").decode("utf-8")
        page = archive.read("OEBPS/pages/page-000001.xhtml").decode("utf-8")
        nav = archive.read("OEBPS/nav.xhtml").decode("utf-8")
    assert '<meta property="schema:accessMode">visual</meta>' in opf
    assert '<meta property="schema:accessMode">textual</meta>' in opf
    assert "Body content is stored as reflowable, selectable text" in opf
    assert '<meta property="rendition:layout">reflowable</meta>' in opf
    assert 'epub:type="pagebreak"' not in page
    assert 'id="section-000001"' in page
    assert 'epub:type="page-list"' not in nav
    assert "pages/page-000001.xhtml#content-000001-" in nav
    assert result.qa_report["structure"]["toc"]["source"] == "pdf_bookmarks"


def test_mobile_profile_keeps_responsive_cover_image(
    embedded_pdf: Path,
    tmp_path: Path,
) -> None:
    output = tmp_path / "mobile.epub"
    convert_pdf(
        embedded_pdf,
        output,
        config=ConversionConfig(disable_ocr=True, output_profile="mobile"),
    )
    with zipfile.ZipFile(output) as archive:
        image_name = next(name for name in archive.namelist() if name.endswith(".jpg"))
        with archive.open(image_name) as stream, Image.open(stream) as image:
            width, height = image.size
        page = archive.read("OEBPS/pages/page-000001.xhtml").decode("utf-8")
    assert width > 0 and height > 0
    assert "<img " in page
    assert 'meta name="viewport"' not in page


def test_no_bookmark_pdf_gets_deterministic_heading_toc(tmp_path: Path) -> None:
    pdf = tmp_path / "no-bookmarks.pdf"
    document = pymupdf.open()
    page = document.new_page(width=400, height=600)
    page.insert_text((95, 90), "Chapter 1: Origins", fontsize=24)
    page.insert_text((50, 180), "Ordinary body text for the chapter.", fontsize=10)
    document.save(pdf)
    document.close()
    output = tmp_path / "book.epub"

    result = convert_pdf(
        pdf,
        output,
        config=ConversionConfig(
            disable_ocr=True,
            image_dpi=96,
            toc_mode="auto",
        ),
    )
    with zipfile.ZipFile(output) as archive:
        nav = archive.read("OEBPS/nav.xhtml").decode("utf-8")
    assert "Chapter 1: Origins" in nav
    assert result.qa_report["structure"]["toc"]["source"] == "auto_headings"
    assert result.qa_report["structure"]["toc"]["entry_count"] == 1

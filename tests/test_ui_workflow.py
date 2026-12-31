from __future__ import annotations

import json
import zipfile
from pathlib import Path
from unittest.mock import patch

import pymupdf
import pytest
from streamlit.testing.v1 import AppTest

from ocr2epub.config import ConversionConfig
from ocr2epub.ocr.llm import LLMOCRResult
from ocr2epub.ui_workflow import (
    create_job_directory,
    inspect_pdf,
    run_conversion_workflow,
    safe_output_stem,
    save_uploaded_pdf,
    scan_epub_symbols,
    validate_page_expression,
)


def test_safe_output_stem_handles_windows_paths_and_reserved_names() -> None:
    assert safe_output_stem("  歷史：筆記?.epub  ") == "歷史-筆記"
    assert safe_output_stem("CON") == "book-con"
    assert safe_output_stem("...") == "converted-book"


def test_uploaded_pdf_is_validated_and_stored(
    embedded_pdf: Path,
    tmp_path: Path,
) -> None:
    destination = tmp_path / "job" / "source.pdf"
    saved = save_uploaded_pdf(embedded_pdf.read_bytes(), destination)
    assert saved == destination
    assert inspect_pdf(saved)["pages"] == 1


def test_uploaded_non_pdf_is_rejected(tmp_path: Path) -> None:
    destination = tmp_path / "job" / "source.pdf"
    try:
        save_uploaded_pdf(b"not a pdf", destination)
    except ValueError as exc:
        assert "PDF" in str(exc)
    else:
        raise AssertionError("non-PDF upload was accepted")
    assert not destination.exists()


def test_page_expression_validation() -> None:
    assert validate_page_expression("1-2,4", page_count=5) == [1, 2, 4]


def test_symbol_scan_reports_cjk_adjacent_ascii(tmp_path: Path) -> None:
    epub = tmp_path / "symbols.epub"
    xhtml = """<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml">
  <body><p>在|道」之間與百分之百J的說法</p></body>
</html>
"""
    with zipfile.ZipFile(epub, "w") as archive:
        archive.writestr("OEBPS/pages/page-000001.xhtml", xhtml)
    report = scan_epub_symbols(epub)
    assert report["high_risk_count"] >= 2
    assert report["automatic_replacement"] is False
    assert report["examples"]


def test_complete_ui_workflow_refines_and_validates(
    embedded_pdf: Path,
    tmp_path: Path,
) -> None:
    job = create_job_directory(tmp_path / "jobs", label="fixture")
    result = run_conversion_workflow(
        input_pdf=embedded_pdf,
        job_directory=job,
        output_stem="fixture",
        config=ConversionConfig(
            language="en",
            ocr_languages="eng",
            disable_ocr=True,
            overwrite=True,
        ),
    )
    assert result.final_epub.exists()
    assert result.qa_report.exists()
    assert result.refine_report.exists()
    assert result.acceptance_report.exists()
    assert result.acceptance["structural_passed"] is True
    assert result.acceptance["llm_used"] is False


def test_streamlit_app_initial_render() -> None:
    app = AppTest.from_file(
        str(Path(__file__).resolve().parents[1] / "streamlit_app.py"), default_timeout=15
    )
    app.run()
    assert not app.exception
    assert app.title[0].value == "PDF 轉可重排 EPUB"
    assert len(app.file_uploader) == 1
    assert any("直排書逐欄辨識" in box.label for box in app.checkbox)


@pytest.mark.parametrize("remote", [False, True])
def test_ui_reports_vision_calls_and_cache_hits(
    image_only_pdf: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, remote: bool
) -> None:
    monkeypatch.setenv("MOCK_OCR_KEY", "dummy")
    config = ConversionConfig(
        force_ocr=True,
        ocr_backend="llm-vision",
        ocr_llm_endpoint="https://mock.invalid/v1" if remote else "http://127.0.0.1:8000/v1",
        ocr_llm_provider="openai",
        ocr_llm_model="test",
        ocr_llm_api_key_env="MOCK_OCR_KEY",
        ocr_llm_allowed_hosts="mock.invalid",
        ocr_cache_dir=str(tmp_path / "cache"),
    )
    with patch(
        "ocr2epub.ocr.llm.openai_provider.OpenAICompatibleProvider.transcribe",
        return_value=LLMOCRResult("Synthetic text for one sample page", "openai", "test"),
    ) as provider:
        for run in range(2):
            result = run_conversion_workflow(
                input_pdf=image_only_pdf,
                job_directory=tmp_path / f"run{run}",
                output_stem="sample",
                config=config,
            )
            report = json.loads(result.acceptance_report.read_text(encoding="utf-8"))
            assert provider.call_count == 1
            assert report["llm_used"] is (run == 0)
            assert report["offline"] is (not remote or run == 1)
            assert report["conversion_summary"]["ocr_llm_requests"] == 1 - run
            assert report["conversion_summary"]["ocr_cache"]["hits"] == run


@pytest.mark.parametrize(
    ("titles", "pages", "content_links"),
    [
        ([], "all", 0),
        (["First", "Second"], "2", 1),
        (["First"], "2", 0),
        (["目錄", "Chapter"], "1", 0),
    ],
)
def test_selected_page_navigation(
    tmp_path: Path, titles: list[str], pages: str, content_links: int
) -> None:
    source = tmp_path / "synthetic.pdf"
    with pymupdf.open() as pdf:
        for _ in range(2):
            pdf.new_page().insert_text((60, 140), "A normal synthetic page in a book")
        pdf.set_toc([[1, title, i] for i, title in enumerate(titles, 1)])
        pdf.save(source)
    result = run_conversion_workflow(
        input_pdf=source,
        job_directory=tmp_path / "job",
        output_stem="sample",
        config=ConversionConfig(disable_ocr=True, page_expression=pages),
    )
    assert result.acceptance["structural_passed"]
    report = result.acceptance["refinement"]
    assert report["pages"] == (2 if pages == "all" else 1)
    assert report["toc_entries"] == 1
    assert report["toc_links_to_content_anchors"] == content_links
    assert report["unresolved_toc_links"] == 0
    assert report["non_traditional_toc_labels"] == 0


def test_scan_only_navigation_checks_the_actual_section() -> None:
    from ocr2epub.epub import EpubPageEntry, _nav_xhtml
    from ocr2epub.models import Bookmark
    from ocr2epub.refine import _verify_navigation

    pages = [EpubPageEntry(1, "section-000001", "pages/page-000001.xhtml", (), ())]
    bookmarks = [Bookmark(1, "Cover", 1)]
    nav = _nav_xhtml(title="Sample", language="en", pages=pages, bookmarks=bookmarks)
    for fragment, count in [("section-000001", 0), ("missing-section", 1)]:
        data = nav.replace("section-000001", fragment).encode()
        result = _verify_navigation(
            raw_members={"OEBPS/nav.xhtml": data}, pages=pages, bookmarks=bookmarks, title="Sample"
        )
        assert result["unresolved"] == count

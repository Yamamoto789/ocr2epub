from __future__ import annotations

import zipfile
from pathlib import Path

from streamlit.testing.v1 import AppTest

from ocr2epub.config import ConversionConfig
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
    app = AppTest.from_file("streamlit_app.py", default_timeout=15)
    app.run()
    assert not app.exception
    assert app.title[0].value == "PDF 轉可重排 EPUB"
    assert len(app.file_uploader) == 1

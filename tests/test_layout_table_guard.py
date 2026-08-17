"""Not mistaking a page of dense CJK text for a table.

A layout model trained on modern documents reads columns of Chinese characters as
a grid: across two sample books it labelled the whole text block "table" on
fourteen of sixteen pages, with scores above 0.9. Each such region costs one
transcription request and comes back as prose that never parses as a table, so
the pages that matter most are the ones where the guard must fire.
"""

from __future__ import annotations

import pytest

from ocr2epub.config import ConfigurationError, ConversionConfig
from ocr2epub.layout import LayoutRegion


def _fraction(region: LayoutRegion, *, width: float, height: float) -> float:
    return region.area / (width * height)


def _region(x0: float, y0: float, x1: float, y1: float, label: str = "table") -> LayoutRegion:
    return LayoutRegion(label=label, score=0.95, x0=x0, y0=y0, x1=x1, y1=y1)


# Page geometry and boxes taken from the QA reports of the two sample books.
SHANG_PAGE = (1062.0, 1662.0)
LEE_PAGE = (378.0, 578.0)


def test_body_text_block_of_a_classical_edition_is_above_the_default() -> None:
    region = _region(41.17, 129.40, 1022.26, 1558.92)
    fraction = _fraction(region, width=SHANG_PAGE[0], height=SHANG_PAGE[1])
    assert fraction == pytest.approx(0.795, abs=0.01)
    assert fraction >= ConversionConfig().layout_table_max_page_fraction


def test_smallest_observed_false_table_is_still_above_the_default() -> None:
    # The tightest spurious region measured across both books, 0.586 of the page.
    region = _region(20.0, 40.0, 340.0, 445.0)
    fraction = _fraction(region, width=LEE_PAGE[0], height=LEE_PAGE[1])
    assert fraction == pytest.approx(0.594, abs=0.02)
    assert fraction >= ConversionConfig().layout_table_max_page_fraction


def test_a_real_illustration_stays_well_below_the_default() -> None:
    # The genuine figure region from the third sample book covered 0.035.
    region = _region(100.0, 100.0, 250.0, 283.0, label="image")
    fraction = _fraction(region, width=595.0, height=884.0)
    assert fraction < ConversionConfig().layout_table_max_page_fraction


def test_guard_can_be_disabled() -> None:
    config = ConversionConfig(layout_table_max_page_fraction=1.0).validate()
    assert config.layout_table_max_page_fraction == 1.0


def test_fraction_is_validated() -> None:
    with pytest.raises(ConfigurationError):
        ConversionConfig(layout_table_max_page_fraction=0.0).validate()
    with pytest.raises(ConfigurationError):
        ConversionConfig(layout_table_max_page_fraction=1.5).validate()


class _CountingTableBackend:
    """Stands in for the LLM backend, recording every table request it receives."""

    def __init__(self) -> None:
        self.requests = 0

    def transcribe_text(self, image_path, *, prompt: str) -> str:
        self.requests += 1
        return "| a | b |\n| --- | --- |\n| 1 | 2 |"


def _run_extraction(pdf, region: LayoutRegion, fraction: float) -> int:
    from ocr2epub.converter import _extract_tables_with_llm
    from ocr2epub.pdf import PDFSource

    backend = _CountingTableBackend()
    with PDFSource(pdf) as source:
        _extract_tables_with_llm(
            regions=(region,),
            source=source,
            page_number=1,
            backend=backend,  # type: ignore[arg-type]
            config=ConversionConfig(layout_table_max_page_fraction=fraction),
            workspace=pdf.parent,
        )
    return backend.requests


def test_a_page_sized_table_region_is_never_transcribed(image_only_pdf) -> None:
    # 612x792pt fixture page; this box covers ~0.79 of it, like the classical edition.
    region = _region(20.0, 20.0, 580.0, 730.0)
    assert _run_extraction(image_only_pdf, region, 0.55) == 0


def test_a_genuine_table_region_is_still_transcribed(image_only_pdf) -> None:
    region = _region(100.0, 100.0, 400.0, 260.0)
    assert _run_extraction(image_only_pdf, region, 0.55) == 1


def test_disabling_the_guard_restores_the_old_behaviour(image_only_pdf) -> None:
    region = _region(20.0, 20.0, 580.0, 730.0)
    assert _run_extraction(image_only_pdf, region, 1.0) == 1

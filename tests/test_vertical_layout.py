"""Recognising vertically typeset pages, and refusing to guess when unsure.

Orientation decides which prompt the whole book is transcribed with, so a wrong
answer is expensive in both directions: calling a horizontal book vertical
garbles it, and missing a vertical book ships silently reordered text. The
detector therefore abstains rather than guessing whenever the page does not
clearly show one geometry.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from ocr2epub.config import ConversionConfig
from ocr2epub.errors import ConfigurationError
from ocr2epub.ocr.llm_vision import strip_injected_meta_sentences
from ocr2epub.ocr.reading_order import detect_vertical_layout


def _page(tmp_path: Path, *, vertical: bool) -> Path:
    """Draw bars standing in for lines of text: columns for 竖排, rows otherwise."""

    image = Image.new("L", (600, 800), color=255)
    draw = ImageDraw.Draw(image)
    if vertical:
        for x in range(60, 540, 40):
            draw.rectangle([x, 60, x + 24, 740], fill=0)
    else:
        for y in range(60, 740, 40):
            draw.rectangle([60, y, 540, y + 24], fill=0)
    path = tmp_path / f"{'vertical' if vertical else 'horizontal'}.png"
    image.save(path)
    return path


def test_vertical_page_is_detected(tmp_path: Path) -> None:
    assert detect_vertical_layout(_page(tmp_path, vertical=True)) is True


def test_horizontal_page_is_detected(tmp_path: Path) -> None:
    assert detect_vertical_layout(_page(tmp_path, vertical=False)) is False


def test_blank_page_abstains(tmp_path: Path) -> None:
    blank = tmp_path / "blank.png"
    Image.new("L", (600, 800), color=255).save(blank)
    assert detect_vertical_layout(blank) is None


@pytest.mark.parametrize(
    "text",
    [
        "此文本为机器翻译，可能不准确或不完整。正文開始。",
        "此文本為機器翻譯，可能不準確或不完整。\n正文開始。",
    ],
)
def test_injected_disclaimers_are_removed(text: str) -> None:
    cleaned, removed = strip_injected_meta_sentences(text)
    assert removed == 1
    assert "機器翻譯" not in cleaned and "机器翻译" not in cleaned
    assert "正文開始" in cleaned


@pytest.mark.parametrize(
    "text",
    [
        "嚴復論及機器翻譯之難，謂其不可盡信也。",
        "本章討論翻譯理論，機器翻譯僅為其一。",
    ],
)
def test_a_book_discussing_machine_translation_is_left_alone(text: str) -> None:
    cleaned, removed = strip_injected_meta_sentences(text)
    assert removed == 0
    assert cleaned == text


def test_vertical_text_mode_is_validated() -> None:
    assert ConversionConfig(vertical_text_mode="on").validate()
    with pytest.raises(ConfigurationError):
        ConversionConfig(vertical_text_mode="sideways").validate()


@pytest.mark.parametrize("layout", ["tiers_with_spanning_title", "nearby_annotation"])
def test_silent_merge_of_vertical_regions_is_rejected(layout: str) -> None:
    from ocr2epub.ocr.columns import column_bounds

    page = Image.new("L", (600, 800), color=255)
    draw = ImageDraw.Draw(page)
    for x in range(50, 570, 65):
        for y in range(50, 722, 48):
            draw.rectangle((x, y, x + 36, y + 36), fill=30)
    assert len(column_bounds(page)) == 8
    if layout == "tiers_with_spanning_title":
        # The first column crosses the gap. The full-page row projection
        # therefore has no completely blank band between the two tiers.
        draw.rectangle((115, 320, 560, 449), fill=255)
    else:
        # Three pixels of separation are too few to form a full gutter.
        draw.rectangle((90, 125, 99, 410), fill=20)
    assert column_bounds(page) == []

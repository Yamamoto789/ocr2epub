from __future__ import annotations

from io import BytesIO
from pathlib import Path

import pymupdf
import pytest
from PIL import Image, ImageDraw

from ocr2epub.config import ConversionConfig
from ocr2epub.pdf import PDFSource


def test_rotated_page_word_boxes_use_display_coordinates(tmp_path: Path) -> None:
    path = tmp_path / "rotated.pdf"
    document = pymupdf.open()
    page = document.new_page(width=300, height=200)
    page.insert_text((50, 80), "ROTATE", fontsize=20)
    page.set_rotation(90)
    document.save(path)
    document.close()

    with PDFSource(path) as source:
        width, height = source.geometry(1)
        text = source.extract_embedded_text(1)

    assert (width, height) == pytest.approx((200.0, 300.0))
    assert len(text.words) == 1
    word = text.words[0]
    assert 0 <= word.x0 < word.x1 <= width
    assert 0 <= word.y0 < word.y1 <= height
    assert word.height > word.width
    assert word.x0 == pytest.approx(114.02, abs=0.1)
    assert word.y0 == pytest.approx(50.0, abs=0.1)


def _full_page_image_pdf(path: Path, *, overlay: bool) -> None:
    image = Image.new("RGB", (300, 400), "white")
    drawing = ImageDraw.Draw(image)
    drawing.rectangle((8, 8, 292, 392), outline="black", width=4)
    drawing.line((30, 60, 270, 60), fill="black", width=3)
    payload = BytesIO()
    image.save(payload, format="PNG")

    document = pymupdf.open()
    page = document.new_page(width=300, height=400)
    page.insert_image(page.rect, stream=payload.getvalue())
    if overlay:
        page.draw_rect(
            pymupdf.Rect(80, 150, 220, 280),
            color=(0, 0, 0),
            fill=(0, 0, 0),
        )
    document.save(path)
    document.close()


def test_direct_full_page_image_is_reused_when_visually_complete(tmp_path: Path) -> None:
    path = tmp_path / "complete-image.pdf"
    _full_page_image_pdf(path, overlay=False)
    with PDFSource(path) as source:
        asset = source.create_page_image(
            1,
            tmp_path / "images-complete",
            ConversionConfig(image_source="auto", image_format="png", image_dpi=96),
        )
    assert asset.strategy == "embedded"
    assert asset.pixel_width == 300
    assert asset.pixel_height == 400


def test_direct_full_page_image_falls_back_when_overlay_would_be_lost(
    tmp_path: Path,
) -> None:
    path = tmp_path / "overlay-image.pdf"
    _full_page_image_pdf(path, overlay=True)
    with PDFSource(path) as source:
        asset = source.create_page_image(
            1,
            tmp_path / "images-overlay",
            ConversionConfig(image_source="auto", image_format="png", image_dpi=96),
        )
    assert asset.strategy == "rendered"

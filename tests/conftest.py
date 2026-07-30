from __future__ import annotations

from pathlib import Path

import pymupdf
import pytest
from PIL import Image


@pytest.fixture
def embedded_pdf(tmp_path: Path) -> Path:
    path = tmp_path / "embedded.pdf"
    document = pymupdf.open()
    page = document.new_page(width=360, height=480)
    page.draw_rect(pymupdf.Rect(24, 24, 336, 456), color=(0, 0, 0), width=1)
    page.insert_text((48, 120), "Embedded searchable text 2026", fontsize=22)
    page.insert_text((48, 170), "Second line for coordinates", fontsize=16)
    document.set_toc([[1, "Synthetic chapter", 1]])
    document.set_metadata({"title": "Embedded Fixture", "author": "Tests"})
    document.save(path)
    document.close()
    return path


@pytest.fixture
def image_only_pdf(tmp_path: Path) -> Path:
    vector_path = tmp_path / "vector.pdf"
    raster_path = tmp_path / "scan.png"
    final_path = tmp_path / "image-only.pdf"

    vector = pymupdf.open()
    page = vector.new_page(width=612, height=792)
    page.insert_text((70, 220), "LOCAL OCR 2026", fontsize=52)
    page.insert_text((70, 300), "IMAGE ONLY PAGE", fontsize=34)
    vector.save(vector_path)
    vector.close()

    with pymupdf.open(vector_path) as rendered:
        pixmap = rendered[0].get_pixmap(dpi=220, colorspace=pymupdf.csRGB, alpha=False)
        pixmap.save(raster_path)

    scan = pymupdf.open()
    scan_page = scan.new_page(width=612, height=792)
    scan_page.insert_image(scan_page.rect, filename=str(raster_path))
    scan.set_metadata({"title": "Image Only Fixture"})
    scan.save(final_path)
    scan.close()
    with pymupdf.open(final_path) as verification:
        assert verification[0].get_text("text").strip() == ""
    return final_path


@pytest.fixture
def blank_pdf(tmp_path: Path) -> Path:
    path = tmp_path / "blank.pdf"
    document = pymupdf.open()
    document.new_page(width=360, height=480)
    document.save(path)
    document.close()
    return path


@pytest.fixture
def complex_visual_pdf(tmp_path: Path) -> Path:
    path = tmp_path / "complex-visual.pdf"
    first_image = tmp_path / "first.png"
    second_image = tmp_path / "second.png"
    Image.new("RGB", (120, 120), (220, 25, 25)).save(first_image)
    Image.new("RGB", (120, 120), (25, 45, 220)).save(second_image)

    document = pymupdf.open()
    cover = document.new_page(width=360, height=480)
    cover.insert_text((110, 220), "Fixture cover", fontsize=24)
    page = document.new_page(width=360, height=480)
    page.insert_image(pymupdf.Rect(35, 45, 145, 155), filename=str(first_image))
    page.insert_image(pymupdf.Rect(215, 245, 325, 355), filename=str(second_image))
    page.draw_line((20, 220), (340, 220), color=(0, 0, 0), width=3)
    page.insert_text((42, 410), "Two illustrations remain on this page", fontsize=16)
    document.save(path)
    document.close()
    return path

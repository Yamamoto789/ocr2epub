from __future__ import annotations

from pathlib import Path

from PIL import Image

from ocr2epub.ocr.tesseract import parse_tesseract_tsv


def test_tsv_coordinates_are_scaled_to_pdf_points(tmp_path: Path) -> None:
    image_path = tmp_path / "page.png"
    Image.new("RGB", (1000, 2000), "white").save(image_path)
    payload = "\n".join(
        [
            (
                "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\t"
                "left\ttop\twidth\theight\tconf\ttext"
            ),
            "5\t1\t1\t1\t1\t1\t100\t200\t200\t100\t95.0\tHello",
            "5\t1\t1\t1\t1\t2\t320\t200\t180\t100\t90.0\tWorld",
        ]
    )
    page = parse_tesseract_tsv(
        payload,
        image_path=image_path,
        page_width=500,
        page_height=1000,
    )
    assert page.text == "Hello World"
    assert len(page.words) == 2
    first = page.words[0]
    assert (first.x0, first.y0, first.x1, first.y1) == (50.0, 100.0, 150.0, 150.0)
    assert page.mean_confidence == 92.5

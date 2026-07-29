from __future__ import annotations

import uuid
import zipfile
from datetime import UTC, datetime
from pathlib import Path

from defusedxml import ElementTree as ET
from PIL import Image

from ocr2epub.checks import check_epub
from ocr2epub.epub import EpubBuilder
from ocr2epub.models import Bookmark, PageImageAsset, PageText, WordBox
from ocr2epub.util import sha256_file


def _build_epub(root: Path, output: Path) -> None:
    builder = EpubBuilder(
        root,
        title="Contract fixture",
        author="Tests",
        language="en",
        identifier=uuid.UUID("12345678-1234-5678-1234-567812345678"),
        modified=datetime(2024, 1, 2, 3, 4, 6, tzinfo=UTC),
        page_progression="ltr",
        image_dpi=144,
    )
    for number in (1, 2):
        image_path = builder.images_directory / f"page-{number:06d}.png"
        Image.new("RGB", (200, 300), "white").save(image_path)
        image = PageImageAsset(
            path=image_path,
            href=f"../images/{image_path.name}",
            media_type="image/png",
            strategy="rendered",
            page_bbox=(0, 0, 100, 150),
            pixel_width=200,
            pixel_height=300,
            sha256=sha256_file(image_path),
        )
        text = PageText(
            text=f"Page {number}",
            words=(WordBox(f"Page{number}", 10, 20, 50, 35),),
            source="embedded",
        )
        builder.add_page(
            page_number=number,
            width_points=100,
            height_points=150,
            image=image,
            page_text=text,
        )
    builder.finalize(
        [
            Bookmark(level=1, title="Root", page_number=1),
            Bookmark(level=3, title="Normalized child", page_number=2),
        ]
    )
    builder.package(output)


def test_generated_epub_contract_and_determinism(tmp_path: Path) -> None:
    first = tmp_path / "first.epub"
    second = tmp_path / "second.epub"
    _build_epub(tmp_path / "a", first)
    _build_epub(tmp_path / "b", second)
    assert first.read_bytes() == second.read_bytes()
    report = check_epub(first)
    assert report["valid"], report
    assert report["stats"]["page_documents"] == 2
    assert report["stats"]["coordinate_spans"] == 2
    with zipfile.ZipFile(first) as archive:
        info = archive.infolist()[0]
        assert info.filename == "mimetype"
        assert info.compress_type == zipfile.ZIP_STORED
        nav = ET.fromstring(archive.read("OEBPS/nav.xhtml"))
        assert nav.findall(".//{http://www.w3.org/1999/xhtml}ol")


def test_contract_rejects_path_traversal_and_wrong_mimetype(tmp_path: Path) -> None:
    bad = tmp_path / "bad.epub"
    with zipfile.ZipFile(bad, "w") as archive:
        archive.writestr("not-mimetype", b"x")
        archive.writestr("../escape", b"x")
    report = check_epub(bad)
    assert not report["valid"]
    assert any("mimetype" in error for error in report["errors"])
    assert any("unsafe EPUB member" in error for error in report["errors"])

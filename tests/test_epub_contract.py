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
            images=(image,),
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
    assert report["stats"]["text_characters"] == 10
    with zipfile.ZipFile(first) as archive:
        info = archive.infolist()[0]
        assert info.filename == "mimetype"
        assert info.compress_type == zipfile.ZIP_STORED
        nav = ET.fromstring(archive.read("OEBPS/nav.xhtml"))
        assert nav.findall(".//{http://www.w3.org/1999/xhtml}ol")
        links = nav.findall(
            ".//{http://www.w3.org/1999/xhtml}nav[@id='toc']//{http://www.w3.org/1999/xhtml}a"
        )
        assert all("#content-" in (link.get("href") or "") for link in links)
        first_page = archive.read("OEBPS/pages/page-000001.xhtml").decode("utf-8")
        assert 'id="content-000001-001"' in first_page


def test_contract_rejects_path_traversal_and_wrong_mimetype(tmp_path: Path) -> None:
    bad = tmp_path / "bad.epub"
    with zipfile.ZipFile(bad, "w") as archive:
        archive.writestr("not-mimetype", b"x")
        archive.writestr("../escape", b"x")
    report = check_epub(bad)
    assert not report["valid"]
    assert any("mimetype" in error for error in report["errors"])
    assert any("unsafe EPUB member" in error for error in report["errors"])


def _rewrite_member(source: Path, destination: Path, name: str, replacement: bytes) -> None:
    with zipfile.ZipFile(source) as existing, zipfile.ZipFile(destination, "w") as rewritten:
        for info in existing.infolist():
            payload = replacement if info.filename == name else existing.read(info)
            rewritten.writestr(info, payload)


def test_contract_rejects_duplicate_xml_ids_and_invalid_image(tmp_path: Path) -> None:
    source = tmp_path / "source.epub"
    duplicate = tmp_path / "duplicate.epub"
    broken_image = tmp_path / "broken-image.epub"
    _build_epub(tmp_path / "source", source)
    with zipfile.ZipFile(source) as archive:
        page = archive.read("OEBPS/pages/page-000001.xhtml")
    page = page.replace(
        b'<div class="text-content"',
        b'<div id="section-000001" class="text-content"',
    )
    _rewrite_member(source, duplicate, "OEBPS/pages/page-000001.xhtml", page)
    _rewrite_member(source, broken_image, "OEBPS/images/page-000001.png", b"not an image")

    duplicate_report = check_epub(duplicate)
    image_report = check_epub(broken_image)
    assert not duplicate_report["valid"]
    assert any("duplicate XML ids" in error for error in duplicate_report["errors"])
    assert not image_report["valid"]
    assert any("cannot be decoded" in error for error in image_report["errors"])


def test_contract_rejects_missing_accessibility_metadata(tmp_path: Path) -> None:
    source = tmp_path / "source.epub"
    damaged = tmp_path / "damaged.epub"
    _build_epub(tmp_path / "source", source)
    with zipfile.ZipFile(source) as archive:
        opf = archive.read("OEBPS/package.opf")
    opf = opf.replace(
        b'    <meta property="schema:accessMode">visual</meta>\n',
        b"",
    )
    _rewrite_member(source, damaged, "OEBPS/package.opf", opf)
    report = check_epub(damaged)
    assert not report["valid"]
    assert any("visual and textual access modes" in error for error in report["errors"])

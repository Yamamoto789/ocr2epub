"""Keep the alpha.2 reference workflow covered using generated PDFs only."""

from __future__ import annotations

import base64
import json
import subprocess
import sys
from pathlib import Path

import pymupdf
import pytest

WORKER = Path(__file__).resolve().parents[1] / "tests/reference/alpha2_worker.py"


def request(**payload):
    result = subprocess.run(
        [sys.executable, "-I", "-B", "-X", "utf8", str(WORKER)],
        input=json.dumps(payload, default=str),
        text=True,
        capture_output=True,
        timeout=40,
    )
    events = [
        json.loads(line.removeprefix("OCR2EPUB:"))
        for line in result.stdout.splitlines()
        if line.startswith("OCR2EPUB:")
    ]
    assert events, result.stderr
    assert result.returncode == int(events[-1]["kind"] == "error"), result.stderr
    return events


@pytest.fixture
def book(tmp_path):
    folder = tmp_path / "中文 sample"
    return request(action="sample", folder=folder)[-1]["path"]


def test_preview(book):
    page = request(action="preview", path=book, page=2)[-1]
    assert page["pages"] == page["page"] == 2
    assert base64.b64decode(page["image"]).startswith(b"\x89PNG")
    assert request(action="preview", path=book, page=3)[-1]["kind"] == "error"


def convert(path, tmp_path, **overrides):
    options = {
        "engine": "tesseract",
        "pages": "2",
        "language": "en",
        "title": "Example",
        "proof": False,
        "force": False,
        **overrides,
    }
    return request(
        action="convert",
        path=path,
        options=options,
        folder=tmp_path / "output",
        cache=tmp_path / "cache",
    )


@pytest.mark.parametrize("change", [{"engine": "openai-vision"}, {"pages": ""}, {"proof": True}])
def test_invalid_options_never_create_output(book, tmp_path, change):
    assert convert(book, tmp_path, **change)[-1]["kind"] == "error"
    assert not (tmp_path / "output").exists()


def test_embedded_selection_and_isolated_output(tmp_path):
    path = tmp_path / "book.pdf"
    with pymupdf.open() as pdf:
        for name in ("First", "Second"):
            page = pdf.new_page()
            page.insert_text((50, 70), (name + " chapter about reading offline.\n") * 25)
        pdf.save(path)
    events = convert(path, tmp_path)
    assert [e["page"] for e in events if e["kind"] == "progress"] == [2]
    result = events[-1]
    assert result["structural"] and result["pages"] == 1
    assert Path(result["file"]).is_file()
    assert result["folder"] != convert(path, tmp_path)[-1]["folder"]


def test_shard_bounds_and_engine_guards(book, tmp_path):
    options = dict(
        engine="tesseract", language="en", force=True, proof=True, pages="all", title="Test"
    )
    args = dict(action="prepare", path=book, options=options, cache=tmp_path / "cache")
    for part, count in [(-1, 2), (2, 2), (0, 5), (0, 0)]:
        assert request(**args, stage="detail", part=part, count=count)[-1]["kind"] == "error"
    assert request(**args, stage="zoom", part=0, count=1)[-1]["kind"] == "error"
    options["force"] = False
    assert request(**args, stage="primary", part=0, count=2)[-1]["kind"] == "error"
    assert not (tmp_path / "cache").exists()


def test_changed_source_refuses_deferred_proof(tmp_path):
    path = tmp_path / "source.pdf"
    with pymupdf.open() as doc:
        doc.new_page().insert_text((50, 60), "Reading on a device.\n" * 24)
        doc.save(path)
    options = dict(
        engine="tesseract", language="en", force=False, proof=True, pages="all", title="Test"
    )
    args = dict(path=path, options=options, folder=tmp_path / "output", cache=tmp_path / "cache")
    result = request(**args, action="convert", deferProof=True)[-1]
    assert result["structural"] and result["review"] is None
    epub = Path(result["file"])
    assert epub.is_file()
    for key in ("pdfHash", "epubHash"):
        hashes = {k: result[k] for k in ("pdfHash", "epubHash")}
        hashes[key] = "0" * 64
        assert request(**args, action="finish", epub=epub, **hashes)[-1]["kind"] == "error"
        assert not (epub.parent / "proof").exists()


def test_tesseract_shard_only_caches_assigned_pages(book, tmp_path):
    import shutil

    if not shutil.which("tesseract"):
        pytest.skip("Needs Tesseract English support")
    languages = subprocess.run(
        ["tesseract", "--list-langs"], capture_output=True, text=True, check=True
    )
    if "eng" not in languages.stdout.splitlines():
        pytest.skip("Needs Tesseract English support")
    cache = tmp_path / "cache"
    options = dict(
        engine="tesseract", language="en", force=True, proof=True, pages="all", title="Test"
    )
    args = dict(action="prepare", path=book, cache=cache, stage="primary", count=2, options=options)
    second = request(**args, part=1)
    assert second[-1]["stats"]["misses"] == 1
    assert [p.name for p in cache.rglob("page-*.json")] == ["page-000002.json"]
    assert request(**args, part=1)[-1]["stats"]["hits"] == 1
    assert request(**args, part=0)[-1]["stats"]["misses"] == 1
    res = request(
        action="convert",
        path=book,
        cache=cache,
        folder=tmp_path / "books",
        options={**options, "proof": False},
    )[-1]
    assert res["structural"]
    qa = json.loads(next(Path(res["folder"]).glob("*.qa.json")).read_text())
    assert qa["summary"]["ocr_cache"]["hits"] == 2

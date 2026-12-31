"""Exercise the desktop JSON boundary using generated PDFs only."""

from __future__ import annotations

import base64
import json
import subprocess
import sys
from pathlib import Path

import pymupdf
import pytest

WORKER = Path(__file__).resolve().parents[1] / "native/worker.py"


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

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

from ocr2epub.ocr.tesseract import TesseractBackend, parse_tesseract_tsv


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


def test_tsv_paragraphs_get_distinct_reconstruction_blocks(tmp_path: Path) -> None:
    image_path = tmp_path / "page.png"
    Image.new("RGB", (1000, 1000), "white").save(image_path)
    payload = "\n".join(
        [
            (
                "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\t"
                "left\ttop\twidth\theight\tconf\ttext"
            ),
            "5\t1\t1\t1\t1\t1\t100\t100\t100\t50\t95.0\tFirst",
            "5\t1\t1\t2\t1\t1\t100\t500\t120\t50\t95.0\tSecond",
        ]
    )
    page = parse_tesseract_tsv(
        payload,
        image_path=image_path,
        page_width=500,
        page_height=500,
    )
    assert page.words[0].line == page.words[1].line == 1
    assert page.words[0].block != page.words[1].block


def test_tsv_literal_double_quote_does_not_consume_following_rows(tmp_path: Path) -> None:
    image_path = tmp_path / "page.png"
    Image.new("RGB", (1000, 1000), "white").save(image_path)
    payload = "\n".join(
        [
            (
                "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\t"
                "left\ttop\twidth\theight\tconf\ttext"
            ),
            '5\t1\t1\t1\t1\t1\t100\t100\t20\t50\t90.0\t"',
            "5\t1\t1\t1\t1\t2\t140\t100\t100\t50\t95.0\tFollowing",
            "5\t1\t1\t1\t1\t3\t260\t100\t60\t50\t95.0\ttext",
        ]
    )
    page = parse_tesseract_tsv(
        payload,
        image_path=image_path,
        page_width=500,
        page_height=500,
    )
    assert [word.text for word in page.words] == ['"', "Following", "text"]
    assert "\t" not in page.text
    assert "\n5\t" not in page.text


def test_empty_primary_ocr_retries_sparse_text_psm(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    image_path = tmp_path / "cover.png"
    Image.new("RGB", (1000, 1500), "white").save(image_path)
    header = (
        "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\t"
        "left\ttop\twidth\theight\tconf\ttext\n"
    )
    recovered = header + "5\t1\t1\t1\t1\t1\t200\t300\t300\t100\t91.0\tHistory\n"
    calls: list[int] = []

    def fake_run(command: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        psm = int(command[command.index("--psm") + 1])
        calls.append(psm)
        return subprocess.CompletedProcess(
            command,
            0,
            stdout=header if psm == 3 else recovered,
            stderr="",
        )

    backend = TesseractBackend(languages="eng", psm=3)
    backend.binary = "tesseract"
    monkeypatch.setattr(backend, "check", lambda: {})
    monkeypatch.setattr(subprocess, "run", fake_run)

    page = backend.recognize(image_path, page_width=500, page_height=750)
    diagnostics = backend.last_diagnostics()
    assert calls == [3, 11]
    assert [word.text for word in page.words] == ["History"]
    assert diagnostics == {
        "psm_attempts": [3, 11],
        "selected_psm": 11,
        "sparse_text_retry_used": True,
        "sparse_text_retry_recovered_words": True,
    }

from __future__ import annotations

import os
from pathlib import Path

import pytest

import ocr2epub.converter as converter
from ocr2epub.config import ConversionConfig


def test_pair_commit_rolls_back_when_epub_install_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    qa_path = tmp_path / "out.qa.json"
    epub_path = tmp_path / "out.epub"
    staged_qa = tmp_path / "qa.partial"
    staged_epub = tmp_path / "epub.partial"
    qa_path.write_bytes(b"old qa")
    epub_path.write_bytes(b"old epub")
    staged_qa.write_bytes(b"new qa")
    staged_epub.write_bytes(b"new epub")

    real_replace = os.replace

    def failing_replace(
        source: str | os.PathLike[str], destination: str | os.PathLike[str]
    ) -> None:
        if Path(source) == staged_epub and Path(destination) == epub_path:
            raise OSError("simulated EPUB commit failure")
        real_replace(source, destination)

    monkeypatch.setattr(os, "replace", failing_replace)
    with pytest.raises(OSError, match="simulated"):
        converter._commit_output_pair(
            staged_qa=staged_qa,
            qa_path=qa_path,
            staged_epub=staged_epub,
            epub_path=epub_path,
        )
    assert qa_path.read_bytes() == b"old qa"
    assert epub_path.read_bytes() == b"old epub"
    assert not list(tmp_path.glob("*.rollback"))


def test_second_stage_reservation_failure_removes_first_stage(
    embedded_pdf: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first_stage = tmp_path / ".first.partial"
    calls = 0

    def reserve(destination: Path) -> Path:
        nonlocal calls
        calls += 1
        if calls == 1:
            first_stage.write_bytes(b"")
            return first_stage
        raise OSError("simulated second stage reservation failure")

    monkeypatch.setattr(converter, "_reserve_stage", reserve)
    with pytest.raises(OSError, match="second stage"):
        converter.convert_pdf(
            embedded_pdf,
            tmp_path / "out.epub",
            config=ConversionConfig(disable_ocr=True),
        )
    assert not first_stage.exists()
    assert not (tmp_path / "out.epub").exists()
    assert not (tmp_path / "out.qa.json").exists()

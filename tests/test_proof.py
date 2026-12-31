from __future__ import annotations

import json
import zipfile
from collections import Counter
from pathlib import Path

import pytest

from ocr2epub.config import ConversionConfig
from ocr2epub.converter import convert_pdf
from ocr2epub.models import WordBox
from ocr2epub.proof import Record, analyze_page, paragraphs, proofread, read_pages
from ocr2epub.proof_apply import apply_review, load_review, manual_flag, revise, save_review
from ocr2epub.proof_scan import pass_config, scan_cache
from ocr2epub.util import sha256_file


def test_rank_consensus_is_not_a_correction() -> None:
    text = "此处有错字"
    box = WordBox(text, 10, 20, 200, 40)
    result = analyze_page(
        1,
        [text],
        {"vision": (text, [box]), "detail": ("此处有措字", []), "tesseract": ("此处有措字", [])},
        Counter(),
    )
    assert len(result) == 1
    assert result[0]["category"] == "priority"
    assert result[0]["options"] == {"detail": "措", "tesseract": "措"}
    assert result[0]["box"] == [10, 20, 200, 40]
    assert revise({1: [text]}, {"issues": result}, {"choices": {}}) == ({1: [text]}, [])


@pytest.mark.parametrize(
    ("text", "other"), [("3.14", "314"), ("314", "3.14"), ("5%", "5"), ("五干", "五千")]
)
def test_numeric_markers(text: str, other: str) -> None:
    items = analyze_page(1, [text], {"vision": (text, []), "detail": (other, [])}, Counter())
    assert items and items[0]["category"] == "number"


def test_refuse_wrong_book() -> None:
    with pytest.raises(ValueError, match="does not match"):
        analyze_page(2, ["x" * 60], {"vision": ("y" * 60, [])}, Counter(), require_match=True)


def test_flag_dash_even_without_ocr_disagreement() -> None:
    items = analyze_page(1, ["甲—一乙——一"], {"vision": ("甲—一乙——一", [])}, Counter())
    assert [i["id"] for i in items] == ["1-2-3"]


@pytest.mark.parametrize("bad", ["overlap", "newline", "stale", "unknown", "empty", "cross"])
def test_reject_unsafe_changes(bad: str) -> None:
    pages = {1: ["abc", "def"]}
    flag = manual_flag(pages, 1, 0, 3)
    edit = {"text": "new"}
    choices = {"1-0-3": edit}
    report = {"issues": [flag]}
    if bad == "overlap":
        report["issues"].append(manual_flag(pages, 1, 1, 1))
        choices["1-1-1"] = edit
    elif bad == "newline":
        edit["text"] = "x\ny"
    elif bad == "stale":
        flag["original"] = "old"
    elif bad == "unknown":
        choices["garbage"] = edit
    elif bad == "empty":
        edit["text"] = ""
    else:
        flag.update({"end": 4, "id": "1-0-4", "original": "abc\n"})
        choices = {"1-0-4": edit}
    with pytest.raises(ValueError):
        revise(pages, report, {"choices": choices})


def test_no_inline_markup() -> None:
    data = b'<div xmlns="http://www.w3.org/1999/xhtml"><div class="text-content"><p><i>x</i></p></div></div>'
    with pytest.raises(ValueError, match="markup"):
        paragraphs(data)


def test_changes_preserve_original_offsets() -> None:
    p = {1: ["abc", "def"]}
    flags = [manual_flag(p, 1, i, j) for i, j in [(0, 1), (2, 3), (4, 4)]]
    changes = {f["id"]: {"text": v} for f, v in zip(flags, ["long", "", "x"], strict=True)}
    assert revise(p, {"issues": flags}, {"choices": changes})[0] == {1: ["longb", "xdef"]}


def test_cached_proof_to_verified_edition(embedded_pdf: Path, tmp_path: Path) -> None:
    from ocr2epub.models import PageText
    from ocr2epub.proof_scan import PASSES

    epub = tmp_path / "in.epub"
    convert_pdf(embedded_pdf, epub, config=ConversionConfig(disable_ocr=True))
    pages = read_pages(epub)
    primary = "\n".join(pages[1])
    assert primary.startswith("Embedded")
    digest = sha256_file(epub)
    proof = tmp_path / "proof"
    for name in PASSES:
        reading = primary if name == "vision" else "X" + primary[1:]
        cache = scan_cache(tmp_path / "cache", sha256_file(embedded_pdf), pass_config(name, "en"))
        cache.put(1, PageText(reading, (WordBox(reading, 40, 60, 300, 90),), "ocr"))
    summary = proofread(embedded_pdf, epub, proof, language="en", cache_dir=tmp_path / "cache")
    assert summary["differences"] == 1
    with pytest.raises(FileExistsError):
        proofread(embedded_pdf, epub, proof, language="en")
    report, previous = load_review(proof)
    key = report["issues"][0]["id"]
    flag = manual_flag(pages, 1, 3, 3)
    current: Record = {
        **previous,
        "choices": {key: {"text": "<&>"}, flag["id"]: {"text": "X"}},
        "manual": [flag],
    }
    save_review(proof, current, previous)
    with pytest.raises(ValueError, match="changed"):
        save_review(proof, current, previous)
    target = tmp_path / "out"
    audit = apply_review(epub, proof, target)
    assert audit["changed"] == 2 and audit["pending"] == 0
    assert read_pages(target / epub.name)[1][0].startswith("<&>mbXedded")
    assert sha256_file(epub) == digest
    assert (target / "transcript" / "book.md").is_file()
    assert json.loads((target / "changes.json").read_text())["choices"] == current["choices"]
    with zipfile.ZipFile(epub) as a, zipfile.ZipFile(target / epub.name) as b:
        assert a.namelist() == b.namelist()
        assert [n for n in a.namelist() if a.read(n) != b.read(n)] == [
            "OEBPS/pages/page-000001.xhtml"
        ]
    with pytest.raises(FileExistsError):
        apply_review(epub, proof, target)
    with pytest.raises(ValueError, match="does not match"):
        apply_review(target / epub.name, proof, tmp_path / "other")
    (proof / "proof.json").write_bytes((proof / "proof.json").read_bytes() + b" ")
    with pytest.raises(ValueError, match="different proof"):
        load_review(proof)

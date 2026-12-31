"""Apply explicit decisions to a new publication and verify every page."""

from __future__ import annotations

import itertools
import json
import tempfile
import zipfile
from collections import defaultdict
from copy import copy
from pathlib import Path
from xml.etree import ElementTree as XML

from defusedxml import ElementTree as ET

from .proof import NS, PAGE, Record, read_pages
from .transcript import export_transcript
from .util import atomic_write_bytes, sha256_file, stable_json_bytes


def load_review(directory: Path) -> tuple[Record, Record]:
    path = directory / "proof.json"
    report = json.loads(path.read_bytes())
    if report.get("schema") != 1:
        raise ValueError("Unsupported proof report")
    decisions = directory / "decisions.json"
    digest = sha256_file(path)
    if not decisions.exists():
        return report, {"proof_sha256": digest, "choices": {}}
    review = json.loads(decisions.read_bytes())
    if review.get("proof_sha256") != digest or not isinstance(review.get("choices"), dict):
        raise ValueError("Decisions belong to a different proof report")
    existing = {i["id"] for i in report["issues"]}
    for item in review.get("manual", []):
        if item["id"] in existing:
            raise ValueError("Duplicate manual flag")
        existing.add(item["id"])
        report["issues"].append(item)
    return report, review


def manual_flag(pages: dict[int, list[str]], page: int, start: int, end: int) -> Record:
    """Add a review location missed by all engines, using immutable source offsets."""
    text = "\n".join(pages[page])
    if not text or not 0 <= start <= end <= len(text) or "\n" in text[start:end]:
        raise ValueError("Invalid selection or paragraph boundary")
    return {
        "id": f"{page}-{start}-{end}",
        "page": page,
        "start": start,
        "end": end,
        "before": text[max(0, start - 25) : start],
        "after": text[end : end + 25],
        "original": text[start:end],
        "kind": "manual",
        "category": "manual",
        "editable": True,
        "options": {},
        "box": [],
        "support": [0, 0],
    }


def save_review(directory: Path, review: Record, previous: Record) -> None:
    # Reject stale tabs instead of replacing decisions from another session.
    if load_review(directory)[1] != previous or review["proof_sha256"] != previous["proof_sha256"]:
        raise ValueError("Review changed on disk. Reload before saving.")
    atomic_write_bytes(directory / "decisions.json", stable_json_bytes(review))


def revise(
    pages: dict[int, list[str]], report: Record, review: Record
) -> tuple[dict[int, list[str]], list[Record]]:
    index = {i["id"]: i for i in report["issues"]}
    edits: dict[int, list[Record]] = defaultdict(list)
    for key, choice in review["choices"].items():
        if key not in index:
            raise ValueError(f"Unknown issue {key}")
        item = index[key]
        n, a, b = item["page"], item["start"], item["end"]
        page = "\n".join(pages[n])
        if key != f"{n}-{a}-{b}" or not 0 <= a <= b <= len(page) or page[a:b] != item["original"]:
            raise ValueError(f"Original text mismatch at {key}")
        text = choice["text"]
        if text == item["original"]:
            continue
        if (
            not item["editable"]
            or "\n" in page[a:b]
            or not isinstance(text, str)
            or any(ord(c) < 32 or c in "\u2028\u2029" for c in text)
        ):
            raise ValueError(f"Invalid or cross-paragraph replacement at {key}")
        edits[n].append(
            {
                "id": key,
                "page": n,
                "start": a,
                "end": b,
                "original": page[a:b],
                "text": text,
                "note": choice.get("note", ""),
            }
        )
    revised = pages.copy()
    changes = []
    for n in sorted(edits):
        ordered = sorted(edits[n], key=lambda e: (e["start"], e["end"]))
        for left, right in itertools.pairwise(ordered):
            if left["end"] > right["start"] or left["start"] == right["start"]:
                raise ValueError(f"Overlapping edits {left['id']} and {right['id']}")
        page = "\n".join(pages[n])
        for edit in reversed(ordered):
            page = page[: edit["start"]] + edit["text"] + page[edit["end"] :]
        blocks = page.split("\n")
        if len(blocks) != len(pages[n]) or not all(s.strip() for s in blocks):
            raise ValueError(f"Edit changes paragraph structure on page {n}")
        revised[n] = blocks
        changes.extend(ordered)
    return revised, changes


def _replace(data: bytes, blocks: list[str]) -> bytes:
    root = ET.fromstring(data)
    nodes = root.findall(f".//{NS}div[@class='text-content']/{NS}p")
    for node, text in zip(nodes, blocks, strict=True):
        node.text = text
    XML.register_namespace("", NS[1:-1])
    return bytes(XML.tostring(root, encoding="utf-8", xml_declaration=True))


def apply_review(epub: Path, directory: Path, output: Path) -> Record:
    report, review = load_review(directory)
    if sha256_file(epub) != report["epub_sha256"]:
        raise ValueError("EPUB does not match the proof report")
    if output.exists():
        raise FileExistsError("Choose a new output directory")
    pages = read_pages(epub)
    revised, changes = revise(pages, report, review)
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
        stage = Path(tmp) / "edition"
        stage.mkdir(mode=0o700)
        dest = stage / epub.name
        with zipfile.ZipFile(epub) as src, zipfile.ZipFile(dest, "x") as target:
            for info in src.infolist():
                data = src.read(info)
                match = PAGE.fullmatch(info.filename)
                if match and revised[int(match[1])] != pages[int(match[1])]:
                    data = _replace(data, revised[int(match[1])])
                target.writestr(copy(info), data)
        if read_pages(dest) != revised or sha256_file(epub) != report["epub_sha256"]:
            raise ValueError("Publication verification failed")
        export_transcript(dest, stage / "transcript")
        audit = {
            "source_sha256": report["epub_sha256"],
            "pdf_sha256": report["pdf_sha256"],
            "output_sha256": sha256_file(dest),
            "proof_sha256": review["proof_sha256"],
            "pages": len(revised),
            "changed": len(changes),
            "kept": len(review["choices"]) - len(changes),
            "manual_flags": len(review.get("manual", [])),
            "pending": len(report["issues"]) - len(review["choices"]),
        }
        atomic_write_bytes(
            stage / "changes.json",
            stable_json_bytes({**audit, "changes": changes, "choices": review["choices"]}),
        )
        stage.rename(output)
    return audit


def carry_review(epub: Path, previous: Path, directory: Path) -> int:
    """Carry verified choices to a fresh report for the exact same document pair."""
    old, decisions = load_review(previous)
    report, initial = load_review(directory)
    if (directory / "decisions.json").exists():
        raise FileExistsError("The target already has review decisions")
    if (
        any(old[k] != report[k] for k in ("pdf_sha256", "epub_sha256"))
        or sha256_file(epub) != report["epub_sha256"]
    ):
        raise ValueError("The source PDF and EPUB must match the previous review")
    pages = read_pages(epub)
    revised, _ = revise(pages, old, decisions)
    existing = {item["id"] for item in report["issues"]}
    manual = []
    for item in old["issues"]:
        key = item["id"]
        if key in decisions["choices"] and key not in existing:
            flag = manual_flag(pages, item["page"], item["start"], item["end"])
            manual.append(flag)
            report["issues"].append(flag)
    updated = {**initial, "choices": decisions["choices"], "manual": manual}
    if revise(pages, report, updated)[0] != revised:
        raise ValueError("Carried decisions changed the reading text")
    save_review(directory, updated, initial)
    return len(updated["choices"])

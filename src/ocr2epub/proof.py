"""Offline proofing of the exact paragraphs in an ocr2epub publication."""

from __future__ import annotations

import re
import unicodedata
import zipfile
from collections import Counter
from collections.abc import Callable
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

from defusedxml import ElementTree as ET

from .checks import assert_epub_contract
from .models import PageText, WordBox
from .pdf import PDFSource
from .proof_diff import compare
from .proof_scan import pass_config, scan, scan_cache, selected_passes
from .util import atomic_write_bytes, sha256_file, stable_json_bytes

NS = "{http://www.w3.org/1999/xhtml}"
PAGE = re.compile(r"OEBPS/pages/page-([0-9]{6})\.xhtml")
Record = dict[str, Any]


def paragraphs(data: bytes) -> list[str]:
    root = ET.fromstring(data)
    body = root.find(f".//{NS}div[@class='text-content']")
    if body is None or body.find(f".//{NS}table") is not None:
        raise ValueError("Proofing requires plain ocr2epub paragraphs without tables")
    nodes = body.findall(NS + "p")
    if any(len(p) for p in nodes):
        raise ValueError("Proofing cannot replace inline markup")
    return [p.text or "" for p in nodes]


def read_pages(epub: Path) -> dict[int, list[str]]:
    assert_epub_contract(epub)
    with zipfile.ZipFile(epub) as z:
        return {
            int(m[1]): paragraphs(z.read(path))
            for path in z.namelist()
            if (m := PAGE.fullmatch(path))
        }


def _compact(s: str) -> str:
    return "".join(unicodedata.normalize("NFKC", s).split())


def _reading(data: PageText | None, width: float, height: float) -> tuple[str, list[WordBox]]:
    if data is None:
        return "", []
    # Discard detached marginal folios, never trim a token from a long line.
    groups: dict[tuple[int, int], list[WordBox]] = {}
    for w in data.words:
        groups.setdefault((w.block, w.line), []).append(w)
    lines = []
    boxes = []
    for line in groups.values():
        x0 = min(w.x0 for w in line)
        x1 = max(w.x1 for w in line)
        y0 = min(w.y0 for w in line)
        y1 = max(w.y1 for w in line)
        if x1 < width * 0.095 or x0 > width * 0.905 or y0 > height * 0.95:
            continue
        text = "".join(w.text for w in line)
        lines.append(text)
        boxes.append(WordBox(text, x0, y0, x1, y1))
    return "\n".join(lines), boxes


def _locate(primary: str, lines: list[WordBox]) -> dict[int, WordBox]:
    # Only map matched characters. Unmatched spans fall back to their nearest
    # neighbours for display, never to a guessed offset for applying an edit.
    positions = [i for i, c in enumerate(primary) if not c.isspace()]
    chars = [(c, line) for line in lines for c in line.text if not c.isspace()]
    matcher = SequenceMatcher(
        None, "".join(primary[i] for i in positions), "".join(c for c, _ in chars), autojunk=False
    )
    return {
        positions[a + i]: chars[b + i][1]
        for a, b, n in matcher.get_matching_blocks()
        for i in range(n)
    }


def _region(loc: dict[int, WordBox], a: int, b: int, size: int) -> list[float]:
    boxes = [loc[i] for i in range(max(a - 2, 0), min(size, b + 2)) if i in loc]
    if not boxes and loc:
        boxes = [loc[min(loc, key=lambda i: abs(i - a))]]
    if not boxes:
        return []
    return [
        round(v, 2)
        for v in (
            min(w.x0 for w in boxes),
            min(w.y0 for w in boxes),
            max(w.x1 for w in boxes),
            max(w.y1 for w in boxes),
        )
    ]


def _terms(pages: dict[int, list[str]]) -> Counter[str]:
    counts: Counter[str] = Counter()
    for blocks in pages.values():
        for block in blocks:
            for run in re.findall(r"[\u3400-\u9fff]+|[A-Za-z]+", _compact(block)):
                for size in (2, 3, 4):
                    counts.update(run[i : i + size] for i in range(len(run) - size + 1))
    return counts


def _support(before: str, reading: str, after: str, counts: Counter[str]) -> int:
    # Count exact local contexts in this book, never a probability of correctness.
    if len(reading) != 1:
        return 0
    return sum(
        counts[term]
        for term in (before[-1:] + reading, reading + after[:1], before[-1:] + reading + after[:1])
        if len(term) > 1
    )


def analyze_page(
    number: int,
    blocks: list[str],
    readings: dict[str, tuple[str, list[WordBox]]],
    counts: Counter[str],
    *,
    require_match: bool = False,
    scores: list[Record] | None = None,
    predict_gap: Callable[[str, int], Record] | None = None,
) -> list[Record]:
    primary = "\n".join(blocks)
    if not primary.strip():
        return []
    from .local_lm import chinese, classify

    if "vision" in readings:
        loc = _locate(primary, readings["vision"][1])
    else:
        loc = max((_locate(primary, r[1]) for r in readings.values()), key=len, default={})
    if require_match and len(_compact(primary)) >= 40 and len(loc) < len(_compact(primary)) * 0.5:
        raise ValueError(
            f"Page {number} does not match the local OCR reading. Check the PDF and EPUB."
        )
    spans: dict[tuple[int, int], Record] = {}
    for engine, (other, _) in readings.items():
        if not other.strip():
            continue
        for diff in compare(primary, other):
            a, b = diff.start, diff.end
            item = spans.setdefault(
                (a, b),
                {
                    "page": number,
                    "start": a,
                    "end": b,
                    "original": primary[a:b],
                    "before": primary[max(0, a - 25) : a],
                    "after": primary[b : b + 25],
                    "box": _region(loc, a, b, len(primary)),
                    "options": {},
                    "kind": diff.kind,
                },
            )
            alternative = other[diff.other_start : diff.other_end]
            item["options"][engine] = alternative
            if item["kind"] == "punctuation" and diff.kind != "punctuation":
                item["kind"] = diff.kind
    # Flag a single dash beside a visually similar CJK numeral even if all
    # readers agree. A rule is evidence for review only, never an edit.
    for match in re.finditer(r"(?<!—)—一(?!—)", primary):
        a, b = match.end() - 1, match.end()
        item = spans.setdefault(
            (a, b),
            {
                "page": number,
                "start": a,
                "end": b,
                "original": primary[a:b],
                "before": primary[max(0, a - 25) : a],
                "after": primary[b : b + 25],
                "box": _region(loc, a, b, len(primary)),
                "kind": "replace",
                "options": {},
            },
        )
        item["options"]["dash_check"] = "—"
    for score in scores or []:
        a = score["offset"]
        b = a + 1
        existing = spans.get((a, b))
        options = list(existing["options"].values()) if existing else []
        signal = classify(primary[a], score, options)
        if existing is None:
            if signal != "context_only":
                continue
            existing = {
                "page": number,
                "start": a,
                "end": b,
                "original": primary[a:b],
                "before": primary[max(0, a - 25) : a],
                "after": primary[b : b + 25],
                "box": _region(loc, a, b, len(primary)),
                "kind": "replace",
                "options": {"bert": score["top"]},
            }
            spans[a, b] = existing
        existing["lm"] = {**score, "signal": signal}
    result = []
    for (a, b), item in sorted(spans.items()):
        choices = item["options"]
        if predict_gap and a == b and any(chinese(v) for v in choices.values()):
            gap = predict_gap(primary, a)
            supported = (
                gap["top"] in choices.values() and gap["prob"] >= 0.5 and chinese(gap["top"])
            )
            item["lm"] = {**gap, "signal": "possible_gap" if supported else "uncertain"}
        opt_counts = Counter(_compact(v) for v in choices.values())
        best, freq = opt_counts.most_common(1)[0]
        value = _compact(item["original"])
        before, after = _compact(item["before"]), _compact(item["after"])
        original_count = _support(before, value, after, counts)
        candidate_count = _support(before, best, after, counts)
        item["support"] = [original_count, candidate_count]
        item["candidate"] = next(v for v in choices.values() if _compact(v) == best)
        item["id"] = f"{number}-{a}-{b}"
        item["editable"] = "\n" not in primary[a:b] and a <= len(primary)
        if max([len(value), *(len(k) for k in opt_counts)]) >= 8:
            category = "long"
        elif (
            any(c.isdigit() or c in "%‰千百億亿万萬" for s in [value, *opt_counts] for c in s)
            or (before[-1:].isdigit() and after[:1].isdigit())
            or (
                (before[-1:].isdigit() or after[:1].isdigit())
                and any(c in ".,+-\u2212" for s in [value, *opt_counts] for c in s)
            )
        ):
            category = "number"
        elif item["kind"] == "punctuation":
            category = "punctuation"
        elif freq >= 2 or candidate_count >= original_count + 4:
            category = "priority"
        else:
            category = "single"
        item["category"] = "model" if "bert" in choices else category
        result.append(item)
    return result


def proofread(
    pdf: Path,
    epub: Path,
    directory: Path,
    *,
    language: str,
    cache_dir: Path | None = None,
    profile: str = "auto",
    model_dir: Path | None = None,
    progress: Callable[[str, int, int], None] | None = None,
) -> Record:
    passes = selected_passes(profile)
    if model_dir and language == "en":
        raise ValueError("The local BERT model requires Chinese text")
    pages = read_pages(epub)
    digest = sha256_file(pdf)
    book = sha256_file(epub)
    with PDFSource(pdf) as source:
        if sorted(pages) != list(range(1, source.page_count + 1)):
            raise ValueError("Use the matching complete book with one EPUB section per PDF page")
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    if any((directory / f).exists() for f in ("proof.json", "decisions.json")):
        raise FileExistsError("Choose a new proof directory to preserve existing decisions")
    cache = cache_dir or directory / "cache"
    stats = {}
    caches = {}
    predictions: dict[int, list[Record]] = {}
    model: Record = {}
    predict_gap = None
    if model_dir:
        from .local_lm import MODEL_ID, REVISION, SCHEMA, ChineseBert, batch_size, score_book

        def model_progress(n: int, total: int) -> None:
            if progress:
                progress("bert", n, total)

        predictions = score_book(epub, model_dir, cache, model_progress)
        predict_gap = ChineseBert(model_dir).predict_gap
        model = {
            "id": MODEL_ID,
            "revision": REVISION,
            "scoring_version": SCHEMA,
            "batch_size": batch_size(),
            "chinese_characters": sum(map(len, predictions.values())),
            "pages_scored": sum(bool(v) for v in predictions.values()),
        }
    for name in passes:

        def update(n: int, total: int, engine: str = name) -> None:
            if progress:
                progress(engine, n, total)

        stats[name] = scan(pdf, cache, name, language, update)
        caches[name] = scan_cache(cache, digest, pass_config(name, language))
    terms = _terms(pages)
    issues = []
    coverage: list[Record] = []
    with PDFSource(pdf) as source:
        for n, blocks in sorted(pages.items()):
            width, height = source.geometry(n)
            readings = {key: _reading(value.get(n), width, height) for key, value in caches.items()}
            findings = analyze_page(
                n,
                blocks,
                readings,
                terms,
                require_match=True,
                scores=predictions.get(n),
                predict_gap=predict_gap,
            )
            issues.extend(findings)
            coverage.append(
                {
                    "page": n,
                    "paragraphs": len(blocks),
                    "scored": len(predictions.get(n, [])),
                    "differences": len(findings),
                    "readings": {k: len(_compact(v[0])) for k, v in readings.items()},
                }
            )
            if progress:
                progress("compare", n, len(pages))
    if digest != sha256_file(pdf) or book != sha256_file(epub):
        raise ValueError("Source changed during proofing")
    missing = {
        str(row["page"]): [k for k, v in row["readings"].items() if not v]
        for row in coverage
        if row["paragraphs"] and not all(row["readings"].values())
    }
    if model:
        model["signals"] = dict(Counter(i["lm"]["signal"] for i in issues if "lm" in i))
    summary = {
        "model": model,
        "missing_readings": missing,
        "pages": len(pages),
        "image_pages": [n for n, v in pages.items() if not v],
        "differences": len(issues),
        "categories": dict(Counter(i["category"] for i in issues)),
        "scans": stats,
    }
    report = {
        "schema": 1,
        "pdf_sha256": digest,
        "epub_sha256": book,
        "language": language,
        "passes": passes,
        "summary": summary,
        "coverage": coverage,
        "issues": issues,
        "frequent_terms": terms.most_common(500),
    }
    atomic_write_bytes(directory / "proof.json", stable_json_bytes(report))
    return summary

"""Score an OCR2EPUB engine against a synthetic proofreading set.

Standard library only. Nothing is written to disk and nothing uses the network.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

GOLD = Path(__file__).with_name("gold.jsonl")
# The engine falls back to its default backend for a name it does not know, so a typo would
# silently measure the wrong model. Accept only the names in the protocol.
MODES = ("cpu", "tiny4", "tiny6", "auto", "hybrid")
FIELDS = {
    "id": str,
    "category": str,
    "text": str,
    "offset": int,
    "candidate": str,
    "gold": str,
    "gap": bool,
}

Row = dict[str, Any]


class EngineError(Exception):
    """The engine did not give a usable answer."""


def observed(row: Row) -> str:
    """The printed character, or nothing where the candidate would be inserted."""
    return "" if row["gap"] else row["text"][row["offset"]]


def is_error(row: Row) -> bool:
    """Whether the engine should recommend the candidate."""
    return bool(row["gold"] == row["candidate"])


def check_row(row: Any) -> None:
    if not isinstance(row, dict) or row.keys() != FIELDS.keys():
        raise ValueError(f"expected exactly these fields: {', '.join(FIELDS)}")
    for name, kind in FIELDS.items():
        # `isinstance` would accept true as an offset.
        if type(row[name]) is not kind:
            raise ValueError(f"{name} must be {kind.__name__}")
        if kind is str and any("\ud800" <= c <= "\udfff" for c in row[name]):
            raise ValueError(f"{name} contains a surrogate, which is not a Unicode scalar")
    for name in ("id", "category", "text"):
        if not row[name].strip():
            raise ValueError(f"{name} is empty")
    # A gap may also follow the last character.
    if not 0 <= row["offset"] < len(row["text"]) + row["gap"]:
        raise ValueError("offset is outside the text")
    if len(row["candidate"]) != 1:
        raise ValueError("candidate must be one character")
    if row["candidate"] == observed(row):
        raise ValueError("candidate is the observed character")
    if row["gold"] not in (observed(row), row["candidate"]):
        raise ValueError("gold must be the observed character or the candidate")


def load(path: Path) -> list[Row]:
    """Read and validate a gold set. Raises ValueError that names the bad line."""
    rows: list[Row] = []
    seen: set[str] = set()
    # Only a newline ends a row: str.splitlines would also split at U+2028.
    for number, line in enumerate(path.read_text("utf-8").removesuffix("\n").split("\n"), 1):
        try:
            row = json.loads(line)
            check_row(row)
            if row["id"] in seen:
                raise ValueError(f"duplicate id {row['id']}")
        except ValueError as error:
            raise ValueError(f"{path.name}:{number}: {error}") from error
        seen.add(row["id"])
        rows.append(row)
    return rows


def parse_answer(stdout: str, count: int) -> dict[str, Any]:
    """Validate the last JSON object line that the engine printed."""
    for line in reversed(stdout.split("\n")):
        try:
            answer = json.loads(line)
        except ValueError:
            continue
        if isinstance(answer, dict):
            break
    else:
        raise EngineError("no JSON object line in the output")
    results, elapsed, model = (answer.get(name) for name in ("results", "elapsed_ms", "model"))
    if not isinstance(results, list) or any(type(result) is not bool for result in results):
        raise EngineError("results must be a list of booleans")
    if len(results) != count:
        raise EngineError(f"{len(results)} results for {count} cases")
    if type(elapsed) not in (int, float) or not math.isfinite(elapsed) or elapsed < 0:
        raise EngineError("elapsed_ms must be a non-negative number")
    if not isinstance(model, str) or not model:
        raise EngineError("model must be a non-empty string")
    return answer


def ask(engine: Path, mode: str, rows: list[Row], timeout: float) -> tuple[dict[str, Any], float]:
    """Run the engine once. Returns its answer and the wall time in milliseconds."""
    cases = [{key: row[key] for key in ("text", "candidate", "offset", "gap")} for row in rows]
    request = json.dumps({"cases": cases}, ensure_ascii=False) + "\n"
    started = time.perf_counter()
    try:
        process = subprocess.run(
            [str(engine.absolute()), "--benchmark"],
            input=request.encode(),
            capture_output=True,
            env={**os.environ, "OCR2EPUB_ACCEL": mode},
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as error:
        raise EngineError(f"no answer within {timeout:g} s") from error
    except OSError as error:
        raise EngineError(f"cannot start: {error}") from error
    wall = (time.perf_counter() - started) * 1000
    if process.returncode:
        detail = process.stderr.decode(errors="replace").strip()[-500:]
        raise EngineError(f"exit status {process.returncode}: {detail}")
    answer = parse_answer(process.stdout.decode(errors="replace"), len(rows))
    # An engine without this mode answers with another backend, and the first pass shares its
    # model with tiny6, so the model name alone cannot show that the second pass ran.
    if mode == "hybrid" and answer.get("backend") != mode:
        raise EngineError(f"backend is {answer.get('backend')!r}, expected {mode!r}")
    return answer, wall


def ratio(part: float, whole: float) -> float | None:
    """A share, or None where it is undefined. Zero would read as a measured failure."""
    return part / whole if whole else None


def score(rows: list[Row], results: list[bool]) -> dict[str, Any]:
    pairs = [(is_error(row), result) for row, result in zip(rows, results, strict=True)]
    hits = pairs.count((True, True))
    missed = pairs.count((True, False))
    false_positives = pairs.count((False, True))
    return {
        "cases": len(pairs),
        "errors": hits + missed,
        "true_positives": hits,
        "false_positives": false_positives,
        "false_negatives": missed,
        "precision": ratio(hits, hits + false_positives),
        "recall": ratio(hits, hits + missed),
        "f1": ratio(2 * hits, 2 * hits + false_positives + missed),
    }


def report(mode: str, rows: list[Row], answer: dict[str, Any], wall: float) -> dict[str, Any]:
    results: list[bool] = answer["results"]
    categories = {}
    for category in dict.fromkeys(row["category"] for row in rows):
        chosen = [index for index, row in enumerate(rows) if row["category"] == category]
        categories[category] = score([rows[i] for i in chosen], [results[i] for i in chosen])
    answers = list(zip(rows, results, strict=True))
    return {
        "mode": mode,
        "model": answer["model"],
        "backend": answer.get("backend"),
        "review": answer.get("review"),
        "elapsed_ms": answer["elapsed_ms"],
        "wall_ms": round(wall, 1),
        "cases_per_second": ratio(len(rows) * 1000, answer["elapsed_ms"]),
        "overall": score(rows, results),
        "categories": categories,
        "false_positive_ids": [r["id"] for r, result in answers if result and not is_error(r)],
        "missed_ids": [r["id"] for r, result in answers if not result and is_error(r)],
    }


def table(result: dict[str, Any]) -> str:
    def share(value: float | None) -> str:
        return "-" if value is None else f"{value:.1%}"

    speed = result["cases_per_second"]
    lines = [
        f"{result['mode']}  model={result['model']}",
        f"{'-' if speed is None else f'{speed:.1f}'} cases/s, engine {result['elapsed_ms']:.1f} ms, "
        f"whole process {result['wall_ms']:.1f} ms",
        f"{'category':<18}{'cases':>6}{'errors':>7}{'FP':>5}{'precision':>11}{'recall':>8}{'F1':>8}",
    ]
    for name, scores in [*result["categories"].items(), ("overall", result["overall"])]:
        lines.append(
            f"{name:<18}{scores['cases']:>6}{scores['errors']:>7}{scores['false_positives']:>5}"
            f"{share(scores['precision']):>11}{share(scores['recall']):>8}{share(scores['f1']):>8}"
        )
    return "\n".join(lines)


def parse_modes(value: str) -> list[str]:
    modes = value.split(",")
    if len(set(modes)) != len(modes) or not set(modes) <= set(MODES):
        raise argparse.ArgumentTypeError(f"choose from {','.join(MODES)}, each at most once")
    return modes


def main(arguments: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("engine", type=Path, help="path to ocr2epub-engine")
    parser.add_argument("--modes", type=parse_modes, default=list(MODES[:3]), metavar=",".join(MODES))
    parser.add_argument("--gold", type=Path, default=GOLD, help="another set to use, such as holdout.jsonl")
    parser.add_argument("--timeout", type=float, default=600, help="seconds for each mode")
    parser.add_argument("--json", action="store_true", help="print JSON, with the failed case ids")
    options = parser.parse_args(arguments)
    try:
        rows = load(options.gold)
    except (OSError, ValueError) as error:
        parser.error(str(error))

    reports = []
    for mode in options.modes:
        try:
            answer, wall = ask(options.engine, mode, rows, options.timeout)
        except EngineError as error:
            # Keep the modes that do work.
            print(f"{mode}: {error}", file=sys.stderr)
            continue
        reports.append(report(mode, rows, answer, wall))
    if options.json:
        print(json.dumps(reports, indent=2))
    else:
        print("\n\n".join(map(table, reports)))
    return 0 if len(reports) == len(options.modes) else 1


if __name__ == "__main__":
    sys.exit(main())

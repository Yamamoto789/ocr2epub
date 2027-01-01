"""Time uncached full-window scoring of selected OCR pages without exporting any text."""
import argparse
import json
import os
from pathlib import Path
import statistics
import subprocess
import time

from run import parse_modes

DEFAULT = ["auto", "tiny4", "tiny6"]


def measure(engine, runs, pages, modes=DEFAULT, readings=None):
    payload = {"pages": pages}
    if readings is not None:
        if len(readings) != len(pages) or any(
            not isinstance(row, list) or len(row) != 4 or any(not isinstance(s, str) for s in row)
            for row in readings
        ):
            raise ValueError("expected four OCR readings per page")
        payload["readings"] = readings
    data = json.dumps(payload, ensure_ascii=False).encode()
    timings = {mode: [] for mode in modes}
    scored = None
    for i in range(runs):
        pivot = i % len(modes)
        for mode in modes[pivot:] + modes[:pivot]:
            start = time.perf_counter()
            answer = json.loads(subprocess.check_output(
                [str(engine.absolute()), "--benchmark"], input=data,
                env={**os.environ, "OCR2EPUB_ACCEL": mode}))
            wall = time.perf_counter() - start
            if mode != "auto" and answer["backend"] != mode:
                raise ValueError(f"{mode} unavailable, engine used {answer['backend']}")
            if scored is None:
                scored = answer["scored"]
            if not scored or scored != answer["scored"] or len(pages) != answer["count"]:
                raise ValueError("unexpected scoring coverage")
            timings[mode].append(dict(model=answer["model"], backend=answer["backend"],
                                      seconds=answer["elapsed_ms"] / 1000, wall_seconds=wall,
                                      review=answer.get("review")))
    return dict(pages=len(pages), scored=scored, with_readings=readings is not None, timings=timings,
                median_seconds={k: statistics.median(row["seconds"] for row in rows)
                                for k, rows in timings.items()})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("engine", type=Path)
    parser.add_argument("pages", type=Path, help="pages.json from a local conversion")
    parser.add_argument("--readings", type=Path, help="optional JSON object mapping page numbers to four OCR texts")
    parser.add_argument("--select", type=int, nargs="+", help="one-based page numbers")
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--modes", type=parse_modes, default=DEFAULT,
                        help="comma-separated, default %s" % ",".join(DEFAULT))
    args = parser.parse_args()
    source = dict(json.loads(args.pages.read_text(encoding="utf-8")))
    if args.runs < 1 or not source:
        parser.error("positive run count and non-empty pages required")
    selected = args.select or list(source)
    if len(set(selected)) != len(selected) or not set(selected) <= source.keys():
        parser.error("duplicate or missing page")
    readings = None
    if args.readings:
        raw = json.loads(args.readings.read_text(encoding="utf-8"))
        if not isinstance(raw, dict) or any(str(n) not in raw for n in selected):
            parser.error("missing OCR readings for selected pages")
        readings = [raw[str(n)] for n in selected]
    result = measure(args.engine, args.runs, [source[n] for n in selected], args.modes, readings)
    print(json.dumps(result, indent=2))

"""Time uncached full-window scoring of selected OCR pages without exporting any text."""
import argparse
import json
import os
from pathlib import Path
import statistics
import subprocess
import time


def measure(engine, runs, pages):
    data = json.dumps({"pages": pages}, ensure_ascii=False).encode()
    modes = ["auto", "tiny4", "tiny6"]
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
                raise ValueError("model unavailable")
            if scored is None:
                scored = answer["scored"]
            if not scored or scored != answer["scored"] or len(pages) != answer["count"]:
                raise ValueError("unexpected scoring coverage")
            timings[mode].append(dict(model=answer["model"], backend=answer["backend"],
                                      seconds=answer["elapsed_ms"] / 1000, wall_seconds=wall))
    return dict(pages=len(pages), scored=scored, timings=timings,
                median_seconds={k: statistics.median(row["seconds"] for row in rows)
                                for k, rows in timings.items()})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("engine", type=Path)
    parser.add_argument("pages", type=Path, help="pages.json from a local conversion")
    parser.add_argument("--select", type=int, nargs="+", help="one-based page numbers")
    parser.add_argument("--runs", type=int, default=3)
    args = parser.parse_args()
    source = dict(json.loads(args.pages.read_text(encoding="utf-8")))
    if args.runs < 1 or not source:
        parser.error("positive run count and non-empty pages required")
    selected = args.select or list(source)
    if len(set(selected)) != len(selected) or not set(selected) <= source.keys():
        parser.error("duplicate or missing page")
    print(json.dumps(measure(args.engine, args.runs, [source[n] for n in selected]), indent=2))

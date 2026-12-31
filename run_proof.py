"""Portable, explicit setup and offline launcher for an extracted source tree."""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser(description="Local OCR proofreading")
    parser.add_argument(
        "--install", action="store_true", help="Create .venv and install dependencies with pip"
    )
    parser.add_argument(
        "--check", action="store_true", help="Test local BERT and Tesseract without a book"
    )
    args = parser.parse_args()
    root = Path(__file__).resolve().parent
    os.chdir(root)
    python = root / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if args.install:
        if not python.is_file():
            subprocess.run([sys.executable, "-m", "venv", ".venv"], check=True)
        subprocess.run([str(python), "-m", "pip", "install", "-e", ".[ui,local-lm]"], check=True)
    if not python.is_file():
        parser.error("Run python run_proof.py --install first")
    if args.check or args.install:
        return subprocess.call(
            [str(python), "-m", "ocr2epub", "check-local-model", ".models/bert-base-chinese"]
        )
    return subprocess.call(
        [
            str(python),
            "-m",
            "streamlit",
            "run",
            "streamlit_app.py",
            "--server.address",
            "127.0.0.1",
            "--server.headless",
            "false",
            "--browser.gatherUsageStats",
            "false",
        ]
    )


if __name__ == "__main__":
    raise SystemExit(main())

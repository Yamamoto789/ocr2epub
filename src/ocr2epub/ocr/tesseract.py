from __future__ import annotations

import csv
import io
import math
import os
import shutil
import subprocess
from collections import defaultdict
from dataclasses import replace
from pathlib import Path
from statistics import fmean
from typing import Any

from PIL import Image

from ..errors import OCRDependencyError, OCRExecutionError
from ..models import PageText, WordBox
from .base import OCRBackend


class TesseractBackend(OCRBackend):
    def __init__(self, *, languages: str, psm: int, timeout_seconds: int = 180) -> None:
        self.languages = languages
        self.psm = psm
        self.timeout_seconds = timeout_seconds
        self.binary = _find_tesseract()
        self.tessdata_directory = _find_project_tessdata(languages)
        self._version: str | None = None
        self._language_cache: set[str] | None = None
        self._last_diagnostics: dict[str, Any] = {}

    @property
    def name(self) -> str:
        return "tesseract"

    def version(self) -> str:
        if self._version is not None:
            return self._version
        binary = self._require_binary()
        result = subprocess.run(
            [binary, "--version"],
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
        )
        if result.returncode != 0:
            raise OCRDependencyError(f"tesseract --version failed: {result.stderr.strip()}")
        first_line = (result.stdout or result.stderr).splitlines()
        if not first_line:
            raise OCRDependencyError("tesseract --version returned no version text")
        self._version = first_line[0].strip()
        return self._version

    def available_languages(self) -> set[str]:
        if self._language_cache is not None:
            return self._language_cache
        binary = self._require_binary()
        result = subprocess.run(
            [binary, *self._tessdata_arguments(), "--list-langs"],
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
        )
        if result.returncode != 0:
            raise OCRDependencyError(f"tesseract --list-langs failed: {result.stderr.strip()}")
        combined = "\n".join((result.stdout, result.stderr))
        lines = [line.strip() for line in combined.splitlines() if line.strip()]
        self._language_cache = {
            line
            for line in lines
            if not line.lower().startswith("list of")
            and "tesseract" not in line.lower()
            and "available languages" not in line.lower()
        }
        return self._language_cache

    def check(self) -> dict[str, object]:
        version = self.version()
        available = self.available_languages()
        requested = {part.strip() for part in self.languages.split("+") if part.strip()}
        if not requested:
            raise OCRDependencyError("no Tesseract language was requested")
        missing = sorted(requested - available)
        if missing:
            raise OCRDependencyError(
                "missing Tesseract traineddata language(s): "
                + ", ".join(missing)
                + ". Install the matching traineddata files and rerun `ocr2epub doctor`."
            )
        return {
            "backend": self.name,
            "binary": self._require_binary(),
            "version": version,
            "requested_languages": sorted(requested),
            "available_language_count": len(available),
            "tessdata_directory": (
                str(self.tessdata_directory) if self.tessdata_directory is not None else "system"
            ),
        }

    def recognize(
        self,
        image_path: Path,
        *,
        page_width: float,
        page_height: float,
    ) -> PageText:
        if not image_path.is_file():
            raise OCRExecutionError(f"OCR image does not exist: {image_path}")
        self.check()
        attempts = [self.psm]
        primary = self._recognize_with_psm(
            image_path,
            page_width=page_width,
            page_height=page_height,
            psm=self.psm,
        )
        selected = primary
        selected_psm = self.psm
        if not primary.words and self.psm != 11:
            attempts.append(11)
            sparse = self._recognize_with_psm(
                image_path,
                page_width=page_width,
                page_height=page_height,
                psm=11,
            )
            if sparse.words:
                selected = sparse
                selected_psm = 11
        self._last_diagnostics = {
            "psm_attempts": attempts,
            "selected_psm": selected_psm,
            "sparse_text_retry_used": len(attempts) > 1,
            "sparse_text_retry_recovered_words": not primary.words and bool(selected.words),
        }
        if self.psm == 5 or any(lang.endswith("_vert") for lang in self.languages.split("+")):
            return replace(selected, vertical_order=True)
        return selected

    def last_diagnostics(self) -> dict[str, Any]:
        return dict(self._last_diagnostics)

    def _recognize_with_psm(
        self,
        image_path: Path,
        *,
        page_width: float,
        page_height: float,
        psm: int,
    ) -> PageText:
        binary = self._require_binary()
        command = [
            binary,
            str(image_path),
            "stdout",
            *self._tessdata_arguments(),
            "-l",
            self.languages,
            "--psm",
            str(psm),
            "tsv",
        ]
        try:
            result = subprocess.run(
                command,
                check=False,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=self.timeout_seconds,
            )
        except subprocess.TimeoutExpired as exc:
            raise OCRExecutionError(
                f"Tesseract timed out after {self.timeout_seconds} seconds for {image_path.name}"
            ) from exc
        except OSError as exc:
            raise OCRExecutionError(f"cannot execute Tesseract: {exc}") from exc
        if result.returncode != 0:
            stderr = result.stderr.strip()
            raise OCRExecutionError(
                "Tesseract failed for "
                f"{image_path.name} with exit code {result.returncode}: {stderr}"
            )
        return parse_tesseract_tsv(
            result.stdout,
            image_path=image_path,
            page_width=page_width,
            page_height=page_height,
        )

    def _require_binary(self) -> str:
        if not self.binary:
            raise OCRDependencyError(
                "Tesseract executable was not found on PATH. Install Tesseract OCR and the "
                "requested language data, or use --disable-ocr only for PDFs whose embedded text "
                "has already been verified."
            )
        return self.binary

    def _tessdata_arguments(self) -> list[str]:
        if self.tessdata_directory is None:
            return []
        return ["--tessdata-dir", str(self.tessdata_directory)]


def _find_tesseract() -> str | None:
    discovered = shutil.which("tesseract")
    if discovered:
        return discovered
    if os.name != "nt":
        return None
    for candidate in (
        Path("C:/Program Files/Tesseract-OCR/tesseract.exe"),
        Path("C:/Program Files (x86)/Tesseract-OCR/tesseract.exe"),
    ):
        if candidate.is_file():
            return str(candidate)
    return None


def _find_project_tessdata(languages: str) -> Path | None:
    if os.environ.get("TESSDATA_PREFIX"):
        return None
    resource = Path(__file__).resolve().parents[3] / "resource"
    requested = languages.split("+")
    if not all(lang.replace("_", "").isalnum() for lang in requested):
        return None
    for candidate in (resource / "tessdata_best", resource / "tessdata_fast"):
        if all((candidate / f"{lang}.traineddata").is_file() for lang in requested):
            return candidate
    return None


def parse_tesseract_tsv(
    payload: str,
    *,
    image_path: Path,
    page_width: float,
    page_height: float,
) -> PageText:
    try:
        with Image.open(image_path) as image:
            image_width, image_height = image.size
    except OSError as exc:
        raise OCRExecutionError(f"cannot read OCR image dimensions: {image_path}") from exc
    if image_width <= 0 or image_height <= 0:
        raise OCRExecutionError("OCR image has invalid dimensions")
    if page_width <= 0 or page_height <= 0:
        raise OCRExecutionError("PDF page has invalid dimensions")
    scale_x = page_width / image_width
    scale_y = page_height / image_height
    # Tesseract's TSV output is not CSV-quoted. A recognized literal `"` is a
    # complete text field, not the start of a quoted multi-line value. Leaving
    # csv's default quote handling enabled can therefore swallow subsequent TSV
    # rows and leak their coordinates into the recognized text.
    reader = csv.DictReader(
        io.StringIO(payload),
        delimiter="\t",
        quoting=csv.QUOTE_NONE,
    )
    required = {"level", "left", "top", "width", "height", "conf", "text"}
    if reader.fieldnames is None or not required.issubset(reader.fieldnames):
        raise OCRExecutionError("Tesseract TSV output is missing required columns")

    words: list[WordBox] = []
    grouped_lines: dict[tuple[int, int, int, int], list[tuple[int, str]]] = defaultdict(list)
    confidences: list[float] = []
    for index, row in enumerate(reader):
        if row.get("level") != "5":
            continue
        token = (row.get("text") or "").strip()
        if not token:
            continue
        try:
            left = float(row["left"])
            top = float(row["top"])
            width = float(row["width"])
            height = float(row["height"])
            confidence = float(row["conf"])
            page = int(row.get("page_num") or 0)
            block = int(row.get("block_num") or 0)
            paragraph = int(row.get("par_num") or 0)
            line = int(row.get("line_num") or 0)
            word_number = int(row.get("word_num") or index)
        except (TypeError, ValueError) as exc:
            raise OCRExecutionError("Tesseract TSV contains invalid numeric values") from exc
        if not all(math.isfinite(value) for value in (left, top, width, height, confidence)):
            raise OCRExecutionError("Tesseract TSV contains non-finite numeric values")
        if width <= 0 or height <= 0:
            continue
        x0 = left * scale_x
        y0 = top * scale_y
        x1 = (left + width) * scale_x
        y1 = (top + height) * scale_y
        words.append(
            WordBox(
                text=token,
                x0=x0,
                y0=y0,
                x1=x1,
                y1=y1,
                confidence=confidence,
                # Tesseract line numbers restart inside each paragraph. Preserve the
                # paragraph identity in the block key so later running-text filtering and
                # XHTML reconstruction cannot merge unrelated lines that share a line number.
                block=block * 10_000 + paragraph,
                line=line,
                order=word_number,
            )
        )
        grouped_lines[(page, block, paragraph, line)].append((word_number, token))
        if confidence >= 0:
            confidences.append(confidence)

    text = "\n".join(
        " ".join(token for _, token in sorted(tokens))
        for _, tokens in sorted(grouped_lines.items())
    )
    return PageText(
        text=text,
        words=tuple(words),
        source="ocr",
        mean_confidence=fmean(confidences) if confidences else None,
    )

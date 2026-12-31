"""Opt-in OCR for regular, single-tier, right-to-left vertical prose."""

from __future__ import annotations

import tempfile
import unicodedata
from dataclasses import replace
from itertools import pairwise
from pathlib import Path
from statistics import fmean, median
from typing import Any

from PIL import Image, ImageFilter

from ..models import PageText, WordBox
from ..util import sha256_text
from .base import OCRBackend

# Share of dark pixels over half a glyph that counts as print rather than dust.
_STRAY_DENSITY = 0.1
# Rendered vertical prose gives about 1.1 characters per glyph width of inked rows and
# about 0.9 per glyph width of column height. The margins allow flat or tall typefaces.
_MIN_FILL = 0.8
_MAX_FILL = 1.6


def _runs(profile: bytes, gap: int) -> list[tuple[int, int]]:
    """Group ink separated by less than a gutter. Bounds are half-open."""
    spans: list[tuple[int, int]] = []
    for x, value in enumerate(profile):
        if value < 2:  # under about 0.6% dark pixels
            continue
        if spans and x - spans[-1][1] < gap:
            spans[-1] = spans[-1][0], x + 1
        else:
            spans.append((x, x + 1))
    return spans


def _ink(image: Image.Image) -> Image.Image:
    return image.convert("L").point(lambda x: 255 if x < 190 else 0)


def _row_profile(mask: Image.Image) -> bytes:
    return mask.resize((1, mask.height), Image.Resampling.BOX).tobytes()


def _column_spans(mask: Image.Image) -> list[tuple[int, int]]:
    """Ink spans left to right, or nothing unless they explain all glyph-sized ink."""
    w, h = mask.size
    profile = mask.resize((w, 1), Image.Resampling.BOX).tobytes()
    spans = _runs(profile, max(3, h // 110))
    if not 2 <= len(spans) <= 32:
        return []
    typical = median(end - start for start, end in spans)
    if not h / 90 <= typical <= h / 6:
        return []
    gap = int(typical * 1.5)
    tiers = _runs(_row_profile(mask), gap)
    if len(tiers) != 1:
        return []
    top, bottom = tiers[0]
    rest = mask.copy()
    fringe = max(2, int(typical * 0.15))
    for start, end in spans:
        if not 0.65 * typical <= end - start <= 1.45 * typical:
            return []
        # A short annotation may sit too close to form a full-width gutter.
        # Check unusually wide columns for a narrow, separate strip of ink.
        if end - start >= 1.2 * typical:
            strips = _runs(profile[start:end], max(2, round(typical * 0.06)))
            if len(strips) > 1 and any(
                0.12 * typical <= b - a <= 0.45 * typical for a, b in strips
            ):
                return []
        # Ink detached from the text block, such as a folio, is not part of the column.
        body = [
            run
            for run in _runs(_row_profile(mask.crop((start, 0, end, h))), gap)
            if run[0] < bottom and run[1] > top
        ]
        if not body or body[-1][1] - body[0][0] < h * 0.35:
            return []
        # A title spanning both tiers can hide their gap in the page-wide
        # projection. Two long runs in this column still indicate a split.
        if sum(b - a >= 3 * typical for a, b in body) > 1:
            return []
        rest.paste(0, (max(0, start - fringe), body[0][0], min(w, end + fringe), body[-1][1]))
    return [] if _has_print(rest, typical) else spans


def _has_print(rest: Image.Image, glyph: float) -> bool:
    """Find print the page-wide profiles miss, which cropping would drop or cut in half.

    Examples are a one-glyph column, a short gloss or a small folio. Ink counts when it is
    dense over about half a glyph, or solid along about a third of one like a lone "一".
    """

    def peak(mask: Image.Image) -> float:
        # This path uses a single-channel L mask. Pillow also types getextrema
        # for multi-channel images, where each channel would return a pair.
        maximum = mask.getextrema()[1]
        assert isinstance(maximum, (int, float))
        return maximum

    if peak(rest.filter(ImageFilter.BoxBlur(glyph / 4))) > 255 * _STRAY_DENSITY:
        return True
    w, h = rest.size
    cell = max(3, int(glyph / 3))
    strips = ((-(-w // cell), h), (w, -(-h // cell)))
    return any(peak(rest.resize(size, Image.Resampling.BOX)) > 250 for size in strips)


def _cuts(spans: list[tuple[int, int]], width: int) -> list[tuple[int, int]]:
    """Cut mid-gutter and return crops from right to left."""
    if not spans:
        return []
    typical = median(end - start for start, end in spans)
    cuts = [(a[1] + b[0]) // 2 for a, b in pairwise(spans)]
    left = max(0, spans[0][0] - int(typical / 2))
    right = min(width, spans[-1][1] + int(typical / 2))
    return list(reversed(list(zip([left, *cuts], [*cuts, right], strict=True))))


def column_bounds(image: Image.Image) -> list[tuple[int, int]]:
    """Abstain on tiers, annotations, merged columns, short plates and unexplained ink."""
    return _cuts(_column_spans(_ink(image)), image.width)


def _length_failure(text: str, column: Image.Image, glyph: float) -> str | None:
    """Compare a reading with the ink it claims to transcribe, without repairing it."""
    rows = _row_profile(column)
    inked = [y for y, value in enumerate(rows) if value]
    characters = "".join(text.split())
    if len(characters) < _MIN_FILL * len(inked) / glyph:
        return "incomplete_column"
    # Only full-width characters have a known pitch. Rotated Latin packs tighter.
    wide = sum(unicodedata.east_asian_width(ch) in "WF" for ch in characters)
    if inked and wide > _MAX_FILL * (inked[-1] + 1 - inked[0]) / glyph:
        return "overlong_column"
    return None


def recognize_columns(
    backend: OCRBackend, path: Path, *, page_width: float, page_height: float
) -> tuple[PageText, dict[str, Any]]:
    """Keep original coordinates and explicit column order. Never publish a partial page."""
    empty = PageText(text="", words=(), source="ocr")
    records: list[dict[str, Any]] = []
    diagnostics: dict[str, Any] = {"segments": records}
    words: list[WordBox] = []
    lines: list[str] = []
    # A private directory beside the render inherits its cleanup and cannot clobber a file.
    with (
        Image.open(path) as image,
        tempfile.TemporaryDirectory(prefix="columns-", dir=path.parent) as directory,
    ):
        crop = Path(directory) / "column.png"
        mask = _ink(image)
        spans = _column_spans(mask)
        bounds = _cuts(spans, image.width)
        if not bounds:
            return empty, {"column_failure": "ambiguous_layout"}
        glyph = median(end - start for start, end in spans)
        scale = page_width / image.width
        for index, (left, right) in enumerate(bounds, 1):
            image.crop((left, 0, right, image.height)).save(crop)
            result = backend.recognize(
                crop, page_width=(right - left) * scale, page_height=page_height
            )
            evidence = backend.last_diagnostics()
            # Carry the backend's retry signal to the page-level DPI loop.
            # A later normal column must not erase an earlier recovery.
            if evidence.get("chat_hallucination"):
                diagnostics["chat_hallucination"] = evidence["chat_hallucination"]
            records.append(
                {
                    "column": index,
                    "total": len(bounds),
                    "left_px": left,
                    "right_px": right,
                    "text_sha256": sha256_text(result.text),
                    "words": len(result.words),
                    "mean_confidence": result.mean_confidence,
                    "selected_psm": evidence.get("selected_psm"),
                }
            )
            if (
                not result.words
                or not result.text.strip()
                or (result.mean_confidence is not None and result.mean_confidence < 40)
            ):
                diagnostics["column_failure"] = "unreadable_column"
                return empty, diagnostics
            failure = _length_failure(result.text, mask.crop((left, 0, right, image.height)), glyph)
            if failure:
                diagnostics["column_failure"] = failure
                return empty, diagnostics
            lines.append(result.text.strip())
            # One block per column. The backend's own token order is local to this crop.
            for order, word in enumerate(result.words, 1):
                words.append(
                    replace(
                        word,
                        x0=word.x0 + left * scale,
                        x1=word.x1 + left * scale,
                        block=index,
                        line=1,
                        order=order,
                    )
                )
    scores = [w.confidence for w in words if w.confidence is not None and w.confidence >= 0]
    return PageText(
        text="\n".join(lines),
        words=tuple(words),
        source="ocr",
        mean_confidence=fmean(scores) if scores else None,
        vertical_order=True,
    ), diagnostics

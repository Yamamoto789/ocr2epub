"""Recognising vertically typeset pages before transcribing them.

Vertically typeset books (竖排, read top-to-bottom then right-to-left) are where a
vision OCR model fails in the way that is hardest to catch: it returns fluent,
correctly recognised text in the wrong order. Nothing downstream can tell that
apart from a good page — the characters are right, the sentences read, every
quality heuristic passes — so a scrambled page ships looking authentic. Telling
the model up front how the page is laid out is the one cheap defence available.

Orientation is decided from ink geometry rather than a model call: on a vertical
page the whitespace between columns runs the full height, and on a horizontal page
it runs the full width. That is deterministic and costs no tokens. Measured
against real scans it separated a 竖排 classical edition from a horizontal modern
monograph on every page tried.

Verifying the resulting *order* was attempted here and deliberately abandoned.
Asking the model about the page does not work — an OCR-tuned model such as
DeepSeek-OCR is not instruction-following and answers a layout question by
transcribing the page anyway. Cropping the right-hand column and checking that it
opens the transcription does work on cleanly reversed pages, but the reordering
seen in practice is interleaved rather than reversed: fragments of the first
column still surface early, so the check passes pages that are badly scrambled.
A check that clears bad pages is worse than no check, so none is shipped, and a
vertical book is instead reported as such in the QA summary for a human to judge.
"""

from __future__ import annotations

from pathlib import Path

VERTICAL_TRANSCRIPTION_PROMPT = (
    "<|grounding|>Convert the document to markdown. The page is typeset "
    "vertically: each line runs from top to bottom, and the lines are ordered "
    "from the RIGHT edge of the page to the LEFT. Transcribe the columns in that "
    "order, beginning with the rightmost."
)


def detect_vertical_layout(
    image_path: Path, *, ink_threshold: int = 200, blank_ratio: float = 0.004
) -> bool | None:
    """Decide from ink geometry whether a page is vertically typeset.

    Vertical typesetting leaves gutters that run the whole height of the text
    block, so blank columns are common and blank rows are rare; horizontal
    typesetting is the mirror image. ``None`` means the page carries too little
    ink, or too even a spread of it, to judge — which keeps blank pages, plates
    and full-page tables out of the decision instead of letting them vote.
    """

    try:
        import numpy
        from PIL import Image
    except ImportError:  # pragma: no cover - both ship with the OCR extra
        return None

    with Image.open(image_path) as handle:
        grey = numpy.asarray(handle.convert("L"), dtype=numpy.uint8)

    ink = grey < ink_threshold
    if ink.mean() < 0.005:
        return None

    blank_rows = float((ink.mean(axis=1) < blank_ratio).mean())
    blank_columns = float((ink.mean(axis=0) < blank_ratio).mean())

    if abs(blank_rows - blank_columns) < 0.02:
        return None
    return blank_columns > blank_rows

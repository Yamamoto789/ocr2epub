from __future__ import annotations

import base64
import io
from pathlib import Path

from PIL import Image

from ...errors import OCRExecutionError
from ...models import WordBox


def encode_image(image_path: Path, *, max_edge: int) -> tuple[bytes, str]:
    """Read and optionally downscale a page image for LLM upload.

    Returns the raw PNG bytes and the media type (``image/png``). Large images are
    downscaled so the longest edge is at most ``max_edge`` pixels (0 disables this),
    which bounds token cost and stays within provider size limits.
    """

    try:
        with Image.open(image_path) as image:
            if max_edge and max(image.size) > max_edge:
                ratio = max_edge / max(image.size)
                new_size = (
                    max(1, int(image.size[0] * ratio)),
                    max(1, int(image.size[1] * ratio)),
                )
                resized = image.resize(new_size, Image.Resampling.LANCZOS)
            else:
                resized = image
            buffer = io.BytesIO()
            resized.convert("RGB").save(buffer, format="PNG")
            data = buffer.getvalue()
    except OSError as exc:
        raise OCRExecutionError(f"cannot read OCR image for LLM upload: {image_path}") from exc
    return data, "image/png"


def data_url(image_bytes: bytes, media_type: str) -> str:
    return f"data:{media_type};base64,{base64.b64encode(image_bytes).decode('ascii')}"


def _is_cjk(character: str) -> bool:
    codepoint = ord(character)
    return (
        0x3040 <= codepoint <= 0x30FF  # Hiragana/Katakana
        or 0x3400 <= codepoint <= 0x9FFF  # CJK Unified + Ext A
        or 0xF900 <= codepoint <= 0xFAFF  # CJK Compatibility
        or 0xFF00 <= codepoint <= 0xFFEF  # Fullwidth forms
        or 0x20000 <= codepoint <= 0x2FFFF  # CJK Ext B+
    )


def _tokenize_line(line: str) -> list[str]:
    """Split a line into word-box tokens: CJK per glyph, Latin on whitespace."""

    tokens: list[str] = []
    buffer = ""
    for character in line:
        if _is_cjk(character):
            if buffer:
                tokens.append(buffer)
                buffer = ""
            tokens.append(character)
        elif character.isspace():
            if buffer:
                tokens.append(buffer)
                buffer = ""
        else:
            buffer += character
    if buffer:
        tokens.append(buffer)
    return tokens


def text_to_word_boxes(
    text: str,
    *,
    page_width: float,
    page_height: float,
    confidence: float | None = None,
) -> tuple[WordBox, ...]:
    """Synthesize coordinate-bearing word boxes from plain OCR text.

    LLM vision models return text without per-word coordinates. The downstream
    pipeline groups word boxes by ``(block, line)`` and orders them by ``order``
    and ``y0``, so this helper lays recognized lines out top-to-bottom across the
    page and left-aligns tokens within each line. The geometry is synthetic but
    valid and reading-order-correct; coordinate-precise features (margin-line
    removal by position, illustration cropping) become heuristic on this path.
    """

    if page_width <= 0 or page_height <= 0:
        raise OCRExecutionError("page dimensions must be positive for LLM OCR box synthesis")
    lines = [line for line in text.splitlines() if line.strip()]
    if not lines:
        return ()
    words: list[WordBox] = []
    line_count = len(lines)
    top_margin = page_height * 0.05
    band = (page_height * 0.90) / line_count
    left_margin = page_width * 0.05
    available_width = page_width * 0.90
    for line_index, line in enumerate(lines):
        tokens = _tokenize_line(line)
        if not tokens:
            continue
        y0 = top_margin + line_index * band
        y1 = y0 + band * 0.70
        total_chars = sum(len(token) for token in tokens)
        if total_chars <= 0:
            continue
        cursor = left_margin
        for order, token in enumerate(tokens):
            width = available_width * (len(token) / total_chars)
            if width <= 0:
                width = 1.0
            words.append(
                WordBox(
                    text=token,
                    x0=cursor,
                    y0=y0,
                    x1=cursor + width,
                    y1=y1,
                    confidence=confidence,
                    block=1,
                    line=line_index + 1,
                    order=order + 1,
                )
            )
            cursor += width
    return tuple(words)

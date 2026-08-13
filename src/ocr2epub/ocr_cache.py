from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any

from . import __version__
from .models import PageText, TextSource, WordBox

_SCHEMA_VERSION = 1


def _effective_prompt(config: Any) -> str | None:
    if config.ocr_backend not in {"llm-vision", "openai-vision"}:
        return None
    from .ocr.llm_vision import resolve_prompt

    return resolve_prompt(model=config.ocr_llm_model, prompt=config.ocr_llm_prompt)


def _uses_system_policy(config: Any) -> bool | None:
    if config.ocr_backend not in {"llm-vision", "openai-vision"}:
        return None
    from .ocr.llm_vision import uses_system_policy

    return uses_system_policy(config.ocr_llm_model)


def cache_fingerprint(*, input_sha256: str, config: Any) -> str:
    """Derive a stable fingerprint for one (input PDF, OCR configuration) pair.

    Any field that can change the OCR text for a page participates, including the
    package version so code changes to transcription post-processing invalidate
    stale entries instead of resurfacing them.
    """

    payload = {
        "schema": _SCHEMA_VERSION,
        "version": __version__,
        "input_sha256": input_sha256,
        "ocr_backend": config.ocr_backend,
        "ocr_languages": config.ocr_languages,
        "ocr_dpi": config.ocr_dpi,
        "tesseract_psm": config.tesseract_psm,
        "ocr_llm_endpoint": config.ocr_llm_endpoint,
        "ocr_llm_model": config.ocr_llm_model,
        "ocr_llm_provider": config.ocr_llm_provider,
        # The *effective* prompt, not the configured one: leaving it unset still
        # selects a model-specific prompt, and changing that selection must
        # invalidate cached pages transcribed under the previous prompt.
        "ocr_llm_prompt": config.ocr_llm_prompt,
        "ocr_llm_effective_prompt": _effective_prompt(config),
        "ocr_llm_system_policy": _uses_system_policy(config),
        "ocr_llm_detail": config.ocr_llm_detail,
        "ocr_llm_max_image_edge": config.ocr_llm_max_image_edge,
    }
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()[:32]


class OCRResultCache:
    """Per-page OCR result cache enabling resume after an interrupted conversion.

    Each recognized page is written immediately as one JSON file under
    ``<directory>/<fingerprint>/page-NNNNNN.json``. A rerun with the same input
    PDF and OCR configuration reuses those results without calling the OCR
    backend again; changing the PDF, backend, model, prompt, DPI, or package
    version yields a different fingerprint and therefore a cold cache.
    """

    def __init__(self, directory: Path, *, fingerprint: str) -> None:
        self.directory = directory / fingerprint
        self.fingerprint = fingerprint
        self.hits = 0
        self.misses = 0
        self.directory.mkdir(parents=True, exist_ok=True)

    def _page_path(self, page_number: int) -> Path:
        return self.directory / f"page-{page_number:06d}.json"

    def get(self, page_number: int) -> PageText | None:
        path = self._page_path(page_number)
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.misses += 1
            return None
        try:
            words = tuple(
                WordBox(
                    text=str(word["text"]),
                    x0=float(word["x0"]),
                    y0=float(word["y0"]),
                    x1=float(word["x1"]),
                    y1=float(word["y1"]),
                    confidence=(
                        None if word.get("confidence") is None else float(word["confidence"])
                    ),
                    block=int(word.get("block", 0)),
                    line=int(word.get("line", 0)),
                    order=int(word.get("order", 0)),
                )
                for word in payload["words"]
            )
            source: TextSource = payload["source"]
            result = PageText(
                text=str(payload["text"]),
                words=words,
                source=source,
                mean_confidence=(
                    None
                    if payload.get("mean_confidence") is None
                    else float(payload["mean_confidence"])
                ),
            )
        except (KeyError, TypeError, ValueError):
            # Corrupt or foreign entry: ignore it and let OCR regenerate the page.
            self.misses += 1
            return None
        self.hits += 1
        return result

    def put(self, page_number: int, page_text: PageText) -> None:
        payload = {
            "schema": _SCHEMA_VERSION,
            "text": page_text.text,
            "source": page_text.source,
            "mean_confidence": page_text.mean_confidence,
            "words": [
                {
                    "text": word.text,
                    "x0": word.x0,
                    "y0": word.y0,
                    "x1": word.x1,
                    "y1": word.y1,
                    "confidence": word.confidence,
                    "block": word.block,
                    "line": word.line,
                    "order": word.order,
                }
                for word in page_text.words
            ],
        }
        path = self._page_path(page_number)
        temporary = path.with_suffix(".json.tmp")
        encoded = json.dumps(payload, ensure_ascii=False)
        with open(temporary, "w", encoding="utf-8") as handle:
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)

    def stats(self) -> dict[str, int | str]:
        return {"fingerprint": self.fingerprint, "hits": self.hits, "misses": self.misses}

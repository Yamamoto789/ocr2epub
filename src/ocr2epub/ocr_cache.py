from __future__ import annotations

import hashlib
import json
import os
import tempfile
from pathlib import Path
from typing import Any

from . import __version__
from .models import PageText, TextSource, WordBox

_SCHEMA_VERSION = 2

# Persist only process evidence. Provider replies, endpoints and secrets stay out.
_DIAGNOSTICS = (
    "psm_attempts",
    "selected_psm",
    "sparse_text_retry_recovered_words",
    "ocr_dpi_attempts",
    "ocr_dpi_used",
    "chat_hallucination",
    "segments",
)


def _digest(payload: dict[str, Any]) -> str:
    encoded = json.dumps(payload, sort_keys=True, ensure_ascii=False, allow_nan=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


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
        "vertical_text_mode": config.vertical_text_mode,
        "retry_dpis": config.retry_dpis(),
        "ocr_llm_max_output_tokens": config.ocr_llm_max_output_tokens,
        "ocr_llm_confidence": config.ocr_llm_confidence,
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
    if config.ocr_backend == "tesseract" and os.environ.get("OCR2EPUB_DESKTOP") == "1":
        from importlib.metadata import version

        payload["tesserocr"] = version("tesserocr")
    if config.ocr_backend == "apple-vision":
        import platform

        payload["vision_macos"] = platform.mac_ver()[0]
        payload["vision_version"] = 1
    # Re-check earlier split pages after tightening column completeness rules.
    # Whole-page runs can keep their existing cache and avoid fresh provider calls.
    if config.vertical_text_mode == "columns":
        payload["column_validation_version"] = 2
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
        self.last_diagnostics: dict[str, Any] = {}
        self.hits = 0
        self.misses = 0
        self.directory.mkdir(parents=True, exist_ok=True)

    def _page_path(self, page_number: int) -> Path:
        return self.directory / f"page-{page_number:06d}.json"

    def get(self, page_number: int) -> PageText | None:
        path = self._page_path(page_number)
        self.last_diagnostics = {}
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.misses += 1
            return None
        try:
            if (
                not isinstance(payload, dict)
                or payload.get("schema") != _SCHEMA_VERSION
                or payload.get("page_number") != page_number
                or payload.get("fingerprint") != self.fingerprint
                or payload.get("source") != "ocr"
                or not payload.get("words")
                or not isinstance(payload.get("diagnostics"), dict)
                or payload.pop("sha256", None) != _digest(payload)
            ):
                raise ValueError("invalid OCR cache entry")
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
                vertical_order=payload["vertical_order"],
                mean_confidence=(
                    None
                    if payload.get("mean_confidence") is None
                    else float(payload["mean_confidence"])
                ),
            )
        except (KeyError, TypeError, ValueError, OverflowError):
            # Corrupt or foreign entry: ignore it and let OCR regenerate the page.
            self.misses += 1
            return None
        self.last_diagnostics = payload["diagnostics"]
        self.hits += 1
        return result

    def put(
        self, page_number: int, page_text: PageText, *, diagnostics: dict[str, Any] | None = None
    ) -> None:
        if not page_text.words:
            return
        evidence = diagnostics or {}
        payload = {
            "page_number": page_number,
            "fingerprint": self.fingerprint,
            "diagnostics": {key: evidence[key] for key in _DIAGNOSTICS if key in evidence},
            "schema": _SCHEMA_VERSION,
            "text": page_text.text,
            "source": page_text.source,
            "vertical_order": page_text.vertical_order,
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
        payload["sha256"] = _digest(payload)
        encoded = json.dumps(payload, ensure_ascii=False)
        fd, name = tempfile.mkstemp(dir=self.directory, prefix=path.name, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(encoded)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(name, path)
        finally:
            Path(name).unlink(missing_ok=True)

    def stats(self) -> dict[str, int | str]:
        return {"fingerprint": self.fingerprint, "hits": self.hits, "misses": self.misses}

from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any

from ..errors import ConfigurationError
from ..models import PageText


class OCRBackend(ABC):
    @property
    @abstractmethod
    def name(self) -> str:
        raise NotImplementedError

    @abstractmethod
    def version(self) -> str:
        raise NotImplementedError

    @abstractmethod
    def check(self) -> dict[str, object]:
        raise NotImplementedError

    @abstractmethod
    def recognize(
        self,
        image_path: Path,
        *,
        page_width: float,
        page_height: float,
    ) -> PageText:
        raise NotImplementedError

    def last_diagnostics(self) -> dict[str, Any]:
        return {}


def create_ocr_backend(
    name: str,
    *,
    languages: str,
    psm: int,
    timeout_seconds: int = 180,
    llm_endpoint: str | None = None,
    llm_model: str | None = None,
    llm_provider: str = "auto",
    llm_api_key_env: str = "OPENAI_API_KEY",
    llm_allowed_hosts: str = "",
    llm_prompt: str | None = None,
    llm_detail: str = "high",
    llm_max_output_tokens: int = 4096,
    llm_timeout_seconds: int = 120,
    llm_confidence: float | None = None,
    llm_max_image_edge: int = 1568,
) -> OCRBackend:
    if name == "apple-vision":
        from .apple_vision import AppleVisionBackend

        return AppleVisionBackend(languages=languages)
    if name == "tesseract":
        import os

        if os.environ.get("OCR2EPUB_DESKTOP") == "1":
            from .bundled import BundledTesseract

            return BundledTesseract(languages=languages, psm=psm, timeout_seconds=timeout_seconds)
        from .tesseract import TesseractBackend

        return TesseractBackend(
            languages=languages,
            psm=psm,
            timeout_seconds=timeout_seconds,
        )
    if name in {"llm-vision", "openai-vision"}:
        from .llm_vision import LLMVisionOCRBackend

        if not (llm_endpoint or "").strip():
            raise ConfigurationError("ocr_llm_endpoint is required for the llm-vision OCR backend")
        assert llm_endpoint is not None
        # ``openai-vision`` is a backward-compat alias that forces the OpenAI-compatible
        # transport; ``llm-vision`` auto-selects (OpenAI-compatible vs Anthropic Claude).
        provider = "openai" if name == "openai-vision" else llm_provider
        return LLMVisionOCRBackend(
            endpoint=llm_endpoint,
            model=llm_model,
            provider=provider,
            api_key_env=llm_api_key_env,
            allowed_hosts=llm_allowed_hosts,
            prompt=llm_prompt,
            detail=llm_detail,
            max_output_tokens=llm_max_output_tokens,
            timeout_seconds=llm_timeout_seconds,
            confidence=llm_confidence,
            max_image_edge=llm_max_image_edge,
        )
    raise ConfigurationError(f"unsupported OCR backend: {name}")

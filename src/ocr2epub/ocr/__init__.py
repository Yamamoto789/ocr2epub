from __future__ import annotations

from .base import OCRBackend, create_ocr_backend
from .llm import (
    AnthropicProvider,
    LLMOCRProvider,
    OpenAICompatibleProvider,
    register_provider,
)
from .llm_vision import LLMVisionOCRBackend
from .tesseract import TesseractBackend

__all__ = [
    "AnthropicProvider",
    "LLMOCRProvider",
    "LLMVisionOCRBackend",
    "OCRBackend",
    "OpenAICompatibleProvider",
    "TesseractBackend",
    "create_ocr_backend",
    "register_provider",
]

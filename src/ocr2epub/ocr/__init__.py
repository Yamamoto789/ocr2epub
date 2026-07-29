from __future__ import annotations

from .base import OCRBackend, create_ocr_backend
from .tesseract import TesseractBackend

__all__ = ["OCRBackend", "TesseractBackend", "create_ocr_backend"]

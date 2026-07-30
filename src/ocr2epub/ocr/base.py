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
) -> OCRBackend:
    if name != "tesseract":
        raise ConfigurationError(f"unsupported OCR backend: {name}")
    from .tesseract import TesseractBackend

    return TesseractBackend(
        languages=languages,
        psm=psm,
        timeout_seconds=timeout_seconds,
    )

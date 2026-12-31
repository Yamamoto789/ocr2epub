"""In-process Tesseract binding for the self-contained desktop editions."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from PIL import Image

from ..errors import OCRDependencyError, OCRExecutionError
from ..models import PageText
from .tesseract import TesseractBackend, parse_tesseract_tsv

HEADER = "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext\n"


class BundledTesseract(TesseractBackend):
    def __init__(self, *, languages: str, psm: int, timeout_seconds: int = 180) -> None:
        super().__init__(languages=languages, psm=psm, timeout_seconds=timeout_seconds)
        import tesserocr

        self.binding = tesserocr
        self.binary = None
        self.tessdata_directory = Path(__file__).resolve().parents[3] / "resource" / "tessdata_fast"
        self._api: Any = None

    def version(self) -> str:
        return str(self.binding.tesseract_version()).splitlines()[0]

    def available_languages(self) -> set[str]:
        if self._language_cache is None:
            self._language_cache = set(self.binding.get_languages(str(self.tessdata_directory))[1])
        return self._language_cache

    def check(self) -> dict[str, object]:
        if not self.languages or not set(self.languages.split("+")) <= self.available_languages():
            raise OCRDependencyError("Missing bundled OCR language data")
        return {
            "backend": self.name,
            "binary": "tesserocr",
            "version": self.version(),
            "requested_languages": self.languages.split("+"),
            "tessdata_directory": str(self.tessdata_directory),
        }

    def _recognize_with_psm(
        self, image_path: Path, *, page_width: float, page_height: float, psm: int
    ) -> PageText:
        try:
            if self._api is None:
                self._api = self.binding.PyTessBaseAPI(
                    path=str(self.tessdata_directory), lang=self.languages, psm=psm
                )
            self._api.SetPageSegMode(psm)
            with Image.open(image_path) as im:
                self._api.SetImage(im)
                if im.info.get("dpi"):
                    self._api.SetSourceResolution(round(im.info["dpi"][0]))
                if not self._api.Recognize(self.timeout_seconds * 1000):
                    raise OCRExecutionError("Bundled Tesseract timed out")
                tsv = self._api.GetTSVText(0)
        except (OSError, RuntimeError, ValueError) as exc:
            raise OCRExecutionError(f"Bundled Tesseract failed: {exc}") from exc
        finally:
            if self._api is not None:
                self._api.Clear()
        return parse_tesseract_tsv(
            HEADER + tsv, image_path=image_path, page_width=page_width, page_height=page_height
        )

"""On-device macOS OCR. Import PyObjC only when this backend is requested."""

from __future__ import annotations

import platform
import sys
from dataclasses import replace
from pathlib import Path
from statistics import fmean, median
from typing import Any

from ..errors import ConfigurationError, OCRDependencyError, OCRExecutionError
from ..models import PageText, WordBox
from .base import OCRBackend

_ALIASES = {"chi_sim": "zh-Hans", "chi_tra": "zh-Hant", "eng": "en-US", "jpn": "ja-JP"}


def page_from_lines(lines: list[WordBox], width: float) -> PageText:
    """Vision supplies line boxes in observation order, including detached folios."""
    if not lines:
        return PageText("", (), "ocr")
    lines.sort(key=lambda w: (w.y0, w.x0))
    body = [w for w in lines if w.width >= width * 0.4] or lines
    left = min(w.x0 for w in body)
    pitch = median(w.height for w in body)
    block = 0
    words = []
    previous = None
    for i, line in enumerate(lines, 1):
        if (
            previous is None
            or line.x0 > left + pitch
            or line.y0 - previous.y1 > 1.3 * pitch
            or previous.x1 < width * 0.75
        ):
            block += 1
        words.append(replace(line, block=block, line=i, order=1))
        previous = line
    scores = [w.confidence for w in words if w.confidence is not None]
    return PageText(
        "\n".join(w.text for w in words),
        tuple(words),
        "ocr",
        fmean(scores) if scores else None,
    )


class AppleVisionBackend(OCRBackend):
    def __init__(self, *, languages: str) -> None:
        self.languages = list(
            dict.fromkeys(
                _ALIASES.get(code.strip(), code.strip())
                for code in languages.split("+")
                if code.strip()
            )
        )
        if not self.languages:
            raise ConfigurationError("Apple Vision requires at least one OCR language")

    @property
    def name(self) -> str:
        return "apple-vision"

    def version(self) -> str:
        return f"Apple Vision macOS {platform.mac_ver()[0]}"

    @staticmethod
    def _frameworks() -> tuple[Any, Any, Any]:
        if sys.platform != "darwin":
            raise OCRDependencyError("Apple Vision requires macOS")
        try:
            import objc
            import Vision
            from Foundation import NSURL
        except ImportError as exc:
            raise OCRDependencyError("Install pyobjc-framework-Vision for Apple Vision") from exc
        return objc, Vision, NSURL

    def _request(self, vision: Any) -> Any:
        req = vision.VNRecognizeTextRequest.alloc().init()
        req.setRecognitionLevel_(vision.VNRequestTextRecognitionLevelAccurate)
        req.setUsesLanguageCorrection_(True)
        req.setRecognitionLanguages_(self.languages)
        return req

    def check(self) -> dict[str, Any]:
        objc, vision, _ = self._frameworks()
        with objc.autorelease_pool():
            req = self._request(vision)
            if hasattr(req, "supportedRecognitionLanguagesAndReturnError_"):
                supported, error = req.supportedRecognitionLanguagesAndReturnError_(None)
                if error or not supported:
                    raise OCRDependencyError("Unable to query Apple Vision OCR languages")
                missing = set(self.languages).difference(supported)
                if missing:
                    raise ConfigurationError(
                        "Unsupported Apple Vision languages: " + ", ".join(sorted(missing))
                    )
            return {
                "backend": self.name,
                "version": self.version(),
                "languages": self.languages,
                "revision": int(req.revision()),
            }

    def recognize(self, image_path: Path, *, page_width: float, page_height: float) -> PageText:
        objc, vision, url = self._frameworks()
        lines: list[WordBox] = []
        try:
            # Drain native image buffers before the next page of a long book.
            with objc.autorelease_pool():
                request = self._request(vision)
                file_url = url.fileURLWithPath_(str(image_path.resolve()))
                handler = vision.VNImageRequestHandler.alloc().initWithURL_options_(file_url, {})
                success, error = handler.performRequests_error_([request], None)
                if not success:
                    raise OCRExecutionError(
                        f"Apple Vision could not recognize this page: {error or 'check local Vision access'}"
                    )
                for observation in request.results() or ():
                    candidates = observation.topCandidates_(1)
                    if not candidates:
                        continue
                    line = candidates[0]
                    text = str(line.string()).strip()
                    if not text:
                        continue
                    # Vision uses normalized bottom-left coordinates. PDFSource uses top-left points.
                    (x, y), (w, h) = observation.boundingBox()
                    lines.append(
                        WordBox(
                            text,
                            x * page_width,
                            (1 - y - h) * page_height,
                            (x + w) * page_width,
                            (1 - y) * page_height,
                            100 * float(line.confidence()),
                        )
                    )
        except OCRExecutionError:
            raise
        except Exception as exc:
            raise OCRExecutionError(f"Apple Vision failed: {exc}") from exc
        return page_from_lines(lines, page_width)

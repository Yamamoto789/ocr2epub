from __future__ import annotations

from pathlib import Path
from typing import Any

from PIL import Image

from ..errors import OCRDependencyError, OCRExecutionError
from .base import LayoutDetector, LayoutRegion, merge_overlaps, register_layout_detector


class PaddleLayoutDetector(LayoutDetector):
    """PicoDet layout detection via PaddleOCR, CPU-only.

    Wraps ``paddleocr.LayoutDetection`` (PP-Structure). Returns regions in PDF
    points. The page is rendered to an image by the caller at ``layout_dpi``; this
    detector reads that image, runs the model, and scales pixel coordinates back to
    PDF points. ``seal`` regions are dropped by default (set ``ignore_seal=False``
    to keep them).
    """

    def __init__(
        self,
        *,
        model_name: str = "PicoDet-S_layout_3cls",
        threshold: float = 0.5,
        cpu_threads: int = 0,
        enable_mkldnn: bool = True,
        ignore_seal: bool = True,
    ) -> None:
        self.model_name = model_name
        self.threshold = threshold
        self.cpu_threads = cpu_threads
        self.enable_mkldnn = enable_mkldnn
        self.ignore_seal = ignore_seal
        self._model: Any = None
        self._version: str | None = None
        self._last_diagnostics: dict[str, Any] = {}

    @property
    def name(self) -> str:
        return "paddle"

    def version(self) -> str:
        self._ensure_model()
        return f"paddle:{self.model_name}"

    def _ensure_model(self) -> Any:
        if self._model is not None:
            return self._model
        try:
            from paddleocr import LayoutDetection
        except ImportError as exc:
            raise OCRDependencyError(
                "paddleocr is not installed. Install the optional [layout] extra: "
                "python -m pip install '.[layout]'"
            ) from exc
        kwargs: dict[str, Any] = {
            "model_name": self.model_name,
            "device": "cpu",
            "enable_mkldnn": self.enable_mkldnn,
        }
        if self.cpu_threads > 0:
            kwargs["cpu_threads"] = self.cpu_threads
        try:
            self._model = LayoutDetection(**kwargs)
        except Exception as exc:  # pragma: no cover - environment dependent
            raise OCRDependencyError(
                f"cannot initialize PaddleLayoutDetection ({self.model_name}): {exc}"
            ) from exc
        return self._model

    def check(self) -> dict[str, object]:
        self._ensure_model()
        return {
            "backend": self.name,
            "version": self.version(),
            "model": self.model_name,
            "device": "cpu",
            "enable_mkldnn": self.enable_mkldnn,
            "cpu_threads": self.cpu_threads or "default",
            "threshold": self.threshold,
            "ignore_seal": self.ignore_seal,
        }

    def detect(
        self,
        image_path: Path,
        *,
        page_width: float,
        page_height: float,
    ) -> tuple[LayoutRegion, ...]:
        if not image_path.is_file():
            raise OCRExecutionError(f"layout image does not exist: {image_path}")
        if page_width <= 0 or page_height <= 0:
            raise OCRExecutionError("page dimensions must be positive for layout detection")
        model = self._ensure_model()
        try:
            with Image.open(image_path) as image:
                image_width, image_height = image.size
        except OSError as exc:
            raise OCRExecutionError(f"cannot read layout image: {image_path}") from exc
        if image_width <= 0 or image_height <= 0:
            raise OCRExecutionError("layout image has invalid dimensions")
        scale_x = page_width / image_width
        scale_y = page_height / image_height
        try:
            output = model.predict(
                str(image_path), batch_size=1, layout_nms=True, threshold=self.threshold
            )
        except Exception as exc:  # pragma: no cover - model dependent
            raise OCRExecutionError(f"layout detection failed: {exc}") from exc
        regions = _parse_output(
            output, scale_x=scale_x, scale_y=scale_y, ignore_seal=self.ignore_seal
        )
        merged = merge_overlaps(regions)
        self._last_diagnostics = {
            "raw_region_count": len(regions),
            "merged_region_count": len(merged),
            "labels": sorted({r.label for r in merged}),
            "image_pixels": [image_width, image_height],
        }
        return merged

    def last_diagnostics(self) -> dict[str, Any]:
        return dict(self._last_diagnostics)


def _parse_output(
    output: Any,
    *,
    scale_x: float,
    scale_y: float,
    ignore_seal: bool,
) -> tuple[LayoutRegion, ...]:
    regions: list[LayoutRegion] = []
    try:
        first = output[0]
    except (IndexError, TypeError) as exc:
        raise OCRExecutionError("layout detection returned no result") from exc
    boxes = _extract_boxes(first)
    for box in boxes:
        label = str(box.get("label", "")).strip().lower()
        if not label:
            continue
        if ignore_seal and label == "seal":
            continue
        coordinate = box.get("coordinate")
        score = float(box.get("score", 0.0))
        if not isinstance(coordinate, (list, tuple)) or len(coordinate) != 4:
            continue
        x0, y0, x1, y1 = (float(value) for value in coordinate)
        if x1 <= x0 or y1 <= y0:
            continue
        regions.append(
            LayoutRegion(
                label=label,
                x0=x0 * scale_x,
                y0=y0 * scale_y,
                x1=x1 * scale_x,
                y1=y1 * scale_y,
                score=score,
            )
        )
    return tuple(regions)


def _extract_boxes(result: Any) -> list[dict[str, Any]]:
    # PaddleOCR returns Result objects; ``.json`` exposes the dict form. Fall back to
    # subscript/dict access for plain dicts or other wrappers.
    res: Any = result
    json_attr = getattr(result, "json", None)
    if isinstance(json_attr, dict):
        res = json_attr
    elif isinstance(result, dict):
        res = result
    elif hasattr(result, "__getitem__"):
        try:
            res = result["res"]
        except (KeyError, TypeError, IndexError):
            return []
    else:
        return []
    if not isinstance(res, dict):
        return []
    boxes = res.get("boxes")
    if not isinstance(boxes, list):
        inner = res.get("res")
        if isinstance(inner, dict):
            boxes = inner.get("boxes")
    if not isinstance(boxes, list):
        return []
    return [b for b in boxes if isinstance(b, dict)]


register_layout_detector("paddle", PaddleLayoutDetector)

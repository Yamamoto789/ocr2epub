from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..errors import ConfigurationError


@dataclass(frozen=True, slots=True)
class LayoutRegion:
    """A detected layout region, in PDF points."""

    label: str
    x0: float
    y0: float
    x1: float
    y1: float
    score: float

    @property
    def width(self) -> float:
        return max(0.0, self.x1 - self.x0)

    @property
    def height(self) -> float:
        return max(0.0, self.y1 - self.y0)

    @property
    def area(self) -> float:
        return self.width * self.height


class LayoutDetector(ABC):
    """Pluggable page layout detector.

    Subclass and register via :func:`register_layout_detector` to plug in your own
    detector. Built-in: ``paddle`` (PicoDet via PaddleOCR, CPU). ``none`` disables
    layout detection and keeps the legacy heuristic illustration path.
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
    def detect(
        self,
        image_path: Path,
        *,
        page_width: float,
        page_height: float,
    ) -> tuple[LayoutRegion, ...]:
        raise NotImplementedError

    def last_diagnostics(self) -> dict[str, Any]:
        return {}


_DETECTORS: dict[str, type[LayoutDetector]] = {}


def register_layout_detector(name: str, cls: type[LayoutDetector]) -> None:
    if not name or not name.strip():
        raise ConfigurationError("layout detector name cannot be empty")
    _DETECTORS[name.strip().lower()] = cls


def create_layout_detector(
    name: str,
    *,
    model: str = "PicoDet-S_layout_3cls",
    threshold: float = 0.5,
    cpu_threads: int = 0,
    enable_mkldnn: bool = True,
    ignore_seal: bool = True,
) -> LayoutDetector | None:
    """Return a detector by name, or ``None`` for the ``none`` backend."""

    if name == "none":
        return None
    cls = _DETECTORS.get(name.strip().lower())
    if cls is None:
        known = ", ".join(sorted(_DETECTORS)) or "(none registered)"
        raise ConfigurationError(f"unknown layout backend: {name!r} (known: {known})")
    return cls(
        model_name=model,
        threshold=threshold,
        cpu_threads=cpu_threads,
        enable_mkldnn=enable_mkldnn,
        ignore_seal=ignore_seal,
    )


def merge_overlaps(
    regions: tuple[LayoutRegion, ...],
    *,
    iou_threshold: float = 0.3,
) -> tuple[LayoutRegion, ...]:
    """Merge overlapping regions into their union, keeping the larger label.

    Handles cases like a large figure box that contains a small table box: instead
    of cropping both and duplicating content, the union is kept once with the
    dominant (larger) region's label.
    """

    if len(regions) < 2:
        return regions
    items = sorted(regions, key=lambda r: (-r.area, r.y0, r.x0))
    merged: list[LayoutRegion] = []
    for region in items:
        absorbed = False
        for index, kept in enumerate(merged):
            if _iou(region, kept) > iou_threshold or _contains(kept, region):
                x0 = min(kept.x0, region.x0)
                y0 = min(kept.y0, region.y0)
                x1 = max(kept.x1, region.x1)
                y1 = max(kept.y1, region.y1)
                label = kept.label if kept.area >= region.area else region.label
                score = max(kept.score, region.score)
                merged[index] = LayoutRegion(label, x0, y0, x1, y1, score)
                absorbed = True
                break
        if not absorbed:
            merged.append(region)
    return tuple(merged)


def _iou(a: LayoutRegion, b: LayoutRegion) -> float:
    inter_x0 = max(a.x0, b.x0)
    inter_y0 = max(a.y0, b.y0)
    inter_x1 = min(a.x1, b.x1)
    inter_y1 = min(a.y1, b.y1)
    inter_w = max(0.0, inter_x1 - inter_x0)
    inter_h = max(0.0, inter_y1 - inter_y0)
    inter = inter_w * inter_h
    union = a.area + b.area - inter
    return inter / union if union > 0 else 0.0


def _contains(outer: LayoutRegion, inner: LayoutRegion) -> bool:
    return (
        outer.x0 <= inner.x0
        and outer.y0 <= inner.y0
        and outer.x1 >= inner.x1
        and outer.y1 >= inner.y1
        and inner.area > 0.0
    )

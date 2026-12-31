from __future__ import annotations

from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Literal

TextSource = Literal["embedded", "ocr", "none"]
ImageStrategy = Literal["embedded", "rendered", "none"]
ImageRole = Literal["cover", "illustration", "fallback"]
MetricValue = float | int | bool


@dataclass(frozen=True, slots=True)
class WordBox:
    text: str
    x0: float
    y0: float
    x1: float
    y1: float
    confidence: float | None = None
    block: int = 0
    line: int = 0
    order: int = 0

    @property
    def width(self) -> float:
        return max(0.0, self.x1 - self.x0)

    @property
    def height(self) -> float:
        return max(0.0, self.y1 - self.y0)


@dataclass(frozen=True, slots=True)
class PageText:
    text: str
    words: tuple[WordBox, ...]
    source: TextSource
    mean_confidence: float | None = None
    vertical_order: bool = False


@dataclass(frozen=True, slots=True)
class QualityAssessment:
    score: float
    acceptable: bool
    severe: bool
    anomalies: tuple[str, ...]
    metrics: dict[str, MetricValue]


@dataclass(frozen=True, slots=True)
class BlankMetrics:
    visually_blank: bool
    ink_fraction: float
    dark_fraction: float
    standard_deviation: float
    entropy: float

    def to_dict(self) -> dict[str, MetricValue]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class PageImageAsset:
    path: Path
    href: str
    media_type: str
    strategy: ImageStrategy
    page_bbox: tuple[float, float, float, float]
    pixel_width: int
    pixel_height: int
    sha256: str
    role: ImageRole = "illustration"


@dataclass(frozen=True, slots=True)
class Bookmark:
    level: int
    title: str
    page_number: int


@dataclass(slots=True)
class PageReport:
    page_number: int
    width_points: float
    height_points: float
    selected_source: TextSource
    selected_score: float
    selected_acceptable: bool
    selected_characters: int
    selected_words: int
    selected_metrics: dict[str, MetricValue]
    anomalies: list[str]
    embedded_score: float
    embedded_acceptable: bool
    embedded_characters: int
    embedded_words: int
    embedded_anomalies: list[str]
    embedded_metrics: dict[str, MetricValue]
    attempted_ocr: bool
    ocr_score: float | None
    ocr_acceptable: bool | None
    ocr_characters: int | None
    ocr_words: int | None
    ocr_mean_confidence: float | None
    ocr_anomalies: list[str]
    ocr_metrics: dict[str, MetricValue]
    fallback_reason: str | None
    visual_blank: bool | None
    blank_metrics: dict[str, MetricValue]
    image_strategy: ImageStrategy
    image_media_type: str
    image_pixel_width: int
    image_pixel_height: int
    image_bytes: int
    image_sha256: str
    text_sha256: str
    sample: str
    retained_image_count: int = 0
    retained_image_roles: list[str] = field(default_factory=list)
    llm_reviews: list[dict[str, Any]] = field(default_factory=list)
    running_text_removed_words: int = 0
    running_text_signatures: list[str] = field(default_factory=list)
    ocr_psm_attempts: list[int] = field(default_factory=list)
    ocr_selected_psm: int | None = None
    ocr_sparse_text_retry_recovered_words: bool = False
    ocr_columns: list[dict[str, Any]] = field(default_factory=list)
    layout_regions: list[dict[str, Any]] = field(default_factory=list)
    layout_diagnostics: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class QAReport:
    schema_version: str
    generator: dict[str, str]
    input: dict[str, Any]
    configuration: dict[str, Any]
    summary: dict[str, Any]
    pages: list[PageReport]
    llm: dict[str, Any]
    structure: dict[str, Any] = field(default_factory=dict)
    debug: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["pages"] = [page.to_dict() for page in self.pages]
        return payload

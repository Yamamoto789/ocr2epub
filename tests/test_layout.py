from __future__ import annotations

import sys
import types
from pathlib import Path
from typing import Any

import pytest

from ocr2epub.config import ConversionConfig
from ocr2epub.errors import ConfigurationError, OCRDependencyError
from ocr2epub.layout import (
    LayoutRegion,
    create_layout_detector,
    merge_overlaps,
)
from ocr2epub.layout.labels import (
    IMAGE_LABELS,
    RUNNING_LABELS,
    TABLE_LABELS,
    category,
    is_heading,
    is_image,
    is_running,
    is_table,
)
from ocr2epub.layout.paddle_detector import PaddleLayoutDetector, _parse_output


def test_merge_overlaps_unions_overlapping_and_keeps_larger_label() -> None:
    a = LayoutRegion("figure", 0.0, 0.0, 100.0, 100.0, 0.9)  # large
    b = LayoutRegion("table", 40.0, 40.0, 60.0, 60.0, 0.8)  # small, inside a
    c = LayoutRegion("table", 200.0, 0.0, 300.0, 50.0, 0.7)  # disjoint
    merged = merge_overlaps((a, b, c))
    assert len(merged) == 2
    by_label = {r.label for r in merged}
    assert by_label == {"figure", "table"}
    figure = next(r for r in merged if r.label == "figure")
    # union of a+b
    assert figure.x0 == 0.0 and figure.y0 == 0.0
    assert figure.x1 == 100.0 and figure.y1 == 100.0


def test_merge_overlaps_disjoint_unchanged() -> None:
    a = LayoutRegion("figure", 0.0, 0.0, 10.0, 10.0, 0.9)
    b = LayoutRegion("table", 100.0, 100.0, 110.0, 110.0, 0.8)
    assert merge_overlaps((a, b)) == (a, b)


def test_parse_output_scales_to_pdf_points_and_drops_seal() -> None:
    output = [
        {
            "res": {
                "boxes": [
                    {"label": "figure", "score": 0.95, "coordinate": [0, 0, 100, 200]},
                    {"label": "table", "score": 0.9, "coordinate": [50, 60, 80, 90]},
                    {"label": "seal", "score": 0.99, "coordinate": [1, 1, 2, 2]},
                ]
            }
        }
    ]
    regions = _parse_output(output, scale_x=2.0, scale_y=3.0, ignore_seal=True)
    assert [r.label for r in regions] == ["figure", "table"]
    figure = regions[0]
    assert figure.x0 == 0.0 and figure.y0 == 0.0
    assert figure.x1 == 200.0 and figure.y1 == 600.0  # 100*2, 200*3
    assert figure.score == 0.95


def test_parse_output_keeps_seal_when_not_ignored() -> None:
    output = [{"res": {"boxes": [{"label": "seal", "score": 0.5, "coordinate": [1, 1, 2, 2]}]}}]
    regions = _parse_output(output, scale_x=1.0, scale_y=1.0, ignore_seal=False)
    assert [r.label for r in regions] == ["seal"]


def _install_fake_paddleocr(monkeypatch: pytest.MonkeyPatch, boxes: list[dict[str, Any]]) -> None:
    fake = types.ModuleType("paddleocr")

    class FakeLayoutDetection:
        def __init__(self, **kwargs: Any) -> None:
            self.kwargs = kwargs

        def predict(self, image: str, **kwargs: Any) -> list[dict[str, Any]]:
            return [{"res": {"boxes": boxes}}]

    fake.LayoutDetection = FakeLayoutDetection  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "paddleocr", fake)


def _make_image(path: Path, size: tuple[int, int] = (100, 200)) -> None:
    from PIL import Image

    Image.new("RGB", size, color="white").save(path, format="PNG")


def test_paddle_detector_detects_and_scales(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    boxes = [
        {"label": "figure", "score": 0.95, "coordinate": [0, 0, 100, 100]},
        {"label": "table", "score": 0.9, "coordinate": [0, 110, 100, 200]},
    ]
    _install_fake_paddleocr(monkeypatch, boxes)
    image = tmp_path / "page.png"
    _make_image(image, size=(100, 200))  # image is 100x200 px
    detector = PaddleLayoutDetector(model_name="PicoDet-S_layout_3cls", threshold=0.5)
    # page is 200pt x 400pt -> scale_x=2, scale_y=2; boxes are disjoint (top/bottom halves)
    regions = detector.detect(image, page_width=200.0, page_height=400.0)
    assert {r.label for r in regions} == {"figure", "table"}
    figure = next(r for r in regions if r.label == "figure")
    assert figure.x1 == 200.0 and figure.y1 == 200.0  # 100*2, 100*2
    diag = detector.last_diagnostics()
    assert diag["raw_region_count"] == 2
    assert diag["merged_region_count"] == 2


def test_paddle_detector_requires_paddleocr(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "paddleocr", None)
    detector = PaddleLayoutDetector()
    with pytest.raises(OCRDependencyError, match="paddleocr is not installed"):
        detector.check()


def test_create_layout_detector_none_returns_none() -> None:
    assert create_layout_detector("none") is None


def test_create_layout_detector_unknown_raises() -> None:
    with pytest.raises(ConfigurationError, match="unknown layout backend"):
        create_layout_detector("custom")


def test_config_layout_validation() -> None:
    ConversionConfig(layout_backend="paddle").validate()
    with pytest.raises(ConfigurationError, match="layout_backend must be"):
        ConversionConfig(layout_backend="custom").validate()
    with pytest.raises(ConfigurationError, match="layout_dpi must be"):
        ConversionConfig(layout_backend="paddle", layout_dpi=10).validate()
    with pytest.raises(ConfigurationError, match="layout_threshold must be"):
        ConversionConfig(layout_backend="paddle", layout_threshold=2.0).validate()
    with pytest.raises(ConfigurationError, match="layout_cpu_threads must be"):
        ConversionConfig(layout_backend="paddle", layout_cpu_threads=200).validate()
    with pytest.raises(ConfigurationError, match="ocr_llm_max_concurrency"):
        ConversionConfig(ocr_llm_max_concurrency=0).validate()


def test_label_categories_route_3cls_and_23cls_labels() -> None:
    # 3-class model labels
    assert is_image("figure")
    assert is_table("table")
    assert category("seal") == "text"  # seal ignored by default, not a figure/table
    # 23-class model labels
    assert is_image("image")
    assert is_image("header_image")
    assert is_running("header")
    assert is_running("footer")
    assert is_heading("paragraph_title")
    assert is_heading("document_title")
    assert category("formula") == "text"
    assert category("table_caption") == "text"
    assert frozenset({"figure", "image", "header_image", "footer_image"}) == IMAGE_LABELS
    assert frozenset({"table"}) == TABLE_LABELS
    assert frozenset({"header", "footer"}) == RUNNING_LABELS


def test_remove_running_region_words_drops_header_footer_words() -> None:
    from ocr2epub.converter import _remove_running_region_words
    from ocr2epub.models import PageText, WordBox

    # Body word at y=500 (mid-page), header word at y=20, footer word at y=780.
    body = WordBox(text="正文", x0=10.0, y0=500.0, x1=50.0, y1=520.0, block=1, line=1, order=1)
    header = WordBox(text="頁眉", x0=10.0, y0=20.0, x1=50.0, y1=40.0, block=1, line=2, order=2)
    footer = WordBox(text="頁腳", x0=10.0, y0=780.0, x1=50.0, y1=800.0, block=1, line=3, order=3)
    selected = PageText(
        text="頁眉\n正文\n頁腳",
        words=(body, header, footer),
        source="ocr",
    )
    regions = (
        LayoutRegion("header", 0.0, 0.0, 100.0, 50.0, 0.9),
        LayoutRegion("footer", 0.0, 750.0, 100.0, 850.0, 0.9),
    )
    filtered, removed = _remove_running_region_words(selected, regions=regions)
    assert removed == 2
    assert [w.text for w in filtered.words] == ["正文"]


def test_remove_running_region_words_no_regions_is_noop() -> None:
    from ocr2epub.converter import _remove_running_region_words
    from ocr2epub.models import PageText, WordBox

    selected = PageText(
        text="x",
        words=(WordBox(text="x", x0=0.0, y0=0.0, x1=10.0, y1=10.0, block=1, line=1, order=1),),
        source="ocr",
    )
    filtered, removed = _remove_running_region_words(selected, regions=())
    assert removed == 0
    assert filtered is selected

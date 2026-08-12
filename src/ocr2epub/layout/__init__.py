from __future__ import annotations

from .base import (
    LayoutDetector,
    LayoutRegion,
    create_layout_detector,
    merge_overlaps,
    register_layout_detector,
)
from .paddle_detector import PaddleLayoutDetector

# Importing paddle_detector registers the "paddle" backend.
__all__ = [
    "LayoutDetector",
    "LayoutRegion",
    "PaddleLayoutDetector",
    "create_layout_detector",
    "merge_overlaps",
    "register_layout_detector",
]

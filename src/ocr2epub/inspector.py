from __future__ import annotations

import platform
from collections import Counter
from pathlib import Path
from typing import Any

import pymupdf

from .pdf import PDFSource
from .quality import assess_text
from .util import compact_sample, sha256_file


def inspect_pdf(
    path: Path,
    *,
    minimum_text_characters: int = 12,
    quality_threshold: float = 0.72,
    sample_characters: int = 120,
) -> dict[str, Any]:
    pages: list[dict[str, Any]] = []
    size_counter: Counter[str] = Counter()
    total_characters = 0
    text_pages = 0
    full_page_image_pages = 0
    ocr_candidate_pages = 0
    with PDFSource(path) as source:
        metadata = source.metadata
        bookmarks = source.bookmarks()
        for page_number in range(1, source.page_count + 1):
            width, height = source.geometry(page_number)
            embedded = source.extract_embedded_text(page_number)
            quality = assess_text(
                embedded,
                page_width=width,
                page_height=height,
                minimum_characters=minimum_text_characters,
                threshold=quality_threshold,
            )
            structure = source.inspect_page(page_number)
            characters = len(embedded.text)
            total_characters += characters
            if embedded.text.strip():
                text_pages += 1
            if int(structure["full_page_image_count"]) > 0:
                full_page_image_pages += 1
            if not quality.acceptable:
                ocr_candidate_pages += 1
            size_key = f"{width:.2f}x{height:.2f}"
            size_counter[size_key] += 1
            pages.append(
                {
                    **structure,
                    "embedded_characters": characters,
                    "embedded_words": len(embedded.words),
                    "embedded_quality_score": quality.score,
                    "embedded_quality_acceptable": quality.acceptable,
                    "anomalies": list(quality.anomalies),
                    "sample": compact_sample(embedded.text, sample_characters),
                }
            )
            source.release_page_cache()
        return {
            "schema_version": "1.0",
            "generator": {
                "python": platform.python_version(),
                "pymupdf": pymupdf.VersionBind,
            },
            "input": {
                "path": str(path),
                "bytes": path.stat().st_size,
                "sha256": sha256_file(path),
                "metadata": metadata,
            },
            "summary": {
                "pages": source.page_count,
                "pages_with_embedded_text": text_pages,
                "pages_with_full_page_image": full_page_image_pages,
                "embedded_character_total": total_characters,
                "ocr_candidate_pages": ocr_candidate_pages,
                "page_sizes_points": dict(sorted(size_counter.items())),
                "bookmark_count": len(bookmarks),
            },
            "bookmarks": [
                {
                    "level": bookmark.level,
                    "title": bookmark.title,
                    "page_number": bookmark.page_number,
                }
                for bookmark in bookmarks
            ],
            "pages": pages,
        }

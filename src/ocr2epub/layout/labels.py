from __future__ import annotations

"""Layout label categorization across PicoDet 3-class and PP-DocLayout 23-class models.

The 3-class model (PicoDet-S_layout_3cls) emits ``figure``/``table``/``seal``.
The 23-class models (PP-DocLayout-S/L) emit those plus titles, formulas, headers,
footers, captions, etc. This module maps any label to a routing category so the
converter does not need to know which model produced it.
"""

# Regions cropped and retained as EPUB illustrations.
IMAGE_LABELS = frozenset({"figure", "image", "header_image", "footer_image"})
# Regions sent to the LLM OCR backend for structured table extraction.
TABLE_LABELS = frozenset({"table"})
# Repeated margin text removed precisely when layout detection is enabled.
RUNNING_LABELS = frozenset({"header", "footer"})
# Heading-like regions recorded as TOC candidates (PDF bookmarks stay preferred).
HEADING_LABELS = frozenset({"document_title", "paragraph_title", "title"})
# Everything else is body text handled by the existing OCR/text pipeline.
TEXT_LABELS = frozenset(
    {
        "text",
        "abstract",
        "table_of_contents",
        "references",
        "footnotes",
        "algorithm",
        "formula",
        "formula_number",
        "page_number",
        "sidebar_text",
        "figure_title",
        "figure_caption",
        "table_title",
        "table_caption",
    }
)


def category(label: str) -> str:
    """Return the routing category for a layout label."""

    label = label.strip().lower()
    if label in IMAGE_LABELS:
        return "figure"
    if label in TABLE_LABELS:
        return "table"
    if label in RUNNING_LABELS:
        return "running"
    if label in HEADING_LABELS:
        return "heading"
    return "text"


def is_image(label: str) -> bool:
    return category(label) == "figure"


def is_table(label: str) -> bool:
    return category(label) == "table"


def is_running(label: str) -> bool:
    return category(label) == "running"


def is_heading(label: str) -> bool:
    return category(label) == "heading"

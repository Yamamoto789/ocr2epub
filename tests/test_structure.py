from __future__ import annotations

from ocr2epub.models import Bookmark, PageText, WordBox
from ocr2epub.structure import (
    PageStructureInput,
    detect_toc_candidates,
    normalize_bookmarks,
    normalize_publication_text,
    remove_running_text,
)


def _word(
    text: str,
    *,
    x0: float,
    y0: float,
    x1: float,
    y1: float,
    line: int,
    order: int,
) -> WordBox:
    return WordBox(
        text=text,
        x0=x0,
        y0=y0,
        x1=x1,
        y1=y1,
        block=0,
        line=line,
        order=order,
    )


def _page(page_number: int, words: tuple[WordBox, ...]) -> PageStructureInput:
    return PageStructureInput(
        page_number=page_number,
        width=600,
        height=800,
        text=PageText(
            text=" ".join(word.text for word in words),
            words=words,
            source="embedded",
        ),
    )


def test_running_headers_and_numbered_footers_are_removed_from_words_only() -> None:
    pages = []
    for page_number in range(1, 5):
        words = (
            _word(
                "History Notes",
                x0=220,
                y0=20,
                x1=380,
                y1=35,
                line=0,
                order=0,
            ),
            _word(
                "Body",
                x0=80,
                y0=200,
                x1=130,
                y1=215,
                line=1,
                order=1,
            ),
            _word(
                str(page_number),
                x0=290,
                y0=770,
                x1=310,
                y1=785,
                line=2,
                order=2,
            ),
        )
        pages.append(_page(page_number, words))

    result = remove_running_text(
        pages,
        header_ratio=0.08,
        footer_ratio=0.08,
        minimum_pages=4,
        minimum_fraction=1.0,
    )

    assert result.removed_counts == (2, 2, 2, 2)
    assert all([word.text for word in page.words] == ["Body"] for page in result.pages)
    assert "header:center:history notes" in result.signatures
    assert "footer:center:#" in result.signatures
    assert all(page.source == "embedded" for page in result.pages)


def test_running_text_is_conservative_for_body_and_low_frequency_margin_text() -> None:
    pages = [
        _page(
            page_number,
            (
                _word(
                    f"Unique {page_number}",
                    x0=20,
                    y0=20,
                    x1=120,
                    y1=35,
                    line=0,
                    order=0,
                ),
                _word(
                    "Repeated body sentence",
                    x0=80,
                    y0=300,
                    x1=300,
                    y1=315,
                    line=1,
                    order=1,
                ),
            ),
        )
        for page_number in range(1, 5)
    ]
    result = remove_running_text(
        pages,
        header_ratio=0.08,
        footer_ratio=0.08,
        minimum_pages=4,
        minimum_fraction=1.0,
    )
    assert result.signatures == ()
    assert result.removed_counts == (0, 0, 0, 0)
    assert all(len(page.words) == 2 for page in result.pages)


def test_short_numbered_footer_is_removed_without_a_global_frequency_match() -> None:
    pages = [
        _page(
            page_number,
            (
                _word(
                    "Body",
                    x0=80,
                    y0=200,
                    x1=130,
                    y1=215,
                    line=0,
                    order=0,
                ),
                _word(
                    f"Essay {page_number}",
                    x0=230,
                    y0=770,
                    x1=370,
                    y1=785,
                    line=1,
                    order=1,
                ),
            ),
        )
        for page_number in range(1, 4)
    ]
    result = remove_running_text(
        pages,
        header_ratio=0.08,
        footer_ratio=0.08,
        minimum_pages=10,
        minimum_fraction=1.0,
    )
    assert all([word.text for word in page.words] == ["Body"] for page in result.pages)
    assert result.removed_counts == (1, 1, 1)


def test_traditional_navigation_normalization_omits_printed_contents() -> None:
    bookmarks = [
        Bookmark(level=1, title="第一册目录", page_number=9),
        Bookmark(level=1, title="第一编 革命与内战", page_number=11),
        Bookmark(level=2, title="创建现代国家", page_number=31),
    ]
    normalized = normalize_bookmarks(bookmarks, language="zh-Hant")
    assert [(item.title, item.page_number) for item in normalized] == [
        ("第一編 革命與內戰", 11),
        ("創建現代國家", 31),
    ]
    assert normalize_publication_text("历史笔记(高华)", language="zh-Hant") == "歷史筆記(高華)"


def test_auto_toc_detects_chapter_heading_and_ignores_ordinary_text() -> None:
    pages = [
        _page(
            1,
            (
                _word(
                    "Chapter 1: Origins",
                    x0=190,
                    y0=100,
                    x1=410,
                    y1=130,
                    line=0,
                    order=0,
                ),
                _word(
                    "ordinary body text",
                    x0=60,
                    y0=220,
                    x1=260,
                    y1=235,
                    line=1,
                    order=1,
                ),
            ),
        ),
        _page(
            2,
            (
                _word(
                    "ordinary body text",
                    x0=60,
                    y0=220,
                    x1=260,
                    y1=235,
                    line=0,
                    order=0,
                ),
            ),
        ),
    ]
    bookmarks, candidates = detect_toc_candidates(pages, confidence_threshold=0.68)
    assert [(item.title, item.page_number) for item in bookmarks] == [("Chapter 1: Origins", 1)]
    assert candidates[0].score >= 0.68
    assert "chapter_pattern" in candidates[0].reasons


def test_auto_toc_returns_empty_for_low_confidence_body_text() -> None:
    page = _page(
        1,
        (
            _word(
                "This is a normal body sentence without heading evidence",
                x0=60,
                y0=300,
                x1=500,
                y1=315,
                line=0,
                order=0,
            ),
        ),
    )
    bookmarks, candidates = detect_toc_candidates([page], confidence_threshold=0.68)
    assert bookmarks == []
    assert candidates == []


def test_margin_removal_keys_on_block_line_order_not_bare_order() -> None:
    """LLM-synthesized word boxes restart ``order`` per line; removing a margin
    line must not wipe same-ordered words from every other line of the page."""

    def page_with_llm_style_orders(page_number: int) -> PageStructureInput:
        words = (
            # Header line (top margin zone), orders restart at 1.
            _word("· 40 ·", x0=250, y0=10, x1=350, y1=24, line=1, order=1),
            # Body lines with the same per-line order values.
            _word("正文", x0=40, y0=300, x1=90, y1=320, line=2, order=1),
            _word("第一句", x0=95, y0=300, x1=170, y1=320, line=2, order=2),
            _word("正文", x0=40, y0=340, x1=90, y1=360, line=3, order=1),
            _word("第二句", x0=95, y0=340, x1=170, y1=360, line=3, order=2),
        )
        return _page(page_number, words)

    pages = [page_with_llm_style_orders(number) for number in (1, 2, 3, 4)]
    result = remove_running_text(
        pages,
        header_ratio=0.08,
        footer_ratio=0.08,
        minimum_pages=3,
        minimum_fraction=0.002,
    )
    for filtered, removed in zip(result.pages, result.removed_counts, strict=True):
        assert removed == 1  # only the header line itself
        assert [word.text for word in filtered.words] == ["正文", "第一句", "正文", "第二句"]

from __future__ import annotations

from ocr2epub.models import PageText, WordBox
from ocr2epub.structure import (
    PageStructureInput,
    detect_toc_candidates,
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

"""Stray Simplified characters in the body text of a Traditional publication.

Metadata and bookmarks were already normalized; body text was not, so an occasional
Simplified character the model mistranscribed reached the finished book. The gate is
the declared publication language, so Simplified publications stay untouched.
"""

from __future__ import annotations

from ocr2epub.models import PageText, WordBox
from ocr2epub.structure import normalize_page_text


def _page(text: str, *words: str) -> PageText:
    boxes = tuple(
        WordBox(text=word, x0=10.0 * index, y0=20.0, x1=10.0 * index + 8.0, y1=40.0, order=index)
        for index, word in enumerate(words or (text,))
    )
    return PageText(text=text, words=boxes, source="ocr")


def test_simplified_body_text_is_converted_for_traditional_publications() -> None:
    page, changed = normalize_page_text(_page("谨此致谢", "谨此致谢"), language="zh-Hant")
    assert page.text == "謹此致謝"
    assert page.words[0].text == "謹此致謝"
    assert changed == 1


def test_word_boxes_keep_their_coordinates() -> None:
    original = _page("谨此致谢", "谨此致谢")
    page, _ = normalize_page_text(original, language="zh-Hant")
    assert page.words[0].x0 == original.words[0].x0
    assert page.words[0].y1 == original.words[0].y1
    assert page.words[0].order == original.words[0].order


def test_already_traditional_text_is_returned_unchanged() -> None:
    original = _page("謹此致謝", "謹此致謝")
    page, changed = normalize_page_text(original, language="zh-Hant")
    assert page is original
    assert changed == 0


def test_simplified_publications_are_not_converted() -> None:
    for language in ("zh-Hans", "zh-CN", "en", ""):
        original = _page("谨此致谢", "谨此致谢")
        page, changed = normalize_page_text(original, language=language)
        assert page is original, language
        assert changed == 0, language


def test_non_chinese_text_is_untouched() -> None:
    original = _page("Chapter 3: Land Reform", "Chapter", "Land")
    page, changed = normalize_page_text(original, language="zh-Hant")
    assert page is original
    assert changed == 0


def test_regional_traditional_tags_are_recognised() -> None:
    for language in ("zh-hant", "zh-Hant-TW", "zh-TW", "zh-HK"):
        page, changed = normalize_page_text(_page("谨此致谢", "谨此致谢"), language=language)
        assert page.text == "謹此致謝", language
        assert changed == 1, language


def test_empty_page_is_handled() -> None:
    original = PageText(text="", words=(), source="none")
    page, changed = normalize_page_text(original, language="zh-Hant")
    assert page is original
    assert changed == 0

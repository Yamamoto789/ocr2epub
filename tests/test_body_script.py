"""Telling what script a book's body is actually written in.

The declared publication language decides whether stray Simplified characters get
normalized, and it is easy to get wrong: a Traditional classical edition can carry
a Simplified title, which is exactly how one of the sample books was misfiled. The
detector reads the text rather than the filename, and abstains when the page holds
too few characters that differ between the scripts to justify a verdict.
"""

from __future__ import annotations

from ocr2epub.structure import detect_body_script


def test_traditional_body_is_recognised() -> None:
    text = (
        "夫禮者，忠信之薄而亂之首。此云暴之道，猶言亂之首耳。嚴萬里曰：一切舊本此下並有脫句，"
        "當補亂國賞多而刑少七字。陶鴻慶曰：賞九而刑一，當作賞五而刑五，謂稱其過善以行賞罰也。"
    )
    assert detect_body_script(text) == "traditional"


def test_simplified_body_is_recognised() -> None:
    text = "这个国家的经济发展战略，说明了对外开放政策的连续性，并且强调了改革的重要意义。"
    assert detect_body_script(text) == "simplified"


def test_a_simplified_title_does_not_outvote_a_traditional_body() -> None:
    text = "商君书锥指\n" + "夫禮者，忠信之薄而亂之首。嚴萬里曰：一切舊本此下並有脫句，當補亂國賞多而刑少七字。"
    assert detect_body_script(text) == "traditional"


def test_mixed_script_is_reported_as_mixed() -> None:
    text = "這個國家的經濟發展戰略說明對外開放" + "这个国家的经济发展战略说明对外开放"
    assert detect_body_script(text) == "mixed"


def test_text_without_deciding_characters_abstains() -> None:
    # Characters identical in both scripts carry no evidence either way.
    assert detect_body_script("大小上下中人山水日月天地") is None


def test_english_and_numerals_abstain() -> None:
    assert detect_body_script("Chapter 3: Land Reform, 1928-1949, pages 45-67.") is None


def test_empty_text_abstains() -> None:
    assert detect_body_script("") is None

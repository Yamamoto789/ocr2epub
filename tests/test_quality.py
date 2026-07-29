from __future__ import annotations

from ocr2epub.models import PageText, WordBox
from ocr2epub.quality import assess_text, choose_text


def _word(text: str, confidence: float | None = None) -> WordBox:
    return WordBox(text=text, x0=10, y0=10, x1=80, y1=30, confidence=confidence)


def test_clean_embedded_text_is_acceptable() -> None:
    text = PageText(
        text="This is a useful searchable line with enough information.",
        words=(_word("This"), _word("useful")),
        source="embedded",
    )
    quality = assess_text(
        text,
        page_width=200,
        page_height=300,
        minimum_characters=12,
        threshold=0.72,
    )
    assert quality.acceptable
    assert quality.score == 1.0


def test_garbage_is_severe_and_ocr_can_win() -> None:
    embedded = PageText(text="�" * 30, words=(_word("�" * 30),), source="embedded")
    embedded_quality = assess_text(
        embedded,
        page_width=200,
        page_height=300,
        minimum_characters=12,
        threshold=0.72,
    )
    ocr = PageText(
        text="Recovered OCR text with normal content",
        words=(_word("Recovered", 92), _word("OCR", 90)),
        source="ocr",
        mean_confidence=91,
    )
    ocr_quality = assess_text(
        ocr,
        page_width=200,
        page_height=300,
        minimum_characters=12,
        threshold=0.72,
    )
    selected, _, reason = choose_text(
        embedded,
        embedded_quality,
        ocr,
        ocr_quality,
        force_ocr=False,
        improvement_margin=0.03,
    )
    assert embedded_quality.severe
    assert selected.source == "ocr"
    assert reason == "embedded_text_severe_anomaly"


def test_text_without_coordinate_words_is_severe() -> None:
    text = PageText(
        text="Extracted text exists but no coordinate words were supplied.",
        words=(),
        source="embedded",
    )
    quality = assess_text(
        text,
        page_width=200,
        page_height=300,
        minimum_characters=12,
        threshold=0.72,
    )
    assert quality.severe
    assert not quality.acceptable
    assert "missing_coordinate_words" in quality.anomalies


def test_long_whitespace_run_is_not_text_repetition() -> None:
    text = PageText(
        text="Meaningful text" + (" " * 80) + "continues normally",
        words=(_word("Meaningful"), _word("continues")),
        source="embedded",
    )
    quality = assess_text(
        text,
        page_width=200,
        page_height=300,
        minimum_characters=12,
        threshold=0.72,
    )
    assert "long_repeated_character_run" not in quality.anomalies
    assert quality.acceptable


def test_empty_embedded_and_empty_ocr_selects_coordinate_safe_none() -> None:
    embedded = PageText(text="", words=(), source="embedded")
    ocr = PageText(text="", words=(), source="ocr")
    embedded_quality = assess_text(
        embedded,
        page_width=200,
        page_height=300,
        minimum_characters=12,
        threshold=0.72,
    )
    ocr_quality = assess_text(
        ocr,
        page_width=200,
        page_height=300,
        minimum_characters=12,
        threshold=0.72,
    )
    selected, selected_quality, reason = choose_text(
        embedded,
        embedded_quality,
        ocr,
        ocr_quality,
        force_ocr=False,
        improvement_margin=0.03,
    )
    assert selected.source == "none"
    assert selected.words == ()
    assert selected_quality is ocr_quality
    assert reason == "ocr_returned_no_words"


def test_unavailable_ocr_and_no_coordinate_text_selects_none() -> None:
    embedded = PageText(
        text="String without coordinate words",
        words=(),
        source="embedded",
    )
    embedded_quality = assess_text(
        embedded,
        page_width=200,
        page_height=300,
        minimum_characters=12,
        threshold=0.72,
    )
    selected, selected_quality, reason = choose_text(
        embedded,
        embedded_quality,
        None,
        None,
        force_ocr=False,
        improvement_margin=0.03,
    )
    assert selected.source == "none"
    assert selected.text == ""
    assert selected_quality is embedded_quality
    assert reason is None

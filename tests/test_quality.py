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


def test_low_confidence_latin_noise_is_flagged_in_cjk_ocr() -> None:
    cjk_text = "這是一段用來驗證繁體中文辨識品質的正文內容" * 6
    text = PageText(
        text=f"{cjk_text} ERE RRP AOE",
        words=(
            _word(cjk_text, 91),
            _word("ERE", 31),
            _word("RRP", 44),
            _word("AOE", 62),
        ),
        source="ocr",
        mean_confidence=88,
    )
    quality = assess_text(
        text,
        page_width=200,
        page_height=300,
        minimum_characters=12,
        threshold=0.72,
    )
    assert "suspicious_latin_ocr_noise" in quality.anomalies
    assert quality.metrics["low_confidence_latin_word_count"] == 3
    assert quality.acceptable


def test_normal_high_confidence_mixed_script_ocr_is_not_flagged() -> None:
    cjk_text = "這是一段包含正常英文專有名詞的繁體中文正文內容" * 6
    text = PageText(
        text=f"{cjk_text} Jay Taylor OXFORD",
        words=(
            _word(cjk_text, 92),
            _word("Jay", 94),
            _word("Taylor", 96),
            _word("OXFORD", 93),
        ),
        source="ocr",
        mean_confidence=93,
    )
    quality = assess_text(
        text,
        page_width=200,
        page_height=300,
        minimum_characters=12,
        threshold=0.72,
    )
    assert "suspicious_latin_ocr_noise" not in quality.anomalies
    assert quality.acceptable

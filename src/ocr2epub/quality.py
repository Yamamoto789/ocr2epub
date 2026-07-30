from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter
from statistics import fmean

from .models import PageText, QualityAssessment, WordBox

_REPEATED_RUN = re.compile(r"(\S)\1{9,}")
_MOJIBAKE = re.compile(r"(?:Ã.|Â.|Ð.|Ñ.){2,}")
_ASCII_ALPHA_WORD = re.compile(r"[A-Za-z]{2,}")


def _is_private_use(character: str) -> bool:
    value = ord(character)
    return 0xE000 <= value <= 0xF8FF or 0xF0000 <= value <= 0x10FFFD


def _bbox_metrics(words: tuple[WordBox, ...], width: float, height: float) -> dict[str, float]:
    if not words:
        return {
            "bbox_valid_ratio": 1.0,
            "bbox_inside_ratio": 1.0,
            "bbox_area_ratio": 0.0,
        }
    valid = 0
    inside = 0
    total_area = 0.0
    for word in words:
        finite = all(math.isfinite(v) for v in (word.x0, word.y0, word.x1, word.y1))
        geometry = word.x1 > word.x0 and word.y1 > word.y0
        if finite and geometry:
            valid += 1
            total_area += word.width * word.height
            if (
                word.x0 >= -2.0
                and word.y0 >= -2.0
                and word.x1 <= width + 2.0
                and word.y1 <= height + 2.0
            ):
                inside += 1
    return {
        "bbox_valid_ratio": valid / len(words),
        "bbox_inside_ratio": inside / len(words),
        "bbox_area_ratio": min(total_area / max(width * height, 1.0), 10.0),
    }


def assess_text(
    page_text: PageText,
    *,
    page_width: float,
    page_height: float,
    minimum_characters: int,
    threshold: float,
) -> QualityAssessment:
    text = unicodedata.normalize("NFC", page_text.text)
    characters = list(text)
    nonspace = [char for char in characters if not char.isspace()]
    printable = sum(char.isprintable() or char in "\n\t\r" for char in characters)
    controls = sum(
        unicodedata.category(char) in {"Cc", "Cf"} and char not in "\n\t\r" for char in characters
    )
    replacement = text.count("\ufffd")
    private_use = sum(_is_private_use(char) for char in nonspace)
    cjk = sum("\u3400" <= char <= "\u9fff" or "\uf900" <= char <= "\ufaff" for char in nonspace)
    whitespace_ratio = (
        sum(char.isspace() for char in characters) / len(characters) if characters else 0.0
    )
    unique_ratio = len(set(nonspace)) / len(nonspace) if nonspace else 0.0
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    line_counts = Counter(lines)
    duplicate_line_count = sum(count - 1 for count in line_counts.values() if count > 1)
    bbox = _bbox_metrics(page_text.words, page_width, page_height)
    confidences = [
        word.confidence
        for word in page_text.words
        if word.confidence is not None and word.confidence >= 0.0
    ]
    mean_confidence = page_text.mean_confidence
    if mean_confidence is None and confidences:
        mean_confidence = fmean(confidences)
    low_confidence_latin_words = sum(
        1
        for word in page_text.words
        if _ASCII_ALPHA_WORD.fullmatch(word.text)
        and word.confidence is not None
        and 0.0 <= word.confidence < 65.0
    )

    metrics: dict[str, float | int | bool] = {
        "character_count": len(text),
        "nonspace_character_count": len(nonspace),
        "word_count": len(page_text.words),
        "printable_ratio": printable / len(characters) if characters else 1.0,
        "control_character_count": controls,
        "replacement_character_count": replacement,
        "private_use_ratio": private_use / len(nonspace) if nonspace else 0.0,
        "cjk_ratio": cjk / len(nonspace) if nonspace else 0.0,
        "whitespace_ratio": whitespace_ratio,
        "unique_character_ratio": unique_ratio,
        "duplicate_line_count": duplicate_line_count,
        "low_confidence_latin_word_count": low_confidence_latin_words,
        **bbox,
    }
    if mean_confidence is not None:
        metrics["mean_confidence"] = round(mean_confidence, 4)

    anomalies: list[str] = []
    score = 1.0
    severe = False

    if not nonspace:
        anomalies.append("no_text")
        score -= 0.75
        severe = True
    elif len(nonspace) < minimum_characters:
        anomalies.append("very_low_text")
        score -= min(
            0.35,
            (minimum_characters - len(nonspace)) / max(minimum_characters, 1) * 0.35,
        )
    if nonspace and not page_text.words:
        # A string without page coordinates cannot satisfy the searchable overlay contract.
        anomalies.append("missing_coordinate_words")
        score -= 0.6
        severe = True
    if controls:
        anomalies.append("control_characters")
        score -= min(0.4, controls / max(len(characters), 1) * 8.0)
    if replacement:
        anomalies.append("replacement_characters")
        score -= min(0.5, replacement / max(len(nonspace), 1) * 8.0)
        severe = True
    if metrics["private_use_ratio"] > 0.02:
        anomalies.append("private_use_characters")
        score -= 0.25
    if metrics["printable_ratio"] < 0.97:
        anomalies.append("low_printable_ratio")
        score -= 0.3
    if len(nonspace) >= 40 and unique_ratio < 0.08:
        anomalies.append("low_information_repetition")
        score -= 0.35
        severe = True
    if _REPEATED_RUN.search(text):
        anomalies.append("long_repeated_character_run")
        score -= 0.25
    if _MOJIBAKE.search(text):
        anomalies.append("possible_mojibake")
        score -= 0.25
    if len(characters) >= 80 and whitespace_ratio > 0.70:
        anomalies.append("excessive_whitespace")
        score -= 0.2
    if duplicate_line_count >= 4:
        anomalies.append("repeated_lines")
        score -= min(0.25, duplicate_line_count * 0.02)
    if bbox["bbox_valid_ratio"] < 0.98:
        anomalies.append("invalid_bounding_boxes")
        score -= 0.35
        severe = True
    if bbox["bbox_inside_ratio"] < 0.95:
        anomalies.append("out_of_bounds_text")
        score -= 0.3
        severe = True
    if page_text.source == "ocr" and mean_confidence is not None:
        if mean_confidence < 40:
            anomalies.append("very_low_ocr_confidence")
            score -= 0.45
            severe = True
        elif mean_confidence < 60:
            anomalies.append("low_ocr_confidence")
            score -= 0.25
        elif mean_confidence < 75:
            anomalies.append("moderate_ocr_confidence")
            score -= 0.08
    if (
        page_text.source == "ocr"
        and len(nonspace) >= 80
        and metrics["cjk_ratio"] >= 0.40
        and low_confidence_latin_words >= 3
    ):
        anomalies.append("suspicious_latin_ocr_noise")
        score -= 0.15

    score = round(max(0.0, min(1.0, score)), 4)
    return QualityAssessment(
        score=score,
        acceptable=score >= threshold and not severe,
        severe=severe,
        anomalies=tuple(anomalies),
        metrics=metrics,
    )


def choose_text(
    embedded: PageText,
    embedded_quality: QualityAssessment,
    ocr: PageText | None,
    ocr_quality: QualityAssessment | None,
    *,
    force_ocr: bool,
    improvement_margin: float,
) -> tuple[PageText, QualityAssessment, str | None]:
    if ocr is None or ocr_quality is None:
        if not embedded.words:
            return PageText(text="", words=(), source="none"), embedded_quality, None
        return embedded, embedded_quality, None
    if force_ocr:
        if ocr.words:
            return ocr, ocr_quality, "forced_ocr"
        if embedded.words:
            return embedded, embedded_quality, "forced_ocr_was_empty"
        return (
            PageText(text="", words=(), source="none"),
            ocr_quality,
            "ocr_returned_no_words",
        )
    if not embedded.words and ocr.words:
        return ocr, ocr_quality, "embedded_text_empty"
    if not ocr.words:
        if embedded.words:
            return embedded, embedded_quality, "ocr_returned_no_words"
        return (
            PageText(text="", words=(), source="none"),
            ocr_quality,
            "ocr_returned_no_words",
        )
    if embedded_quality.severe and ocr_quality.score >= embedded_quality.score:
        return ocr, ocr_quality, "embedded_text_severe_anomaly"
    if ocr_quality.score >= embedded_quality.score + improvement_margin:
        return ocr, ocr_quality, "ocr_quality_improved"
    return embedded, embedded_quality, "ocr_not_better_than_embedded"

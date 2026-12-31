from __future__ import annotations

import math
import re
import unicodedata
from collections import defaultdict
from dataclasses import dataclass, replace
from statistics import median
from typing import cast

from opencc import OpenCC

from .models import Bookmark, PageText, WordBox

_DIGITS_RE = re.compile(r"\d+")
_NUMBERED_PAGE_RE = re.compile(r"^(?:(?:page|p\.?|页|頁)\s*)?\d+$", re.IGNORECASE)
_SPACE_RE = re.compile(r"\s+")
_ROMAN_PAGE_RE = re.compile(r"^[ivxlcdm]+$", re.IGNORECASE)
_CHAPTER_RE = re.compile(
    r"^(?:第[一二三四五六七八九十百千万〇零\d]+[章节篇部卷回]|"
    r"(?:chapter|part|book|section)\s+[0-9ivxlcdm]+(?:\b|[.:\uff1a]))",
    re.IGNORECASE,
)
_NUMBERED_HEADING_RE = re.compile(
    r"^(?:\d+(?:\.\d+){0,3}|[一二三四五六七八九十]+[\u3001.\uff0e])\s*\S+"
)
_PRINTED_CONTENTS_RE = re.compile(r"(?:目錄|目录)\s*$")
_S2T = OpenCC("s2t")


@dataclass(frozen=True, slots=True)
class PageStructureInput:
    page_number: int
    width: float
    height: float
    text: PageText


@dataclass(frozen=True, slots=True)
class RunningTextResult:
    pages: tuple[PageText, ...]
    removed_counts: tuple[int, ...]
    removed_signatures: tuple[tuple[str, ...], ...]
    signatures: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class TocCandidate:
    page_number: int
    title: str
    score: float
    reasons: tuple[str, ...]

    def to_dict(self) -> dict[str, object]:
        return {
            "page_number": self.page_number,
            "title": self.title,
            "score": self.score,
            "reasons": list(self.reasons),
        }


@dataclass(frozen=True, slots=True)
class _Line:
    words: tuple[WordBox, ...]
    text: str
    x0: float
    y0: float
    x1: float
    y1: float

    @property
    def height(self) -> float:
        return max(0.0, self.y1 - self.y0)

    @property
    def center_x(self) -> float:
        return (self.x0 + self.x1) / 2.0


def remove_running_text(
    pages: list[PageStructureInput],
    *,
    header_ratio: float,
    footer_ratio: float,
    minimum_pages: int,
    minimum_fraction: float,
) -> RunningTextResult:
    """Remove only repeated margin lines from searchable words.

    Detection includes vertical zone and coarse horizontal alignment in its signature, so
    identical body text cannot be removed merely because it occurs on several pages.
    """

    occurrences: dict[str, set[int]] = defaultdict(set)
    line_signatures: list[list[tuple[_Line, str]]] = []
    for page_index, page in enumerate(pages):
        candidates: list[tuple[_Line, str]] = []
        if page.text.vertical_order:
            # A short column is not a horizontal running header or footer.
            line_signatures.append([])
            continue
        for line in _lines(page.text.words):
            zone = _margin_zone(
                line,
                page_height=page.height,
                header_ratio=header_ratio,
                footer_ratio=footer_ratio,
            )
            if zone is None:
                continue
            normalized = _normalize_running_text(
                line.text,
                generalize_digits=zone == "footer",
            )
            if not normalized:
                continue
            alignment = _alignment(line.center_x, page.width)
            signature = f"{zone}:{alignment}:{normalized}"
            candidates.append((line, signature))
            occurrences[signature].add(page_index)
        line_signatures.append(candidates)

    threshold = max(minimum_pages, math.ceil(len(pages) * minimum_fraction))
    repeated = {
        signature
        for signature, page_indexes in occurrences.items()
        if len(page_indexes) >= threshold
    }
    filtered_pages: list[PageText] = []
    removed_counts: list[int] = []
    page_removed_signatures: list[tuple[str, ...]] = []
    for page, candidates in zip(pages, line_signatures, strict=True):
        # Identify removed words by (block, line, order): ``order`` alone is only
        # unique within one line for Tesseract TSV words. Synthesized LLM word
        # boxes restart ``order`` on every line — filtering by bare order would
        # wipe same-ordered words from every other line of the page.
        removed_keys: set[tuple[int, int, int]] = set()
        matched: list[str] = []
        for line, signature in candidates:
            zone = signature.split(":", 1)[0]
            if signature not in repeated and not _is_unambiguous_margin_marker(
                line.text,
                zone=zone,
            ):
                continue
            removed_keys.update((word.block, word.line, word.order) for word in line.words)
            matched.append(signature)
        words = tuple(
            word
            for word in page.text.words
            if (word.block, word.line, word.order) not in removed_keys
        )
        # A text-only page may contain just a running heading. Never turn
        # an otherwise usable page into an invalid empty text source.
        if not words and page.text.words:
            words = page.text.words
            matched = []
        text = page.text.text if page.text.vertical_order else _text_from_words(words)
        filtered_pages.append(replace(page.text, text=text, words=words))
        removed_counts.append(len(page.text.words) - len(words))
        page_removed_signatures.append(tuple(sorted(set(matched))))
    return RunningTextResult(
        pages=tuple(filtered_pages),
        removed_counts=tuple(removed_counts),
        removed_signatures=tuple(page_removed_signatures),
        signatures=tuple(sorted(repeated)),
    )


_T2S_SCRIPT = OpenCC("t2s")


def detect_body_script(text: str, *, minimum_evidence: int = 12) -> str | None:
    """Identify the script a passage is actually written in.

    A character counts as evidence only when it survives one conversion and not
    the other: 「說」 is Traditional because simplifying it changes it, 「说」 is
    Simplified for the mirror reason, and the majority of Chinese characters —
    identical in both scripts — say nothing and are ignored. Returns ``None``
    when too few deciding characters appear to be worth a verdict, which is the
    usual answer for a page of English, numerals, or classical text that happens
    to use no divergent forms.
    """

    traditional = 0
    simplified = 0
    for character in text:
        if not "一" <= character <= "鿿":
            continue
        if _T2S_SCRIPT.convert(character) != character:
            traditional += 1
        elif _S2T.convert(character) != character:
            simplified += 1

    total = traditional + simplified
    if total < minimum_evidence:
        return None
    if traditional >= total * 0.75:
        return "traditional"
    if simplified >= total * 0.75:
        return "simplified"
    return "mixed"


def targets_traditional_chinese(language: str) -> bool:
    normalized_language = language.strip().lower()
    return normalized_language.startswith("zh-hant") or normalized_language in {"zh-hk", "zh-tw"}


def normalize_publication_text(text: str, *, language: str) -> str:
    """Normalize Chinese metadata without changing non-Traditional publications."""

    if targets_traditional_chinese(language):
        return cast(str, _S2T.convert(text))
    return text


def normalize_page_text(page_text: PageText, *, language: str) -> tuple[PageText, int]:
    """Convert stray Simplified characters in body text of a Traditional publication.

    A vision OCR model transcribing a Traditional book emits an occasional Simplified
    character, which is a transcription error rather than a faithful reading. Metadata
    was already normalized; body text was not, so those characters reached the page.

    Words are converted individually so each box keeps describing its own glyphs, and
    the count of changed words is returned for the QA report. Publications that are not
    declared Traditional are returned untouched.
    """

    if not targets_traditional_chinese(language) or not page_text.text:
        return page_text, 0

    converted_text = cast(str, _S2T.convert(page_text.text))
    converted_words = []
    changed = 0
    for word in page_text.words:
        converted_word = cast(str, _S2T.convert(word.text))
        if converted_word != word.text:
            changed += 1
            converted_words.append(replace(word, text=converted_word))
        else:
            converted_words.append(word)

    if converted_text == page_text.text and not changed:
        return page_text, 0
    return replace(page_text, text=converted_text, words=tuple(converted_words)), changed


def normalize_bookmarks(
    bookmarks: list[Bookmark],
    *,
    language: str,
    omit_printed_contents: bool = True,
) -> list[Bookmark]:
    """Normalize bookmark labels and omit links back to paper-only contents pages."""

    normalized: list[Bookmark] = []
    for bookmark in bookmarks:
        title = normalize_publication_text(bookmark.title, language=language).strip()
        if not title:
            continue
        if omit_printed_contents and _PRINTED_CONTENTS_RE.search(title):
            continue
        normalized.append(
            Bookmark(
                level=bookmark.level,
                title=title,
                page_number=bookmark.page_number,
            )
        )
    return normalized


def detect_toc_candidates(
    pages: list[PageStructureInput],
    *,
    confidence_threshold: float,
    maximum_candidates: int = 200,
) -> tuple[list[Bookmark], list[TocCandidate]]:
    candidates: list[TocCandidate] = []
    seen_titles: set[str] = set()
    for page in pages:
        lines = _lines(page.text.words)
        heights = [word.height for word in page.text.words if word.height > 0]
        if not lines or not heights:
            continue
        body_height = median(heights)
        page_candidates: list[TocCandidate] = []
        for line in lines:
            title = _SPACE_RE.sub(" ", line.text).strip()
            normalized = unicodedata.normalize("NFKC", title).casefold()
            if len(title) < 2 or len(title) > 100 or not any(char.isalnum() for char in title):
                continue
            if _normalize_running_text(title) == "#":
                continue
            punctuation = sum(
                unicodedata.category(char).startswith("P") for char in title if not char.isspace()
            )
            if punctuation / max(len(title), 1) > 0.45:
                continue
            score = 0.0
            reasons: list[str] = []
            if _CHAPTER_RE.match(title):
                score += 0.55
                reasons.append("chapter_pattern")
            elif _NUMBERED_HEADING_RE.match(title):
                score += 0.35
                reasons.append("numbered_pattern")
            height_ratio = line.height / max(body_height, 0.1)
            if height_ratio >= 1.5:
                score += 0.35
                reasons.append("large_text")
            elif height_ratio >= 1.25:
                score += 0.25
                reasons.append("larger_text")
            if len(title) <= 60:
                score += 0.1
                reasons.append("short_line")
            if line.y0 <= page.height * 0.70:
                score += 0.1
                reasons.append("upper_page")
            if abs(line.center_x - page.width / 2.0) <= page.width * 0.12:
                score += 0.1
                reasons.append("centered")
            score = round(min(score, 1.0), 3)
            if score < confidence_threshold or normalized in seen_titles:
                continue
            page_candidates.append(
                TocCandidate(
                    page_number=page.page_number,
                    title=title,
                    score=score,
                    reasons=tuple(reasons),
                )
            )
        if page_candidates:
            best = max(page_candidates, key=lambda item: (item.score, -len(item.title), item.title))
            seen_titles.add(unicodedata.normalize("NFKC", best.title).casefold())
            candidates.append(best)
            if len(candidates) >= maximum_candidates:
                break
    bookmarks = [
        Bookmark(level=1, title=candidate.title, page_number=candidate.page_number)
        for candidate in candidates
    ]
    return bookmarks, candidates


def _lines(words: tuple[WordBox, ...]) -> list[_Line]:
    grouped: dict[tuple[int, int], list[WordBox]] = defaultdict(list)
    for word in words:
        if word.text.strip():
            grouped[(word.block, word.line)].append(word)
    result: list[_Line] = []
    for line_words in grouped.values():
        ordered = tuple(sorted(line_words, key=lambda item: (item.order, item.x0, item.y0)))
        result.append(
            _Line(
                words=ordered,
                text=" ".join(word.text.strip() for word in ordered if word.text.strip()),
                x0=min(word.x0 for word in ordered),
                y0=min(word.y0 for word in ordered),
                x1=max(word.x1 for word in ordered),
                y1=max(word.y1 for word in ordered),
            )
        )
    return sorted(result, key=lambda item: (item.y0, item.x0, item.text))


def _margin_zone(
    line: _Line,
    *,
    page_height: float,
    header_ratio: float,
    footer_ratio: float,
) -> str | None:
    center_y = (line.y0 + line.y1) / 2.0
    if center_y <= page_height * header_ratio:
        return "header"
    if center_y >= page_height * (1.0 - footer_ratio):
        return "footer"
    return None


def _alignment(center_x: float, page_width: float) -> str:
    ratio = center_x / max(page_width, 1e-6)
    if ratio < 0.38:
        return "left"
    if ratio > 0.62:
        return "right"
    return "center"


def _normalize_running_text(text: str, *, generalize_digits: bool = False) -> str:
    normalized = unicodedata.normalize("NFKC", text).casefold().strip()
    normalized = _SPACE_RE.sub(" ", normalized)
    if _ROMAN_PAGE_RE.fullmatch(normalized) or _NUMBERED_PAGE_RE.fullmatch(normalized):
        return "#"
    if generalize_digits:
        normalized = _DIGITS_RE.sub("#", normalized)
    normalized = normalized.strip(" \t\r\n-\u2013\u2014|\u00b7\u2022.:\uff1a")
    return normalized


def _is_unambiguous_margin_marker(text: str, *, zone: str) -> bool:
    normalized = unicodedata.normalize("NFKC", text).casefold().strip()
    stripped = normalized.strip(" \t\r\n-\u2013\u2014|\u00b7\u2022.")
    if _NUMBERED_PAGE_RE.fullmatch(stripped) or _ROMAN_PAGE_RE.fullmatch(stripped):
        return True
    # Printed footers commonly combine the changing page number with a book or
    # chapter label. Restrict this shortcut to short lines in the footer band;
    # footnotes remain above that band.
    return zone == "footer" and len(normalized) <= 120 and bool(_DIGITS_RE.search(normalized))


def _text_from_words(words: tuple[WordBox, ...]) -> str:
    grouped: dict[tuple[int, int], list[WordBox]] = defaultdict(list)
    for word in words:
        grouped[(word.block, word.line)].append(word)
    lines = [
        " ".join(
            word.text.strip()
            for word in sorted(items, key=lambda item: (item.order, item.x0))
            if word.text.strip()
        )
        for _, items in sorted(
            grouped.items(),
            key=lambda item: (
                min(word.y0 for word in item[1]),
                min(word.x0 for word in item[1]),
                item[0],
            ),
        )
    ]
    return "\n".join(line for line in lines if line)

from __future__ import annotations

import json
import os
import platform
import tempfile
import uuid
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, replace
from pathlib import Path
from statistics import fmean
from typing import Any

import PIL
import pymupdf

from . import __version__
from .checks import assert_epub_contract
from .config import ConversionConfig
from .debug import DebugRecorder
from .epub import EpubBuilder, EpubTableEntry
from .errors import ConfigurationError, LLMReviewError, Ocr2EpubError, OCRTruncatedError
from .layout import LayoutDetector, LayoutRegion, create_layout_detector
from .layout.labels import RUNNING_LABELS
from .llm import review_flagged_pages
from .models import PageImageAsset, PageReport, PageText, QAReport, QualityAssessment, WordBox
from .ocr import OCRBackend, create_ocr_backend
from .ocr.apple_vision import page_from_lines
from .ocr.columns import recognize_columns
from .ocr.llm_vision import TABLE_PROMPT, LLMVisionOCRBackend
from .ocr.reading_order import VERTICAL_TRANSCRIPTION_PROMPT, detect_vertical_layout
from .ocr_cache import OCRResultCache, cache_fingerprint
from .pdf import PDFSource
from .quality import assess_text, choose_text
from .structure import (
    PageStructureInput,
    RunningTextResult,
    detect_body_script,
    detect_toc_candidates,
    normalize_bookmarks,
    normalize_page_text,
    normalize_publication_text,
    remove_running_text,
    targets_traditional_chinese,
)
from .tables import parse_markdown_table, to_epub_table
from .util import (
    compact_sample,
    fsync_directory,
    fsync_file,
    parse_page_expression,
    sha256_file,
    sha256_text,
    source_modified_time,
    stable_json_bytes,
)

ProgressCallback = Callable[[dict[str, Any]], None]

# Enough body text to decide Traditional vs Simplified many times over, while
# keeping a 600-page book from accumulating its whole text just to be counted.
_SCRIPT_EVIDENCE_CHARACTERS = 20_000


@dataclass(frozen=True, slots=True)
class ConversionResult:
    epub_path: Path
    qa_report_path: Path
    epub_contract: dict[str, Any]
    qa_report: dict[str, Any]


@dataclass(slots=True)
class _PendingPage:
    page_number: int
    width: float
    height: float
    images: tuple[PageImageAsset, ...]
    text: PageText
    report: PageReport
    tables: tuple[EpubTableEntry, ...] = ()


def _marginal(word: WordBox, width: float, height: float, config: ConversionConfig) -> bool:
    center = (word.y0 + word.y1) / (2 * height)
    return (
        center <= config.header_margin_ratio
        or center >= 1 - config.footer_margin_ratio
        or word.x1 <= width * 0.095
        or word.x0 >= width * 0.905
    )


def _only_margins(text: PageText, width: float, height: float, config: ConversionConfig) -> bool:
    return (
        bool(text.words)
        and not text.vertical_order
        and all(_marginal(word, width, height, config) for word in text.words)
    )


def _clean_scan_margins(
    text: PageText, overlay: PageText, width: float, height: float, config: ConversionConfig
) -> PageText:
    """Discard OCR echoes of a marginal overlay and isolated side folios on scans."""
    if text.vertical_order or config.running_text_mode != "auto":
        return text

    def artifact(word: WordBox) -> bool:
        if not _marginal(word, width, height, config):
            return False
        # Check both overlap and vertical alignment. OCR may split or join
        # the individual tokens of an embedded footer or watermark.
        if any(
            min(word.x1, mark.x1) > max(word.x0, mark.x0)
            and min(word.y1, mark.y1) - max(word.y0, mark.y0) > 0.5 * word.height
            for mark in overlay.words
        ):
            return True
        # Vision returns whole lines. Do not use this rule on individual
        # Tesseract tokens or a letter at the end of a line could disappear.
        if config.ocr_backend != "apple-vision" or not (
            word.x1 <= width * 0.095 or word.x0 >= width * 0.905
        ):
            return False
        label = word.text.strip()
        if (
            len(label) <= 4
            and any(c.isdigit() for c in label)
            and all(c.isdigit() or c in "IlO[]\uff3b\uff3d" for c in label)
        ):
            return True
        # A stacked side title can have one character per observation.
        return len(label) == 1 and any(
            other is not word
            and len(other.text.strip()) == 1
            and abs(other.x0 - word.x0) < 0.03 * width
            and abs(other.y0 - word.y0) < 0.05 * height
            for other in text.words
        )

    kept = tuple(w for w in text.words if not artifact(w))
    if len(kept) == len(text.words):
        return text
    if config.ocr_backend == "apple-vision":
        return page_from_lines(list(kept), width)
    scores = [w.confidence for w in kept if w.confidence is not None]
    return replace(
        text,
        words=kept,
        text=_words_to_text(kept),
        mean_confidence=fmean(scores) if scores else None,
    )


def _check_scan_coverage(
    source: PDFSource,
    page_number: int,
    text: PageText,
    config: ConversionConfig,
    *,
    overlay: PageText | None,
) -> tuple[PageText, str | None]:
    """Check raw results on both cold and cached reads, using measured boxes only."""
    if (
        not text.words
        or text.vertical_order
        or config.ocr_backend not in {"tesseract", "apple-vision"}
    ):
        return text, None
    if overlay is None and not source.inspect_page(page_number)["full_page_image_count"]:
        return text, None
    width, height = source.geometry(page_number)
    if _only_margins(text, width, height, config):
        return PageText("", (), "ocr"), "ocr_margin_only"
    cleaned = _clean_scan_margins(text, overlay or PageText("", (), "none"), width, height, config)
    # Sparse OCR on a drawing can contain a few plausible symbols even
    # inside the body. Avoid a second render on ordinary prose pages.
    if len(cleaned.text.strip()) < 120 and source.has_unread_body(page_number, cleaned.words):
        return PageText("", (), "ocr"), "ocr_unexplained_image"
    return cleaned, None


def _remove_running_region_words(
    selected_text: PageText,
    *,
    regions: tuple[LayoutRegion, ...],
) -> tuple[PageText, int]:
    """Precisely drop words whose boxes fall inside layout-detected header/footer
    regions. Returns the filtered page text and the number of removed words.

    Unlike the heuristic running-text pass, this is exact when a 23-class layout
    model labels header/footer boxes, so repeated margin text is removed even on
    pages where the heuristic signature would not yet have enough occurrences.
    """

    running = [r for r in regions if r.label in RUNNING_LABELS and r.area > 0]
    if not running or not selected_text.words:
        return selected_text, 0

    # Both TSV word numbers and synthetic word orders restart on each line.
    # Test each box directly so a header never erases body words of the same rank.
    def in_margin(word: WordBox) -> bool:
        x = (word.x0 + word.x1) / 2
        y = (word.y0 + word.y1) / 2
        return bool(word.text.strip()) and any(
            region.x0 <= x <= region.x1 and region.y0 <= y <= region.y1 for region in running
        )

    kept = tuple(word for word in selected_text.words if not in_margin(word))
    if len(kept) == len(selected_text.words):
        return selected_text, 0
    return (
        replace(
            selected_text,
            text=_words_to_text(kept),
            words=kept,
        ),
        len(selected_text.words) - len(kept),
    )


def _words_to_text(words: tuple[WordBox, ...]) -> str:
    from collections import defaultdict

    grouped: dict[tuple[int, int], list[WordBox]] = defaultdict(list)
    for word in words:
        if word.text.strip():
            grouped[(word.block, word.line)].append(word)
    return "\n".join(
        " ".join(
            w.text.strip()
            for w in sorted(items, key=lambda item: (item.order, item.x0, item.y0))
            if w.text.strip()
        )
        for _, items in sorted(grouped.items())
    )


def _probe_book_orientation(
    source: PDFSource,
    selected_pages: tuple[int, ...],
    workspace: Path,
    *,
    samples: int = 3,
    dpi: int = 150,
) -> bool | None:
    """Vote on whether a book is vertically typeset, from a few sampled pages.

    Sampling is spread across the book so a vertical run of plates or a blank
    front matter page cannot decide it alone. Pages too sparse to judge abstain,
    and an even split returns ``None`` so the caller keeps its default.
    """

    if not selected_pages:
        return None
    probe_directory = workspace / "orientation"
    probe_directory.mkdir(parents=True, exist_ok=True)
    step = max(1, len(selected_pages) // (samples + 1))
    candidates = selected_pages[step::step][:samples] or selected_pages[:1]

    votes: list[bool] = []
    probe_path = probe_directory / "probe.png"
    try:
        for page_number in candidates:
            try:
                source.render_ocr_image(page_number, probe_path, dpi=dpi)
            except Ocr2EpubError:
                continue
            verdict = detect_vertical_layout(probe_path)
            if verdict is not None:
                votes.append(verdict)
    finally:
        probe_path.unlink(missing_ok=True)
        with suppress(OSError):
            probe_directory.rmdir()

    if not votes:
        return None
    vertical = sum(votes)
    if vertical * 2 == len(votes):
        return None
    return vertical * 2 > len(votes)


def _extract_tables_with_llm(
    *,
    regions: tuple[LayoutRegion, ...],
    source: PDFSource,
    page_number: int,
    backend: LLMVisionOCRBackend,
    config: ConversionConfig,
    workspace: Path,
) -> tuple[EpubTableEntry, ...]:
    """Hybrid routing: send each table region to the LLM OCR backend with a table
    prompt and return structured XHTML table entries.

    Figure regions are NOT handled here; they are retained as illustration crops by
    ``create_retained_images``. Only ``table`` regions are sent to the LLM, and only
    when an LLM OCR backend is configured. The model's Markdown reply is parsed into
    header + rows; tables that fail to parse or transcribe are silently skipped (the
    table is still retained as an illustration when ``layout_retain_tables`` is set).
    """

    # A layout model trained on modern documents reads a page of dense CJK body text
    # as a grid and labels the whole text block "table", confidently and on most
    # pages of some books. Transcribing those regions costs a request each and
    # returns prose that never parses as a table, so a region covering most of the
    # page is treated as the text block it is. Measured on two sample books the
    # spurious regions covered 0.59-0.88 of the page, while a real illustration
    # covered 0.04. The cost of the guard is structured markup for a table that
    # genuinely fills a page; its text is still transcribed as ordinary page text.
    width, height = source.geometry(page_number)
    page_area = width * height
    table_regions = [
        r
        for r in regions
        if r.label == "table"
        and r.area > 0
        and (page_area <= 0 or r.area / page_area < config.layout_table_max_page_fraction)
    ]
    if not table_regions:
        return ()
    table_directory = workspace / "tables"
    table_directory.mkdir(parents=True, exist_ok=True)
    concurrency = max(1, min(config.ocr_llm_max_concurrency, len(table_regions)))

    # Phase 1 (serial): render each table crop with PyMuPDF. MuPDF is not safe to
    # drive from multiple threads on the same page, so cropping is done sequentially
    # here and only the LLM HTTP calls are parallelized below.
    crops: list[tuple[int, Path, LayoutRegion]] = []
    for index, region in enumerate(table_regions, start=1):
        crop_path = table_directory / f"table-{page_number:06d}-{index:02d}.png"
        try:
            source.render_region_image(
                page_number,
                (region.x0, region.y0, region.x1, region.y1),
                crop_path,
                dpi=config.ocr_dpi,
            )
        except Ocr2EpubError:
            continue
        crops.append((index, crop_path, region))

    def _transcribe_one(item: tuple[int, Path, LayoutRegion]) -> tuple[int, str] | None:
        index, crop_path, _region = item
        try:
            text = backend.transcribe_text(crop_path, prompt=TABLE_PROMPT)
        except Ocr2EpubError:
            return None
        finally:
            crop_path.unlink(missing_ok=True)
        return index, text

    raw_replies: dict[int, str] = {}
    if concurrency == 1:
        for item in crops:
            result = _transcribe_one(item)
            if result is not None:
                raw_replies[result[0]] = result[1]
    else:
        from concurrent.futures import ThreadPoolExecutor

        with ThreadPoolExecutor(max_workers=concurrency) as pool:
            futures = {pool.submit(_transcribe_one, item): item for item in crops}
            for future in futures:
                result = future.result()
                if result is not None:
                    raw_replies[result[0]] = result[1]

    entries: list[EpubTableEntry] = []
    for index in sorted(raw_replies):
        parsed = parse_markdown_table(raw_replies[index])
        if parsed is None or not parsed.rows:
            continue
        entries.append(
            to_epub_table(
                parsed,
                table_id=f"table-{page_number:06d}-{len(entries) + 1:02d}",
            )
        )
    return tuple(entries)


def convert_pdf(
    input_pdf: Path,
    output_epub: Path,
    *,
    config: ConversionConfig,
    qa_report_path: Path | None = None,
    progress: ProgressCallback | None = None,
) -> ConversionResult:
    config = config.validate().resolved()
    input_pdf = input_pdf.expanduser().resolve()
    output_epub = output_epub.expanduser().resolve()
    qa_path = (
        qa_report_path.expanduser().resolve()
        if qa_report_path is not None
        else output_epub.with_suffix(".qa.json")
    )
    _validate_output_paths(input_pdf, output_epub, qa_path, config)
    output_epub.parent.mkdir(parents=True, exist_ok=True)
    qa_path.parent.mkdir(parents=True, exist_ok=True)

    input_sha256 = sha256_file(input_pdf)
    ocr_cache: OCRResultCache | None = None
    if config.ocr_cache_dir:
        ocr_cache = OCRResultCache(
            Path(config.ocr_cache_dir).expanduser(),
            fingerprint=cache_fingerprint(input_sha256=input_sha256, config=config),
        )
    debug = DebugRecorder(
        config.debug_directory,
        input_pdf=input_pdf,
        output_epub=output_epub,
        qa_path=qa_path,
    )
    staged_epub = _reserve_stage(output_epub)
    try:
        staged_qa = _reserve_stage(qa_path)
    except BaseException:
        staged_epub.unlink(missing_ok=True)
        raise
    committed = False
    contract: dict[str, Any] | None = None
    qa_payload: dict[str, Any] | None = None
    try:
        with tempfile.TemporaryDirectory(prefix=".ocr2epub-build-", dir=output_epub.parent) as tmp:
            workspace = Path(tmp)
            with PDFSource(input_pdf) as source:
                selected_pages = parse_page_expression(config.page_expression, source.page_count)
                metadata = source.metadata
                title = normalize_publication_text(
                    config.title or metadata.get("title") or input_pdf.stem,
                    language=config.language,
                )
                raw_author = config.author or metadata.get("author") or None
                author = (
                    normalize_publication_text(raw_author, language=config.language)
                    if raw_author
                    else None
                )
                modified = source_modified_time(metadata.get("modDate"))
                identifier = _publication_identifier(
                    input_sha256=input_sha256,
                    config=config,
                    title=title,
                    author=author,
                    selected_pages=selected_pages,
                )
                builder = EpubBuilder(
                    workspace / "epub",
                    title=title,
                    author=author,
                    language=config.language,
                    identifier=identifier,
                    modified=modified,
                    page_progression=config.page_progression,
                    image_dpi=config.image_dpi,
                )
                reports: list[PageReport] = []
                pending_pages: list[_PendingPage] = []
                backend: OCRBackend | None = None
                backend_info: dict[str, Any] | None = None
                ocr_directory = workspace / "ocr"
                ocr_directory.mkdir(parents=True, exist_ok=True)
                layout_detector: LayoutDetector | None = create_layout_detector(
                    config.layout_backend,
                    model=config.layout_model,
                    threshold=config.layout_threshold,
                    cpu_threads=config.layout_cpu_threads,
                    enable_mkldnn=config.layout_enable_mkldnn,
                    ignore_seal=config.layout_ignore_seal,
                )
                layout_info: dict[str, Any] | None = None
                if layout_detector is not None:
                    layout_info = layout_detector.check()
                layout_directory = workspace / "layout"
                if layout_detector is not None:
                    layout_directory.mkdir(parents=True, exist_ok=True)
                # Vertical typesetting is a property of the edition, not of a page, so
                # it is probed once from sampled pages and then fixes the prompt for the
                # whole book. An explicit prompt always wins.
                script_evidence: list[str] = []
                script_evidence_characters = 0
                effective_llm_prompt = config.ocr_llm_prompt
                vertical_layout: bool | None = None
                if config.vertical_text_mode != "off":
                    vertical_layout = _probe_book_orientation(source, selected_pages, workspace)
                # Detection only reports; it does not change how the book is read. The
                # vertical prompt was measured against the default on a 竖排 edition and
                # moved which pages derailed without reducing how many, so imposing it
                # would trade one set of lost pages for another. It stays one flag away
                # for a book where it demonstrably helps.
                if config.vertical_text_mode == "on" and config.ocr_llm_prompt is None:
                    effective_llm_prompt = VERTICAL_TRANSCRIPTION_PROMPT

                # Eagerly create the LLM OCR backend when layout detection is enabled so
                # table regions can be routed to it even on pages whose main text needed
                # no OCR fallback. Tesseract stays lazy (created on first OCR need).
                if layout_detector is not None and config.ocr_backend in {
                    "llm-vision",
                    "openai-vision",
                }:
                    backend = create_ocr_backend(
                        config.ocr_backend,
                        languages=config.ocr_languages,
                        psm=config.tesseract_psm,
                        llm_endpoint=config.ocr_llm_endpoint,
                        llm_model=config.ocr_llm_model,
                        llm_provider=config.ocr_llm_provider,
                        llm_api_key_env=config.ocr_llm_api_key_env,
                        llm_allowed_hosts=config.ocr_llm_allowed_hosts,
                        llm_prompt=effective_llm_prompt,
                        llm_detail=config.ocr_llm_detail,
                        llm_max_output_tokens=config.ocr_llm_max_output_tokens,
                        llm_timeout_seconds=config.ocr_llm_timeout_seconds,
                        llm_confidence=config.ocr_llm_confidence,
                        llm_max_image_edge=config.ocr_llm_max_image_edge,
                    )
                    backend_info = backend.check()

                for ordinal, page_number in enumerate(selected_pages, start=1):
                    width, height = source.geometry(page_number)
                    if debug.enabled:
                        debug.record_inspect(
                            page_number,
                            {
                                **source.inspect_page(page_number),
                                "ordinal": ordinal,
                                "selected_count": len(selected_pages),
                            },
                        )
                    embedded = source.extract_embedded_text(page_number)
                    embedded_quality = assess_text(
                        embedded,
                        page_width=width,
                        page_height=height,
                        minimum_characters=config.minimum_text_characters,
                        threshold=config.quality_threshold,
                    )
                    # A scan may have a perfectly legible PDF layer consisting
                    # entirely of a site URL. Never use it as a body or fallback.
                    margin_layer = _only_margins(embedded, width, height, config) and bool(
                        source.inspect_page(page_number)["full_page_image_count"]
                    )
                    usable_embedded = embedded
                    if margin_layer:
                        usable_embedded = PageText("", (), "none")
                        embedded_quality = replace(
                            embedded_quality,
                            acceptable=False,
                            severe=True,
                            score=0.0,
                            anomalies=(*embedded_quality.anomalies, "embedded_margin_only"),
                        )
                    attempted_ocr = False
                    fallback_reason: str | None = None
                    blank = None
                    ocr_text: PageText | None = None
                    ocr_quality: QualityAssessment | None = None
                    ocr_diagnostics: dict[str, Any] = {}
                    scan_failure = None
                    needs_ocr = config.force_ocr or not embedded_quality.acceptable
                    if needs_ocr:
                        blank = source.blank_metrics(
                            page_number,
                            dpi=config.blank_check_dpi,
                            ink_fraction_threshold=config.blank_ink_fraction,
                            standard_deviation_threshold=config.blank_standard_deviation,
                        )
                        if blank.visually_blank:
                            fallback_reason = "visual_blank_ocr_skipped"
                        elif config.disable_ocr:
                            fallback_reason = "ocr_disabled"
                        else:
                            attempted_ocr = True
                            cached_text = (
                                ocr_cache.get(page_number) if ocr_cache is not None else None
                            )
                            if cached_text is not None:
                                ocr_text = cached_text
                                assert ocr_cache is not None
                                ocr_diagnostics = ocr_cache.last_diagnostics.copy()
                            else:
                                if backend is None:
                                    backend = create_ocr_backend(
                                        config.ocr_backend,
                                        languages=config.ocr_languages,
                                        psm=config.tesseract_psm,
                                        llm_endpoint=config.ocr_llm_endpoint,
                                        llm_model=config.ocr_llm_model,
                                        llm_provider=config.ocr_llm_provider,
                                        llm_api_key_env=config.ocr_llm_api_key_env,
                                        llm_allowed_hosts=config.ocr_llm_allowed_hosts,
                                        llm_prompt=effective_llm_prompt,
                                        llm_detail=config.ocr_llm_detail,
                                        llm_max_output_tokens=config.ocr_llm_max_output_tokens,
                                        llm_timeout_seconds=config.ocr_llm_timeout_seconds,
                                        llm_confidence=config.ocr_llm_confidence,
                                        llm_max_image_edge=config.ocr_llm_max_image_edge,
                                    )
                                    backend_info = backend.check()
                                ocr_image = ocr_directory / f"page-{page_number:06d}.png"
                                # A derailed page is usually not a permanently unreadable
                                # page: the same model often transcribes it cleanly from a
                                # different render. Re-render at the configured fallback
                                # resolutions before giving up and keeping the scan.
                                for attempt, dpi in enumerate(
                                    (config.ocr_dpi, *config.retry_dpis()), start=1
                                ):
                                    source.render_ocr_image(
                                        page_number,
                                        ocr_image,
                                        dpi=dpi,
                                        grayscale=config.ocr_backend == "apple-vision",
                                    )
                                    try:
                                        if config.vertical_text_mode == "columns":
                                            ocr_text, ocr_diagnostics = recognize_columns(
                                                backend,
                                                ocr_image,
                                                page_width=width,
                                                page_height=height,
                                            )
                                        else:
                                            ocr_text = backend.recognize(
                                                ocr_image, page_width=width, page_height=height
                                            )
                                            ocr_diagnostics = backend.last_diagnostics()
                                    except OCRTruncatedError:
                                        # Rendering at higher DPI cannot lift a provider token cap.
                                        ocr_text = PageText(text="", words=(), source="ocr")
                                        ocr_diagnostics = {"truncated": True}
                                    finally:
                                        ocr_image.unlink(missing_ok=True)
                                    if attempt > 1:
                                        ocr_diagnostics["ocr_dpi_attempts"] = attempt
                                        ocr_diagnostics["ocr_dpi_used"] = dpi
                                    if ocr_diagnostics.get("chat_hallucination") != "unrecovered":
                                        break
                                assert ocr_text is not None
                                if ocr_cache is not None and ocr_text.words:
                                    ocr_cache.put(
                                        page_number, ocr_text, diagnostics=ocr_diagnostics
                                    )
                            ocr_text, scan_failure = _check_scan_coverage(
                                source,
                                page_number,
                                ocr_text,
                                config,
                                overlay=embedded if margin_layer else None,
                            )
                            ocr_quality = assess_text(
                                ocr_text,
                                page_width=width,
                                page_height=height,
                                minimum_characters=config.minimum_text_characters,
                                threshold=config.quality_threshold,
                            )

                    if blank is not None and blank.visually_blank and not usable_embedded.words:
                        selected_text = PageText(text="", words=(), source="none")
                        empty_quality = assess_text(
                            selected_text,
                            page_width=width,
                            page_height=height,
                            minimum_characters=config.minimum_text_characters,
                            threshold=config.quality_threshold,
                        )
                        blank_metrics = dict(empty_quality.metrics)
                        blank_metrics["intentionally_blank"] = True
                        selected_quality = QualityAssessment(
                            score=1.0,
                            acceptable=True,
                            severe=False,
                            anomalies=(),
                            metrics=blank_metrics,
                        )
                    elif ocr_diagnostics.get("truncated") and ocr_quality is not None:
                        selected_text = PageText(text="", words=(), source="none")
                        selected_quality = ocr_quality
                        fallback_reason = "ocr_output_truncated"
                    elif "column_failure" in ocr_diagnostics and ocr_quality is not None:
                        # Never substitute an unverified embedded layer on a failed split.
                        selected_text = PageText(text="", words=(), source="none")
                        selected_quality = ocr_quality
                        fallback_reason = "vertical_" + ocr_diagnostics["column_failure"]
                    else:
                        selected_text, selected_quality, choice_reason = choose_text(
                            usable_embedded,
                            embedded_quality,
                            ocr_text,
                            ocr_quality,
                            force_ocr=config.force_ocr,
                            improvement_margin=config.ocr_improvement_margin,
                        )
                        if choice_reason is not None:
                            fallback_reason = choice_reason

                    if scan_failure and selected_text.source == "none":
                        fallback_reason = scan_failure
                    # Sampled before normalization: converting the page first would make
                    # every book look Traditional and the verdict meaningless.
                    if script_evidence_characters < _SCRIPT_EVIDENCE_CHARACTERS:
                        script_evidence.append(selected_text.text)
                        script_evidence_characters += len(selected_text.text)

                    # Applied after the OCR cache, so re-running a book does not have to
                    # re-transcribe it, and the cache keeps the model's raw reading.
                    selected_text, simplified_converted = normalize_page_text(
                        selected_text, language=config.language
                    )

                    layout_regions: tuple[LayoutRegion, ...] = ()
                    layout_diagnostics: dict[str, Any] = {}
                    # Run layout detection on every non-blank page. ``blank`` is only probed
                    # when OCR may be needed; a page with good embedded text has blank=None
                    # but is not visually blank, so it should still be layout-analyzed.
                    page_is_blank = blank is not None and blank.visually_blank
                    if layout_detector is not None and not page_is_blank:
                        layout_image = layout_directory / f"page-{page_number:06d}.png"
                        source.render_ocr_image(page_number, layout_image, dpi=config.layout_dpi)
                        try:
                            layout_regions = layout_detector.detect(
                                layout_image, page_width=width, page_height=height
                            )
                            layout_diagnostics = layout_detector.last_diagnostics()
                        finally:
                            layout_image.unlink(missing_ok=True)

                    # Precise running-text removal: when a 23-class layout model labels
                    # header/footer regions, drop those words exactly (independent of the
                    # heuristic repetition pass that runs later).
                    if layout_regions and not selected_text.vertical_order:
                        selected_text, removed_running = _remove_running_region_words(
                            selected_text, regions=layout_regions
                        )
                        if removed_running:
                            selected_quality = replace(
                                selected_quality,
                                metrics={
                                    **selected_quality.metrics,
                                    "layout_running_words_removed": removed_running,
                                },
                            )

                    if (
                        selected_text.source != "none"
                        and not selected_text.words
                        and not selected_text.text.strip()
                    ):
                        selected_text = PageText("", (), "none")
                        selected_quality = replace(
                            selected_quality, acceptable=False, severe=True, score=0.0
                        )
                        fallback_reason = "layout_removed_all_text"

                    # Hybrid routing: send table regions to the LLM OCR backend (when
                    # configured) and parse the Markdown reply into structured XHTML
                    # tables. Figure regions are retained as precise illustration crops
                    # by create_retained_images below.
                    page_tables: tuple[EpubTableEntry, ...] = ()
                    if layout_regions and isinstance(backend, LLMVisionOCRBackend):
                        page_tables = _extract_tables_with_llm(
                            regions=layout_regions,
                            source=source,
                            page_number=page_number,
                            backend=backend,
                            config=config,
                            workspace=workspace,
                        )

                    # When a table is rendered as a structured XHTML table and the user did
                    # not opt into also keeping its image, drop table regions from the
                    # illustration crops (figures are always kept). Layout disabled ->
                    # None -> legacy heuristic illustration path.
                    if layout_detector is None:
                        crop_regions: tuple[LayoutRegion, ...] | None = None
                    elif page_tables and not config.layout_retain_tables:
                        crop_regions = tuple(r for r in layout_regions if r.label != "table")
                    else:
                        crop_regions = layout_regions
                    images = source.create_retained_images(
                        page_number,
                        builder.images_directory,
                        config,
                        page_text=selected_text,
                        visually_blank=bool(blank is not None and blank.visually_blank),
                        layout_regions=crop_regions,
                    )
                    for image in images:
                        debug.record_rendered(page_number, image)
                    primary_image = images[0] if images else None
                    anomalies = list(selected_quality.anomalies)
                    if scan_failure:
                        anomalies.append(scan_failure)
                    if any(image.role == "fallback" for image in images):
                        anomalies.append("scan_retained_for_review")
                    if blank is not None and blank.visually_blank:
                        anomalies.append("visual_blank")
                    if fallback_reason == "ocr_disabled":
                        anomalies.append("ocr_disabled_for_unacceptable_text")
                    if (
                        attempted_ocr
                        and ocr_text is not None
                        and not ocr_text.words
                        and not scan_failure
                    ):
                        anomalies.append("ocr_returned_no_words")
                    if ocr_diagnostics.get("truncated"):
                        anomalies.append("ocr_output_truncated")
                    if "column_failure" in ocr_diagnostics:
                        anomalies.append(f"vertical_{ocr_diagnostics['column_failure']}")
                    hallucination = ocr_diagnostics.get("chat_hallucination")
                    if hallucination:
                        anomalies.append(f"llm_chat_hallucination_{hallucination}")
                    if ocr_diagnostics.get("ocr_dpi_attempts"):
                        anomalies.append(f"ocr_rerendered_at_{ocr_diagnostics['ocr_dpi_used']}dpi")
                    if simplified_converted:
                        anomalies.append(f"simplified_characters_normalized_{simplified_converted}")
                    report = PageReport(
                        page_number=page_number,
                        width_points=round(width, 4),
                        height_points=round(height, 4),
                        selected_source=selected_text.source,
                        selected_score=selected_quality.score,
                        selected_acceptable=selected_quality.acceptable,
                        selected_characters=len(selected_text.text),
                        selected_words=len(selected_text.words),
                        selected_metrics=dict(selected_quality.metrics),
                        anomalies=list(dict.fromkeys(anomalies)),
                        embedded_score=embedded_quality.score,
                        embedded_acceptable=embedded_quality.acceptable,
                        embedded_characters=len(embedded.text),
                        embedded_words=len(embedded.words),
                        embedded_anomalies=list(embedded_quality.anomalies),
                        embedded_metrics=dict(embedded_quality.metrics),
                        attempted_ocr=attempted_ocr,
                        ocr_score=ocr_quality.score if ocr_quality is not None else None,
                        ocr_acceptable=(
                            ocr_quality.acceptable if ocr_quality is not None else None
                        ),
                        ocr_characters=len(ocr_text.text) if ocr_text is not None else None,
                        ocr_words=len(ocr_text.words) if ocr_text is not None else None,
                        ocr_mean_confidence=(
                            ocr_text.mean_confidence if ocr_text is not None else None
                        ),
                        ocr_anomalies=(
                            list(ocr_quality.anomalies) if ocr_quality is not None else []
                        ),
                        ocr_metrics=(dict(ocr_quality.metrics) if ocr_quality is not None else {}),
                        fallback_reason=fallback_reason,
                        visual_blank=blank.visually_blank if blank is not None else None,
                        blank_metrics=blank.to_dict() if blank is not None else {},
                        image_strategy=(
                            primary_image.strategy if primary_image is not None else "none"
                        ),
                        image_media_type=(
                            primary_image.media_type if primary_image is not None else ""
                        ),
                        image_pixel_width=(
                            primary_image.pixel_width if primary_image is not None else 0
                        ),
                        image_pixel_height=(
                            primary_image.pixel_height if primary_image is not None else 0
                        ),
                        image_bytes=sum(image.path.stat().st_size for image in images),
                        image_sha256=(primary_image.sha256 if primary_image is not None else ""),
                        retained_image_count=len(images),
                        retained_image_roles=[image.role for image in images],
                        text_sha256=sha256_text(selected_text.text),
                        sample=compact_sample(selected_text.text),
                        ocr_psm_attempts=[
                            int(value) for value in ocr_diagnostics.get("psm_attempts", [])
                        ],
                        ocr_selected_psm=(
                            int(ocr_diagnostics["selected_psm"])
                            if "selected_psm" in ocr_diagnostics
                            else None
                        ),
                        ocr_sparse_text_retry_recovered_words=bool(
                            ocr_diagnostics.get("sparse_text_retry_recovered_words", False)
                        ),
                        ocr_columns=ocr_diagnostics.get("segments", []),
                        layout_regions=[
                            {
                                "label": r.label,
                                "bbox": [
                                    round(r.x0, 4),
                                    round(r.y0, 4),
                                    round(r.x1, 4),
                                    round(r.y1, 4),
                                ],
                                "score": round(r.score, 4),
                            }
                            for r in layout_regions
                        ],
                        layout_diagnostics=dict(layout_diagnostics),
                    )
                    reports.append(report)
                    pending_pages.append(
                        _PendingPage(
                            page_number=page_number,
                            width=width,
                            height=height,
                            images=images,
                            text=selected_text,
                            report=report,
                            tables=page_tables,
                        )
                    )
                    if progress is not None:
                        progress(
                            {
                                "ordinal": ordinal,
                                "selected_count": len(selected_pages),
                                "page_number": page_number,
                                "source": selected_text.source,
                                "quality": selected_quality.score,
                                "image_strategy": (
                                    primary_image.strategy if primary_image is not None else "none"
                                ),
                                "retained_images": len(images),
                                "attempted_ocr": attempted_ocr,
                            }
                        )

                    source.release_page_cache()

                structure_inputs = [
                    PageStructureInput(
                        page_number=item.page_number,
                        width=item.width,
                        height=item.height,
                        text=item.text,
                    )
                    for item in pending_pages
                ]
                if config.running_text_mode == "auto":
                    running_result = remove_running_text(
                        structure_inputs,
                        header_ratio=config.header_margin_ratio,
                        footer_ratio=config.footer_margin_ratio,
                        minimum_pages=config.running_text_min_pages,
                        minimum_fraction=config.running_text_min_fraction,
                    )
                else:
                    running_result = RunningTextResult(
                        pages=tuple(item.text for item in pending_pages),
                        removed_counts=tuple(0 for _ in pending_pages),
                        removed_signatures=tuple(() for _ in pending_pages),
                        signatures=(),
                    )

                filtered_structure_inputs: list[PageStructureInput] = []
                for item, filtered, removed, signatures in zip(
                    pending_pages,
                    running_result.pages,
                    running_result.removed_counts,
                    running_result.removed_signatures,
                    strict=True,
                ):
                    item.text = filtered
                    item.report.selected_characters = len(filtered.text)
                    item.report.selected_words = len(filtered.words)
                    item.report.text_sha256 = sha256_text(filtered.text)
                    item.report.sample = compact_sample(filtered.text)
                    item.report.running_text_removed_words = removed
                    item.report.running_text_signatures = list(signatures)
                    debug.record_selected(
                        item.page_number,
                        filtered,
                        removed_words=removed,
                        signatures=list(signatures),
                    )
                    builder.add_page(
                        page_number=item.page_number,
                        width_points=item.width,
                        height_points=item.height,
                        images=item.images,
                        page_text=filtered,
                        tables=item.tables,
                    )
                    filtered_structure_inputs.append(
                        PageStructureInput(
                            page_number=item.page_number,
                            width=item.width,
                            height=item.height,
                            text=filtered,
                        )
                    )

                raw_pdf_bookmarks = source.bookmarks()
                pdf_bookmarks = normalize_bookmarks(
                    raw_pdf_bookmarks,
                    language=config.language,
                )
                selected_page_set = set(selected_pages)
                selected_pdf_bookmarks = [
                    bookmark
                    for bookmark in pdf_bookmarks
                    if bookmark.page_number in selected_page_set
                ]
                generated_candidates: list[dict[str, object]] = []
                if config.toc_mode == "none":
                    chosen_bookmarks = []
                    toc_source = "none"
                elif pdf_bookmarks:
                    chosen_bookmarks = selected_pdf_bookmarks
                    toc_source = (
                        "pdf_bookmarks"
                        if chosen_bookmarks
                        else "publication_title_fallback_no_selected_bookmarks"
                    )
                elif config.toc_mode == "auto":
                    chosen_bookmarks, candidates = detect_toc_candidates(
                        filtered_structure_inputs,
                        confidence_threshold=config.toc_confidence_threshold,
                    )
                    chosen_bookmarks = normalize_bookmarks(
                        chosen_bookmarks,
                        language=config.language,
                        omit_printed_contents=False,
                    )
                    generated_candidates = [candidate.to_dict() for candidate in candidates]
                    toc_source = (
                        "auto_headings" if chosen_bookmarks else "publication_title_fallback"
                    )
                else:
                    chosen_bookmarks = []
                    toc_source = "publication_title_fallback"
                structure_summary: dict[str, Any] = {
                    "running_text": {
                        "mode": config.running_text_mode,
                        "signatures": list(running_result.signatures),
                        "removed_words": sum(running_result.removed_counts),
                        "affected_pages": sum(count > 0 for count in running_result.removed_counts),
                        "visual_page_modified": False,
                    },
                    "toc": {
                        "mode": config.toc_mode,
                        "source": toc_source,
                        "pdf_bookmark_count": len(raw_pdf_bookmarks),
                        "omitted_printed_contents_entries": (
                            len(raw_pdf_bookmarks) - len(pdf_bookmarks)
                        ),
                        "title_normalization": (
                            "opencc_s2t"
                            if config.language.lower().startswith("zh-hant")
                            or config.language.lower() in {"zh-hk", "zh-tw"}
                            else "none"
                        ),
                        "entry_count": len(chosen_bookmarks),
                        "generated_candidates": generated_candidates,
                    },
                }

                builder.finalize(chosen_bookmarks)
                builder.package(staged_epub)
                contract = assert_epub_contract(staged_epub)
                debug.record_packaged(
                    staged_epub,
                    contract=contract,
                    structure=structure_summary,
                )
                try:
                    llm_summary = review_flagged_pages(reports, config)
                except LLMReviewError as exc:
                    llm_summary = {
                        "enabled": True,
                        "provider": config.llm_provider,
                        "reviewed_pages": 0,
                        "status": "degraded_after_error",
                        "error": str(exc),
                        "automatic_text_modification": False,
                    }
                qa = _build_qa_report(
                    input_pdf=input_pdf,
                    input_sha256=input_sha256,
                    source=source,
                    metadata=metadata,
                    config=config,
                    selected_pages=selected_pages,
                    reports=reports,
                    backend_info=backend_info,
                    layout_info=layout_info,
                    vertical_layout=vertical_layout,
                    body_script=detect_body_script("\n".join(script_evidence)),
                    llm_summary=llm_summary,
                    contract=contract,
                    structure=structure_summary,
                    debug_summary=debug.summary(),
                )
                if isinstance(backend, LLMVisionOCRBackend):
                    qa.summary.update(backend.request_summary())
                else:
                    qa.summary.update(ocr_llm_requests=0, ocr_llm_remote=False)
                if ocr_cache is not None:
                    qa.summary["ocr_cache"] = ocr_cache.stats()
                qa_payload = qa.to_dict()
                staged_qa.write_bytes(stable_json_bytes(qa_payload))

        fsync_file(staged_qa)
        fsync_file(staged_epub)
        _commit_output_pair(
            staged_qa=staged_qa,
            qa_path=qa_path,
            staged_epub=staged_epub,
            epub_path=output_epub,
        )
        committed = True
        if contract is None or qa_payload is None:
            raise AssertionError("conversion completed without contract or QA payload")
        return ConversionResult(
            epub_path=output_epub,
            qa_report_path=qa_path,
            epub_contract=contract,
            qa_report=qa_payload,
        )
    finally:
        if not committed:
            staged_epub.unlink(missing_ok=True)
            staged_qa.unlink(missing_ok=True)


def _validate_output_paths(
    input_pdf: Path,
    output_epub: Path,
    qa_path: Path,
    config: ConversionConfig,
) -> None:
    if input_pdf in (output_epub, qa_path):
        raise ConfigurationError("input, EPUB output, and QA output paths must all differ")
    if output_epub == qa_path:
        raise ConfigurationError("QA report path must differ from the EPUB path")
    if output_epub.suffix.lower() != ".epub":
        raise ConfigurationError("output file must use the .epub extension")
    if qa_path.suffix.lower() != ".json":
        raise ConfigurationError("QA report file must use the .json extension")
    for destination in (output_epub, qa_path):
        if destination.exists() and not destination.is_file():
            raise ConfigurationError(f"output path is not a regular file: {destination}")
        if destination.exists() and not config.overwrite:
            raise ConfigurationError(f"output already exists; pass --overwrite: {destination}")


def _build_qa_report(
    *,
    input_pdf: Path,
    input_sha256: str,
    source: PDFSource,
    metadata: dict[str, str],
    config: ConversionConfig,
    selected_pages: tuple[int, ...],
    reports: list[PageReport],
    backend_info: dict[str, Any] | None,
    layout_info: dict[str, Any] | None,
    vertical_layout: bool | None,
    body_script: str | None,
    llm_summary: dict[str, Any],
    contract: dict[str, Any],
    structure: dict[str, Any],
    debug_summary: dict[str, Any],
) -> QAReport:
    source_counts: dict[str, int] = {"embedded": 0, "ocr": 0, "none": 0}
    image_counts: dict[str, int] = {"embedded": 0, "rendered": 0, "none": 0}
    image_role_counts: dict[str, int] = {"cover": 0, "illustration": 0, "fallback": 0}
    anomaly_counts: dict[str, int] = {}
    for report in reports:
        source_counts[report.selected_source] += 1
        image_counts[report.image_strategy] += 1
        for role in report.retained_image_roles:
            image_role_counts[role] = image_role_counts.get(role, 0) + 1
        for anomaly in report.anomalies:
            anomaly_counts[anomaly] = anomaly_counts.get(anomaly, 0) + 1
    scores = [report.selected_score for report in reports]
    confidences = [
        report.ocr_mean_confidence for report in reports if report.ocr_mean_confidence is not None
    ]
    generator = {
        "name": "ocr2epub",
        "version": __version__,
        "python": platform.python_version(),
        "pymupdf": str(pymupdf.VersionBind),
        "pillow": PIL.__version__,
    }
    if backend_info is not None:
        generator["ocr_backend"] = str(
            backend_info.get("version", backend_info.get("backend", "unknown"))
        )
    if layout_info is not None:
        generator["layout_backend"] = str(
            layout_info.get("version", layout_info.get("backend", "unknown"))
        )
    summary: dict[str, Any] = {
        "scan_review_pages": [
            r.page_number for r in reports if "fallback" in r.retained_image_roles
        ],
        "embedded_margin_pages": [
            r.page_number for r in reports if "embedded_margin_only" in r.embedded_anomalies
        ],
        "vertical_layout_detected": vertical_layout,
        "ocr_truncated_pages": [
            r.page_number for r in reports if "ocr_output_truncated" in r.anomalies
        ],
        "vertical_review_pages": [
            r.page_number for r in reports if any(a.startswith("vertical_") for a in r.anomalies)
        ],
        "body_script": body_script,
        "body_script_matches_language": (
            None
            if body_script is None or body_script == "mixed"
            else (body_script == "traditional") == targets_traditional_chinese(config.language)
        ),
        "input_pages": source.page_count,
        "selected_pages": len(selected_pages),
        "text_source_pages": source_counts,
        "image_strategy_pages": image_counts,
        "retained_images": sum(report.retained_image_count for report in reports),
        "retained_image_roles": image_role_counts,
        "ocr_attempted_pages": sum(report.attempted_ocr for report in reports),
        "ocr_sparse_text_retry_pages": sum(len(report.ocr_psm_attempts) > 1 for report in reports),
        "ocr_sparse_text_retry_recovered_pages": sum(
            report.ocr_sparse_text_retry_recovered_words for report in reports
        ),
        "visually_blank_pages": sum(report.visual_blank is True for report in reports),
        "pages_with_anomalies": sum(bool(report.anomalies) for report in reports),
        "pages_below_quality_threshold": sum(not report.selected_acceptable for report in reports),
        "anomaly_counts": dict(sorted(anomaly_counts.items())),
        "mean_selected_quality": round(fmean(scores), 4) if scores else None,
        "mean_ocr_confidence": round(fmean(confidences), 4) if confidences else None,
        "epub_contract": contract,
        "streaming_model": (
            "one PDF page is processed at a time; body pages are stored as reflowable text, "
            "and only covers, independent illustrations, or necessary fallbacks are rasterized"
        ),
        "atomic_commit": "EPUB and QA staged, validated, fsynced, and rollback-protected",
    }
    return QAReport(
        schema_version="1.2",
        generator=generator,
        input={
            "path": str(input_pdf),
            "bytes": input_pdf.stat().st_size,
            "sha256": input_sha256,
            "pages": source.page_count,
            "metadata": metadata,
            "bookmark_count": len(source.bookmarks()),
        },
        configuration={
            **config.public_dict(),
            "selected_page_numbers": list(selected_pages),
        },
        summary=summary,
        pages=reports,
        llm=llm_summary,
        structure=structure,
        debug=debug_summary,
    )


def _publication_identifier(
    *,
    input_sha256: str,
    config: ConversionConfig,
    title: str,
    author: str | None,
    selected_pages: tuple[int, ...],
) -> uuid.UUID:
    reproducible = {
        "publication_model": "reflowable-text-v1",
        "input_sha256": input_sha256,
        "title": title,
        "author": author,
        "language": config.language,
        "page_progression": config.page_progression,
        "pages": selected_pages,
        "image_dpi": config.image_dpi,
        "image_format": config.image_format,
        "image_mode": config.image_mode,
        "jpeg_quality": config.jpeg_quality,
        "image_source": config.image_source,
        "output_profile": config.output_profile,
        "ocr_backend": config.ocr_backend,
        "ocr_languages": config.ocr_languages,
        "ocr_dpi": config.ocr_dpi,
        "tesseract_psm": config.tesseract_psm,
        "vertical_text_mode": config.vertical_text_mode,
        "retry_dpis": config.retry_dpis(),
        "disable_ocr": config.disable_ocr,
        "force_ocr": config.force_ocr,
        "layout_backend": config.layout_backend,
        "layout_model": config.layout_model,
        "layout_dpi": config.layout_dpi,
        "layout_threshold": config.layout_threshold,
        "quality_threshold": config.quality_threshold,
        "minimum_text_characters": config.minimum_text_characters,
        "ocr_improvement_margin": config.ocr_improvement_margin,
        "running_text_mode": config.running_text_mode,
        "header_margin_ratio": config.header_margin_ratio,
        "footer_margin_ratio": config.footer_margin_ratio,
        "running_text_min_pages": config.running_text_min_pages,
        "running_text_min_fraction": config.running_text_min_fraction,
        "toc_mode": config.toc_mode,
        "toc_confidence_threshold": config.toc_confidence_threshold,
    }
    fingerprint = json.dumps(
        reproducible,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return uuid.uuid5(uuid.NAMESPACE_URL, f"ocr2epub:{fingerprint}")


def _reserve_stage(destination: Path) -> Path:
    fd, name = tempfile.mkstemp(
        prefix=f".{destination.name}.",
        suffix=".partial",
        dir=destination.parent,
    )
    os.close(fd)
    return Path(name)


def _reserve_backup(destination: Path) -> Path:
    fd, name = tempfile.mkstemp(
        prefix=f".{destination.name}.",
        suffix=".rollback",
        dir=destination.parent,
    )
    os.close(fd)
    backup = Path(name)
    backup.unlink()
    return backup


def _commit_output_pair(
    *,
    staged_qa: Path,
    qa_path: Path,
    staged_epub: Path,
    epub_path: Path,
) -> None:
    """Commit two outputs with per-file atomic replace and best-effort pair rollback.

    The EPUB is installed last. A failure before that point cannot leave a newly named EPUB.
    Existing outputs are moved to same-directory rollback paths and restored on any failure.
    """
    pairs = ((staged_qa, qa_path), (staged_epub, epub_path))
    backups: dict[Path, Path] = {}
    installed: list[Path] = []
    try:
        for _, destination in pairs:
            if destination.exists():
                backup = _reserve_backup(destination)
                os.replace(destination, backup)
                backups[destination] = backup
                fsync_directory(destination.parent)
        for staged, destination in pairs:
            os.replace(staged, destination)
            installed.append(destination)
            fsync_directory(destination.parent)
    except BaseException as commit_error:
        rollback_errors: list[OSError] = []
        for destination in reversed(installed):
            try:
                destination.unlink(missing_ok=True)
            except OSError as exc:
                rollback_errors.append(exc)
        for destination, backup in backups.items():
            try:
                if backup.exists():
                    os.replace(backup, destination)
                    fsync_directory(destination.parent)
            except OSError as exc:
                rollback_errors.append(exc)
        if rollback_errors:
            raise OSError(
                "output commit failed and rollback was incomplete: "
                + "; ".join(str(error) for error in rollback_errors)
            ) from commit_error
        raise
    else:
        for backup in backups.values():
            # The validated outputs are already atomically installed. A backup cleanup
            # failure must not turn a successful conversion into a false failure while
            # leaving a success-named EPUB behind.
            with suppress(OSError):
                backup.unlink(missing_ok=True)
        for directory in {qa_path.parent, epub_path.parent}:
            fsync_directory(directory)

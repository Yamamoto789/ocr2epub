from __future__ import annotations

import json
import os
import platform
import tempfile
import uuid
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from statistics import fmean
from typing import Any

import PIL
import pymupdf

from . import __version__
from .checks import assert_epub_contract
from .config import ConversionConfig
from .debug import DebugRecorder
from .epub import EpubBuilder
from .errors import ConfigurationError, LLMReviewError
from .llm import review_flagged_pages
from .models import PageImageAsset, PageReport, PageText, QAReport, QualityAssessment
from .ocr import OCRBackend, create_ocr_backend
from .pdf import PDFSource
from .quality import assess_text, choose_text
from .structure import (
    PageStructureInput,
    RunningTextResult,
    detect_toc_candidates,
    normalize_bookmarks,
    normalize_publication_text,
    remove_running_text,
)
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
                    attempted_ocr = False
                    fallback_reason: str | None = None
                    blank = None
                    ocr_text: PageText | None = None
                    ocr_quality: QualityAssessment | None = None
                    ocr_diagnostics: dict[str, Any] = {}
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
                            if backend is None:
                                backend = create_ocr_backend(
                                    config.ocr_backend,
                                    languages=config.ocr_languages,
                                    psm=config.tesseract_psm,
                                )
                                backend_info = backend.check()
                            attempted_ocr = True
                            ocr_image = ocr_directory / f"page-{page_number:06d}.png"
                            source.render_ocr_image(page_number, ocr_image, dpi=config.ocr_dpi)
                            try:
                                ocr_text = backend.recognize(
                                    ocr_image,
                                    page_width=width,
                                    page_height=height,
                                )
                                ocr_diagnostics = backend.last_diagnostics()
                            finally:
                                ocr_image.unlink(missing_ok=True)
                            ocr_quality = assess_text(
                                ocr_text,
                                page_width=width,
                                page_height=height,
                                minimum_characters=config.minimum_text_characters,
                                threshold=config.quality_threshold,
                            )

                    if blank is not None and blank.visually_blank and not embedded.words:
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
                    else:
                        selected_text, selected_quality, choice_reason = choose_text(
                            embedded,
                            embedded_quality,
                            ocr_text,
                            ocr_quality,
                            force_ocr=config.force_ocr,
                            improvement_margin=config.ocr_improvement_margin,
                        )
                        if choice_reason is not None:
                            fallback_reason = choice_reason

                    images = source.create_retained_images(
                        page_number,
                        builder.images_directory,
                        config,
                        page_text=selected_text,
                        visually_blank=bool(blank is not None and blank.visually_blank),
                    )
                    for image in images:
                        debug.record_rendered(page_number, image)
                    primary_image = images[0] if images else None
                    anomalies = list(selected_quality.anomalies)
                    if blank is not None and blank.visually_blank:
                        anomalies.append("visual_blank")
                    if fallback_reason == "ocr_disabled":
                        anomalies.append("ocr_disabled_for_unacceptable_text")
                    if attempted_ocr and ocr_text is not None and not ocr_text.words:
                        anomalies.append("ocr_returned_no_words")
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
                    llm_summary=llm_summary,
                    contract=contract,
                    structure=structure_summary,
                    debug_summary=debug.summary(),
                )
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
    summary: dict[str, Any] = {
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
        "disable_ocr": config.disable_ocr,
        "force_ocr": config.force_ocr,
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

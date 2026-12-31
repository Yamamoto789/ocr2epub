from __future__ import annotations

import argparse
import json
import sys
import traceback
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from . import __version__
from .checks import check_epub
from .config import ConversionConfig, load_toml_config, merge_config
from .converter import convert_pdf
from .errors import Ocr2EpubError
from .inspector import inspect_pdf
from .ocr import create_ocr_backend
from .transcript import export_transcript
from .util import atomic_write_bytes, stable_json_bytes


def _add_conversion_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--config", type=Path, help="TOML configuration file")
    parser.add_argument("--qa-report", type=Path, help="QA JSON output path")
    parser.add_argument("--title")
    parser.add_argument("--author")
    parser.add_argument("--language")
    parser.add_argument("--page-progression", choices=("ltr", "rtl", "default"))
    parser.add_argument("--pages", dest="page_expression", help="Page expression: all, 1-5,8")
    parser.add_argument("--image-dpi", type=int)
    parser.add_argument("--image-format", choices=("jpeg", "png"))
    parser.add_argument("--image-mode", choices=("rgb", "gray"))
    parser.add_argument("--jpeg-quality", type=int)
    parser.add_argument("--image-source", choices=("auto", "render"))
    parser.add_argument(
        "--output-profile",
        choices=("custom", "archive", "standard", "mobile"),
        help="Image size/quality preset; custom preserves explicit image settings",
    )
    parser.add_argument(
        "--running-text-mode",
        choices=("auto", "off"),
        help="Conservatively omit repeated headers/footers from the search layer only",
    )
    parser.add_argument("--header-margin-ratio", type=float)
    parser.add_argument("--footer-margin-ratio", type=float)
    parser.add_argument("--running-text-min-pages", type=int)
    parser.add_argument("--running-text-min-fraction", type=float)
    parser.add_argument(
        "--toc-mode",
        choices=("auto", "bookmarks", "none"),
        help="Use PDF bookmarks, detect headings when absent, or suppress structural TOC",
    )
    parser.add_argument("--toc-confidence-threshold", type=float)
    parser.add_argument(
        "--debug-dir",
        dest="debug_directory",
        help="Write opt-in staged diagnostic evidence to a new directory",
    )
    parser.add_argument(
        "--ocr-backend",
        choices=("tesseract", "apple-vision", "llm-vision", "openai-vision"),
        help="Local Tesseract, macOS Apple Vision or LLM vision OCR (llm-vision auto-selects provider; "
        "openai-vision forces the OpenAI-compatible transport)",
    )
    parser.add_argument(
        "--ocr-languages",
        help="OCR languages, e.g. chi_tra+eng (Apple Vision also accepts zh-Hant+en-US)",
    )
    parser.add_argument("--ocr-dpi", type=int)
    parser.add_argument(
        "--vertical-text-mode",
        choices=("auto", "on", "off", "columns"),
        help=(
            "Vertical (竖排) typesetting: auto reports it in the QA summary (default), "
            "on switches prompts, off skips the probe, columns OCRs each vertical column separately (more calls)"
        ),
    )
    parser.add_argument(
        "--ocr-retry-dpis",
        help=(
            "Comma-separated render resolutions retried when a page comes back derailed "
            "(default 400,500,350; empty string disables retrying)"
        ),
    )
    parser.add_argument("--tesseract-psm", type=int)
    parser.add_argument(
        "--ocr-llm-endpoint",
        help="Chat completions (OpenAI-compatible) or Messages (Anthropic) URL for the LLM OCR backend",
    )
    parser.add_argument(
        "--ocr-llm-model",
        help="Model name; auto-selected from the endpoint when omitted",
    )
    parser.add_argument(
        "--ocr-llm-provider",
        choices=("auto", "openai", "anthropic"),
        help="Transport for llm-vision: auto-detect, OpenAI-compatible, or Anthropic Claude",
    )
    parser.add_argument(
        "--ocr-llm-api-key-env",
        help="Environment variable name holding the OCR LLM API key",
    )
    parser.add_argument(
        "--ocr-llm-allowed-hosts",
        help="Comma-separated HTTPS host allow-list for remote OCR LLM endpoints",
    )
    parser.add_argument("--ocr-llm-prompt", help="Override the OCR transcription prompt")
    parser.add_argument(
        "--ocr-llm-detail",
        choices=("low", "high", "auto"),
        help="Vision detail level sent to the OCR model",
    )
    parser.add_argument("--ocr-llm-max-output-tokens", type=int)
    parser.add_argument("--ocr-llm-timeout-seconds", type=int)
    parser.add_argument(
        "--ocr-llm-confidence",
        type=float,
        help="Placeholder confidence (0-100) recorded for synthesized word boxes",
    )
    parser.add_argument(
        "--ocr-llm-max-image-edge",
        type=int,
        help="Downscale page images to this long-edge pixel size before upload (0 disables)",
    )
    parser.add_argument(
        "--ocr-llm-max-concurrency",
        type=int,
        help="Max parallel LLM requests for table extraction (1-32)",
    )
    parser.add_argument(
        "--ocr-cache-dir",
        help=(
            "Directory for the per-page OCR result cache; an interrupted conversion "
            "resumes from already-recognized pages on rerun"
        ),
    )
    parser.add_argument(
        "--layout-backend",
        choices=("none", "paddle"),
        help="CPU layout detection (PicoDet) to find figure/table regions before OCR",
    )
    parser.add_argument("--layout-model", help="PicoDet layout model name")
    parser.add_argument("--layout-dpi", type=int, help="DPI for layout detection rendering")
    parser.add_argument("--layout-threshold", type=float, help="Detection confidence threshold")
    parser.add_argument("--layout-cpu-threads", type=int, help="CPU threads (0 = default)")
    parser.add_argument(
        "--layout-enable-mkldnn",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Enable MKL-DNN/oneDNN CPU acceleration for layout detection",
    )
    parser.add_argument(
        "--layout-ignore-seal",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Drop detected seal regions",
    )
    parser.add_argument(
        "--layout-retain-tables",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Also keep table images alongside structured XHTML tables",
    )
    parser.add_argument(
        "--layout-table-max-page-fraction",
        type=float,
        help=(
            "Ignore detected table regions covering more than this share of the page; "
            "they are body text a layout model misread as a grid (default 0.55, 1.0 disables)"
        ),
    )
    parser.add_argument("--minimum-text-characters", type=int)
    parser.add_argument("--quality-threshold", type=float)
    parser.add_argument("--ocr-improvement-margin", type=float)
    parser.add_argument("--blank-check-dpi", type=int)
    parser.add_argument("--blank-ink-fraction", type=float)
    parser.add_argument("--blank-standard-deviation", type=float)
    parser.add_argument("--llm-provider", choices=("none", "command", "openai-compatible"))
    parser.add_argument("--llm-command")
    parser.add_argument("--llm-endpoint")
    parser.add_argument("--llm-model")
    parser.add_argument("--llm-api-key-env")
    parser.add_argument(
        "--llm-allowed-hosts",
        help="Comma-separated HTTPS host allow-list for remote LLM review",
    )
    parser.add_argument("--llm-max-pages", type=int)
    parser.add_argument("--llm-snippet-characters", type=int)
    parser.add_argument("--llm-timeout-seconds", type=int)
    parser.add_argument(
        "--disable-ocr",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Do not run OCR fallback; low-quality pages remain flagged",
    )
    parser.add_argument(
        "--force-ocr",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Run OCR even when embedded text is acceptable",
    )
    parser.add_argument(
        "--overwrite",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Replace existing EPUB and QA files atomically",
    )
    parser.add_argument(
        "--progress",
        choices=("human", "json", "quiet"),
        default="human",
        help="Progress output format",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ocr2epub",
        description=(
            "Convert PDF pages to a reflowable EPUB 3 publication with real selectable "
            "text, retained covers and illustrations, and local OCR fallback."
        ),
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument(
        "--debug", action="store_true", help="Show tracebacks for unexpected errors"
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    convert = subparsers.add_parser("convert", help="Convert a PDF to reflowable EPUB 3")
    convert.add_argument("input_pdf", type=Path)
    convert.add_argument("output_epub", type=Path)
    _add_conversion_options(convert)

    inspect = subparsers.add_parser("inspect", help="Inspect every PDF page and emit JSON")
    inspect.add_argument("input_pdf", type=Path)
    inspect.add_argument("--output", type=Path, help="Write JSON to a file instead of stdout")
    inspect.add_argument("--minimum-text-characters", type=int, default=12)
    inspect.add_argument("--quality-threshold", type=float, default=0.72)
    inspect.add_argument("--sample-characters", type=int, default=120)

    transcript = subparsers.add_parser(
        "transcript", help="Export reflowable EPUB text to Markdown and a page manifest"
    )
    transcript.add_argument("epub", type=Path)
    transcript.add_argument("directory", type=Path, help="New output directory")
    local = subparsers.add_parser("check-local-model", help="Test local Chinese BERT and Tesseract")
    local.add_argument("directory", type=Path)
    proof = subparsers.add_parser(
        "proofread", help="Compare local OCR readings with a complete EPUB"
    )
    proof.add_argument("pdf", type=Path)
    proof.add_argument("epub", type=Path)
    proof.add_argument("directory", type=Path)
    proof.add_argument("--language", choices=["zh-Hans", "zh-Hant", "en"], default="zh-Hans")
    proof.add_argument("--cache-dir", type=Path)
    proof.add_argument(
        "--profile",
        choices=["auto", "portable", "mac"],
        default="auto",
        help="portable uses Tesseract only; mac adds Apple Vision",
    )
    proof.add_argument(
        "--model-dir", type=Path, help="Enable offline Chinese BERT with local weights"
    )
    carry = subparsers.add_parser(
        "carry-proof", help="Reuse previous decisions for identical inputs"
    )
    carry.add_argument("epub", type=Path)
    carry.add_argument("previous", type=Path)
    carry.add_argument("directory", type=Path)
    apply = subparsers.add_parser("apply-proof", help="Export reviewed EPUB into a new directory")
    apply.add_argument("epub", type=Path)
    apply.add_argument("directory", type=Path)
    apply.add_argument("output", type=Path)
    check = subparsers.add_parser("check", help="Run internal EPUB ZIP/package/text contracts")
    check.add_argument("epub", type=Path)
    check.add_argument("--output", type=Path, help="Write JSON to a file instead of stdout")

    doctor = subparsers.add_parser("doctor", help="Check runtime and local OCR dependencies")
    doctor.add_argument(
        "--ocr-backend",
        default="tesseract",
        choices=("tesseract", "apple-vision", "llm-vision", "openai-vision"),
    )
    doctor.add_argument("--ocr-languages", default="eng")
    doctor.add_argument("--tesseract-psm", type=int, default=3)
    doctor.add_argument("--ocr-llm-endpoint")
    doctor.add_argument("--ocr-llm-model")
    doctor.add_argument(
        "--ocr-llm-provider", default="auto", choices=("auto", "openai", "anthropic")
    )
    doctor.add_argument("--ocr-llm-api-key-env", default="OPENAI_API_KEY")
    doctor.add_argument("--ocr-llm-allowed-hosts", default="")
    doctor.add_argument("--ocr-llm-detail", default="high", choices=("low", "high", "auto"))
    doctor.add_argument("--ocr-llm-max-output-tokens", type=int, default=4096)
    doctor.add_argument("--ocr-llm-timeout-seconds", type=int, default=120)
    doctor.add_argument("--ocr-llm-confidence", type=float, default=None)
    doctor.add_argument("--ocr-llm-max-image-edge", type=int, default=1568)
    doctor.add_argument("--ocr-llm-max-concurrency", type=int, default=4)
    doctor.add_argument("--layout-backend", default="none", choices=("none", "paddle"))
    doctor.add_argument("--layout-model", default="PicoDet-S_layout_3cls")
    doctor.add_argument("--layout-dpi", type=int, default=144)
    doctor.add_argument("--layout-threshold", type=float, default=0.5)
    doctor.add_argument("--layout-cpu-threads", type=int, default=0)
    doctor.add_argument(
        "--layout-enable-mkldnn", action=argparse.BooleanOptionalAction, default=True
    )
    doctor.add_argument("--layout-ignore-seal", action=argparse.BooleanOptionalAction, default=True)
    doctor.add_argument(
        "--layout-retain-tables", action=argparse.BooleanOptionalAction, default=False
    )
    doctor.add_argument("--output", type=Path, help="Write JSON to a file instead of stdout")
    return parser


def _conversion_overrides(namespace: argparse.Namespace) -> dict[str, Any]:
    names = (
        "title",
        "author",
        "language",
        "page_progression",
        "page_expression",
        "image_dpi",
        "image_format",
        "image_mode",
        "jpeg_quality",
        "image_source",
        "output_profile",
        "running_text_mode",
        "header_margin_ratio",
        "footer_margin_ratio",
        "running_text_min_pages",
        "running_text_min_fraction",
        "toc_mode",
        "toc_confidence_threshold",
        "debug_directory",
        "ocr_backend",
        "ocr_languages",
        "ocr_dpi",
        "ocr_retry_dpis",
        "vertical_text_mode",
        "tesseract_psm",
        "ocr_llm_endpoint",
        "ocr_llm_model",
        "ocr_llm_provider",
        "ocr_llm_api_key_env",
        "ocr_llm_allowed_hosts",
        "ocr_llm_prompt",
        "ocr_llm_detail",
        "ocr_llm_max_output_tokens",
        "ocr_llm_timeout_seconds",
        "ocr_llm_confidence",
        "ocr_llm_max_image_edge",
        "ocr_llm_max_concurrency",
        "ocr_cache_dir",
        "layout_backend",
        "layout_model",
        "layout_dpi",
        "layout_threshold",
        "layout_cpu_threads",
        "layout_enable_mkldnn",
        "layout_ignore_seal",
        "layout_retain_tables",
        "layout_table_max_page_fraction",
        "disable_ocr",
        "force_ocr",
        "minimum_text_characters",
        "quality_threshold",
        "ocr_improvement_margin",
        "blank_check_dpi",
        "blank_ink_fraction",
        "blank_standard_deviation",
        "overwrite",
        "llm_provider",
        "llm_command",
        "llm_endpoint",
        "llm_model",
        "llm_api_key_env",
        "llm_allowed_hosts",
        "llm_max_pages",
        "llm_snippet_characters",
        "llm_timeout_seconds",
    )
    return {name: getattr(namespace, name, None) for name in names}


def _emit(payload: dict[str, Any], output: Path | None) -> None:
    encoded = stable_json_bytes(payload)
    if output is None:
        sys.stdout.buffer.write(encoded)
        return
    atomic_write_bytes(output.expanduser().resolve(), encoded)
    print(str(output), file=sys.stderr)


def _progress_callback(
    mode: str,
) -> Callable[[dict[str, Any]], None] | None:
    if mode == "quiet":
        return None

    def report(event: dict[str, Any]) -> None:
        if mode == "json":
            print(
                json.dumps(event, ensure_ascii=False, sort_keys=True),
                file=sys.stderr,
                flush=True,
            )
            return
        print(
            "page "
            f"{event['ordinal']}/{event['selected_count']} "
            f"(PDF {event['page_number']}): "
            f"text={event['source']} quality={event['quality']:.3f} "
            f"image={event['image_strategy']} ocr={str(event['attempted_ocr']).lower()}",
            file=sys.stderr,
            flush=True,
        )

    return report


def _run(namespace: argparse.Namespace) -> int:
    if namespace.command == "convert":
        base = load_toml_config(namespace.config) if namespace.config else ConversionConfig()
        config = merge_config(base, _conversion_overrides(namespace))
        result = convert_pdf(
            namespace.input_pdf,
            namespace.output_epub,
            config=config,
            qa_report_path=namespace.qa_report,
            progress=_progress_callback(namespace.progress),
        )
        payload = {
            "epub": str(result.epub_path),
            "qa_report": str(result.qa_report_path),
            "epub_contract": result.epub_contract,
            "summary": result.qa_report["summary"],
        }
        sys.stdout.buffer.write(stable_json_bytes(payload))
        return 0
    if namespace.command == "inspect":
        payload = inspect_pdf(
            namespace.input_pdf.expanduser().resolve(),
            minimum_text_characters=namespace.minimum_text_characters,
            quality_threshold=namespace.quality_threshold,
            sample_characters=namespace.sample_characters,
        )
        _emit(payload, namespace.output)
        return 0
    if namespace.command == "transcript":
        _emit(export_transcript(namespace.epub, namespace.directory), None)
        return 0
    if namespace.command == "check-local-model":
        from .local_lm import ChineseBert

        bert = ChineseBert(namespace.directory)
        if len(bert.predict("本机校对")) != 4:
            raise ValueError("BERT mask check failed")
        engines = {
            lang: create_ocr_backend("tesseract", languages=lang, psm=3).check()
            for lang in ("chi_sim", "chi_tra", "eng")
        }
        _emit({"bert_cpu": "ok", "tesseract": engines}, None)
        return 0
    if namespace.command == "proofread":
        from .proof import proofread

        def progress(name: str, page: int, total: int) -> None:
            if page % 25 == 0 or page == total:
                print(f"{name} {page}/{total}", file=sys.stderr, flush=True)

        _emit(
            proofread(
                namespace.pdf,
                namespace.epub,
                namespace.directory,
                language=namespace.language,
                cache_dir=namespace.cache_dir,
                profile=namespace.profile,
                model_dir=namespace.model_dir,
                progress=progress,
            ),
            None,
        )
        return 0
    if namespace.command == "carry-proof":
        from .proof_apply import carry_review

        _emit(
            {"carried": carry_review(namespace.epub, namespace.previous, namespace.directory)}, None
        )
        return 0
    if namespace.command == "apply-proof":
        from .proof_apply import apply_review

        _emit(apply_review(namespace.epub, namespace.directory, namespace.output), None)
        return 0
    if namespace.command == "check":
        payload = check_epub(namespace.epub.expanduser().resolve())
        _emit(payload, namespace.output)
        return 0 if bool(payload.get("valid")) else 3
    if namespace.command == "doctor":
        backend = create_ocr_backend(
            namespace.ocr_backend,
            languages=namespace.ocr_languages,
            psm=namespace.tesseract_psm,
            llm_endpoint=namespace.ocr_llm_endpoint,
            llm_model=namespace.ocr_llm_model,
            llm_provider=namespace.ocr_llm_provider,
            llm_api_key_env=namespace.ocr_llm_api_key_env,
            llm_allowed_hosts=namespace.ocr_llm_allowed_hosts,
            llm_detail=namespace.ocr_llm_detail,
            llm_max_output_tokens=namespace.ocr_llm_max_output_tokens,
            llm_timeout_seconds=namespace.ocr_llm_timeout_seconds,
            llm_confidence=namespace.ocr_llm_confidence,
            llm_max_image_edge=namespace.ocr_llm_max_image_edge,
        )
        payload = {
            "ocr": backend.check(),
            "privacy": {
                "network_required_for_conversion": namespace.ocr_backend
                in {"llm-vision", "openai-vision"},
                "api_key_required_for_conversion": namespace.ocr_backend
                in {"llm-vision", "openai-vision"},
            },
        }
        if namespace.layout_backend != "none":
            from .layout import create_layout_detector

            layout_detector = create_layout_detector(
                namespace.layout_backend,
                model=namespace.layout_model,
                threshold=namespace.layout_threshold,
                cpu_threads=namespace.layout_cpu_threads,
                enable_mkldnn=namespace.layout_enable_mkldnn,
                ignore_seal=namespace.layout_ignore_seal,
            )
            if layout_detector is not None:
                payload["layout"] = layout_detector.check()
        _emit(payload, namespace.output)
        return 0
    raise AssertionError(f"unknown command: {namespace.command}")


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    namespace = parser.parse_args(argv)
    try:
        return _run(namespace)
    except Ocr2EpubError as exc:
        print(f"ocr2epub: error: {exc}", file=sys.stderr)
        return 2
    except (OSError, ValueError) as exc:
        print(f"ocr2epub: error: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("ocr2epub: interrupted", file=sys.stderr)
        return 130
    except Exception as exc:  # pragma: no cover - defensive CLI boundary
        if namespace.debug:
            traceback.print_exc()
        else:
            print(f"ocr2epub: unexpected error: {exc}", file=sys.stderr)
            print("rerun with --debug for a traceback", file=sys.stderr)
        return 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())

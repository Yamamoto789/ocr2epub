from __future__ import annotations

import json
import re
import unicodedata
import uuid
import zipfile
from collections import Counter
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pymupdf
from defusedxml import ElementTree as ET

from .checks import check_epub
from .config import ConversionConfig
from .converter import ProgressCallback, convert_pdf
from .ocr import create_ocr_backend
from .refine import refine_epub
from .util import parse_page_expression, stable_json_bytes

_XHTML_NS = "http://www.w3.org/1999/xhtml"
_PAGE_PATH_RE = re.compile(r"(?:^|/)page-(\d+)\.xhtml$")
_WINDOWS_RESERVED_NAMES = {
    "AUX",
    "COM1",
    "COM2",
    "COM3",
    "COM4",
    "COM5",
    "COM6",
    "COM7",
    "COM8",
    "COM9",
    "CON",
    "LPT1",
    "LPT2",
    "LPT3",
    "LPT4",
    "LPT5",
    "LPT6",
    "LPT7",
    "LPT8",
    "LPT9",
    "NUL",
    "PRN",
}
_SUSPICIOUS_SYMBOLS = frozenset("[]|{}\\_@#$%^&*~")


@dataclass(frozen=True, slots=True)
class WorkflowResult:
    job_directory: Path
    input_pdf: Path
    base_epub: Path
    final_epub: Path
    qa_report: Path
    refine_report: Path
    acceptance_report: Path
    acceptance: dict[str, Any]


def safe_output_stem(value: str, *, fallback: str = "converted-book") -> str:
    normalized = unicodedata.normalize("NFKC", value).strip()
    if normalized.lower().endswith(".epub"):
        normalized = normalized[:-5]
    normalized = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "-", normalized)
    normalized = re.sub(r"\s+", " ", normalized).strip(" .-")
    normalized = normalized[:80].rstrip(" .-")
    if not normalized:
        normalized = fallback
    if normalized.upper() in _WINDOWS_RESERVED_NAMES:
        normalized = f"book-{normalized.lower()}"
    return normalized


def create_job_directory(root: Path, *, label: str) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    path = root / f"{timestamp}-{safe_output_stem(label)[:30]}-{uuid.uuid4().hex[:8]}"
    path.mkdir(parents=False, exist_ok=False)
    return path


def save_uploaded_pdf(data: bytes, destination: Path) -> Path:
    if len(data) < 5 or not data.lstrip().startswith(b"%PDF-"):
        raise ValueError("上傳內容不是有效的 PDF 檔案。")
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(data)
    try:
        inspect_pdf(destination)
    except Exception:
        destination.unlink(missing_ok=True)
        raise
    return destination


def inspect_pdf(path: Path) -> dict[str, Any]:
    resolved = path.expanduser().resolve()
    if not resolved.is_file():
        raise FileNotFoundError(f"找不到 PDF：{resolved}")
    if resolved.suffix.lower() != ".pdf":
        raise ValueError("來源檔案必須使用 .pdf 副檔名。")
    try:
        with pymupdf.open(resolved) as document:
            if document.needs_pass:
                raise ValueError("目前不支援受密碼保護的 PDF。")
            if document.page_count < 1:
                raise ValueError("PDF 沒有可處理的頁面。")
            metadata = document.metadata or {}
            return {
                "path": str(resolved),
                "bytes": resolved.stat().st_size,
                "pages": document.page_count,
                "title": str(metadata.get("title") or resolved.stem),
                "author": str(metadata.get("author") or "").strip(),
                "bookmarks": len(document.get_toc(simple=True)),
            }
    except (RuntimeError, ValueError):
        raise
    except Exception as exc:
        raise ValueError(f"無法讀取 PDF：{exc}") from exc


def validate_page_expression(expression: str, *, page_count: int) -> list[int]:
    try:
        return list(parse_page_expression(expression, page_count))
    except Exception as exc:
        raise ValueError(f"抽樣頁碼無效：{exc}") from exc


def check_ocr_environment(languages: str) -> dict[str, Any]:
    backend = create_ocr_backend("tesseract", languages=languages, psm=3)
    return backend.check()


def run_conversion_workflow(
    *,
    input_pdf: Path,
    job_directory: Path,
    output_stem: str,
    config: ConversionConfig,
    progress: ProgressCallback | None = None,
) -> WorkflowResult:
    job_directory.mkdir(parents=True, exist_ok=True)
    stem = safe_output_stem(output_stem)
    base_epub = job_directory / f"{stem}.base.epub"
    final_epub = job_directory / f"{stem}.epub"
    qa_report = job_directory / f"{stem}.qa.json"
    refine_report = job_directory / f"{stem}.refine.json"
    acceptance_report = job_directory / f"{stem}.acceptance.json"

    safe_config = ConversionConfig(
        **{
            **config.public_dict(),
            "llm_provider": "none",
            "llm_command": None,
            "llm_endpoint": None,
            "llm_model": None,
            # public_dict() masks these for QA redaction; restore the real values so the
            # llm-vision OCR backend can actually run when the user opted into it.
            "ocr_llm_endpoint": config.ocr_llm_endpoint,
            "ocr_llm_model": config.ocr_llm_model,
            "ocr_llm_allowed_hosts": config.ocr_llm_allowed_hosts,
            "ocr_llm_prompt": config.ocr_llm_prompt,
            "debug_directory": config.debug_directory,
            "overwrite": True,
        }
    ).validate()
    conversion = convert_pdf(
        input_pdf,
        base_epub,
        config=safe_config,
        qa_report_path=qa_report,
        progress=progress,
    )
    refined = refine_epub(
        input_epub=base_epub,
        source_pdf=input_pdf,
        output_epub=final_epub,
        language=safe_config.language,
        publication_title=safe_config.title,
        publication_author=safe_config.author,
    )
    refine_report.write_bytes(stable_json_bytes(asdict(refined)))

    contract = check_epub(final_epub)
    symbol_scan = scan_epub_symbols(final_epub)
    structural_passed = bool(
        contract.get("valid")
        and refined.epub_contract_valid
        and refined.unresolved_toc_links == 0
        and refined.residual_running_footers == 0
    )
    summary = conversion.qa_report["summary"]
    text_review_passed = (
        not summary["scan_review_pages"]
        and not summary["vertical_review_pages"]
        and not summary["ocr_truncated_pages"]
        and symbol_scan["high_risk_count"] == 0
    )
    acceptance: dict[str, Any] = {
        "schema_version": "1.0",
        "generated_at": datetime.now(UTC).isoformat(),
        # UI disables optional text review. Count OCR requests for this run,
        # including table crops and retries, excluding pure cache hits.
        "offline": not summary["ocr_llm_remote"],
        "llm_used": summary["ocr_llm_requests"] > 0,
        "passed": structural_passed and text_review_passed,
        "structural_passed": structural_passed,
        "text_review_passed": text_review_passed,
        "contract": contract,
        "refinement": asdict(refined),
        "symbol_scan": symbol_scan,
        "conversion_summary": conversion.qa_report.get("summary", {}),
        "artifacts": {
            "epub": str(final_epub.resolve()),
            "qa_report": str(qa_report.resolve()),
            "refine_report": str(refine_report.resolve()),
        },
    }
    acceptance_report.write_bytes(stable_json_bytes(acceptance))
    return WorkflowResult(
        job_directory=job_directory,
        input_pdf=input_pdf.resolve(),
        base_epub=base_epub,
        final_epub=final_epub,
        qa_report=qa_report,
        refine_report=refine_report,
        acceptance_report=acceptance_report,
        acceptance=acceptance,
    )


def scan_epub_symbols(path: Path, *, maximum_examples: int = 100) -> dict[str, Any]:
    counts: Counter[str] = Counter()
    pages: dict[str, set[int]] = {
        "symbol_touching_cjk": set(),
        "symbol_between_cjk": set(),
        "single_latin_between_cjk": set(),
        "quote_mismatch": set(),
    }
    examples: list[dict[str, Any]] = []

    def record(category: str, page: int, symbol: str, text: str, index: int) -> None:
        counts[category] += 1
        pages[category].add(page)
        if len(examples) < maximum_examples:
            examples.append(
                {
                    "page": page,
                    "category": category,
                    "symbol": symbol,
                    "context": text[max(0, index - 24) : min(len(text), index + 25)],
                }
            )

    with zipfile.ZipFile(path) as archive:
        for member in archive.namelist():
            match = _PAGE_PATH_RE.search(member)
            if match is None:
                continue
            page = int(match.group(1))
            root = ET.fromstring(archive.read(member))
            text = "\n".join(
                "".join(element.itertext())
                for element in root.iter()
                if element.tag
                in {
                    f"{{{_XHTML_NS}}}p",
                    f"{{{_XHTML_NS}}}h1",
                    f"{{{_XHTML_NS}}}h2",
                }
            )
            for index, character in enumerate(text):
                previous = text[index - 1] if index else ""
                following = text[index + 1] if index + 1 < len(text) else ""
                previous_is_cjk = bool(previous and _is_cjk(previous))
                following_is_cjk = bool(following and _is_cjk(following))
                if character in _SUSPICIOUS_SYMBOLS and (previous_is_cjk or following_is_cjk):
                    record("symbol_touching_cjk", page, character, text, index)
                    if previous_is_cjk and following_is_cjk:
                        record("symbol_between_cjk", page, character, text, index)
                if (
                    character.isascii()
                    and character.isalpha()
                    and previous_is_cjk
                    and following_is_cjk
                ):
                    record("single_latin_between_cjk", page, character, text, index)
                if (
                    character in "[|"
                    and following_is_cjk
                    and (
                        "」" in text[index + 1 : index + 25] or "』" in text[index + 1 : index + 25]
                    )
                ):
                    record("quote_mismatch", page, character, text, index)
                if (
                    character in "J]"
                    and previous_is_cjk
                    and (
                        "「" in text[max(0, index - 24) : index]
                        or "『" in text[max(0, index - 24) : index]
                    )
                ):
                    record("quote_mismatch", page, character, text, index)

    high_risk_count = (
        counts["symbol_between_cjk"] + counts["single_latin_between_cjk"] + counts["quote_mismatch"]
    )
    return {
        "high_risk_count": high_risk_count,
        "candidate_count": counts["symbol_touching_cjk"] + counts["single_latin_between_cjk"],
        "counts": dict(sorted(counts.items())),
        "affected_pages": {key: len(value) for key, value in sorted(pages.items())},
        "examples": examples,
        "automatic_replacement": False,
    }


def load_json(path: Path) -> dict[str, Any]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"JSON 根節點不是物件：{path}")
    return payload


def _is_cjk(character: str) -> bool:
    codepoint = ord(character)
    return (
        0x3400 <= codepoint <= 0x4DBF
        or 0x4E00 <= codepoint <= 0x9FFF
        or 0xF900 <= codepoint <= 0xFAFF
    )

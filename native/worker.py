"""Single-request, offline worker. Only JSON protocol records carry the OCR2EPUB prefix."""

from __future__ import annotations

import base64
import json
import os
import sys
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
ROOT = HERE if (HERE / "src").is_dir() else HERE.parent
sys.path.insert(0, str(ROOT / "src"))

LANGUAGES = {"zh-Hant": "chi_tra+eng", "zh-Hans": "chi_sim+eng", "en": "eng"}


def emit(kind: str, **values: Any) -> None:
    print("OCR2EPUB:" + json.dumps(dict(kind=kind, **values), ensure_ascii=True), flush=True)


def sample(directory: Path) -> Path:
    """Create a two-page image-only PDF in a fresh smoke-test directory."""
    import pymupdf

    directory.mkdir(parents=True, exist_ok=False)
    path = directory / "Sample book.pdf"
    with pymupdf.open() as book:
        for title in ("First", "Second"):
            with pymupdf.open() as src:
                page = src.new_page(width=460, height=300)
                for y in range(45, 260, 42):
                    page.insert_text((30, y), title + " chapter on local reading", fontsize=20)
                bitmap = page.get_pixmap(matrix=pymupdf.Matrix(2, 2))
            page = book.new_page(width=460, height=300)
            page.insert_image(page.rect, pixmap=bitmap)
        book.save(path)
    return path


def run(request: dict[str, Any]) -> dict[str, Any]:
    import pymupdf

    from ocr2epub.ui_workflow import (
        create_job_directory,
        inspect_pdf,
        run_conversion_workflow,
        validate_page_expression,
    )

    if request["action"] == "sample":
        return {"path": str(sample(Path(request["folder"])))}
    path = Path(request["path"])
    info = inspect_pdf(path)
    if request["action"] == "preview":
        n = request["page"]
        if not 1 <= n <= info["pages"]:
            raise ValueError("頁碼超出範圍")
        with pymupdf.open(path) as doc:
            page = doc[n - 1]
            scale = 1080 / max(page.rect.width, page.rect.height)
            data = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False).tobytes("png")
        return {**info, "page": n, "image": base64.b64encode(data).decode("ascii")}

    if request["action"] != "convert":
        raise ValueError("未知任務")
    from ocr2epub.config import ConversionConfig

    options = request["options"]
    language, engine = options["language"], options["engine"]
    if language not in LANGUAGES or engine not in ("apple-vision", "tesseract"):
        raise ValueError("只支援本機辨識引擎與指定語言")
    selection = options["pages"].strip()
    if not selection:
        raise ValueError("請填寫頁碼範圍")
    pages = validate_page_expression(selection, page_count=info["pages"])
    proof = options["proof"]
    if proof and len(pages) != info["pages"]:
        raise ValueError("多輪校對需要完整書籍")
    title = options["title"].strip() or path.stem
    cache = Path(request["cache"])
    cfg = ConversionConfig(
        title=title,
        language=language,
        page_expression=selection,
        ocr_backend=engine,
        ocr_languages=LANGUAGES[language],
        force_ocr=options["force"],
        ocr_dpi=288 if engine == "apple-vision" else 300,
        output_profile="standard",
        # Conversion and proofing already key raw pages by PDF and engine settings.
        ocr_cache_dir=str(cache),
    ).validate()
    folder = create_job_directory(Path(request["folder"]), label=title)

    def progress(event: dict[str, Any]) -> None:
        emit(
            "progress",
            stage="ocr",
            current=event["ordinal"],
            total=event["selected_count"],
            page=event["page_number"],
            source=event["source"],
        )

    result = run_conversion_workflow(
        input_pdf=path, job_directory=folder, output_stem=title, config=cfg, progress=progress
    )
    report = result.acceptance
    summary = report["conversion_summary"]
    review = None
    warning = None
    if proof:
        from ocr2epub.proof import proofread

        try:
            review = proofread(
                path,
                result.final_epub,
                folder / "proof",
                language=language,
                model_dir=ROOT / ".models/bert-base-chinese" if language != "en" else None,
                profile="mac" if engine == "apple-vision" else "portable",
                cache_dir=cache,
                progress=lambda stage, n, total: emit(
                    "progress", stage=stage, current=n, total=total
                ),
            )["differences"]
        except Exception as exc:
            # Keep the valid EPUB available even if an optional pass fails.
            warning = f"已輸出 EPUB。額外校對未完成。{exc}"
    return {
        "file": str(result.final_epub),
        "folder": str(folder),
        "pages": len(pages),
        "structural": report["structural_passed"],
        "textOk": report["text_review_passed"],
        "review": review,
        "warning": warning,
        "imagePages": summary["scan_review_pages"],
    }


if __name__ == "__main__":
    os.environ.pop("TESSDATA_PREFIX", None)
    try:
        emit("result", **run(json.load(sys.stdin)))
    except Exception as exc:
        emit("error", message=str(exc) or type(exc).__name__)
        sys.exit(1)

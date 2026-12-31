"""Independent on-device readings, cached per source PDF and engine settings."""

from __future__ import annotations

import sys
import tempfile
from collections.abc import Callable, Sequence
from pathlib import Path

from .config import ConversionConfig
from .ocr import create_ocr_backend
from .ocr_cache import OCRResultCache, cache_fingerprint
from .pdf import PDFSource
from .util import sha256_file

PASSES = {
    "vision": ("apple-vision", 288, 3),
    "tesseract": ("tesseract", 300, 3),
    "detail": ("tesseract", 400, 6),
    "zoom": ("apple-vision", 360, 3),
}


def selected_passes(profile: str) -> dict[str, tuple[str, int, int]]:
    if profile == "auto":
        profile = "mac" if sys.platform == "darwin" else "portable"
    if profile == "portable":
        return {k: v for k, v in PASSES.items() if v[0] == "tesseract"}
    if profile != "mac" or sys.platform != "darwin":
        raise ValueError("Use the portable profile without macOS Vision")
    return PASSES.copy()


def pass_config(name: str, language: str) -> ConversionConfig:
    engine, dpi, psm = PASSES[name]
    languages = {"zh-Hans": "chi_sim", "zh-Hant": "chi_tra", "en": "eng"}
    if language not in languages:
        raise ValueError("Proofreading supports zh-Hans, zh-Hant and en")
    lang = languages[language]
    if engine == "apple-vision" and lang != "eng":
        lang += "+eng"
    return ConversionConfig(
        language=language,
        ocr_backend=engine,
        ocr_languages=lang,
        ocr_dpi=dpi,
        tesseract_psm=psm,
        force_ocr=True,
    )


def scan_cache(cache_dir: Path, digest: str, cfg: ConversionConfig) -> OCRResultCache:
    return OCRResultCache(cache_dir, fingerprint=cache_fingerprint(input_sha256=digest, config=cfg))


def scan(
    pdf: Path,
    cache_dir: Path,
    name: str,
    language: str,
    progress: Callable[[int, int], None] | None = None,
) -> dict[str, int | str]:
    config = pass_config(name, language)
    return scan_pages(pdf, cache_dir, config, progress=progress)


def scan_pages(
    pdf: Path,
    cache_dir: Path,
    config: ConversionConfig,
    *,
    numbers: Sequence[int] | None = None,
    progress: Callable[[int, int], None] | None = None,
) -> dict[str, int | str]:
    """Read a disjoint page selection with one reusable, process-local OCR engine."""
    cache = scan_cache(cache_dir, sha256_file(pdf), config)
    engine = create_ocr_backend(
        config.ocr_backend, languages=config.ocr_languages, psm=config.tesseract_psm
    )
    checked = False
    with PDFSource(pdf) as source, tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "page.png"
        selected = range(1, source.page_count + 1) if numbers is None else numbers
        for ordinal, number in enumerate(selected, 1):
            if cache.get(number) is None:
                if not checked:
                    engine.check()
                    checked = True
                width, height = source.geometry(number)
                source.render_ocr_image(
                    number, path, dpi=config.ocr_dpi, grayscale=config.ocr_backend == "apple-vision"
                )
                page = engine.recognize(path, page_width=width, page_height=height)
                cache.put(number, page, diagnostics=engine.last_diagnostics())
            source.release_page_cache()
            if progress:
                progress(ordinal, len(selected))
    return cache.stats()

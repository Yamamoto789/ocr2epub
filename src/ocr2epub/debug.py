from __future__ import annotations

from pathlib import Path
from typing import Any

from PIL import Image

from .errors import ConfigurationError
from .models import PageImageAsset, PageText
from .util import sha256_file, stable_json_bytes


class DebugRecorder:
    """Opt-in, bounded conversion evidence that never participates in EPUB packaging."""

    def __init__(
        self,
        configured_path: str | None,
        *,
        input_pdf: Path,
        output_epub: Path,
        qa_path: Path,
    ) -> None:
        self.root: Path | None = None
        if not configured_path:
            return
        root = Path(configured_path).expanduser().resolve()
        if root in {input_pdf, output_epub, qa_path}:
            raise ConfigurationError("debug directory must differ from input and output paths")
        if root.exists():
            raise ConfigurationError("debug directory must not already exist")
        ancestor = root.parent
        while not ancestor.exists() and ancestor != ancestor.parent:
            ancestor = ancestor.parent
        if ancestor.is_symlink():
            raise ConfigurationError("debug directory ancestor must not be a symbolic link")
        root.mkdir(parents=True)
        for stage in ("inspect", "selected", "rendered", "packaged"):
            (root / stage).mkdir()
        self.root = root
        self._write(
            "manifest.json",
            {
                "schema_version": "1.0",
                "notice": (
                    "Opt-in local diagnostics. Text samples and page thumbnails may contain "
                    "document content; review before sharing."
                ),
                "input": {
                    "name": input_pdf.name,
                    "bytes": input_pdf.stat().st_size,
                    "sha256": sha256_file(input_pdf),
                },
            },
        )

    @property
    def enabled(self) -> bool:
        return self.root is not None

    def record_inspect(self, page_number: int, payload: dict[str, Any]) -> None:
        self._write(f"inspect/page-{page_number:06d}.json", payload)

    def record_selected(
        self,
        page_number: int,
        page_text: PageText,
        *,
        removed_words: int,
        signatures: list[str],
    ) -> None:
        self._write(
            f"selected/page-{page_number:06d}.json",
            {
                "page_number": page_number,
                "source": page_text.source,
                "characters": len(page_text.text),
                "words": len(page_text.words),
                "removed_running_text_words": removed_words,
                "running_text_signatures": signatures,
                "text_sha256": _sha256_text(page_text.text),
                "sample": _bounded_sample(page_text.text, 240),
            },
        )

    def record_rendered(self, page_number: int, image: PageImageAsset) -> None:
        if self.root is None:
            return
        thumbnail = self.root / "rendered" / f"page-{page_number:06d}.jpg"
        with Image.open(image.path) as opened:
            preview = opened.convert("RGB")
            preview.thumbnail((480, 480), Image.Resampling.LANCZOS)
            preview.save(
                thumbnail,
                format="JPEG",
                quality=72,
                optimize=False,
                progressive=False,
            )
        self._write(
            f"rendered/page-{page_number:06d}.json",
            {
                "page_number": page_number,
                "strategy": image.strategy,
                "media_type": image.media_type,
                "pixel_width": image.pixel_width,
                "pixel_height": image.pixel_height,
                "bytes": image.path.stat().st_size,
                "sha256": image.sha256,
                "preview": thumbnail.name,
                "preview_sha256": sha256_file(thumbnail),
            },
        )

    def record_packaged(
        self,
        epub_path: Path,
        *,
        contract: dict[str, Any],
        structure: dict[str, Any],
    ) -> None:
        self._write(
            "packaged/result.json",
            {
                "epub_bytes": epub_path.stat().st_size,
                "epub_sha256": sha256_file(epub_path),
                "contract": contract,
                "structure": structure,
            },
        )

    def summary(self) -> dict[str, Any]:
        if self.root is None:
            return {"enabled": False}
        return {
            "enabled": True,
            "directory": str(self.root),
            "contains_document_content": True,
            "share_only_after_review": True,
        }

    def _write(self, relative: str, payload: dict[str, Any]) -> None:
        if self.root is None:
            return
        destination = self.root / relative
        destination.write_bytes(stable_json_bytes(payload))


def _sha256_text(value: str) -> str:
    import hashlib

    return hashlib.sha256(value.encode("utf-8")).hexdigest().upper()


def _bounded_sample(value: str, limit: int) -> str:
    return " ".join(value.split())[:limit]

"""Export the actual reflowable EPUB reading text for local Markdown ingestion."""

from __future__ import annotations

import html
import re
import zipfile
from pathlib import Path
from typing import Any

from defusedxml import ElementTree as ET

from .checks import assert_epub_contract
from .errors import EPUBContractError
from .util import sha256_file, sha256_text, stable_json_bytes

_NS = "{http://www.w3.org/1999/xhtml}"
_OPF = "{http://www.idpf.org/2007/opf}"


def _literal(text: str) -> str:
    # Keep OCR output inert, including literal image/link syntax and HTML.
    value = html.escape(" ".join(text.split()), quote=False)
    value = re.sub(r"([\\`*_{}\[\]()#+!|~$])", r"\\\1", value)
    return re.sub(r"^(\d{0,9})([-.=])", r"\1\\\2", value)


def transcript(epub: Path) -> tuple[str, dict[str, Any]]:
    assert_epub_contract(epub)
    parts: list[str] = []
    pages: list[dict[str, Any]] = []
    with zipfile.ZipFile(epub) as archive:
        if "OEBPS/package.opf" not in archive.namelist():
            raise EPUBContractError("transcript requires an ocr2epub reflowable publication")
        package = ET.fromstring(archive.read("OEBPS/package.opf"))
        items = {e.get("id"): e.get("href", "") for e in package.iter(_OPF + "item")}
        for ref in package.iter(_OPF + "itemref"):
            href = items[ref.get("idref")]
            match = re.fullmatch(r"pages/page-([0-9]{6})\.xhtml", href)
            if not match:
                raise EPUBContractError("unexpected spine item in ocr2epub publication")
            number = int(match[1])
            page = ET.fromstring(archive.read("OEBPS/" + href))
            body = page.find(f".//{_NS}div[@class='text-content']")
            if body is None:
                raise EPUBContractError(f"missing text layer on page {number}")
            blocks: list[str] = []
            for node in body.iter():
                if node.tag in {_NS + "p", _NS + "caption"}:
                    blocks.append(_literal("".join(node.itertext())))
                elif node.tag == _NS + "tr":
                    blocks.append(" · ".join(_literal("".join(c.itertext())) for c in node))
            blocks = [block for block in blocks if block]
            content = "\n\n".join(blocks)
            pages.append(
                {
                    "page": number,
                    "source": body.get("data-source"),
                    "first_block": len(parts) + 1 if blocks else None,
                    "block_count": len(blocks),
                    "empty": not content,
                    "sha256": sha256_text(content),
                }
            )
            parts.extend(blocks)
    markdown = "\n\n".join(parts) + "\n"
    return markdown, {
        "epub_sha256": sha256_file(epub),
        "markdown_sha256": sha256_text(markdown),
        "pages": pages,
    }


def export_transcript(epub: Path, directory: Path) -> dict[str, Any]:
    markdown, manifest = transcript(epub)
    directory.mkdir(parents=True, exist_ok=False)
    with (directory / "book.md").open("xb") as output:
        output.write(markdown.encode("utf-8"))
    with (directory / "manifest.json").open("xb") as output:
        output.write(stable_json_bytes(manifest))
    return {
        "directory": str(directory),
        "pages": len(manifest["pages"]),
        "empty_pages": [p["page"] for p in manifest["pages"] if p["empty"]],
    }

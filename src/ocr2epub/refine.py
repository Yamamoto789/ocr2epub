from __future__ import annotations

import argparse
import copy
import hashlib
import json
import re
import unicodedata
import zipfile
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import cast
from xml.etree import ElementTree as ET

import pymupdf

from .checks import assert_epub_contract
from .epub import (
    EpubPageEntry,
    EpubParagraphEntry,
    _nav_xhtml,
)
from .models import Bookmark
from .structure import normalize_bookmarks, normalize_publication_text

_XHTML_NS = "http://www.w3.org/1999/xhtml"
_EPUB_NS = "http://www.idpf.org/2007/ops"
_OPF_NS = "http://www.idpf.org/2007/opf"
_DC_NS = "http://purl.org/dc/elements/1.1/"
_PAGE_PATH_RE = re.compile(r"^OEBPS/pages/page-(\d{6})\.xhtml$")
_STANDALONE_PAGE_RE = re.compile(
    r"[\s.·•\-\u2013\u2014|丨]*[0-9ivxlcdm一二三四五六七八九十百]+" r"[\s.·•\-\u2013\u2014|丨]*",
    re.IGNORECASE,
)
_MERGED_FOOTER_RE = re.compile(r"\s*©\s*\d.{0,40}$")


@dataclass(frozen=True, slots=True)
class RefineReport:
    input_epub: str
    output_epub: str
    output_sha256: str
    pages: int
    footer_paragraphs_removed: int
    merged_footer_suffixes_removed: int
    toc_entries: int
    printed_contents_entries_omitted: int
    printed_contents_pages_omitted: int
    toc_links_to_content_anchors: int
    unresolved_toc_links: int
    non_traditional_toc_labels: int
    residual_running_footers: int
    epub_contract_valid: bool


def refine_epub(
    *,
    input_epub: Path,
    source_pdf: Path,
    output_epub: Path,
    language: str = "zh-Hant",
    publication_title: str | None = None,
    publication_author: str | None = None,
) -> RefineReport:
    raw_members, member_info = _read_epub(input_epub)
    title, author, raw_bookmarks = _source_navigation(source_pdf, language=language)
    if publication_title:
        title = normalize_publication_text(publication_title, language=language)
    if publication_author:
        author = normalize_publication_text(publication_author, language=language)
    # The UI can refine a sample containing only a few pages of the PDF.
    # Bookmarks outside the sample must not count as missing links.
    included = {int(match[1]) for path in raw_members if (match := _PAGE_PATH_RE.fullmatch(path))}
    omitted_contents_pages = included & _printed_contents_page_numbers(
        raw_bookmarks,
        language=language,
    )
    if included == omitted_contents_pages:
        # A sample made entirely of contents pages must still be readable.
        omitted_contents_pages.clear()
    selected = [b for b in raw_bookmarks if b.page_number in included]
    bookmarks = [
        b
        for b in normalize_bookmarks(selected, language=language)
        if b.page_number not in omitted_contents_pages
    ]
    all_bookmarks = normalize_bookmarks(
        raw_bookmarks,
        language=language,
        omit_printed_contents=False,
    )
    identities = (title, author or "", _short_title(title))

    pages: list[EpubPageEntry] = []
    removed = 0
    merged = 0
    for path in sorted(raw_members):
        match = _PAGE_PATH_RE.fullmatch(path)
        if match is None:
            continue
        page_number = int(match.group(1))
        if page_number in omitted_contents_pages:
            raw_members.pop(path)
            continue
        root = ET.fromstring(raw_members[path])
        paragraphs = root.findall(f".//{{{_XHTML_NS}}}div[@class='text-content']/{{{_XHTML_NS}}}p")
        nonempty = [paragraph for paragraph in paragraphs if _element_text(paragraph)]
        if nonempty:
            last = nonempty[-1]
            last_text = _element_text(last)
            stripped = _MERGED_FOOTER_RE.sub("", last_text).rstrip()
            if stripped != last_text:
                last.text = stripped
                merged += 1
                if not stripped:
                    parent = root.find(f".//{{{_XHTML_NS}}}div[@class='text-content']")
                    if parent is not None:
                        parent.remove(last)
                    nonempty.pop()
            if nonempty and _should_remove_footer(
                page_number=page_number,
                paragraphs=nonempty,
                bookmarks=all_bookmarks,
                identities=identities,
            ):
                parent = root.find(f".//{{{_XHTML_NS}}}div[@class='text-content']")
                if parent is not None:
                    parent.remove(nonempty[-1])
                    removed += 1

        current = root.findall(f".//{{{_XHTML_NS}}}div[@class='text-content']/{{{_XHTML_NS}}}p")
        nonempty_current = [paragraph for paragraph in current if _element_text(paragraph)]
        while len(nonempty_current) > 1 and _is_identity_footer(
            _element_text(nonempty_current[-1]),
            identities=identities,
        ):
            parent = root.find(f".//{{{_XHTML_NS}}}div[@class='text-content']")
            if parent is None:
                break
            parent.remove(nonempty_current[-1])
            nonempty_current.pop()
            removed += 1

        paragraph_entries: list[EpubParagraphEntry] = []
        current_paragraphs = root.findall(
            f".//{{{_XHTML_NS}}}div[@class='text-content']/{{{_XHTML_NS}}}p"
        )
        for index, paragraph in enumerate(current_paragraphs, start=1):
            paragraph_id = f"content-{page_number:06d}-{index:03d}"
            paragraph.set("id", paragraph_id)
            paragraph_entries.append(
                EpubParagraphEntry(
                    paragraph_id=paragraph_id,
                    text=_element_text(paragraph),
                )
            )
        title_element = root.find(f".//{{{_XHTML_NS}}}title")
        if title_element is not None:
            title_element.text = title
        raw_members[path] = _xml_bytes(root)
        pages.append(
            EpubPageEntry(
                source_page_number=page_number,
                page_id=f"section-{page_number:06d}",
                xhtml_path=f"pages/page-{page_number:06d}.xhtml",
                images=(),
                paragraphs=tuple(paragraph_entries),
            )
        )

    raw_members["OEBPS/nav.xhtml"] = _nav_xhtml(
        title=title,
        language=language,
        pages=pages,
        bookmarks=bookmarks,
    ).encode("utf-8")
    _update_package_metadata(
        raw_members,
        title=title,
        author=author,
        language=language,
        omitted_pages=omitted_contents_pages,
    )
    _write_epub(output_epub, raw_members, member_info)

    contract = assert_epub_contract(output_epub)
    navigation = _verify_navigation(
        raw_members=raw_members,
        pages=pages,
        bookmarks=bookmarks,
        title=title,
    )
    residual = _count_residual_footers(
        raw_members=raw_members,
        bookmarks=all_bookmarks,
        identities=identities,
    )
    return RefineReport(
        input_epub=str(input_epub.resolve()),
        output_epub=str(output_epub.resolve()),
        output_sha256=hashlib.sha256(output_epub.read_bytes()).hexdigest().upper(),
        pages=len(pages),
        footer_paragraphs_removed=removed,
        merged_footer_suffixes_removed=merged,
        toc_entries=navigation["entries"],
        printed_contents_entries_omitted=len(selected) - len(bookmarks),
        printed_contents_pages_omitted=len(omitted_contents_pages),
        toc_links_to_content_anchors=navigation["content_links"],
        unresolved_toc_links=navigation["unresolved"],
        non_traditional_toc_labels=navigation["non_traditional"],
        residual_running_footers=residual,
        epub_contract_valid=bool(contract["valid"]),
    )


def _read_epub(
    path: Path,
) -> tuple[dict[str, bytes], dict[str, zipfile.ZipInfo]]:
    with zipfile.ZipFile(path) as archive:
        members = {info.filename: archive.read(info.filename) for info in archive.infolist()}
        info = {item.filename: copy.copy(item) for item in archive.infolist()}
    return members, info


def _source_navigation(
    source_pdf: Path,
    *,
    language: str,
) -> tuple[str, str | None, list[Bookmark]]:
    with pymupdf.open(source_pdf) as document:
        metadata = document.metadata or {}
        raw_title = str(metadata.get("title") or source_pdf.stem)
        raw_author = str(metadata.get("author") or "").strip() or None
        raw_bookmarks = [
            Bookmark(level=int(level), title=str(title).strip(), page_number=int(page))
            for level, title, page in document.get_toc(simple=True)
            if str(title).strip()
        ]
    title = normalize_publication_text(raw_title, language=language)
    author = (
        normalize_publication_text(raw_author, language=language)
        if raw_author is not None
        else None
    )
    if author is None:
        match = re.search(r"\(([^)]+)\)", title)
        if match is not None:
            author = match.group(1).strip()
    return title, author, raw_bookmarks


def _short_title(title: str) -> str:
    return re.split(r"[.\uff08(]", title, maxsplit=1)[0].strip()


def _printed_contents_page_numbers(
    bookmarks: list[Bookmark],
    *,
    language: str,
) -> set[int]:
    normalized = normalize_bookmarks(
        bookmarks,
        language=language,
        omit_printed_contents=False,
    )
    omitted: set[int] = set()
    for index, bookmark in enumerate(normalized):
        if not re.search(r"目錄\s*$", bookmark.title):
            continue
        next_page = next(
            (
                following.page_number
                for following in normalized[index + 1 :]
                if following.page_number > bookmark.page_number
            ),
            bookmark.page_number + 1,
        )
        omitted.update(range(bookmark.page_number, next_page))
    return omitted


def _element_text(element: ET.Element) -> str:
    return "".join(element.itertext()).strip()


def _text_key(text: str) -> str:
    normalized = unicodedata.normalize("NFKC", text).casefold()
    return "".join(character for character in normalized if character.isalnum())


def _active_title(page_number: int, bookmarks: list[Bookmark]) -> str:
    active = [
        bookmark
        for bookmark in bookmarks
        if bookmark.page_number <= page_number and bookmark.level <= 2
    ]
    return active[-1].title if active else ""


def _should_remove_footer(
    *,
    page_number: int,
    paragraphs: list[ET.Element],
    bookmarks: list[Bookmark],
    identities: tuple[str, ...],
) -> bool:
    if len(paragraphs) <= 1:
        return False
    text = _element_text(paragraphs[-1])
    if not text or len(text) > 140:
        return False
    normalized = unicodedata.normalize("NFKC", text)
    if _STANDALONE_PAGE_RE.fullmatch(normalized):
        return True
    # XHTML has no geometry. A number in a sentence or a year in a
    # signature is not evidence of a footer. Require a known running
    # title with a page number when there is no positional evidence.
    active_title = _active_title(page_number, bookmarks)
    return _is_identity_footer(normalized, identities=(*identities, active_title))


def _is_identity_footer(text: str, *, identities: tuple[str, ...]) -> bool:
    key = _text_key(text)
    for name in identities:
        label = _text_key(name)
        if (
            label
            and not label.isdigit()
            and (
                (key.startswith(label) and key[len(label) :].isdecimal())
                or (key.endswith(label) and key[: -len(label)].isdecimal())
            )
        ):
            return True
    return False


def _xml_bytes(root: ET.Element) -> bytes:
    ET.register_namespace("", _XHTML_NS)
    ET.register_namespace("epub", _EPUB_NS)
    return cast(bytes, ET.tostring(root, encoding="utf-8", xml_declaration=True))


def _update_package_metadata(
    raw_members: dict[str, bytes],
    *,
    title: str,
    author: str | None,
    language: str,
    omitted_pages: set[int],
) -> None:
    path = "OEBPS/package.opf"
    root = ET.fromstring(raw_members[path])
    title_element = root.find(f".//{{{_DC_NS}}}title")
    language_element = root.find(f".//{{{_DC_NS}}}language")
    creator_element = root.find(f".//{{{_DC_NS}}}creator")
    if title_element is not None:
        title_element.text = title
    if language_element is not None:
        language_element.text = language
    if creator_element is not None and author:
        creator_element.text = author
    manifest = root.find(f".//{{{_OPF_NS}}}manifest")
    spine = root.find(f".//{{{_OPF_NS}}}spine")
    omitted_ids = {f"section-{page:06d}" for page in omitted_pages}
    if manifest is not None:
        for item in list(manifest):
            if item.get("id") in omitted_ids:
                manifest.remove(item)
    if spine is not None:
        for itemref in list(spine):
            if itemref.get("idref") in omitted_ids:
                spine.remove(itemref)
    ET.register_namespace("", _OPF_NS)
    ET.register_namespace("dc", _DC_NS)
    raw_members[path] = ET.tostring(root, encoding="utf-8", xml_declaration=True)


def _write_epub(
    output_epub: Path,
    members: dict[str, bytes],
    member_info: dict[str, zipfile.ZipInfo],
) -> None:
    output_epub.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(output_epub, mode="w") as archive:
        ordered = ["mimetype", *sorted(name for name in members if name != "mimetype")]
        for name in ordered:
            info = copy.copy(member_info[name])
            if name == "mimetype":
                info.compress_type = zipfile.ZIP_STORED
            archive.writestr(info, members[name])


def _verify_navigation(
    *,
    raw_members: dict[str, bytes],
    pages: list[EpubPageEntry],
    bookmarks: list[Bookmark],
    title: str,
) -> dict[str, int]:
    root = ET.fromstring(raw_members["OEBPS/nav.xhtml"])
    toc = next(
        nav
        for nav in root.findall(f".//{{{_XHTML_NS}}}nav")
        if nav.get(f"{{{_EPUB_NS}}}type") == "toc"
    )
    links = toc.findall(f".//{{{_XHTML_NS}}}a")
    page_by_path = {page.xhtml_path: page for page in pages}
    # With no selected bookmarks the writer emits one title link to the first
    # section. A bookmark on a scan-only page also legitimately targets a section.
    expected = bookmarks or [
        Bookmark(level=1, title=title, page_number=pages[0].source_page_number)
    ]
    unresolved = max(0, len(expected) - len(links))
    label_mismatches = unresolved
    content_links = 0
    for index, link in enumerate(links):
        path, _, fragment = (link.get("href") or "").partition("#")
        page = page_by_path.get(path)
        target = expected[index] if index < len(expected) else None
        if target is None or _element_text(link) != target.title:
            label_mismatches += 1
        if page is None or target is None or page.source_page_number != target.page_number:
            unresolved += 1
        elif not bookmarks or not page.paragraphs:
            if fragment != page.page_id:
                unresolved += 1
        elif any(fragment == paragraph.paragraph_id for paragraph in page.paragraphs):
            content_links += 1
        else:
            unresolved += 1
    return {
        "entries": len(links),
        "content_links": content_links,
        "unresolved": unresolved,
        "non_traditional": label_mismatches,
    }


def _count_residual_footers(
    *,
    raw_members: dict[str, bytes],
    bookmarks: list[Bookmark],
    identities: tuple[str, ...],
) -> int:
    residual = 0
    for path, payload in raw_members.items():
        match = _PAGE_PATH_RE.fullmatch(path)
        if match is None:
            continue
        root = ET.fromstring(payload)
        paragraphs = root.findall(f".//{{{_XHTML_NS}}}div[@class='text-content']/{{{_XHTML_NS}}}p")
        nonempty = [paragraph for paragraph in paragraphs if _element_text(paragraph)]
        if _looks_like_residual_footer(
            page_number=int(match.group(1)),
            paragraphs=nonempty,
            bookmarks=bookmarks,
            identities=identities,
        ):
            residual += 1
    return residual


def _looks_like_residual_footer(
    *,
    page_number: int,
    paragraphs: list[ET.Element],
    bookmarks: list[Bookmark],
    identities: tuple[str, ...],
) -> bool:
    if len(paragraphs) <= 1:
        return False
    text = _element_text(paragraphs[-1])
    if not text or len(text) > 140:
        return False
    del page_number, bookmarks
    return _is_identity_footer(text, identities=identities)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("input_epub", type=Path)
    parser.add_argument("source_pdf", type=Path)
    parser.add_argument("output_epub", type=Path)
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    report = refine_epub(
        input_epub=args.input_epub,
        source_pdf=args.source_pdf,
        output_epub=args.output_epub,
    )
    payload = json.dumps(asdict(report), ensure_ascii=False, indent=2) + "\n"
    if args.report is not None:
        args.report.write_text(payload, encoding="utf-8", newline="\n")
    print(payload, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

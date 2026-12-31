from __future__ import annotations

import difflib
import html
import shutil
import unicodedata
import uuid
import zipfile
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Final

from .models import Bookmark, PageImageAsset, PageText, WordBox
from .util import safe_epub_member, zip_datetime

_XHTML_NS: Final = "http://www.w3.org/1999/xhtml"
_EPUB_NS: Final = "http://www.idpf.org/2007/ops"
_OPF_NS: Final = "http://www.idpf.org/2007/opf"
_DC_NS: Final = "http://purl.org/dc/elements/1.1/"


@dataclass(frozen=True, slots=True)
class EpubImageEntry:
    image_id: str
    image_path: str
    image_media_type: str
    role: str


@dataclass(frozen=True, slots=True)
class EpubParagraphEntry:
    paragraph_id: str
    text: str


@dataclass(frozen=True, slots=True)
class EpubTableEntry:
    """A structured table to render as an XHTML <table>."""

    table_id: str
    caption: str
    header: tuple[str, ...]
    rows: tuple[tuple[str, ...], ...]


@dataclass(frozen=True, slots=True)
class EpubPageEntry:
    source_page_number: int
    page_id: str
    xhtml_path: str
    images: tuple[EpubImageEntry, ...]
    paragraphs: tuple[EpubParagraphEntry, ...]
    tables: tuple[EpubTableEntry, ...] = ()


@dataclass(slots=True)
class _NavNode:
    bookmark: Bookmark
    children: list[_NavNode] = field(default_factory=list)


class EpubBuilder:
    def __init__(
        self,
        root: Path,
        *,
        title: str,
        author: str | None,
        language: str,
        identifier: uuid.UUID,
        modified: datetime,
        page_progression: str,
        image_dpi: int,
    ) -> None:
        self.root = root
        self.oebps = root / "OEBPS"
        self.pages_directory = self.oebps / "pages"
        self.images_directory = self.oebps / "images"
        self.styles_directory = self.oebps / "styles"
        self.title = title
        self.author = author
        self.language = language
        self.identifier = identifier
        self.modified = modified
        self.page_progression = page_progression
        self.image_dpi = image_dpi
        self.pages: list[EpubPageEntry] = []
        self._prepare()

    def _prepare(self) -> None:
        (self.root / "META-INF").mkdir(parents=True, exist_ok=True)
        self.pages_directory.mkdir(parents=True, exist_ok=True)
        self.images_directory.mkdir(parents=True, exist_ok=True)
        self.styles_directory.mkdir(parents=True, exist_ok=True)
        (self.root / "mimetype").write_bytes(b"application/epub+zip")
        (self.root / "META-INF" / "container.xml").write_text(
            """<?xml version="1.0" encoding="UTF-8"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <rootfiles>
    <rootfile full-path="OEBPS/package.opf" media-type="application/oebps-package+xml"/>
  </rootfiles>
</container>
""",
            encoding="utf-8",
            newline="\n",
        )
        (self.styles_directory / "page.css").write_text(_PAGE_CSS, encoding="utf-8", newline="\n")

    def add_page(
        self,
        *,
        page_number: int,
        width_points: float,
        height_points: float,
        images: tuple[PageImageAsset, ...],
        page_text: PageText,
        tables: tuple[EpubTableEntry, ...] = (),
    ) -> EpubPageEntry:
        del width_points, height_points
        page_id = f"section-{page_number:06d}"
        xhtml_path = f"pages/page-{page_number:06d}.xhtml"
        image_entries = tuple(
            EpubImageEntry(
                image_id=f"img-{page_number:06d}-{index:02d}",
                image_path=f"images/{image.path.name}",
                image_media_type=image.media_type,
                role=image.role,
            )
            for index, image in enumerate(images, start=1)
        )
        paragraph_entries = tuple(
            EpubParagraphEntry(
                paragraph_id=f"content-{page_number:06d}-{index:03d}",
                text=paragraph,
            )
            for index, paragraph in enumerate(_text_paragraphs(page_text), start=1)
            if paragraph.strip()
        )
        entry = EpubPageEntry(
            source_page_number=page_number,
            page_id=page_id,
            xhtml_path=xhtml_path,
            images=image_entries,
            paragraphs=paragraph_entries,
            tables=tables,
        )
        xhtml = _page_xhtml(
            entry=entry,
            images=images,
            page_text=page_text,
            language=self.language,
            publication_title=self.title,
        )
        (self.oebps / xhtml_path).write_text(xhtml, encoding="utf-8", newline="\n")
        self.pages.append(entry)
        return entry

    def finalize(self, bookmarks: list[Bookmark]) -> None:
        if not self.pages:
            raise ValueError("cannot finalize an EPUB without pages")
        (self.oebps / "nav.xhtml").write_text(
            _nav_xhtml(
                title=self.title,
                language=self.language,
                pages=self.pages,
                bookmarks=bookmarks,
            ),
            encoding="utf-8",
            newline="\n",
        )
        (self.oebps / "package.opf").write_text(
            _package_opf(
                title=self.title,
                author=self.author,
                language=self.language,
                identifier=self.identifier,
                modified=self.modified,
                page_progression=self.page_progression,
                pages=self.pages,
            ),
            encoding="utf-8",
            newline="\n",
        )

    def package(self, destination: Path) -> None:
        timestamp = zip_datetime(self.modified)
        files = sorted(
            (path for path in self.root.rglob("*") if path.is_file() and path.name != "mimetype"),
            key=lambda path: path.relative_to(self.root).as_posix(),
        )
        with zipfile.ZipFile(
            destination,
            mode="w",
            compression=zipfile.ZIP_DEFLATED,
            compresslevel=9,
            strict_timestamps=False,
        ) as archive:
            mimetype_info = _zip_info("mimetype", timestamp, zipfile.ZIP_STORED)
            archive.writestr(mimetype_info, b"application/epub+zip")
            for path in files:
                name = path.relative_to(self.root).as_posix()
                safe_epub_member(name)
                info = _zip_info(name, timestamp, zipfile.ZIP_DEFLATED)
                with path.open("rb") as source, archive.open(info, mode="w") as target:
                    shutil.copyfileobj(source, target, length=1024 * 1024)


def _zip_info(
    name: str,
    timestamp: tuple[int, int, int, int, int, int],
    compression: int,
) -> zipfile.ZipInfo:
    info = zipfile.ZipInfo(filename=name, date_time=timestamp)
    info.compress_type = compression
    info.create_system = 3
    info.external_attr = (0o100644 & 0xFFFF) << 16
    info.flag_bits |= 0x800
    return info


def _page_xhtml(
    *,
    entry: EpubPageEntry,
    images: tuple[PageImageAsset, ...],
    page_text: PageText,
    language: str,
    publication_title: str,
) -> str:
    source = html.escape(page_text.source, quote=True)
    figures = "\n".join(_figure_xhtml(image) for image in images)
    paragraphs = "\n".join(
        f'        <p id="{paragraph.paragraph_id}">{html.escape(paragraph.text)}</p>'
        for paragraph in entry.paragraphs
    )
    tables = "\n".join(_table_xhtml(table) for table in entry.tables)
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE html>
<html
  xmlns="{_XHTML_NS}"
  xmlns:epub="{_EPUB_NS}"
  xml:lang="{html.escape(language, quote=True)}"
  lang="{html.escape(language, quote=True)}">
  <head>
    <meta charset="UTF-8"/>
    <title>{html.escape(publication_title)}</title>
    <link rel="stylesheet" type="text/css" href="../styles/page.css"/>
  </head>
  <body>
    <section
      id="{entry.page_id}"
      class="page"
      aria-label="{html.escape(publication_title, quote=True)}">
{figures}
      <div class="text-content" data-source="{source}">
{paragraphs}
{tables}
      </div>
    </section>
  </body>
</html>
"""


def _figure_xhtml(image: PageImageAsset) -> str:
    role_class = html.escape(image.role, quote=True)
    if image.role == "cover":
        alt = "Book cover"
    elif image.role == "fallback":
        alt = "Scanned content; no usable text was recovered"
    else:
        alt = "Illustration"
    return (
        f'      <figure class="{role_class}">\n'
        f'        <img src="{html.escape(image.href, quote=True)}" '
        f'alt="{html.escape(alt, quote=True)}"/>\n'
        "      </figure>"
    )


def _table_xhtml(table: EpubTableEntry) -> str:
    caption = (
        f"        <caption>{html.escape(table.caption)}</caption>\n"
        if table.caption.strip()
        else ""
    )
    header_cells = "\n".join(f"          <th>{html.escape(cell)}</th>" for cell in table.header)
    header = (
        f"        <thead>\n          <tr>\n{header_cells}\n          </tr>\n        </thead>\n"
        if table.header
        else ""
    )
    body_rows = []
    for row in table.rows:
        cells = "\n".join(f"          <td>{html.escape(cell)}</td>" for cell in row)
        body_rows.append(f"          <tr>\n{cells}\n          </tr>")
    body = f"        <tbody>\n{''.join(body_rows)}\n        </tbody>" if body_rows else ""
    return (
        f'        <table id="{html.escape(table.table_id, quote=True)}">\n'
        f"{caption}{header}{body}\n"
        "        </table>"
    )


def _text_paragraphs(page_text: PageText) -> list[str]:
    if not page_text.words:
        return [line.strip() for line in page_text.text.splitlines() if line.strip()]
    blocks: dict[int, list[WordBox]] = defaultdict(list)
    for word in page_text.words:
        if word.text.strip():
            blocks[word.block].append(word)
    # Vertical TSV and segmented OCR already carry reading order. A top-edge
    # sort interleaves columns even on scans skewed by just a few pixels.
    ordered_blocks = (
        list(blocks.values())
        if page_text.vertical_order
        else sorted(
            blocks.values(),
            key=lambda words: (
                min(word.y0 for word in words),
                min(word.x0 for word in words),
                min(word.order for word in words),
            ),
        )
    )
    paragraphs: list[str] = []
    for block_words in ordered_blocks:
        lines: dict[int, list[WordBox]] = defaultdict(list)
        for word in block_words:
            lines[word.line].append(word)
        ordered_lines = (
            list(lines.values())
            if page_text.vertical_order
            else sorted(
                lines.values(),
                key=lambda words: (
                    min(word.y0 for word in words),
                    min(word.x0 for word in words),
                    min(word.order for word in words),
                ),
            )
        )
        line_texts = [
            _join_tokens(
                [
                    word.text.strip()
                    for word in sorted(
                        words,
                        key=lambda item: (item.order, item.x0, item.y0),
                    )
                    if word.text.strip()
                ]
            )
            for words in ordered_lines
        ]
        paragraph = _join_lines([line for line in line_texts if line])
        if paragraph:
            paragraphs.append(paragraph)
    return paragraphs


def _join_tokens(tokens: list[str]) -> str:
    result = ""
    for token in tokens:
        if not result:
            result = token
        elif _needs_space(result[-1], token[0]):
            result += " " + token
        else:
            result += token
    return result


def _join_lines(lines: list[str]) -> str:
    result = ""
    for line in lines:
        if not result:
            result = line
        elif result.endswith("-") and line[0].islower():
            result = result[:-1] + line
        elif _needs_space(result[-1], line[0]):
            result += " " + line
        else:
            result += line
    return result


def _needs_space(left: str, right: str) -> bool:
    no_space_before = set(
        ",.;:!?)]}"
        "\u3001\u3002\uff0c\uff0e\uff1a\uff1b\uff01\uff1f"
        "\u3009\u300b\u300d\u300f\u3011\u3015\u3017\u3019\u301b"
    )
    no_space_after = set("([{<\u3008\u300a\u300c\u300e\u3010\u3014\u3016\u3018\u301a")
    if right in no_space_before or left in no_space_after:
        return False
    return not (_is_cjk(left) or _is_cjk(right))


def _is_cjk(character: str) -> bool:
    return (
        "\u3400" <= character <= "\u9fff"
        or "\uf900" <= character <= "\ufaff"
        or "\u3040" <= character <= "\u30ff"
    )


def _package_opf(
    *,
    title: str,
    author: str | None,
    language: str,
    identifier: uuid.UUID,
    modified: datetime,
    page_progression: str,
    pages: list[EpubPageEntry],
) -> str:
    creator = (
        f"    <dc:creator>{html.escape(author)}</dc:creator>\n" if author and author.strip() else ""
    )
    manifest_lines = [
        '    <item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>',
        '    <item id="style" href="styles/page.css" media-type="text/css"/>',
    ]
    cover_declared = False
    for page in pages:
        for image in page.images:
            image_properties = ""
            if image.role == "cover" and not cover_declared:
                image_properties = ' properties="cover-image"'
                cover_declared = True
            image_href = html.escape(image.image_path, quote=True)
            manifest_lines.append(
                f'    <item id="{image.image_id}" href="{image_href}" '
                f'media-type="{image.image_media_type}"{image_properties}/>'
            )
        page_href = html.escape(page.xhtml_path, quote=True)
        manifest_lines.append(
            f'    <item id="{page.page_id}" href="{page_href}" media-type="application/xhtml+xml"/>'
        )
    spine_direction = (
        f' page-progression-direction="{page_progression}"'
        if page_progression in {"ltr", "rtl"}
        else ""
    )
    spine_lines = [f'    <itemref idref="{page.page_id}" linear="yes"/>' for page in pages]
    modified_value = modified.strftime("%Y-%m-%dT%H:%M:%SZ")
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<package
  xmlns="{_OPF_NS}"
  version="3.0"
  unique-identifier="pub-id"
  prefix="rendition: http://www.idpf.org/vocab/rendition/# schema: http://schema.org/">
  <metadata xmlns:dc="{_DC_NS}">
    <dc:identifier id="pub-id">urn:uuid:{identifier}</dc:identifier>
    <dc:title>{html.escape(title)}</dc:title>
{creator}    <dc:language>{html.escape(language)}</dc:language>
    <meta property="dcterms:modified">{modified_value}</meta>
    <meta property="rendition:layout">reflowable</meta>
    <meta property="rendition:orientation">auto</meta>
    <meta property="rendition:spread">auto</meta>
    <meta property="rendition:flow">auto</meta>
    <meta property="schema:accessMode">visual</meta>
    <meta property="schema:accessMode">textual</meta>
    <meta property="schema:accessModeSufficient">visual,textual</meta>
    <meta property="schema:accessibilityFeature">readingOrder</meta>
    <meta property="schema:accessibilitySummary">
      Body content is stored as reflowable, selectable text. The publication retains the
      cover, independently placed illustrations, and a page image only when no usable text
      could be recovered. OCR text may contain recognition errors.
    </meta>
  </metadata>
  <manifest>
{chr(10).join(manifest_lines)}
  </manifest>
  <spine{spine_direction}>
{chr(10).join(spine_lines)}
  </spine>
</package>
"""


def _nav_xhtml(
    *,
    title: str,
    language: str,
    pages: list[EpubPageEntry],
    bookmarks: list[Bookmark],
) -> str:
    page_by_number = {page.source_page_number: page for page in pages}
    selected_bookmarks = [
        bookmark for bookmark in bookmarks if bookmark.page_number in page_by_number
    ]
    toc_items = _bookmark_list(selected_bookmarks, page_by_number)
    if not toc_items:
        first = pages[0]
        toc_items = (
            f'<ol><li><a href="{first.xhtml_path}#{first.page_id}">'
            f"{html.escape(title)}</a></li></ol>"
        )
    first = pages[0]
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE html>
<html
  xmlns="{_XHTML_NS}"
  xmlns:epub="{_EPUB_NS}"
  xml:lang="{html.escape(language, quote=True)}"
  lang="{html.escape(language, quote=True)}">
  <head>
    <meta charset="UTF-8"/>
    <title>{html.escape(title)} - Navigation</title>
  </head>
  <body>
    <nav epub:type="toc" id="toc">
      <h1>{html.escape(title)}</h1>
      {toc_items}
    </nav>
    <nav epub:type="landmarks" id="landmarks" hidden="hidden">
      <h2>Landmarks</h2>
      <ol><li><a epub:type="bodymatter"
        href="{first.xhtml_path}#{first.page_id}">Start</a></li></ol>
    </nav>
  </body>
</html>
"""


def _bookmark_list(bookmarks: list[Bookmark], page_by_number: dict[int, EpubPageEntry]) -> str:
    roots = _bookmark_tree(bookmarks)
    if not roots:
        return ""

    def render(nodes: list[_NavNode]) -> str:
        items: list[str] = []
        for node in nodes:
            page = page_by_number[node.bookmark.page_number]
            fragment = _bookmark_fragment(node.bookmark, page)
            link = f'<a href="{page.xhtml_path}#{fragment}">{html.escape(node.bookmark.title)}</a>'
            children = render(node.children) if node.children else ""
            items.append(f"<li>{link}{children}</li>")
        return "<ol>" + "".join(items) + "</ol>"

    return render(roots)


def _bookmark_fragment(bookmark: Bookmark, page: EpubPageEntry) -> str:
    if not page.paragraphs:
        return page.page_id
    ranked = [
        (_title_similarity(bookmark.title, paragraph.text), -index, paragraph.paragraph_id)
        for index, paragraph in enumerate(page.paragraphs)
    ]
    return max(ranked)[2]


def _title_similarity(left: str, right: str) -> float:
    normalized_left = _navigation_text_key(left)
    normalized_right = _navigation_text_key(right)
    if not normalized_left or not normalized_right:
        return 0.0
    score = difflib.SequenceMatcher(None, normalized_left, normalized_right).ratio()
    if normalized_left in normalized_right or normalized_right in normalized_left:
        containment = min(len(normalized_left), len(normalized_right)) / max(
            len(normalized_left),
            len(normalized_right),
        )
        score = max(score, min(1.0, containment + 0.2))
    return score


def _navigation_text_key(text: str) -> str:
    normalized = unicodedata.normalize("NFKC", text).casefold()
    return "".join(character for character in normalized if character.isalnum())


def _bookmark_tree(bookmarks: list[Bookmark]) -> list[_NavNode]:
    roots: list[_NavNode] = []
    stack: list[tuple[int, _NavNode]] = []
    for bookmark in bookmarks:
        requested_level = max(1, bookmark.level)
        level = 1 if not stack else min(requested_level, stack[-1][0] + 1)
        while stack and stack[-1][0] >= level:
            stack.pop()
        node = _NavNode(bookmark=bookmark)
        if stack:
            stack[-1][1].children.append(node)
        else:
            roots.append(node)
        stack.append((level, node))
    return roots


_PAGE_CSS = """@charset "UTF-8";
html {
  background: #ffffff;
  color: #111111;
}
body {
  margin: 0;
  padding: 1rem;
  font-family: serif;
  line-height: 1.65;
}
.page {
  display: block;
  margin: 0 auto;
  max-width: 42rem;
}
.text-content {
  user-select: text;
  -webkit-user-select: text;
}
.text-content p {
  margin: 0 0 0.75em;
  text-indent: 2em;
  orphans: 2;
  widows: 2;
}
figure {
  break-inside: avoid;
  margin: 1em auto;
  text-align: center;
}
figure img {
  display: block;
  width: auto;
  height: auto;
  max-width: 100%;
  max-height: 90vh;
  margin: 0 auto;
}
.text-content table {
  border-collapse: collapse;
  margin: 1em 0;
  break-inside: avoid;
  width: 100%;
}
.text-content table caption {
  caption-side: top;
  font-size: 0.92em;
  margin-bottom: 0.4em;
}
.text-content th,
.text-content td {
  border: 1px solid #bbb;
  padding: 0.35em 0.5em;
  text-align: start;
  vertical-align: top;
}
.text-content th {
  background: #f2f2f2;
  font-weight: 600;
}
figure.cover {
  break-after: page;
  margin: 0;
}
figure.fallback {
  break-before: page;
  break-after: page;
}
"""

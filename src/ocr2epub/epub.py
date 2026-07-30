from __future__ import annotations

import html
import math
import shutil
import uuid
import zipfile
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
class EpubPageEntry:
    source_page_number: int
    page_id: str
    xhtml_path: str
    width_points: float
    height_points: float
    viewport_width: int
    viewport_height: int
    image_id: str
    image_path: str
    image_media_type: str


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
        image: PageImageAsset,
        page_text: PageText,
    ) -> EpubPageEntry:
        if image.strategy == "rendered" and _covers_page(
            image.page_bbox,
            width_points=width_points,
            height_points=height_points,
        ):
            viewport_width = image.pixel_width
            viewport_height = image.pixel_height
        else:
            viewport_width = max(1, round(width_points * self.image_dpi / 72.0))
            viewport_height = max(1, round(height_points * self.image_dpi / 72.0))
        page_id = f"page-{page_number:06d}"
        image_id = f"img-{page_number:06d}"
        xhtml_path = f"pages/{page_id}.xhtml"
        image_path = f"images/{image.path.name}"
        entry = EpubPageEntry(
            source_page_number=page_number,
            page_id=page_id,
            xhtml_path=xhtml_path,
            width_points=width_points,
            height_points=height_points,
            viewport_width=viewport_width,
            viewport_height=viewport_height,
            image_id=image_id,
            image_path=image_path,
            image_media_type=image.media_type,
        )
        xhtml = _page_xhtml(
            entry=entry,
            image=image,
            page_text=page_text,
            language=self.language,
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
    image: PageImageAsset,
    page_text: PageText,
    language: str,
) -> str:
    sx = entry.viewport_width / max(entry.width_points, 1e-6)
    sy = entry.viewport_height / max(entry.height_points, 1e-6)
    image_bbox = image.page_bbox
    ix = _number(image_bbox[0] * sx)
    iy = _number(image_bbox[1] * sy)
    iw = _number(max(0.0, image_bbox[2] - image_bbox[0]) * sx)
    ih = _number(max(0.0, image_bbox[3] - image_bbox[1]) * sy)
    spans = "\n".join(
        _word_span(word, sx=sx, sy=sy, viewport=(entry.viewport_width, entry.viewport_height))
        for word in page_text.words
        if word.text.strip()
    )
    title = f"Page {entry.source_page_number}"
    source = html.escape(page_text.source, quote=True)
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE html>
<html
  xmlns="{_XHTML_NS}"
  xmlns:epub="{_EPUB_NS}"
  xmlns:svg="http://www.w3.org/2000/svg"
  xml:lang="{html.escape(language, quote=True)}"
  lang="{html.escape(language, quote=True)}">
  <head>
    <meta charset="UTF-8"/>
    <meta name="viewport" content="width={entry.viewport_width},height={entry.viewport_height}"/>
    <title>{html.escape(title)}</title>
    <link rel="stylesheet" type="text/css" href="../styles/page.css"/>
  </head>
  <body>
    <section
      id="{entry.page_id}"
      class="page"
      epub:type="pagebreak"
      title="{entry.source_page_number}"
      aria-label="{html.escape(title, quote=True)}"
      data-pdf-page="{entry.source_page_number}"
      style="width:{entry.viewport_width}px;height:{entry.viewport_height}px">
      <svg:svg
        class="page-art"
        viewBox="0 0 {entry.viewport_width} {entry.viewport_height}"
        width="{entry.viewport_width}"
        height="{entry.viewport_height}"
        aria-hidden="true"
        focusable="false">
        <svg:rect
          x="0"
          y="0"
          width="{entry.viewport_width}"
          height="{entry.viewport_height}"
          fill="#ffffff"/>
        <svg:image
          href="{html.escape(image.href, quote=True)}"
          x="{ix}"
          y="{iy}"
          width="{iw}"
          height="{ih}"
          preserveAspectRatio="none"/>
      </svg:svg>
      <div class="text-layer" data-source="{source}" aria-label="Searchable text layer">
{spans}
      </div>
    </section>
  </body>
</html>
"""


def _word_span(
    word: WordBox,
    *,
    sx: float,
    sy: float,
    viewport: tuple[int, int],
) -> str:
    viewport_width, viewport_height = viewport
    x = min(max(word.x0 * sx, 0.0), max(float(viewport_width) - 0.5, 0.0))
    y = min(max(word.y0 * sy, 0.0), max(float(viewport_height) - 0.5, 0.0))
    width = min(max(word.width * sx, 0.5), max(float(viewport_width) - x, 0.5))
    height = min(max(word.height * sy, 0.5), max(float(viewport_height) - y, 0.5))
    font_size = max(1.0, height * 0.90)
    visible_characters = [char for char in word.text if not char.isspace()]
    vertical = (
        height > width * 2.2
        and bool(visible_characters)
        and all(_is_cjk(char) for char in visible_characters)
    )
    classes = "ocr-word vertical" if vertical else "ocr-word"
    confidence = ""
    if word.confidence is not None and math.isfinite(word.confidence):
        confidence = f' data-confidence="{_number(word.confidence)}"'
    style = (
        f"left:{_number(x)}px;top:{_number(y)}px;width:{_number(width)}px;"
        f"height:{_number(height)}px;font-size:{_number(font_size)}px"
    )
    return (
        f'        <span class="{classes}" style="{style}"{confidence}>'
        f"{html.escape(word.text)}</span>"
    )


def _is_cjk(character: str) -> bool:
    return "\u3400" <= character <= "\u9fff" or "\uf900" <= character <= "\ufaff"


def _covers_page(
    bbox: tuple[float, float, float, float],
    *,
    width_points: float,
    height_points: float,
) -> bool:
    tolerance = 0.01
    return (
        abs(bbox[0]) <= tolerance
        and abs(bbox[1]) <= tolerance
        and abs(bbox[2] - width_points) <= tolerance
        and abs(bbox[3] - height_points) <= tolerance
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
    for index, page in enumerate(pages):
        image_properties = ' properties="cover-image"' if index == 0 else ""
        image_href = html.escape(page.image_path, quote=True)
        manifest_lines.append(
            f'    <item id="{page.image_id}" href="{image_href}" '
            f'media-type="{page.image_media_type}"{image_properties}/>'
        )
        page_href = html.escape(page.xhtml_path, quote=True)
        manifest_lines.append(
            f'    <item id="{page.page_id}" href="{page_href}" '
            'media-type="application/xhtml+xml" properties="svg"/>'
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
    <meta property="rendition:layout">pre-paginated</meta>
    <meta property="rendition:orientation">auto</meta>
    <meta property="rendition:spread">auto</meta>
    <meta property="rendition:flow">paginated</meta>
    <meta property="schema:accessMode">visual</meta>
    <meta property="schema:accessMode">textual</meta>
    <meta property="schema:accessModeSufficient">visual,textual</meta>
    <meta property="schema:accessibilityFeature">pageNavigation</meta>
    <meta property="schema:accessibilityFeature">readingOrder</meta>
    <meta property="schema:accessibilitySummary">
      Each fixed-layout page preserves the original page as an image and provides a
      coordinate-aligned searchable text layer. OCR text may contain recognition errors, and
      illustrations do not have individual alternative descriptions.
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
        toc_items = f'<ol><li><a href="{first.xhtml_path}">{html.escape(title)}</a></li></ol>'
    page_items = "\n".join(
        f'        <li><a href="{page.xhtml_path}">{page.source_page_number}</a></li>'
        for page in pages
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
    <nav epub:type="page-list" id="page-list" hidden="hidden">
      <h2>Pages</h2>
      <ol>
{page_items}
      </ol>
    </nav>
    <nav epub:type="landmarks" id="landmarks" hidden="hidden">
      <h2>Landmarks</h2>
      <ol><li><a epub:type="bodymatter" href="{first.xhtml_path}">Start</a></li></ol>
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
            link = f'<a href="{page.xhtml_path}">{html.escape(node.bookmark.title)}</a>'
            children = render(node.children) if node.children else ""
            items.append(f"<li>{link}{children}</li>")
        return "<ol>" + "".join(items) + "</ol>"

    return render(roots)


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


def _number(value: float) -> str:
    if abs(value) < 0.0005:
        value = 0.0
    return f"{value:.3f}".rstrip("0").rstrip(".")


_PAGE_CSS = """@charset "UTF-8";
html, body {
  margin: 0;
  padding: 0;
  width: 100%;
  height: 100%;
  overflow: hidden;
  background: #ffffff;
}
body {
  display: flex;
  align-items: flex-start;
  justify-content: center;
}
.page {
  position: relative;
  display: block;
  margin: 0;
  padding: 0;
  overflow: hidden;
  background: #ffffff;
}
.page-art,
.text-layer {
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
  margin: 0;
  padding: 0;
}
.page-art {
  z-index: 0;
}
.text-layer {
  z-index: 1;
  overflow: hidden;
  pointer-events: auto;
  user-select: text;
  -webkit-user-select: text;
}
.ocr-word {
  position: absolute;
  display: block;
  margin: 0;
  padding: 0;
  overflow: hidden;
  white-space: pre;
  line-height: 1;
  font-family: serif;
  font-weight: 400;
  color: rgba(0, 0, 0, 0.001);
  text-shadow: none;
  transform-origin: 0 0;
}
.ocr-word.vertical {
  writing-mode: vertical-rl;
  text-orientation: upright;
}
.ocr-word::selection {
  color: transparent;
  background: rgba(65, 105, 225, 0.35);
}
"""

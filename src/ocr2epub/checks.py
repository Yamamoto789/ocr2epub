from __future__ import annotations

import posixpath
import re
import stat
import zipfile
from collections.abc import Callable
from io import BytesIO
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import unquote, urlsplit

from defusedxml import ElementTree as ET
from PIL import Image

from .errors import EPUBContractError
from .util import safe_epub_member

_CONTAINER_NS = "urn:oasis:names:tc:opendocument:xmlns:container"
_OPF_NS = "http://www.idpf.org/2007/opf"
_DC_NS = "http://purl.org/dc/elements/1.1/"
_XHTML_NS = "http://www.w3.org/1999/xhtml"
_EPUB_NS = "http://www.idpf.org/2007/ops"
_MODIFIED_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
_ALLOWED_COMPRESSION = {zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED}


def check_epub(path: Path) -> dict[str, Any]:
    errors: list[str] = []
    warnings: list[str] = []
    stats: dict[str, Any] = {}
    if not path.is_file():
        return _result([f"EPUB does not exist: {path}"], warnings, stats)
    try:
        archive = zipfile.ZipFile(path)
    except (OSError, zipfile.BadZipFile) as exc:
        return _result([f"not a readable ZIP/EPUB: {exc}"], warnings, stats)

    with archive:
        infos = archive.infolist()
        names = [info.filename for info in infos]
        name_set = set(names)
        stats["zip_members"] = len(infos)
        stats["compressed_bytes"] = path.stat().st_size
        stats["uncompressed_bytes"] = sum(info.file_size for info in infos)
        if not infos:
            return _result(["EPUB ZIP is empty"], warnings, stats)

        _check_zip_contract(archive, infos, names, errors)
        if "META-INF/container.xml" not in name_set:
            errors.append("META-INF/container.xml is missing")
            return _result(errors, warnings, stats)
        container = _read_xml(
            archive,
            "META-INF/container.xml",
            errors,
            maximum_bytes=1024 * 1024,
            label="container.xml",
        )
        if container is None:
            return _result(errors, warnings, stats)
        rootfile = container.find(f".//{{{_CONTAINER_NS}}}rootfile")
        if rootfile is None or not rootfile.get("full-path"):
            errors.append("container.xml has no rootfile full-path")
            return _result(errors, warnings, stats)
        opf_path = rootfile.get("full-path", "")
        try:
            safe_epub_member(opf_path)
        except Exception as exc:
            errors.append(str(exc))
            return _result(errors, warnings, stats)
        if rootfile.get("media-type") != "application/oebps-package+xml":
            errors.append("container rootfile media-type is invalid")
        if opf_path not in name_set:
            errors.append(f"package document is missing: {opf_path}")
            return _result(errors, warnings, stats)

        opf = _read_xml(
            archive,
            opf_path,
            errors,
            maximum_bytes=4 * 1024 * 1024,
            label="package document",
        )
        if opf is None:
            return _result(errors, warnings, stats)
        if opf.tag != f"{{{_OPF_NS}}}package":
            errors.append("package document root is not an OPF package element")
        if opf.get("version") != "3.0":
            errors.append("package version must be 3.0")
        metadata = opf.find(f"{{{_OPF_NS}}}metadata")
        manifest = opf.find(f"{{{_OPF_NS}}}manifest")
        spine = opf.find(f"{{{_OPF_NS}}}spine")
        if metadata is None or manifest is None or spine is None:
            errors.append("package must contain metadata, manifest, and spine")
            return _result(errors, warnings, stats)
        _check_duplicate_ids(opf, "package document", errors)
        _check_metadata(opf, metadata, errors)

        opf_directory = PurePosixPath(opf_path).parent
        manifest_by_id: dict[str, dict[str, str]] = {}
        manifest_by_path: dict[str, dict[str, str]] = {}
        nav_items: list[dict[str, str]] = []
        for item in manifest.findall(f"{{{_OPF_NS}}}item"):
            item_id = item.get("id") or ""
            href = item.get("href") or ""
            media_type = item.get("media-type") or ""
            if not item_id or not href or not media_type:
                errors.append("manifest item is missing id, href, or media-type")
                continue
            resolved = _resolve_member(
                opf_directory,
                href,
                errors,
                allow_fragment=False,
                allow_query=False,
            )
            if resolved is None:
                continue
            if resolved not in name_set:
                errors.append(f"manifest resource is missing: {resolved}")
            if item_id in manifest_by_id:
                errors.append(f"duplicate manifest id: {item_id}")
            if resolved in manifest_by_path:
                errors.append(f"duplicate manifest href resolves to: {resolved}")
            record = {
                "id": item_id,
                "href": href,
                "path": resolved,
                "media_type": media_type,
                "properties": item.get("properties") or "",
            }
            manifest_by_id[item_id] = record
            manifest_by_path[resolved] = record
            _check_media_type_extension(resolved, media_type, errors)
            if "nav" in record["properties"].split():
                nav_items.append(record)
        if len(nav_items) != 1:
            errors.append("manifest must contain exactly one nav item")

        progression = spine.get("page-progression-direction")
        if progression not in {None, "ltr", "rtl", "default"}:
            errors.append("spine page-progression-direction is invalid")
        spine_ids: list[str] = []
        for itemref in spine.findall(f"{{{_OPF_NS}}}itemref"):
            idref = itemref.get("idref") or ""
            if not idref or idref not in manifest_by_id:
                errors.append(f"spine references unknown manifest id: {idref}")
                continue
            if idref in spine_ids:
                errors.append(f"spine contains duplicate idref: {idref}")
            spine_ids.append(idref)
        stats["spine_items"] = len(spine_ids)
        if not spine_ids:
            errors.append("spine is empty")

        page_paths: set[str] = set()
        image_references: set[str] = set()
        stylesheet_references: set[str] = set()
        for idref in spine_ids:
            item = manifest_by_id[idref]
            if item["media_type"] != "application/xhtml+xml":
                errors.append(f"spine item is not XHTML: {item['path']}")
                continue
            page_paths.add(item["path"])
            _check_page_document(
                archive,
                item["path"],
                names=name_set,
                manifest_by_path=manifest_by_path,
                errors=errors,
                warnings=warnings,
                image_references=image_references,
                stylesheet_references=stylesheet_references,
                span_counter=lambda amount: _increment(stats, "text_characters", amount),
            )
        stats["page_documents"] = len(page_paths)
        stats["text_characters"] = int(stats.get("text_characters", 0))

        if nav_items:
            nav = nav_items[0]
            if nav["media_type"] != "application/xhtml+xml":
                errors.append("nav item media-type must be application/xhtml+xml")
            _check_nav_document(archive, nav["path"], name_set, errors)

        oebps_prefix = f"{opf_directory.as_posix()}/" if str(opf_directory) != "." else ""
        packaged_resources = {
            name
            for name in names
            if name.startswith(oebps_prefix) and name != opf_path and not name.endswith("/")
        }
        unmanifested = sorted(packaged_resources - set(manifest_by_path))
        if unmanifested:
            errors.append("unmanifested package resources: " + ", ".join(unmanifested[:20]))
        for referenced in sorted(image_references):
            image_record = manifest_by_path.get(referenced)
            if image_record is None:
                errors.append(f"referenced image is not in the manifest: {referenced}")
            elif image_record["media_type"] not in {"image/jpeg", "image/png"}:
                errors.append(f"page image has unsupported media type: {referenced}")
            else:
                _check_image_resource(
                    archive,
                    referenced,
                    expected_media_type=image_record["media_type"],
                    errors=errors,
                )
        for referenced in sorted(stylesheet_references):
            stylesheet_record = manifest_by_path.get(referenced)
            if stylesheet_record is None:
                errors.append(f"referenced stylesheet is not in the manifest: {referenced}")
            elif stylesheet_record["media_type"] != "text/css":
                errors.append(f"stylesheet has incorrect media type: {referenced}")
        if not stylesheet_references:
            errors.append("reflowable pages do not reference a packaged stylesheet")
        for referenced in sorted(stylesheet_references):
            _check_stylesheet(archive, referenced, errors)

        referenced_resources = (
            page_paths
            | image_references
            | stylesheet_references
            | {item["path"] for item in nav_items}
        )
        unreferenced_manifest = sorted(set(manifest_by_path) - referenced_resources)
        if unreferenced_manifest:
            warnings.append(
                "manifest resources are not referenced by the generated reading system: "
                + ", ".join(unreferenced_manifest[:20])
            )

        bad_member = archive.testzip()
        if bad_member is not None:
            errors.append(f"ZIP CRC check failed for member: {bad_member}")
        stats["manifest_items"] = len(manifest_by_id)
        stats["referenced_images"] = len(image_references)
        stats["referenced_stylesheets"] = len(stylesheet_references)
    return _result(errors, warnings, stats)


def assert_epub_contract(path: Path) -> dict[str, Any]:
    report = check_epub(path)
    if not report["valid"]:
        raise EPUBContractError("EPUB contract failed: " + "; ".join(report["errors"]))
    return report


def _check_zip_contract(
    archive: zipfile.ZipFile,
    infos: list[zipfile.ZipInfo],
    names: list[str],
    errors: list[str],
) -> None:
    if names[0] != "mimetype":
        errors.append("mimetype is not the first ZIP member")
    else:
        first = infos[0]
        if first.header_offset != 0:
            errors.append("mimetype local ZIP header must begin at byte zero")
        if first.compress_type != zipfile.ZIP_STORED:
            errors.append("mimetype must be stored without compression")
        if first.extra:
            errors.append("mimetype ZIP entry must not contain an extra field")
        if archive.read(first) != b"application/epub+zip":
            errors.append("mimetype content is not application/epub+zip")
    if len(names) != len(set(names)):
        errors.append("EPUB contains duplicate ZIP member names")
    uncompressed = 0
    for info in infos:
        try:
            safe_epub_member(info.filename)
        except Exception as exc:
            errors.append(str(exc))
        if info.flag_bits & 0x1:
            errors.append(f"encrypted ZIP member is not allowed: {info.filename}")
        if info.compress_type not in _ALLOWED_COMPRESSION:
            errors.append(f"unsupported ZIP compression method: {info.filename}")
        mode = (info.external_attr >> 16) & 0xFFFF
        if stat.S_ISLNK(mode):
            errors.append(f"symlink ZIP member is not allowed: {info.filename}")
        if info.file_size > 2 * 1024 * 1024 * 1024:
            errors.append(f"ZIP member exceeds 2 GiB safety limit: {info.filename}")
        uncompressed += info.file_size
        if (
            info.file_size > 64 * 1024 * 1024
            and info.compress_size > 0
            and info.file_size / info.compress_size > 2000
        ):
            errors.append(f"suspicious ZIP compression ratio: {info.filename}")
    if uncompressed > 8 * 1024 * 1024 * 1024:
        errors.append("EPUB exceeds 8 GiB uncompressed safety limit")


def _check_metadata(opf: Any, metadata: Any, errors: list[str]) -> None:
    title = metadata.find(f"{{{_DC_NS}}}title")
    language = metadata.find(f"{{{_DC_NS}}}language")
    identifier_id = opf.get("unique-identifier") or ""
    identifiers = metadata.findall(f"{{{_DC_NS}}}identifier")
    if title is None or not (title.text or "").strip():
        errors.append("dc:title metadata is missing or empty")
    if language is None or not (language.text or "").strip():
        errors.append("dc:language metadata is missing or empty")
    if not identifier_id:
        errors.append("package unique-identifier is missing")
    elif not any(
        item.get("id") == identifier_id and (item.text or "").strip() for item in identifiers
    ):
        errors.append("package unique-identifier does not resolve to dc:identifier")
    properties: dict[str, list[str]] = {}
    for item in metadata.findall(f"{{{_OPF_NS}}}meta"):
        name = item.get("property")
        if name:
            properties.setdefault(name, []).append((item.text or "").strip())
    if properties.get("rendition:layout") != ["reflowable"]:
        errors.append("rendition:layout must be reflowable")
    modified_values = properties.get("dcterms:modified", [])
    modified = modified_values[0] if len(modified_values) == 1 else ""
    if not _MODIFIED_RE.fullmatch(modified):
        errors.append("dcterms:modified metadata is missing or invalid")
    access_modes = set(properties.get("schema:accessMode", []))
    if not {"visual", "textual"}.issubset(access_modes):
        errors.append("accessibility metadata must declare visual and textual access modes")
    features = set(properties.get("schema:accessibilityFeature", []))
    if "readingOrder" not in features:
        errors.append("accessibility metadata must declare the readingOrder feature")
    if "pageNavigation" in features:
        errors.append("pageNavigation must not be declared when source page numbers are omitted")
    summaries = [value for value in properties.get("schema:accessibilitySummary", []) if value]
    if len(summaries) != 1:
        errors.append("accessibility summary metadata is missing or duplicated")


def _check_page_document(
    archive: zipfile.ZipFile,
    path: str,
    *,
    names: set[str],
    manifest_by_path: dict[str, dict[str, str]],
    errors: list[str],
    warnings: list[str],
    image_references: set[str],
    stylesheet_references: set[str],
    span_counter: Callable[[int], None],
) -> None:
    root = _read_xml(
        archive,
        path,
        errors,
        maximum_bytes=32 * 1024 * 1024,
        label=f"XHTML page {path}",
    )
    if root is None:
        return
    _check_duplicate_ids(root, f"XHTML page {path}", errors)
    if root.tag != f"{{{_XHTML_NS}}}html":
        errors.append(f"page document root is not XHTML html: {path}")
    if root.findall(f".//{{{_XHTML_NS}}}script"):
        errors.append(f"scripts are not allowed in generated page documents: {path}")
    page_directory = PurePosixPath(path).parent
    images = root.findall(f".//{{{_XHTML_NS}}}img")
    for image in images:
        href = image.get("src") or ""
        resolved = _resolve_member(
            page_directory,
            href,
            errors,
            allow_fragment=False,
            allow_query=False,
        )
        if resolved is None:
            continue
        image_references.add(resolved)
        if resolved not in names:
            errors.append(f"page image reference is missing: {path} -> {resolved}")
        if resolved not in manifest_by_path:
            errors.append(f"page image reference is not manifested: {path} -> {resolved}")
        if not (image.get("alt") or "").strip():
            errors.append(f"page image lacks alternative text: {path}")

    links = root.findall(f".//{{{_XHTML_NS}}}link")
    styles = [link for link in links if (link.get("rel") or "").lower() == "stylesheet"]
    if len(styles) != 1:
        errors.append(f"page must reference exactly one stylesheet: {path}")
    for link in styles:
        href = link.get("href") or ""
        resolved = _resolve_member(
            page_directory,
            href,
            errors,
            allow_fragment=False,
            allow_query=False,
        )
        if resolved is not None:
            stylesheet_references.add(resolved)
            if resolved not in names:
                errors.append(f"page stylesheet reference is missing: {path} -> {resolved}")

    text_layers = [
        item
        for item in root.findall(f".//{{{_XHTML_NS}}}div")
        if "text-content" in (item.get("class") or "").split()
    ]
    if len(text_layers) != 1:
        errors.append(f"page must contain exactly one reflowable text container: {path}")
    source = text_layers[0].get("data-source") if text_layers else None
    if source not in {"embedded", "ocr", "none"}:
        errors.append(f"page text container has invalid data-source: {path}")

    text_value = "".join(text_layers[0].itertext()).strip() if text_layers else ""
    span_counter(len(text_value))
    if source in {"embedded", "ocr"} and not text_value:
        errors.append(f"nonblank text source has no reflowable text: {path}")
    elif source == "none" and text_value:
        errors.append(f"source=none page unexpectedly contains reflowable text: {path}")
    elif not text_value and not images:
        warnings.append(f"page has neither text nor retained images: {path}")
    page_sections = [
        item
        for item in root.findall(f".//{{{_XHTML_NS}}}section")
        if "page" in (item.get("class") or "").split()
    ]
    if len(page_sections) != 1:
        errors.append(f"page document must contain exactly one anchored section: {path}")
    elif not (page_sections[0].get("id") or "").strip():
        errors.append(f"page section lacks a navigation anchor: {path}")
    if any(
        item.get(f"{{{_EPUB_NS}}}type") == "pagebreak"
        for item in root.findall(f".//{{{_XHTML_NS}}}span")
    ):
        errors.append(f"source page-number marker must not be exposed: {path}")


def _check_nav_document(
    archive: zipfile.ZipFile,
    path: str,
    names: set[str],
    errors: list[str],
) -> None:
    root = _read_xml(
        archive,
        path,
        errors,
        maximum_bytes=8 * 1024 * 1024,
        label=f"nav XHTML {path}",
    )
    if root is None:
        return
    _check_duplicate_ids(root, f"nav XHTML {path}", errors)
    if root.findall(f".//{{{_XHTML_NS}}}script"):
        errors.append("scripts are not allowed in nav.xhtml")
    navs = root.findall(f".//{{{_XHTML_NS}}}nav")
    toc = [nav for nav in navs if nav.get(f"{{{_EPUB_NS}}}type") == "toc"]
    if len(toc) != 1:
        errors.append("nav document must contain exactly one epub:type=toc")
    page_lists = [nav for nav in navs if nav.get(f"{{{_EPUB_NS}}}type") == "page-list"]
    if page_lists:
        errors.append("nav document must not expose a source-PDF page list")
    base = PurePosixPath(path).parent
    anchors = root.findall(f".//{{{_XHTML_NS}}}a")
    if not anchors:
        errors.append("nav document contains no links")
    for anchor in anchors:
        href = anchor.get("href") or ""
        resolved = _resolve_member(base, href, errors, allow_fragment=True, allow_query=False)
        if resolved is not None and resolved not in names:
            errors.append(f"nav link target is missing: {href}")
            continue
        fragment = unquote(urlsplit(href).fragment)
        if resolved is not None and fragment and resolved in names:
            target = _read_xml(
                archive,
                resolved,
                errors,
                maximum_bytes=32 * 1024 * 1024,
                label=f"navigation target {resolved}",
            )
            if target is not None:
                identifiers = {
                    element.get("id")
                    for element in target.iter()
                    if (element.get("id") or "").strip()
                }
                if fragment not in identifiers:
                    errors.append(f"nav fragment target is missing: {href}")


def _check_duplicate_ids(root: Any, label: str, errors: list[str]) -> None:
    seen: set[str] = set()
    duplicates: set[str] = set()
    for element in root.iter():
        identifier = (element.get("id") or "").strip()
        if not identifier:
            continue
        if identifier in seen:
            duplicates.add(identifier)
        seen.add(identifier)
    if duplicates:
        errors.append(f"{label} contains duplicate XML ids: {', '.join(sorted(duplicates)[:20])}")


def _check_media_type_extension(path: str, media_type: str, errors: list[str]) -> None:
    extension = PurePosixPath(path).suffix.lower()
    expected = {
        ".xhtml": "application/xhtml+xml",
        ".css": "text/css",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".png": "image/png",
    }.get(extension)
    if expected is not None and media_type != expected:
        errors.append(
            f"manifest media type does not match extension: {path} "
            f"(expected {expected}, found {media_type})"
        )


def _check_image_resource(
    archive: zipfile.ZipFile,
    path: str,
    *,
    expected_media_type: str,
    errors: list[str],
) -> None:
    try:
        info = archive.getinfo(path)
        if info.file_size > 512 * 1024 * 1024:
            errors.append(f"image resource exceeds 512 MiB decode safety limit: {path}")
            return
        payload = archive.read(info)
        with Image.open(BytesIO(payload)) as image:
            image.verify()
        with Image.open(BytesIO(payload)) as image:
            width, height = image.size
            actual_media_type = Image.MIME.get(image.format or "")
    except Exception as exc:
        errors.append(f"image resource cannot be decoded: {path}: {exc}")
        return
    if width < 1 or height < 1 or width > 100_000 or height > 100_000:
        errors.append(f"image dimensions are outside safety bounds: {path} ({width}x{height})")
    if actual_media_type != expected_media_type:
        errors.append(
            f"decoded image type disagrees with manifest: {path} "
            f"(decoded {actual_media_type}, manifest {expected_media_type})"
        )


def _check_stylesheet(
    archive: zipfile.ZipFile,
    path: str,
    errors: list[str],
) -> None:
    try:
        info = archive.getinfo(path)
        if info.file_size > 2 * 1024 * 1024:
            errors.append(f"stylesheet exceeds 2 MiB safety limit: {path}")
            return
        css = archive.read(info).decode("utf-8-sig")
    except (KeyError, OSError, UnicodeError) as exc:
        errors.append(f"stylesheet is not readable UTF-8: {path}: {exc}")
        return
    compact = re.sub(r"\s+", " ", css).casefold()
    if "@import" in compact or re.search(r"url\s*\(\s*['\"]?(?:https?:|//)", compact):
        errors.append(f"stylesheet must not load remote resources: {path}")
    for selector in (".page", ".text-content", "figure img"):
        if selector not in compact:
            errors.append(f"stylesheet lacks required generated selector {selector}: {path}")
    if "user-select: text" not in compact and "user-select:text" not in compact:
        errors.append(f"stylesheet does not preserve selectable body text: {path}")


def _read_xml(
    archive: zipfile.ZipFile,
    path: str,
    errors: list[str],
    *,
    maximum_bytes: int,
    label: str,
) -> Any | None:
    try:
        info = archive.getinfo(path)
    except KeyError:
        errors.append(f"missing XML resource: {path}")
        return None
    if info.file_size > maximum_bytes:
        errors.append(f"{label} exceeds {maximum_bytes} byte safety limit")
        return None
    try:
        return ET.fromstring(archive.read(info))
    except Exception as exc:
        errors.append(f"{label} is not safe, well-formed XML: {exc}")
        return None


def _resolve_member(
    base: PurePosixPath,
    href: str,
    errors: list[str],
    *,
    allow_fragment: bool,
    allow_query: bool,
) -> str | None:
    split = urlsplit(href)
    if split.scheme or split.netloc:
        errors.append(f"remote or absolute resource is not allowed: {href}")
        return None
    if split.query and not allow_query:
        errors.append(f"resource query is not allowed: {href}")
        return None
    if split.fragment and not allow_fragment:
        errors.append(f"resource fragment is not allowed here: {href}")
        return None
    raw_path = unquote(split.path)
    if not raw_path:
        errors.append(f"resource path is empty: {href}")
        return None
    normalized = posixpath.normpath((base / raw_path).as_posix())
    try:
        safe_epub_member(normalized)
    except Exception as exc:
        errors.append(str(exc))
        return None
    return normalized


def _increment(stats: dict[str, Any], key: str, amount: int) -> None:
    stats[key] = int(stats.get(key, 0)) + amount


def _result(errors: list[str], warnings: list[str], stats: dict[str, Any]) -> dict[str, Any]:
    return {
        "valid": not errors,
        "errors": errors,
        "warnings": warnings,
        "stats": stats,
    }

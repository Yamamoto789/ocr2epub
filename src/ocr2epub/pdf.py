from __future__ import annotations

import math
from dataclasses import replace
from io import BytesIO
from pathlib import Path
from typing import Any

import pymupdf
from PIL import Image, ImageChops, ImageFilter, ImageStat

from .config import ConversionConfig
from .errors import PDFError
from .layout import LayoutRegion
from .models import BlankMetrics, Bookmark, PageImageAsset, PageText, WordBox
from .util import sha256_file


class PDFSource:
    """Streaming facade over a PDF document.

    PyMuPDF coordinates used here have a top-left origin, matching CSS and OCR image coordinates.
    Only one full-resolution page pixmap is retained at a time.
    """

    def __init__(self, path: Path) -> None:
        self.path = path
        self._document: pymupdf.Document | None = None

    def __enter__(self) -> PDFSource:
        if not self.path.is_file():
            raise PDFError(f"input PDF does not exist: {self.path}")
        try:
            document = pymupdf.open(self.path)
        except Exception as exc:
            raise PDFError(f"cannot open PDF {self.path}: {exc}") from exc
        if document.needs_pass:
            document.close()
            raise PDFError("encrypted PDFs requiring a password are not supported")
        if document.page_count < 1:
            document.close()
            raise PDFError("input PDF has no pages")
        self._document = document
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        if self._document is not None:
            self._document.close()
            self._document = None

    @property
    def document(self) -> pymupdf.Document:
        if self._document is None:
            raise RuntimeError("PDFSource is not open")
        return self._document

    @property
    def page_count(self) -> int:
        return int(self.document.page_count)

    @property
    def metadata(self) -> dict[str, str]:
        raw = self.document.metadata or {}
        return {str(key): str(value) for key, value in raw.items() if value is not None}

    def release_page_cache(self) -> None:
        """Ask MuPDF to release cached display resources between streamed pages."""
        try:
            pymupdf.TOOLS.store_shrink(100)
        except Exception:
            # Cache shrinking is an optimization and must not change conversion semantics.
            return

    def bookmarks(self) -> list[Bookmark]:
        bookmarks: list[Bookmark] = []
        for item in self.document.get_toc(simple=True):
            if len(item) < 3:
                continue
            level, title, page_number = int(item[0]), str(item[1]).strip(), int(item[2])
            if title and level >= 1 and 1 <= page_number <= self.page_count:
                bookmarks.append(Bookmark(level=level, title=title, page_number=page_number))
        return bookmarks

    def page(self, page_number: int) -> pymupdf.Page:
        if page_number < 1 or page_number > self.page_count:
            raise PDFError(f"page {page_number} is outside 1-{self.page_count}")
        page: pymupdf.Page = self.document.load_page(page_number - 1)
        return page

    def geometry(self, page_number: int) -> tuple[float, float]:
        rect = self.page(page_number).rect
        return float(rect.width), float(rect.height)

    def extract_embedded_text(self, page_number: int) -> PageText:
        page = self.page(page_number)
        try:
            raw_words = page.get_text("words", sort=True)
            text = page.get_text("text", sort=True)
        except Exception as exc:
            raise PDFError(f"embedded text extraction failed on page {page_number}: {exc}") from exc
        words: list[WordBox] = []
        for index, item in enumerate(raw_words):
            if len(item) < 5:
                continue
            token = str(item[4])
            if not token:
                continue
            block = int(item[5]) if len(item) > 5 else 0
            line = int(item[6]) if len(item) > 6 else 0
            order = int(item[7]) if len(item) > 7 else index
            rectangle = pymupdf.Rect(
                float(item[0]),
                float(item[1]),
                float(item[2]),
                float(item[3]),
            )
            # PyMuPDF text extraction always reports unrotated page coordinates, while
            # page.rect and get_pixmap() use the displayed rotation. The EPUB viewport is
            # based on that displayed geometry, so rotate word boxes into the same space.
            if page.rotation:
                rectangle = rectangle * page.rotation_matrix
            words.append(
                WordBox(
                    text=token,
                    x0=float(rectangle.x0),
                    y0=float(rectangle.y0),
                    x1=float(rectangle.x1),
                    y1=float(rectangle.y1),
                    block=block,
                    line=line,
                    order=order,
                )
            )
        return PageText(text=text, words=tuple(words), source="embedded")

    def page_image_info(
        self,
        page_number: int,
        *,
        hashes: bool = False,
        xrefs: bool = False,
    ) -> list[dict[str, Any]]:
        page = self.page(page_number)
        try:
            return list(page.get_image_info(hashes=hashes, xrefs=xrefs))
        except Exception as exc:
            raise PDFError(f"image inspection failed on page {page_number}: {exc}") from exc

    def inspect_page(self, page_number: int) -> dict[str, Any]:
        page = self.page(page_number)
        width, height = float(page.rect.width), float(page.rect.height)
        images = self.page_image_info(page_number)
        page_area = max(width * height, 1.0)
        full_page_images = 0
        for info in images:
            bbox = _tuple4(info.get("bbox"))
            if bbox is None:
                continue
            coverage = max(0.0, bbox[2] - bbox[0]) * max(0.0, bbox[3] - bbox[1]) / page_area
            if coverage >= 0.95:
                full_page_images += 1
        return {
            "page_number": page_number,
            "width_points": round(width, 4),
            "height_points": round(height, 4),
            "rotation": int(page.rotation),
            "image_count": len(images),
            "full_page_image_count": full_page_images,
        }

    def blank_metrics(
        self,
        page_number: int,
        *,
        dpi: int,
        ink_fraction_threshold: float,
        standard_deviation_threshold: float,
    ) -> BlankMetrics:
        page = self.page(page_number)
        pixmap = page.get_pixmap(dpi=dpi, colorspace=pymupdf.csGRAY, alpha=False, annots=True)
        image = Image.frombytes("L", (pixmap.width, pixmap.height), pixmap.samples)
        if max(image.size) > 384:
            image.thumbnail((384, 384), Image.Resampling.BILINEAR)
        histogram = image.histogram()
        total = max(sum(histogram), 1)
        background = _percentile_from_histogram(histogram, 0.90)
        ink_cutoff = max(0, background - 18)
        dark_cutoff = max(0, background - 55)
        ink = sum(histogram[: ink_cutoff + 1]) / total
        dark = sum(histogram[: dark_cutoff + 1]) / total
        stats = ImageStat.Stat(image)
        deviation = float(stats.stddev[0])
        entropy = float(image.entropy())
        visually_blank = ink <= ink_fraction_threshold and deviation <= standard_deviation_threshold
        return BlankMetrics(
            visually_blank=visually_blank,
            ink_fraction=round(ink, 6),
            dark_fraction=round(dark, 6),
            standard_deviation=round(deviation, 4),
            entropy=round(entropy, 4),
        )

    def has_unread_body(self, page_number: int, words: tuple[WordBox, ...]) -> bool:
        """Is there substantial ink away from the few detected text boxes?

        On a sparse scan, a logo, a speck or a mark on a drawing can be
        mistaken for the entire page. Inspect only a small grayscale preview.
        """
        page = self.page(page_number)
        pix = page.get_pixmap(dpi=48, colorspace=pymupdf.csGRAY, alpha=False)
        image = Image.frombytes("L", (pix.width, pix.height), pix.samples)
        sx, sy = pix.width / page.rect.width, pix.height / page.rect.height
        for w in words:
            image.paste(
                255,
                (int(w.x0 * sx) - 2, int(w.y0 * sy) - 2, int(w.x1 * sx) + 3, int(w.y1 * sy) + 3),
            )
        dx, dy = pix.width // 10, pix.height // 10
        body = image.crop((dx, dy, pix.width - dx, pix.height - dy))
        return sum(body.histogram()[:205]) > 0.005 * body.width * body.height

    def render_ocr_image(
        self, page_number: int, destination: Path, *, dpi: int, grayscale: bool = False
    ) -> None:
        page = self.page(page_number)
        try:
            pixmap = page.get_pixmap(
                dpi=dpi,
                colorspace=pymupdf.csGRAY if grayscale else pymupdf.csRGB,
                alpha=False,
                annots=True,
            )
            image = Image.frombytes(
                "L" if grayscale else "RGB", (pixmap.width, pixmap.height), pixmap.samples
            )
            image.save(destination, format="PNG", optimize=False)
        except Exception as exc:
            raise PDFError(f"OCR rendering failed on page {page_number}: {exc}") from exc

    def render_region_image(
        self,
        page_number: int,
        bbox: tuple[float, float, float, float],
        destination: Path,
        *,
        dpi: int,
    ) -> tuple[int, int]:
        """Render a clipped PDF region to PNG. Returns (pixel_width, pixel_height)."""

        page = self.page(page_number)
        page_width = float(page.rect.width)
        page_height = float(page.rect.height)
        clip = pymupdf.Rect(
            max(0.0, bbox[0]),
            max(0.0, bbox[1]),
            min(page_width, bbox[2]),
            min(page_height, bbox[3]),
        )
        try:
            pixmap = page.get_pixmap(
                dpi=dpi,
                colorspace=pymupdf.csRGB,
                alpha=False,
                annots=True,
                clip=clip,
            )
            image = Image.frombytes("RGB", (pixmap.width, pixmap.height), pixmap.samples)
            image.save(destination, format="PNG", optimize=False)
        except Exception as exc:
            raise PDFError(f"region rendering failed on page {page_number}: {exc}") from exc
        return pixmap.width, pixmap.height

    def create_page_image(
        self,
        page_number: int,
        destination_directory: Path,
        config: ConversionConfig,
    ) -> PageImageAsset:
        destination_directory.mkdir(parents=True, exist_ok=True)
        page = self.page(page_number)
        width, height = float(page.rect.width), float(page.rect.height)
        if config.image_source == "auto":
            direct = self._try_extract_full_page_image(
                page_number, destination_directory, max_embedded_bytes=2_000_000
            )
            if direct is not None:
                return direct

        suffix = ".jpg" if config.image_format == "jpeg" else ".png"
        destination = destination_directory / f"page-{page_number:06d}{suffix}"
        colorspace = pymupdf.csRGB if config.image_mode == "rgb" else pymupdf.csGRAY
        try:
            pixmap = page.get_pixmap(
                dpi=config.image_dpi,
                colorspace=colorspace,
                alpha=False,
                annots=True,
            )
            mode = "RGB" if colorspace == pymupdf.csRGB else "L"
            image = Image.frombytes(mode, (pixmap.width, pixmap.height), pixmap.samples)
            if config.image_format == "jpeg":
                image.save(
                    destination,
                    format="JPEG",
                    quality=config.jpeg_quality,
                    optimize=False,
                    progressive=False,
                    subsampling=0,
                )
                media_type = "image/jpeg"
            else:
                image.save(destination, format="PNG", optimize=False)
                media_type = "image/png"
        except Exception as exc:
            raise PDFError(f"page rendering failed on page {page_number}: {exc}") from exc
        return PageImageAsset(
            path=destination,
            href=f"../images/{destination.name}",
            media_type=media_type,
            strategy="rendered",
            page_bbox=(0.0, 0.0, width, height),
            pixel_width=image.width,
            pixel_height=image.height,
            sha256=sha256_file(destination),
        )

    def create_retained_images(
        self,
        page_number: int,
        destination_directory: Path,
        config: ConversionConfig,
        *,
        page_text: PageText,
        visually_blank: bool,
        layout_regions: tuple[LayoutRegion, ...] | None = None,
    ) -> tuple[PageImageAsset, ...]:
        """Create only images that carry information not represented by EPUB text.

        A scanned PDF commonly exposes one raster covering the entire page. That raster is
        the OCR source, not an illustration, and retaining it beside recognized text would
        turn the EPUB back into a page-image book. Full pages are therefore kept only for the
        publication cover, visually rich internal covers, or as a last-resort fallback when
        no text could be recovered. Independently placed, substantial images are cropped as
        illustrations.

        When ``layout_regions`` is a tuple (layout detection enabled), figure/table regions
        are cropped precisely from the model's boxes instead of the legacy heuristic
        image-info pass. An empty tuple still means "layout mode" (no illustrations); pass
        ``None`` to use the legacy heuristic path.
        """

        if page_number == 1 or self._looks_like_internal_cover(page_number, page_text):
            return (
                replace(
                    self.create_page_image(page_number, destination_directory, config), role="cover"
                ),
            )
        if page_text.source == "none" and not visually_blank:
            return (
                replace(
                    self.create_page_image(page_number, destination_directory, config),
                    role="fallback",
                ),
            )
        if visually_blank:
            return ()
        if layout_regions is not None:
            return self._create_layout_illustrations(
                page_number, destination_directory, config, regions=layout_regions
            )
        return self._create_illustration_images(page_number, destination_directory, config)

    def _create_layout_illustrations(
        self,
        page_number: int,
        destination_directory: Path,
        config: ConversionConfig,
        *,
        regions: tuple[LayoutRegion, ...],
    ) -> tuple[PageImageAsset, ...]:
        page = self.page(page_number)
        page_width = float(page.rect.width)
        page_height = float(page.rect.height)
        # Keep figure and table regions; tables are retained as visible illustrations so
        # their structure is preserved while their text is extracted separately.
        crops = [r for r in regions if r.label in {"figure", "table", "image"} and r.area > 0]
        if not crops:
            return ()
        destination_directory.mkdir(parents=True, exist_ok=True)
        assets: list[PageImageAsset] = []
        for index, region in enumerate(crops, start=1):
            bbox = (
                max(0.0, region.x0),
                max(0.0, region.y0),
                min(page_width, region.x1),
                min(page_height, region.y1),
            )
            if bbox[2] <= bbox[0] or bbox[3] <= bbox[1]:
                continue
            suffix = ".jpg" if config.image_format == "jpeg" else ".png"
            destination = (
                destination_directory / f"illustration-{page_number:06d}-{index:02d}{suffix}"
            )
            colorspace = pymupdf.csRGB if config.image_mode == "rgb" else pymupdf.csGRAY
            try:
                pixmap = page.get_pixmap(
                    dpi=config.image_dpi,
                    colorspace=colorspace,
                    alpha=False,
                    annots=True,
                    clip=pymupdf.Rect(bbox),
                )
                mode = "RGB" if colorspace == pymupdf.csRGB else "L"
                image = Image.frombytes(mode, (pixmap.width, pixmap.height), pixmap.samples)
                if config.image_format == "jpeg":
                    image.save(
                        destination,
                        format="JPEG",
                        quality=config.jpeg_quality,
                        optimize=False,
                        progressive=False,
                        subsampling=0,
                    )
                    media_type = "image/jpeg"
                else:
                    image.save(destination, format="PNG", optimize=False)
                    media_type = "image/png"
            except Exception as exc:
                raise PDFError(
                    f"layout illustration rendering failed on page {page_number}: {exc}"
                ) from exc
            assets.append(
                PageImageAsset(
                    path=destination,
                    href=f"../images/{destination.name}",
                    media_type=media_type,
                    strategy="rendered",
                    page_bbox=bbox,
                    pixel_width=image.width,
                    pixel_height=image.height,
                    sha256=sha256_file(destination),
                    role="illustration",
                )
            )
        return tuple(assets)

    def _looks_like_internal_cover(self, page_number: int, page_text: PageText) -> bool:
        if len(page_text.words) > 5:
            return False
        page = self.page(page_number)
        try:
            pixmap = page.get_pixmap(
                dpi=36,
                colorspace=pymupdf.csGRAY,
                alpha=False,
                annots=True,
            )
            image = Image.frombytes("L", (pixmap.width, pixmap.height), pixmap.samples)
            histogram = image.histogram()
            ink_fraction = sum(histogram[:221]) / max(sum(histogram), 1)
            return ink_fraction >= 0.45 and image.entropy() >= 2.0
        except Exception:
            return False

    def _create_illustration_images(
        self,
        page_number: int,
        destination_directory: Path,
        config: ConversionConfig,
    ) -> tuple[PageImageAsset, ...]:
        page = self.page(page_number)
        page_area = max(float(page.rect.width * page.rect.height), 1.0)
        candidates: list[tuple[float, float, float, float]] = []
        for info in self.page_image_info(page_number):
            bbox = _tuple4(info.get("bbox"))
            transform = _tuple6(info.get("transform"))
            if bbox is None or transform is None:
                continue
            width = max(0.0, bbox[2] - bbox[0])
            height = max(0.0, bbox[3] - bbox[1])
            coverage = width * height / page_area
            axis_aligned = abs(transform[1]) < 1e-5 and abs(transform[2]) < 1e-5
            if (
                not axis_aligned
                or coverage < 0.03
                or coverage > 0.72
                or width < float(page.rect.width) * 0.12
                or height < float(page.rect.height) * 0.08
            ):
                continue
            clipped = (
                max(0.0, bbox[0]),
                max(0.0, bbox[1]),
                min(float(page.rect.width), bbox[2]),
                min(float(page.rect.height), bbox[3]),
            )
            if any(_bbox_overlap_ratio(clipped, existing) >= 0.9 for existing in candidates):
                continue
            candidates.append(clipped)

        assets: list[PageImageAsset] = []
        destination_directory.mkdir(parents=True, exist_ok=True)
        for index, bbox in enumerate(candidates, start=1):
            suffix = ".jpg" if config.image_format == "jpeg" else ".png"
            destination = (
                destination_directory / f"illustration-{page_number:06d}-{index:02d}{suffix}"
            )
            colorspace = pymupdf.csRGB if config.image_mode == "rgb" else pymupdf.csGRAY
            try:
                pixmap = page.get_pixmap(
                    dpi=config.image_dpi,
                    colorspace=colorspace,
                    alpha=False,
                    annots=True,
                    clip=pymupdf.Rect(bbox),
                )
                mode = "RGB" if colorspace == pymupdf.csRGB else "L"
                image = Image.frombytes(mode, (pixmap.width, pixmap.height), pixmap.samples)
                if config.image_format == "jpeg":
                    image.save(
                        destination,
                        format="JPEG",
                        quality=config.jpeg_quality,
                        optimize=False,
                        progressive=False,
                        subsampling=0,
                    )
                    media_type = "image/jpeg"
                else:
                    image.save(destination, format="PNG", optimize=False)
                    media_type = "image/png"
            except Exception as exc:
                raise PDFError(
                    f"illustration rendering failed on page {page_number}: {exc}"
                ) from exc
            assets.append(
                PageImageAsset(
                    path=destination,
                    href=f"../images/{destination.name}",
                    media_type=media_type,
                    strategy="rendered",
                    page_bbox=bbox,
                    pixel_width=image.width,
                    pixel_height=image.height,
                    sha256=sha256_file(destination),
                    role="illustration",
                )
            )
        return tuple(assets)

    def _try_extract_full_page_image(
        self,
        page_number: int,
        destination_directory: Path,
        *,
        max_embedded_bytes: int,
    ) -> PageImageAsset | None:
        page = self.page(page_number)
        if page.rotation != 0 or page.first_annot is not None:
            return None
        width, height = float(page.rect.width), float(page.rect.height)
        page_area = max(width * height, 1.0)
        candidates: list[dict[str, Any]] = []
        for info in self.page_image_info(page_number, xrefs=True):
            bbox = _tuple4(info.get("bbox"))
            transform = _tuple6(info.get("transform"))
            xref = int(info.get("xref", 0) or 0)
            if bbox is None or transform is None or xref <= 0:
                continue
            coverage = max(0.0, bbox[2] - bbox[0]) * max(0.0, bbox[3] - bbox[1]) / page_area
            axis_aligned = (
                abs(transform[1]) < 1e-5
                and abs(transform[2]) < 1e-5
                and transform[0] > 0
                and transform[3] > 0
            )
            if coverage >= 0.985 and axis_aligned:
                candidates.append(info)
        if len(candidates) != 1:
            return None
        info = candidates[0]
        try:
            extracted = self.document.extract_image(int(info["xref"]))
        except Exception:
            return None
        extension = str(extracted.get("ext", "")).lower()
        payload = extracted.get("image")
        if extension not in {"png", "jpg", "jpeg"} or not isinstance(payload, bytes):
            return None
        if int(extracted.get("smask", 0) or 0) != 0:
            return None
        bpc = int(extracted.get("bpc", 8) or 8)
        colorspace = int(extracted.get("colorspace", 0) or 0)
        compact_bilevel = extension == "png" and colorspace == 1 and bpc <= 1
        if len(payload) > max_embedded_bytes and not compact_bilevel:
            return None
        bbox = _tuple4(info.get("bbox"))
        if bbox is None:
            return None
        decoded_size = self._verified_embedded_image_size(page, payload, bbox)
        if decoded_size is None:
            return None
        normalized_extension = "jpg" if extension in {"jpg", "jpeg"} else "png"
        destination = destination_directory / f"page-{page_number:06d}.{normalized_extension}"
        destination.write_bytes(payload)
        extracted_width = int(extracted.get("width", info.get("width", 0)) or 0)
        extracted_height = int(extracted.get("height", info.get("height", 0)) or 0)
        return PageImageAsset(
            path=destination,
            href=f"../images/{destination.name}",
            media_type="image/jpeg" if normalized_extension == "jpg" else "image/png",
            strategy="embedded",
            page_bbox=bbox,
            pixel_width=extracted_width if extracted_width > 0 else decoded_size[0],
            pixel_height=extracted_height if extracted_height > 0 else decoded_size[1],
            sha256=sha256_file(destination),
        )

    def _verified_embedded_image_size(
        self,
        page: pymupdf.Page,
        payload: bytes,
        bbox: tuple[float, float, float, float],
    ) -> tuple[int, int] | None:
        """Return decoded size only when the raster reproduces the visible page.

        A nominally full-page image can still have visible PDF text, vector marks, or other
        overlays above it. Copying only that raster would silently lose content. A cheap
        low-resolution comparison keeps direct extraction conservative without retaining a
        second full-resolution page image.
        """

        try:
            with Image.open(BytesIO(payload)) as opened:
                opened.load()
                embedded = opened.convert("RGB")
            pixel_width, pixel_height = embedded.size
            if pixel_width < 1 or pixel_height < 1:
                return None

            pixmap = page.get_pixmap(
                dpi=36,
                colorspace=pymupdf.csRGB,
                alpha=False,
                annots=True,
            )
            reference = Image.frombytes(
                "RGB",
                (pixmap.width, pixmap.height),
                pixmap.samples,
            )
            page_width = max(float(page.rect.width), 1e-6)
            page_height = max(float(page.rect.height), 1e-6)
            scale_x = reference.width / page_width
            scale_y = reference.height / page_height
            left = round(bbox[0] * scale_x)
            top = round(bbox[1] * scale_y)
            right = round(bbox[2] * scale_x)
            bottom = round(bbox[3] * scale_y)
            target_width = right - left
            target_height = bottom - top
            if target_width < 1 or target_height < 1:
                return None

            embedded = embedded.resize(
                (target_width, target_height),
                Image.Resampling.LANCZOS,
            )
            source_left = max(0, -left)
            source_top = max(0, -top)
            source_right = min(target_width, reference.width - left)
            source_bottom = min(target_height, reference.height - top)
            if source_right <= source_left or source_bottom <= source_top:
                return None
            visible = embedded.crop((source_left, source_top, source_right, source_bottom))
            composed = Image.new("RGB", reference.size, "white")
            composed.paste(visible, (max(0, left), max(0, top)))

            reference_gray = reference.convert("L").filter(ImageFilter.GaussianBlur(0.5))
            composed_gray = composed.convert("L").filter(ImageFilter.GaussianBlur(0.5))
            difference = ImageChops.difference(reference_gray, composed_gray)
            mean_difference = float(ImageStat.Stat(difference).mean[0])
            histogram = difference.histogram()
            total_pixels = max(sum(histogram), 1)
            large_difference_fraction = sum(histogram[33:]) / total_pixels
            if mean_difference > 4.0 or large_difference_fraction > 0.015:
                return None
            return pixel_width, pixel_height
        except Exception:
            # Any decoding or comparison ambiguity falls back to a complete page render.
            return None


def _tuple4(value: Any) -> tuple[float, float, float, float] | None:
    try:
        items = tuple(float(item) for item in value)
    except (TypeError, ValueError):
        return None
    if len(items) != 4 or not all(math.isfinite(item) for item in items):
        return None
    return items[0], items[1], items[2], items[3]


def _tuple6(value: Any) -> tuple[float, float, float, float, float, float] | None:
    try:
        items = tuple(float(item) for item in value)
    except (TypeError, ValueError):
        return None
    if len(items) != 6 or not all(math.isfinite(item) for item in items):
        return None
    return items[0], items[1], items[2], items[3], items[4], items[5]


def _bbox_overlap_ratio(
    first: tuple[float, float, float, float],
    second: tuple[float, float, float, float],
) -> float:
    left = max(first[0], second[0])
    top = max(first[1], second[1])
    right = min(first[2], second[2])
    bottom = min(first[3], second[3])
    intersection = max(0.0, right - left) * max(0.0, bottom - top)
    first_area = max(0.0, first[2] - first[0]) * max(0.0, first[3] - first[1])
    second_area = max(0.0, second[2] - second[0]) * max(0.0, second[3] - second[1])
    return intersection / max(min(first_area, second_area), 1e-6)


def _percentile_from_histogram(histogram: list[int], quantile: float) -> int:
    target = sum(histogram) * quantile
    cumulative = 0
    for value, count in enumerate(histogram):
        cumulative += count
        if cumulative >= target:
            return value
    return 255

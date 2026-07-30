# Architecture and design decisions

## 1. Goal

Generate an offline-first EPUB 3 fixed-layout publication that keeps every PDF page visually
intact while exposing searchable text at page coordinates. The visual plane and text plane are
separated deliberately: rasterized source pages preserve typography and illustrations; the
transparent word layer supports search without attempting to reflow or visually reproduce the
PDF fonts.

## 2. Pipeline

```text
PDF -> preflight/open -> page selection -> for each page:
  geometry
  embedded words/text -> quality score
  low-resolution blank probe when needed
  optional Tesseract PNG -> TSV -> PDF-point word boxes -> quality score
  source decision
  safe full-page image extraction OR MuPDF render
  XHTML/SVG + transparent word layer
  per-page QA record
-> nav/OPF/container -> deterministic EPUB ZIP -> internal contract
-> optional bounded LLM review -> QA JSON
-> fsync + rollback-protected pair commit
```

The converter holds one PDF page, one OCR raster, and one final page image at a time. Final page
assets are streamed into the EPUB ZIP rather than loaded together.

## 3. Coordinate model

PyMuPDF returns embedded word boxes in unrotated top-left PDF coordinates. For rotated pages, each
box is transformed by the page rotation matrix into the displayed `page.rect` coordinate system.
Tesseract returns TSV boxes in top-left pixels for the already displayed raster. OCR coordinates
are mapped using independent X/Y scale factors:

```text
x_pt = x_px * page_width_pt / image_width_px
y_pt = y_px * page_height_pt / image_height_px
```

XHTML viewport dimensions are derived from page points and `image_dpi`. Each word is scaled from
PDF points to CSS pixels and clamped to the viewport. Likely vertical CJK tokens receive vertical
writing mode; all text remains transparent but selectable.

## 4. Page visual fidelity

The page image is the sole visible content. It therefore contains the complete source page,
including photographs, diagrams, ornaments, and background marks.

In auto mode, direct extraction is allowed only when all of these hold:

- page rotation is zero;
- the page has no annotation that would be lost;
- exactly one image covers at least 98.5% of the page;
- the image transform is axis-aligned and positive;
- the asset is PNG/JPEG, has no soft mask, and is compact, or is a compact 1-bit grayscale PNG.
- a 36 DPI composition of the extracted raster is visually equivalent to a complete MuPDF page
  render within conservative mean-error and changed-pixel thresholds.

Everything else is rendered with MuPDF. Large color cover images are rendered rather than copied
when direct extraction would produce disproportionate EPUB size.

## 5. Text quality and fallback

Quality scoring combines:

- nonspace character count and information density;
- printable, replacement, control, private-use, and mojibake ratios;
- repeated-character and duplicate-line signals;
- whitespace and unique-character ratios;
- word-box finite geometry, containment, and page-area coverage;
- mean OCR confidence where available.

Missing coordinate words, severe coordinate corruption, or pathological text can force rejection even if the aggregate score
is above threshold. Empty/low-quality pages receive a blankness probe before OCR. A visually blank
page becomes source `none`; it is not sent to Tesseract.

OCR replaces embedded text only when forced, when the embedded candidate is empty, or when the OCR
score clears the configured improvement margin. Both candidates remain auditable in QA. If neither
candidate has coordinate words, the page uses source `none`, remains visually present, and is
explicitly flagged instead of emitting an invalid empty `embedded` or `ocr` layer.

## 6. EPUB package

The ZIP is written with these guarantees:

- `mimetype` is the first member, stored without compression, exact content
  `application/epub+zip`;
- `META-INF/container.xml` points to the OPF;
- OPF version is 3.0 and includes unique identifier, title, language, modified time, fixed-layout
  rendition metadata, complete manifest, and ordered spine;
- each page is a separate XHTML document with inline SVG;
- each page XHTML and page image has a unique manifest item;
- nav includes hierarchical PDF bookmarks where the target page is selected, a page list, and a
  landmark;
- member names are relative POSIX paths and are checked against traversal, absolute paths,
  backslashes, drive names, symlinks, duplicates, suspicious sizes, and unsupported compression.

The internal contract resolves all OPF/nav/spine/image/style references, parses XML with
`defusedxml`, checks viewport/SVG/text-layer invariants, verifies CRCs, and reports counts.

## 7. Atomic output

The EPUB and QA report are generated into random same-directory staging files. The EPUB is
contract-checked before installation. Existing final outputs are moved to rollback paths. The QA
file is installed first and the EPUB last; any failure removes new files and restores old files.
Directories and files are fsynced where supported.

This is pair-level best-effort transactional behavior on a local same-filesystem directory. No
cross-filesystem rename or remote filesystem atomicity is claimed.

## 8. Optional LLM review

LLM review is downstream of conversion and cannot change source text. Only short snippets from
flagged pages are eligible. The request includes no image, whole-page text, path, PDF bytes, or API
key. Remote calls require HTTPS and an exact host allow-list, refuse redirects and URL credentials,
and cap response size. Pydantic rejects extra or malformed fields. Suggested corrections remain
QA annotations.

## 9. Reproducibility

The UUID is UUIDv5 over input SHA-256 plus output-affecting settings. ZIP member order and timestamps
are deterministic. The package modified time uses a parsed PDF modification date when available,
otherwise a stable fallback. JSON uses stable key order. Tesseract version or language data changes
can change OCR text and therefore the final bytes; such environmental versions are recorded.

## 10. Cross-page structure and output profiles

Selected `PageText` word boxes are retained as lightweight records after each page raster has been
written. A deterministic cross-page pass groups words by source block/line. Only margin lines with
the same normalized text, vertical zone, and coarse horizontal alignment on the configured minimum
number/fraction of pages are excluded from the searchable overlay. The image asset is never edited.

PDF bookmarks remain authoritative. When none exist and automatic TOC mode is enabled, the same
line records are scored using explicit chapter patterns, relative text-box height, line length,
centering, and vertical position. At most one high-confidence candidate is selected per page.

Named output profiles resolve to explicit DPI/JPEG settings and force a full-page render. This
makes the profile effective even when the PDF contains a large reusable raster and preserves any
visible PDF overlays. Complete rendered pages use their actual pixel dimensions as the viewport.

## 11. Debug evidence and accessibility

An opt-in debug recorder writes into a caller-selected directory that must not already exist. It
records bounded inspect/selected/rendered/packaged evidence and small thumbnails outside the EPUB
workspace. Its path is excluded from output identity, so the EPUB remains byte-identical.

The OPF declares visual and textual access modes, page navigation and reading order, plus a summary
that explicitly discloses possible OCR errors and the absence of per-illustration descriptions.
Page sections carry EPUB pagebreak semantics and a reader-visible accessible label.

## 12. External references

- W3C, EPUB 3.3: https://www.w3.org/TR/epub-33/
- W3C, EPUB Reading Systems 3.3: https://www.w3.org/TR/epub-rs-33/
- W3C EPUBCheck project: https://github.com/w3c/epubcheck
- PyMuPDF page/text/image APIs: https://pymupdf.readthedocs.io/
- Tesseract command-line and TSV output: https://tesseract-ocr.github.io/tessdoc/

# Architecture and design decisions

## 1. Scope

The system converts selected pages of a PDF into an EPUB 3 fixed-layout publication while preserving each page as the visual authority and adding a coordinate-searchable text layer. It handles PDFs with usable embedded OCR and image-only scans. It deliberately does not create a reflowed ebook, operate a service, persist a database, or require a cloud model.

## 2. Components

```text
CLI
  -> configuration validation
  -> PDFSource (PyMuPDF)
       -> page geometry / bookmarks / embedded word boxes
       -> blank-page raster metrics
       -> original full-page image extraction or page rendering
  -> quality assessor
       -> embedded acceptance decision
       -> optional Tesseract OCR TSV fallback
       -> embedded-vs-OCR selection
  -> EpubBuilder
       -> XHTML/SVG page + positioned text spans
       -> OPF manifest/spine/FXL metadata
       -> nav TOC/page-list/landmarks
       -> deterministic ZIP packaging
  -> internal EPUB contract validator
  -> optional bounded LLM review of flagged snippets
  -> QA JSON
  -> rollback-protected pair commit
```

The OCR backend is abstracted by `OCRBackend`; `TesseractBackend` is the concrete local implementation.

## 3. Why fixed layout

A scanned book page is a composed artifact: typography, footnotes, illustrations, marginalia, tables, and whitespace all carry meaning. Reconstructing it as reflowed HTML would lose layout and often duplicate or detach illustrations. Fixed-layout EPUB uses one viewport per PDF page, with the page scan in SVG and the text layer superimposed in the same coordinate system.

The viewport uses `round(points * dpi / 72)`. Both image placement and word boxes use the same X/Y scale, so OCR pixels are first normalized to PDF points and then scaled into the EPUB viewport.

## 4. Visual image strategy

`image_source=auto` attempts direct reuse only when the page has exactly one safe full-page image candidate that is:

- axis aligned and covers at least 98.5% of the page;
- on an unrotated page without annotations;
- a PNG or JPEG without a soft mask;
- within the configured safety policy (large compact bilevel PNGs are allowed).
- visually equivalent at low resolution to a full MuPDF page render, so visible PDF overlays are
  not silently dropped.

The original compressed image payload is copied byte for byte. This maximizes visual fidelity and avoids recompression. Any ambiguity falls back to PyMuPDF rendering at `image_dpi`. Rendered JPEG uses no chroma subsampling to protect small text and line art.

The background image already contains illustrations; they are neither separately extracted nor duplicated.

## 5. Embedded text and OCR decision

Embedded text is not trusted merely because `get_text()` returns characters. The assessor records and scores:

- nonspace and total character counts;
- printable, control, replacement, private-use, CJK, whitespace, and unique-character ratios;
- repeated lines, repeated-character runs, and likely mojibake;
- word count and bounding-box validity, in-page coverage, and aggregate area;
- OCR mean confidence when available.

A text string with no coordinate words is a severe `missing_coordinate_words` anomaly because it cannot satisfy the overlay contract. Empty or severe embedded text triggers blank-page detection and, for nonblank pages, real OCR. Tesseract emits TSV word boxes and confidence. Pixel coordinates are scaled back to PDF points before the same quality assessment is applied.

If the configured Tesseract segmentation mode returns zero words for a nonblank page, the backend
performs one deterministic retry with PSM 11 (sparse text). This specifically recovers covers and
other sparse layouts without multiplying OCR work on ordinary pages. QA records both attempts and
the selected mode.

Selection favors good embedded text. OCR wins when embedded words are absent, the embedded layer
has a severe anomaly and OCR is no worse, or OCR improves the score by the configured margin. If
both candidates lack coordinate words, the page uses source `none` and remains explicitly
unacceptable in QA unless the blank-page probe established that it is intentionally blank. All
candidates and the reason remain in QA.

## 6. Blank-page handling

Potential OCR pages are rendered at low DPI in grayscale. A percentile-derived local background and image variance determine whether the page is visually blank. Blank pages keep the visual page but use `data-source=none`; the internal contract permits this with a warning rather than wasting OCR or manufacturing text.

## 7. EPUB package

The builder writes:

- uncompressed first ZIP member `mimetype` at local-header offset zero;
- `META-INF/container.xml`;
- `OEBPS/package.opf` with EPUB 3 metadata and rendition properties;
- one image and one XHTML/SVG page document per selected PDF page;
- a shared CSS file;
- `nav.xhtml` with TOC, page-list, and landmarks.

PDF bookmarks are normalized into a valid nested navigation tree and mapped to selected pages. A subset conversion includes only bookmarks whose destinations are present; otherwise it receives a safe fallback TOC entry.

## 8. Contract validation and hostile EPUB handling

The internal checker is not just a ZIP-open test. It validates:

- safe POSIX member names, duplicates, encryption, symlinks, supported compression, sizes, and CRC;
- container and OPF XML using `defusedxml` with size limits;
- unique identifier, title, language, modified time, and fixed-layout metadata;
- manifest resource existence, uniqueness, media types, and no unmanifested package files;
- spine item validity and `svg` properties;
- nav TOC/page-list targets;
- exactly one page image and stylesheet per page;
- exactly one text layer, valid source, positive finite coordinates inside the viewport;
- one unique image per fixed-layout page.

Remote references, absolute paths, traversal, queries where disallowed, scripts, and unsafe XML are rejected.

## 9. Privacy-controlled LLM review

LLM review is post-conversion QA only. It never determines whether the core EPUB can be produced and never changes source text. Only short samples from meaningfully anomalous pages are sent, capped by page count and characters. Images, full pages, full books, and key values are excluded.

Local commands run without a shell and exchange JSON over standard input/output. Remote endpoints require explicit opt-in, absolute HTTP(S), HTTPS for non-local hosts, a hostname allow-list, no URL credentials, no redirects, bounded response bytes, and strict Pydantic response validation. Suggested corrections are bounded by length and similarity and remain advisory records.

## 10. Cross-page structure

The converter keeps selected word boxes, but not page rasters, until all selected pages have been
processed. This is the minimum cross-page state needed for conservative repeated-margin detection
and heading analysis without running embedded extraction or OCR twice.

Repeated-margin normalization applies only to whole numeric page labels and otherwise retains
changing digits, preventing chapter names such as `Chapter 1` and `Chapter 2` from collapsing into
one removable signature. A signature also includes header/footer zone and left/center/right
alignment. Failure to meet both absolute and fractional occurrence thresholds means retain.

Navigation uses PDF bookmarks first. Automatic detection runs only when bookmarks are absent and
requires an explicit score threshold. Low-confidence books receive the publication-title fallback
instead of a fabricated table of contents.

## 11. Profiles, debug evidence, and accessibility

`custom` retains the historical image strategy. Named archive/standard/mobile profiles select
explicit render DPI and JPEG quality and force full-page rendering, so page overlays cannot be
dropped and the requested size policy remains effective.

Debug evidence is opt-in, must target a new directory, is never packaged, and does not enter the
UUID fingerprint. It contains document-derived thumbnails and samples and is therefore marked as
sensitive local evidence.

Accessibility metadata describes only capabilities actually present: a visual page, searchable
positioned text, page navigation, and reading order. The summary states that OCR may be inaccurate
and illustrations lack individual alternatives. No conformance certification is claimed.

## 12. Streaming, reproducibility, and failure semantics

Conversion iterates selected page numbers. The PDF document stays open, but only the current page raster and OCR image are materialized. The temporary OCR PNG is deleted immediately after recognition. EPUB files are streamed into ZIP members in 1 MiB chunks. QA retains compact per-page records, not images.

Output identity uses a UUIDv5 fingerprint over the input SHA-256 and output-affecting settings. ZIP ordering and timestamps are deterministic. OCR bytes may differ across Tesseract or traineddata versions, so those versions are recorded.

EPUB and QA have independent staging files. The EPUB is contract-checked before commit. Existing destinations are moved to rollback paths; QA is installed first and EPUB last so a pre-EPUB failure cannot leave a newly successful-looking EPUB. Any failure removes staged files and restores existing files where atomic filesystem operations succeed.

## 13. Tradeoffs and limits

- A visual page image is larger than reflowed text but is the only general method that preserves arbitrary scanned layouts.
- Word-level spans give search and selectable coordinates without pretending to reconstruct semantic paragraphs.
- Direct source-image reuse is conservative; rendering is preferred over silently omitting vector overlays or annotations.
- Image-only pages require a system OCR binary because a Python-only placeholder would not be a real OCR backend.
- The internal checker enforces the project contract, while external EPUBCheck remains a separate standards implementation.

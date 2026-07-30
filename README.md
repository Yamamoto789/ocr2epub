# ocr2epub

`ocr2epub` is an offline-first Python 3.11+ command-line converter for turning PDF books into EPUB 3 fixed-layout publications. Each selected PDF page remains a separate visual page, backed by the original full-page scan when it can be reused safely or by a deterministic page render otherwise. Searchable text is emitted as word-level, page-coordinate XHTML overlays.

The converter supports both PDFs with usable embedded OCR text and image-only scans. Embedded text is scored page by page. Only pages that are empty, malformed, low quality, or missing coordinate words fall back to a real local Tesseract OCR backend.

## Core guarantees

- EPUB 3 fixed layout (`rendition:layout=pre-paginated`), not reflowed prose.
- One XHTML/SVG document per selected PDF page.
- Full-page scan or render retained as the visual source, including illustrations.
- Word-level searchable text spans aligned to PDF page coordinates.
- Per-page embedded-text quality decisions and OCR fallback evidence.
- Machine-readable JSON QA report with hashes, metrics, anomalies, sources, and contract results.
- Memory-bounded conversion: one PDF page and one full-resolution raster are retained in memory at
  a time; lightweight selected word boxes are retained for cross-page structure analysis.
- Conservative repeated header/footer removal from the search layer only; page artwork is unchanged.
- PDF-bookmark-first navigation with deterministic heading detection when bookmarks are absent.
- Named archive, standard, and mobile raster profiles plus an opt-in staged debug evidence directory.
- Staged, contract-checked, fsynced output with rollback protection for the EPUB/QA pair.
- Optional LLM review is explicit opt-in, snippet-only, schema-validated, and never edits source text automatically.
- No server, database, telemetry, browser state, cloud account, or API key is required for normal conversion.

## Requirements

- Python 3.11 or newer.
- Python dependencies declared in `pyproject.toml`.
- Tesseract 5.x on `PATH` for image-only pages or bad-page fallback.
- The requested Tesseract traineddata files, such as `eng`, `chi_sim`, or `chi_tra`.

Tesseract is a real external runtime dependency, not a mock. Verify it before a long conversion:

```bash
ocr2epub doctor --ocr-languages chi_tra+eng
```

## Installation

```bash
python -m venv .venv
# Linux/macOS: . .venv/bin/activate
# Windows PowerShell: .venv\Scripts\Activate.ps1
python -m pip install .
```

For development gates:

```bash
python -m pip install '.[dev]'
```

## Quick start

Convert a Chinese OCR PDF, reusing good embedded text and falling back to local OCR only where needed:

```bash
ocr2epub convert input.pdf output.epub \
  --language zh-Hant \
  --ocr-languages chi_tra+eng \
  --output-profile standard \
  --progress json
```

The default QA report is written beside the EPUB as `output.qa.json`.

Run a controlled representative-page smoke without converting the whole book:

```bash
ocr2epub convert input.pdf smoke.epub \
  --pages 1,9,100,800 \
  --language zh-Hant \
  --ocr-languages chi_tra+eng
```

Inspect PDF capabilities and per-page embedded-text quality:

```bash
ocr2epub inspect input.pdf --output inspection.json
```

Validate an existing EPUB with the internal ZIP, OPF, navigation, fixed-layout, resource, path-safety, and coordinate contracts:

```bash
ocr2epub check output.epub --output epub-contract.json
```

Use the safe example configuration:

```bash
ocr2epub convert input.pdf output.epub --config examples/config.toml
```

Command-line values override the TOML file.

## Page decision pipeline

For every selected page, the converter:

1. extracts embedded text and word boxes with PyMuPDF;
2. scores Unicode quality, information content, repeated text, OCR-like corruption, and bounding-box validity;
3. checks a low-resolution raster only when OCR may be needed, so visually blank pages are not sent to OCR;
4. invokes Tesseract TSV OCR only when required, retries sparse-text PSM 11 only when the primary
   segmentation returns zero words, and maps image pixels back to PDF points;
5. chooses embedded or OCR text using quality and severity, while preserving both decision records in QA;
6. verifies a safe axis-aligned full-page PNG/JPEG against a low-resolution complete-page render
   before reusing it; any visible overlay or ambiguity forces a complete page render;
7. compares selected text across pages and conservatively omits recurring margin lines from the
   search layer only;
8. uses PDF bookmarks, or deterministic high-confidence headings when bookmarks are absent, to
   create navigation;
9. writes the page image and searchable word spans into a fixed-layout XHTML/SVG page;
10. packages the EPUB deterministically and validates it before committing either final output.

A nonblank image-only page cannot silently become a successful textless EPUB. Missing Tesseract or
traineddata produces an actionable error and leaves existing outputs intact. If an invoked OCR
backend legitimately returns no coordinate words, the visual page is retained with source `none`
and the QA report records `ocr_returned_no_words`; no empty source `ocr` layer is manufactured.

## Fixed-layout representation

For complete rendered pages, the EPUB viewport uses the renderer's actual pixel dimensions. For a
safely reused embedded page raster, it is derived from PDF points and `image_dpi`:

```text
viewport_px = round(page_points * image_dpi / 72)
```

The page scan is placed in SVG using its PDF-page bounding box. Each embedded or OCR word box is
scaled by the same factors and emitted as an absolutely positioned XHTML span. PyMuPDF embedded
boxes from rotated PDF pages are first transformed into the displayed page coordinate system. The
visual image remains authoritative; the nearly transparent text exists for search and selection.

When a PDF already contains one safe full-page raster, the original compressed PNG/JPEG bytes are
reused only after a low-resolution visual equivalence probe confirms that no visible text, vector,
annotation, or other overlay would be omitted. This avoids recompression and preserves
illustrations exactly. Pages with rotation, annotations, unsupported image encodings, multiple
competing full-page images, oversized non-bilevel image payloads, or a failed equivalence probe are
rendered instead.

### Search-layer structure

With the default `--running-text-mode auto`, only lines whose normalized text, vertical margin
zone, and coarse horizontal alignment recur on enough selected pages are omitted from searchable
spans. Whole numeric page labels are normalized across pages. Body text, low-frequency margin text,
and changing labels are retained. The full visual page remains untouched, and QA records every
signature and removed-word count. Use `--running-text-mode off` to disable this pass.

`--toc-mode auto` prefers valid PDF bookmarks. Only when none exist does it score short heading
lines using chapter patterns, relative word-box height, centering, and page position. Candidates
below `--toc-confidence-threshold` are not promoted. `bookmarks` disables fallback detection, while
`none` suppresses structural entries and leaves the required publication-title fallback.

### Output profiles and debug evidence

`--output-profile custom` preserves explicit image settings. Named profiles force a complete page
render so their size promise cannot be bypassed by a large embedded raster:

| Profile | DPI | JPEG quality | Intended use |
| --- | ---: | ---: | --- |
| `archive` | 180 | 92 | Higher-fidelity local archive |
| `standard` | 144 | 85 | General readers |
| `mobile` | 110 | 78 | Smaller handheld copy |

Profiles never crop or reflow a page; illustrations remain in the page image.

`--debug-dir NEW_DIRECTORY` explicitly writes bounded `inspect`, `selected`, `rendered`, and
`packaged` evidence. The path must not already exist and is never deleted or packaged. It contains
text samples and page thumbnails, so review it before sharing. Enabling it does not change the EPUB
UUID or bytes.

## QA report

The JSON report uses schema version `1.1`. It includes:

- input path, bytes, SHA-256, page count, metadata, and bookmark count;
- public conversion configuration and selected page numbers;
- generator and OCR backend versions;
- per-page embedded/OCR/selected scores and sources;
- character and word counts, coordinate coverage, Unicode anomalies, confidence, and fallback reason;
- Tesseract PSM attempts, selected PSM, and whether sparse-text retry recovered words;
- visual blank metrics;
- image strategy, dimensions, bytes, media type, and SHA-256;
- short text sample and full selected-text SHA-256;
- repeated-margin signatures/removal counts and TOC source/candidates;
- output profile and effective image settings;
- optional debug-evidence location and disclosure warning;
- optional structured LLM review records;
- internal EPUB contract errors, warnings, and statistics.

The report stores the configured API-key environment variable name only. It never stores the key value.

## Optional LLM review

LLM review is disabled by default and is not required for conversion. It examines only short snippets from already flagged pages. Images, full pages, the full book, and credentials are not sent.

A local command provider reads one JSON request from standard input and must return the documented JSON schema:

```bash
ocr2epub convert input.pdf output.epub \
  --llm-provider command \
  --llm-command 'local-reviewer --json' \
  --llm-max-pages 10 \
  --llm-snippet-characters 240
```

The remote OpenAI-compatible provider requires an explicit HTTPS host allow-list and reads the API key from the named environment variable. Redirects are refused. Localhost may use HTTP. Invalid, incomplete, oversized, or unbounded responses degrade to a QA error record; they never rewrite the EPUB text.

## Reproducibility and atomicity

The publication UUID is derived from the input SHA-256 and output-affecting configuration. ZIP member order, timestamps, compression settings, and JSON ordering are deterministic. Byte-for-byte output is expected for the same input, configuration, dependency versions, and OCR backend version.

EPUB and QA files are first written to same-directory staging paths. The EPUB is internally validated before commit. Existing outputs are moved to rollback files, QA is installed first, and EPUB last. Any commit failure removes newly installed files and restores previous outputs where the filesystem permits atomic replacement.

## Tests

```bash
python -m compileall -q src tests
PYTHONPATH=src python tools/quality_gate.py --root .
python -m ruff check .
python -m black --check src tests
python -m mypy src tests
python -m pytest -ra
python -m pytest --cov=ocr2epub --cov-report=term-missing
```

The test suite labels tests that execute real external OCR with `integration`. The image-only E2E
fixture first verifies that its PDF has no embedded text and then asserts that Tesseract supplied
the selected coordinate layer. Unit tests also cover output rollback, deterministic EPUB
packaging, path traversal rejection, manifest/spine/navigation consistency, repeated-margin
conservatism, automatic TOC thresholds, profile dimensions, debug determinism, accessibility
metadata, LLM privacy boundaries, and TSV coordinate scaling.

`epubcheck` is recommended as an additional external conformance gate when version 5.3.0 or another current release is installed:

```bash
epubcheck output.epub
```

## Known limits

- Tesseract is the only implemented OCR backend, although the backend interface is pluggable.
- Password-protected PDFs are rejected.
- The EPUB is intentionally fixed layout and does not provide reflowed semantic paragraphs.
- Automatic TOC detection is conservative and may leave books with unusual heading typography at
  the publication-title fallback; PDF bookmarks remain preferred.
- Search-layer header/footer removal does not erase those marks from page images.
- Search and selection behavior varies among EPUB readers, especially for invisible positioned CJK text.
- The converter does not perform geometric dewarping, handwriting recognition, or page-language auto-detection.
- Very complex vector PDFs are rasterized for visual fidelity; vector objects are not reconstructed as EPUB vectors.
- External `epubcheck` is separate from the built-in contract validator.

See [docs/DESIGN.md](docs/DESIGN.md) for architecture and tradeoffs and [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) for dependency licensing.

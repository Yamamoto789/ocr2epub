# ocr2epub

[繁體中文說明 → README.zh-Hant.md](README.zh-Hant.md)

`ocr2epub` is a Python 3.11+ converter (CLI + Streamlit UI) for turning PDF books into reflowable EPUB 3 publications. Embedded or OCR text is emitted as real, selectable XHTML characters. Full-page scans are not copied into ordinary body pages: only covers, substantial independently placed illustrations, and necessary no-text fallbacks are retained as images.

For scanned books the recommended OCR engine is **LLM vision OCR** (`--ocr-backend llm-vision`): DeepSeek-OCR-2 (via Novita or local vLLM), Claude, GPT-4o, or Gemini transcribe each page image with far higher accuracy than traditional local OCR, and table regions found by the CPU layout detector are extracted as structured Markdown tables. The Streamlit UI defaults to this engine. A fully offline Tesseract backend remains available as the fallback engine when nothing may leave the machine.

The converter supports both PDFs with usable embedded OCR text and image-only scans. Embedded text is scored page by page. Only pages that are empty, malformed, low quality, or missing coordinate words fall back to the configured OCR backend.

## Core guarantees

- EPUB 3 reflowable layout (`rendition:layout=reflowable`).
- Real XHTML paragraphs rather than transparent coordinate overlays.
- Cover and independently placed illustrations retained without packaging every scanned page.
- Full-page image fallback only when a nonblank page has no usable embedded or OCR text.
- Per-page embedded-text quality decisions and OCR fallback evidence.
- Machine-readable JSON QA report with hashes, metrics, anomalies, sources, and contract results.
- Memory-bounded conversion: one PDF page is processed at a time; lightweight selected word boxes
  are retained for cross-page structure analysis.
- Conservative repeated header/footer removal from emitted body text.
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

Validate an existing EPUB with the internal ZIP, OPF, navigation, reflowable-text, resource, and path-safety contracts:

```bash
ocr2epub check output.epub --output epub-contract.json
```

Use the safe example configuration:

```bash
ocr2epub convert input.pdf output.epub --config examples/config.toml
```

Command-line values override the TOML file.

## LLM vision OCR backend

For scanned books where Tesseract quality is insufficient, switch the OCR backend to
`llm-vision`, which drives any LLM vision endpoint through a pluggable, auto-selected
provider. The page image is base64-encoded and sent to the model; the returned text is
parsed into synthetic word boxes so the downstream reflowable pipeline still works.

Two transports are built in and auto-selected from the endpoint/model:

- `openai` — any OpenAI-compatible chat completions endpoint: local vLLM serving
  DeepSeek-OCR-2, Ollama serving Qwen2.5-VL, or cloud Novita DeepSeek OCR, OpenAI
  GPT-4o/mini, Google Gemini OpenAI-compat, OpenRouter.
- `anthropic` — Claude Messages API (`api.anthropic.com`), best for complex layouts.

The model is auto-selected when omitted (e.g. `api.anthropic.com` → `claude-sonnet-4-5`,
`api.novita.ai` → `deepseek/deepseek-ocr-2`). Override with `--ocr-llm-model` anytime,
and force a transport with `--ocr-llm-provider openai|anthropic` (default `auto`).

Local DeepSeek-OCR via Ollama (easiest fully-local setup: no API key, no GPU required,
content never leaves the machine). Install [Ollama](https://ollama.com) 0.13.0+, pull the
model once, then convert:

```bash
winget install Ollama.Ollama   # or download from ollama.com
ollama pull deepseek-ocr:3b
ocr2epub convert input.pdf output.epub \
  --ocr-backend llm-vision \
  --ocr-llm-endpoint http://127.0.0.1:11434/v1/chat/completions \
  --ocr-llm-model deepseek-ocr:3b \
  --force-ocr \
  --language zh-Hant
```

Ollama uses the GPU when one is available and falls back to pure CPU otherwise. This is
also the default preset in the Streamlit UI (`本地 Ollama · DeepSeek-OCR`).

Long conversions can be made resumable with `--ocr-cache-dir DIR`: every recognized page
is cached immediately, so rerunning the same command after an interruption skips
already-recognized pages instead of calling the OCR backend again. The cache key covers
the input PDF hash and every OCR-affecting setting, and cached runs produce byte-identical
output. The Streamlit UI enables this by default under `tmp/ocr-cache`.

Local DeepSeek-OCR-2 via vLLM (privacy-preserving, no API key, best reading order):

```bash
ocr2epub convert input.pdf output.epub \
  --ocr-backend llm-vision \
  --ocr-llm-endpoint http://127.0.0.1:8000/v1/chat/completions \
  --ocr-llm-model deepseek-ai/DeepSeek-OCR-2 \
  --language zh-Hant
```

Cloud DeepSeek-OCR 2 via Novita (~$0.05 per 1000 pages). Set the API key in the named
environment variable and allow-list the HTTPS host:

```bash
export NOVITA_API_KEY=sk-...
ocr2epub convert input.pdf output.epub \
  --ocr-backend llm-vision \
  --ocr-llm-endpoint https://api.novita.ai/v3/openai/chat/completions \
  --ocr-llm-api-key-env NOVITA_API_KEY \
  --ocr-llm-allowed-hosts api.novita.ai \
  --language zh-Hant
```

Anthropic Claude (auto-detected from the host; model defaults to claude-sonnet-4-5):

```bash
export ANTHROPIC_API_KEY=sk-ant-...
ocr2epub convert input.pdf output.epub \
  --ocr-backend llm-vision \
  --ocr-llm-endpoint https://api.anthropic.com/v1/messages \
  --ocr-llm-api-key-env ANTHROPIC_API_KEY \
  --ocr-llm-allowed-hosts api.anthropic.com \
  --language zh-Hant
```

Verify the backend before a long conversion:

```bash
ocr2epub doctor --ocr-backend llm-vision \
  --ocr-llm-endpoint http://127.0.0.1:8000/v1/chat/completions \
  --ocr-llm-model deepseek-ai/DeepSeek-OCR-2
```

Plugging in your own API: subclass `ocr2epub.ocr.llm.LLMOCRProvider` (implement
`transcribe`), then `register_provider("your-name", YourProvider)` and select it with
`--ocr-llm-provider your-name`. Notes: remote endpoints must use HTTPS and an explicit
host allow-list; localhost may use HTTP without an API key. Large page images are
downscaled to `--ocr-llm-max-image-edge` (default 1568px) before upload. Because LLM OCR
returns text without per-word coordinates, margin-line removal by position and
illustration cropping become heuristic on this backend; prefer PDF bookmarks for
navigation. `openai-vision` remains as a backward-compat alias that forces the
OpenAI-compatible transport.

## Layout detection (hybrid OCR)

For scanned books with tables and figures, enable CPU layout detection to find those
regions cheaply before OCR, then route them precisely:

- **figure** regions are cropped as precise illustrations (replacing the legacy
  heuristic illustration detection);
- **table** regions are sent to the LLM OCR backend with a table prompt; the Markdown
  reply is parsed into a structured XHTML `<table>` (searchable, copyable, reflowable).
  Pass `--layout-retain-tables` to also keep the table image alongside the structured
  table (default: the structured table replaces the image);
- overlapping regions (e.g. a large figure containing a small table) are merged so
  nothing is duplicated.

Layout detection runs on CPU via PicoDet (PaddleOCR PP-Structure), ~17 ms/page — no GPU
needed. Install the optional extra first:

```powershell
python -m pip install '.[layout]'
```

Then combine it with an LLM OCR backend (tables → LLM, figures → precise crops, text →
existing pipeline):

```bash
ocr2epub convert input.pdf output.epub \
  --ocr-backend llm-vision \
  --ocr-llm-endpoint https://api.novita.ai/v3/openai/chat/completions \
  --ocr-llm-api-key-env NOVITA_API_KEY --ocr-llm-allowed-hosts api.novita.ai \
  --layout-backend paddle --layout-model PicoDet-S_layout_3cls \
  --language zh-Hant
```

`--layout-backend none` (default) keeps the legacy heuristic illustration path. Verify
the layout backend with `ocr2epub doctor --layout-backend paddle`. Note: PaddlePaddle
3.3.0 has a CPU oneDNN regression; the `[layout]` extra pins `paddlepaddle==3.2.2` to
avoid it.

**23-class models:** `--layout-model PP-DocLayout-S` (or `-L`) detects 23 layout
categories (titles, formulas, headers, footers, captions, …) instead of 3.
Figures still become illustrations and tables still become structured XHTML
tables; header/footer regions are removed precisely (replacing the heuristic
repetition pass) and title regions are recorded in QA for future TOC use. Body
text, formulas, and captions flow through the existing text pipeline.

**Concurrency:** table extraction sends each table region to the LLM in parallel
up to `--ocr-llm-max-concurrency` (default 4) concurrent requests, so a page
with many tables finishes in one round-trip instead of serially.

**Streamlit UI:** layout detection is on by default in LLM mode and can be
toggled under 進階設定. It is disabled automatically when the `[layout]` extra
is not installed.

## Local UI

Install the optional UI dependency and start the local-only Streamlit app:

```powershell
python -m pip install ".[ui]"
python -m streamlit run streamlit_app.py
```

The app opens at `http://127.0.0.1:8501`. The main screen carries only what a
conversion needs — PDF source (upload or local path), OCR engine (本機
DeepSeek-OCR via Ollama, 雲端 DeepSeek-OCR via Novita, or 離線 Tesseract),
output name, language, sample pages, and resume — with metadata, endpoint/model
overrides, DPI, image profile, TOC source, layout detection, and running-text
removal under a single 進階設定 expander. Any provider the library supports is
reachable by overriding endpoint and model there.

Runs report live page-level progress with an estimated time remaining, then
deterministic refinement, contract validation, suspicious OCR-symbol reporting,
and downloads for the EPUB, QA JSON, and acceptance JSON. A line under the
buttons always states where page images go: local-only, or the named upload
host.

UI jobs are isolated under `tmp/ui-jobs`. The app binds only to localhost,
disables Streamlit usage telemetry, keeps LLM review disabled, and never sends
book content to a remote service.

## Page decision pipeline

For every selected page, the converter:

1. extracts embedded text and word boxes with PyMuPDF;
2. scores Unicode quality, information content, repeated text, OCR-like corruption, and bounding-box validity;
3. checks a low-resolution raster only when OCR may be needed, so visually blank pages are not sent to OCR;
4. invokes Tesseract TSV OCR only when required, retries sparse-text PSM 11 only when the primary
   segmentation returns zero words, and maps image pixels back to PDF points;
5. chooses embedded or OCR text using quality and severity, while preserving both decision records in QA;
6. classifies retained imagery: the first page and visually rich internal covers are kept, while
   independently placed substantial image regions are cropped as illustrations;
7. compares selected text across pages and conservatively omits recurring margin lines;
8. uses PDF bookmarks, or deterministic high-confidence headings when bookmarks are absent, to
   create navigation;
9. reconstructs reading-order blocks as ordinary reflowable XHTML paragraphs;
10. packages the EPUB deterministically and validates it before committing either final output.

A nonblank image-only page cannot silently become a successful textless EPUB. Missing Tesseract or
traineddata produces an actionable error and leaves existing outputs intact. If an invoked OCR
backend legitimately returns no words, that page alone is retained as an image with source `none`
and the QA report records `ocr_returned_no_words`; no empty source `ocr` layer is manufactured.

## Reflowable representation

Selected word boxes are grouped by PDF block and line, then joined into XHTML paragraphs in reading
order. CJK text is joined without artificial spaces; Latin text retains word spacing and simple
line-end hyphenation is repaired. The result is visible, selectable text that readers can resize,
search, copy, and reflow.

The converter deliberately rejects a full-page scan as an “illustration” on a page that already has
usable text. Covers are rendered responsively. On digitally composed PDFs, independent image regions
covering a meaningful portion of the page are cropped and retained. A scanned page whose illustration
is inseparably baked into the same raster as all body text is not automatically copied wholesale.

### Text structure

With the default `--running-text-mode auto`, only lines whose normalized text, vertical margin
zone, and coarse horizontal alignment recur on enough selected pages are omitted from body text.
Whole numeric page labels are normalized across pages. Body text, low-frequency margin text,
and changing labels are retained, and QA records every
signature and removed-word count. Use `--running-text-mode off` to disable this pass.

`--toc-mode auto` prefers valid PDF bookmarks. Only when none exist does it score short heading
lines using chapter patterns, relative word-box height, centering, and page position. Candidates
below `--toc-confidence-threshold` are not promoted. `bookmarks` disables fallback detection, while
`none` suppresses structural entries and leaves the required publication-title fallback.

### Output profiles and debug evidence

`--output-profile custom` preserves explicit image settings. Named profiles control cover,
illustration, and fallback-image rendering:

| Profile | DPI | JPEG quality | Intended use |
| --- | ---: | ---: | --- |
| `archive` | 180 | 92 | Higher-fidelity local archive |
| `standard` | 144 | 85 | General readers |
| `mobile` | 110 | 78 | Smaller handheld copy |

Profiles do not affect the reflowable body text.

`--debug-dir NEW_DIRECTORY` explicitly writes bounded `inspect`, `selected`, `rendered`, and
`packaged` evidence. The path must not already exist and is never deleted or packaged. It contains
text samples and page thumbnails, so review it before sharing. Enabling it does not change the EPUB
UUID or bytes.

## QA report

The JSON report uses schema version `1.2`. It includes:

- input path, bytes, SHA-256, page count, metadata, and bookmark count;
- public conversion configuration and selected page numbers;
- generator and OCR backend versions;
- per-page embedded/OCR/selected scores and sources;
- character and word counts, Unicode anomalies, confidence, and fallback reason;
- Tesseract PSM attempts, selected PSM, and whether sparse-text retry recovered words;
- visual blank metrics;
- retained-image count, roles, strategy, dimensions, bytes, media type, and SHA-256;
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
the selected text. Unit tests also cover output rollback, deterministic EPUB
packaging, path traversal rejection, manifest/spine/navigation consistency, repeated-margin
conservatism, automatic TOC thresholds, profile dimensions, debug determinism, accessibility
metadata, LLM privacy boundaries, illustration cropping, and TSV coordinate scaling.

`epubcheck` is recommended as an additional external conformance gate when version 5.3.0 or another current release is installed:

```bash
epubcheck output.epub
```

## Known limits

- The `llm-vision` OCR backend drives any LLM vision endpoint through a pluggable,
  auto-selected provider: OpenAI-compatible (DeepSeek-OCR via Novita or local vLLM,
  OpenAI, Gemini-compat, OpenRouter) or Anthropic Claude. It returns text without
  per-word coordinates, so coordinate-precise features (margin-line removal by position,
  illustration cropping) become heuristic on this backend; reading order and paragraph
  reconstruction remain correct.
- Password-protected PDFs are rejected.
- Paragraph reconstruction is heuristic because PDF and OCR word boxes do not encode complete ebook
  semantics.
- Automatic TOC detection is conservative and may leave books with unusual heading typography at
  the publication-title fallback; PDF bookmarks remain preferred.
- Illustrations baked into the same full-page scan as body text are retained only when they can be
  separated confidently; the converter will not duplicate every scan to avoid missing one.
- The converter does not perform geometric dewarping, handwriting recognition, or page-language auto-detection.
- Complex vector illustrations are not reconstructed as EPUB vectors.
- External `epubcheck` is separate from the built-in contract validator.

See [docs/DESIGN.md](docs/DESIGN.md) for architecture and tradeoffs and [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) for dependency licensing.

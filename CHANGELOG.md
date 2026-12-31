# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/), and this project adheres to
[Semantic Versioning](https://semver.org/).

## [0.4.0] — 2027-01-01

- Desktop packages for Apple Silicon and Windows x64 with embedded Python, Tesseract, Chinese OCR data and local BERT proofreading.
- Apple Vision OCR, original-page review, resumable proofreading, correction export and vertical column handling.
- Browser-only single-page demo with editable text and EPUB export.

### LLM-based OCR and layout detection in the source distribution

A hybrid OCR pipeline that combines a lightweight CPU layout detector (PicoDet) with
LLM vision OCR (DeepSeek-OCR-2 / Claude / GPT-4o / Gemini), replacing the
Tesseract-only local algorithm. Backwards compatible: `--layout-backend none`
and `--ocr-backend tesseract` (the defaults) reproduce the previous behavior.

### Added

- **Resumable conversions (`--ocr-cache-dir`)**: every recognized page is
  written immediately to a per-page OCR result cache keyed by input SHA-256 +
  OCR configuration + package version (`ocr_cache.py`). Rerunning after an
  interruption reuses cached pages without calling the OCR backend (cached
  pages don't even need the backend online); changing the PDF, model, prompt,
  or DPI yields a cold cache. Output bytes are identical to an uncached run.
  Enabled by default in the UI (`tmp/ocr-cache`), opt-in on the CLI.
- **Conversion ETA**: the UI progress bar and status log now show an estimated
  time remaining, computed from the running average of already-processed pages
  (`預計剩餘 X 分 X 秒`), plus total elapsed time on completion.
- **LLM-first Streamlit UI**: the OCR engine choice (LLM OCR vs 本機 Tesseract) is
  now a top-level control, defaulting to LLM OCR with connection presets
  (DeepSeek-OCR via Novita, OpenAI, Anthropic Claude, Google Gemini, local
  vLLM/custom). Engine and layout-detection settings moved out of the `st.form`
  so they react immediately (the old in-form checkbox never expanded its
  settings until a rerun). Layout detection defaults to on in LLM mode.
  Tesseract-only options (PSM) are hidden in LLM mode.
- **Local Ollama preset**: the UI's default LLM preset is now
  `本地 Ollama · DeepSeek-OCR`（`http://127.0.0.1:11434/v1/chat/completions` +
  `deepseek-ocr:3b`）— fully local, no API key, GPU-accelerated when available.
  README documents the `winget install Ollama.Ollama` + `ollama pull deepseek-ocr:3b`
  setup. Verified end-to-end on real scanned zh-Hant book pages (~8 s/page on a
  GTX 1080).
- **Markdown artifact stripping** (`strip_markdown_artifacts` in
  `ocr/llm_vision.py`): OCR-tuned VLMs (DeepSeek-OCR especially) emit `#`
  headings, `**bold**`, `<sup>`/`<hr>` markup even when prompted for plain text;
  the page-transcription path now strips unambiguous markup before word-box
  synthesis (the table path keeps raw Markdown by design).
- **Chat-mode contamination defenses** (`sanitize_transcription`): DeepSeek-OCR
  under a generic instruction prompt intermittently leaks chat-role labels
  (`system`/`用户`) as leading lines, emits `<seg_N>`/`<|...|>`/pseudo-tag
  tokens, or derails entirely into conversational replies and repetition loops
  (observed on 368 of 629 pages of a real book). Three fixes: (1) models whose
  name contains `deepseek-ocr` now default to the native `Free OCR.` training
  prompt instead of the generic instruction prompt (explicit `--ocr-llm-prompt`
  still wins); (2) leading role-label lines are dropped and pseudo-tags
  stripped; (3) runs of 3+ identical consecutive lines or sentences are
  collapsed to two occurrences.
- **LLM vision OCR backend** (`ocr/llm/`): pluggable `LLMOCRProvider`
  interface with built-in `OpenAICompatibleProvider` (DeepSeek-OCR-2 via Novita or
  local vLLM, OpenAI, Gemini-compat, OpenRouter) and `AnthropicProvider`
  (Claude Messages API). Provider and model are auto-selected from the
  endpoint when omitted (`api.anthropic.com` → `claude-sonnet-4-5`,
  `api.novita.ai` → `deepseek/deepseek-ocr-2`). Custom providers can be
  registered via `register_provider`. Page images are base64-uploaded; large
  images are downscaled to `ocr_llm_max_image_edge` (default 1568px). Remote
  endpoints require HTTPS + an explicit host allow-list + an API key env var.
- **CPU layout detection** (`layout/`): `PaddleLayoutDetector` wrapping
  PaddleOCR PicoDet (~17 ms/page, no GPU). Produces `LayoutRegion` boxes in PDF
  points; overlapping regions are merged. Optional `[layout]` extra
  (`paddleocr` + `paddlepaddle==3.2.2` to avoid the 3.3.0 oneDNN regression).
- **Hybrid routing**: figure regions → precise illustration crops (replacing the
  legacy heuristic); table regions → LLM OCR with a table prompt → parsed
  Markdown → structured XHTML `<table>` (searchable, copyable, with CSS);
  header/footer regions → precise removal; title regions recorded in QA.
- **23-class models**: `--layout-model PP-DocLayout-S/L` detects 23 layout
  categories (titles, formulas, headers, footers, captions, …); labels are
  categorized via `layout/labels.py` so the converter routes any model's output
  uniformly.
- **Concurrency**: table extraction renders crops serially (MuPDF is not
  thread-safe) and sends LLM requests in parallel up to `ocr_llm_max_concurrency`
  (default 4).
- **CLI / doctor**: `--ocr-backend {tesseract,llm-vision,openai-vision}`,
  `--ocr-llm-*` flags, `--layout-backend {none,paddle}`, `--layout-*` flags,
  `--layout-retain-tables`, `--ocr-llm-max-concurrency`. `doctor`
  checks the selected OCR and layout backends.
- **Streamlit UI**: "LLM 與版面偵測（選用）" panel to enable LLM OCR
  (endpoint/model/API-key host/concurrency) and/or CPU layout detection
  (model/threshold/retain-tables), with a cloud-upload warning. LLM
  *review* stays off; only the LLM *OCR* backend is opt-in.
- **Config**: `ocr_llm_*` and `layout_*` fields in `ConversionConfig` with
  validation; `public_dict()` redacts `ocr_llm_endpoint`/`ocr_llm_prompt`.
- **QA report**: per-page `layout_regions` + `layout_diagnostics`; generator
  records the layout backend version.
- **Startup script**: `start.ps1` bootstraps the venv + deps and runs a
  conversion (or the UI) for a chosen mode (local vLLM / Novita / Claude / Tesseract).
- Tests: `tests/test_llm_vision_ocr.py`, `tests/test_layout.py`,
  `tests/test_tables.py` covering provider auto-selection, mocked HTTP,
  markdown-table parsing, XHTML table rendering, label routing, overlap merge,
  precise running-text removal, and config validation.

### Changed

- `create_ocr_backend` factory dispatches `llm-vision` (auto-selects provider)
  and `openai-vision` (backward-compat alias forcing the OpenAI-compatible
  transport).
- `PDFSource.create_retained_images` accepts `layout_regions: tuple | None`
  (`None` → legacy heuristic; a tuple → layout mode, even if empty) and a new
  `render_region_image` helper for clipping arbitrary regions.
- `EpubPageEntry` carries `tables`; `_page_xhtml` renders `<table>` with
 escaping; stylesheet adds table CSS.
- `PageReport` carries `layout_regions` / `layout_diagnostics`.

### Notes

- Cost estimates (local vs cloud) live in the `llm-ocr-options` canvas.
- Privacy: local vLLM/Qwen keeps content on-machine; cloud APIs upload
  page/table images to the provider.

# QA report contract

The converter writes UTF-8 JSON with `schema_version` currently equal to `1.1`.

## Top level

- `generator`: converter, Python, PyMuPDF, Pillow, and OCR backend versions.
- `input`: path, byte length, SHA-256, PDF pages, metadata, and bookmark count.
- `configuration`: validated settings and the exact selected PDF page numbers. It contains the API
  key environment-variable name, never the key value. Configured LLM commands and endpoints are
  represented only as `<configured>` so command arguments or URL paths cannot leak into QA.
- `summary`: page counts by selected text source and image strategy, OCR/blank/anomaly counts,
  aggregate quality/confidence, EPUB contract counts, streaming model, and atomic-commit statement.
- `pages`: ordered page records.
- `llm`: disabled/completed/degraded status, bounded review count, and no-auto-modification flag.

## Per-page record

Each entry includes:

- PDF page number and point dimensions;
- selected source (`embedded`, `ocr`, or `none`), score, acceptability, text/word counts, metrics,
  anomalies, sample, and SHA-256;
- embedded candidate score, metrics, anomalies, and counts;
- whether OCR ran, OCR score, acceptability, counts, mean confidence, anomalies, and metrics;
- fallback/selection reason;
- blank-probe result and measurements;
- page-image source (`embedded` or `rendered`), media type, pixel dimensions, byte length, and
  SHA-256;
- structured LLM review items, when requested.

## Quality anomalies

Current anomaly names include, depending on input:

- `no_text`, `very_low_text`, `missing_coordinate_words`;
- `control_characters`, `replacement_characters`, `private_use_characters`;
- `low_printable_ratio`, `possible_mojibake`, `excessive_whitespace`;
- `low_information_repetition`, `long_repeated_character_run`, `repeated_lines`;
- `invalid_bounding_boxes`, `out_of_bounds_text`;
- `moderate_ocr_confidence`, `low_ocr_confidence`, `very_low_ocr_confidence`;
- `visual_blank`, `ocr_disabled_for_unacceptable_text`, `ocr_returned_no_words`.

Consumers should tolerate additional anomaly names in future minor releases.

## Integrity

`text_sha256` hashes the exact selected UTF-8 text. `image_sha256` hashes the exact page image stored
in the EPUB. Input SHA-256 identifies the source PDF bytes. These fields permit page-level audit and
reproduction checks without embedding source content in the report.

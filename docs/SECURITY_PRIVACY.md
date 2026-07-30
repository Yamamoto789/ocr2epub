# Security and privacy model

## Default behavior

Core PDF inspection, rendering, OCR, EPUB generation, and QA are local. No network connection or
API key is required. There is no telemetry, database, browser state, daemon, upload service, or
production deployment component.

## Input handling

- input must be a regular local PDF;
- encrypted PDFs requiring passwords are rejected;
- selected page expressions are range-checked;
- output paths must differ from the input and each other;
- temporary workspaces are deleted automatically;
- OCR images are removed immediately after each page;
- output is not installed until the EPUB contract succeeds.

## EPUB/ZIP safety

The checker rejects absolute paths, parent traversal, backslashes, drive-prefixed names, duplicate
members, symlinks, unsupported compression, very large members, suspicious expansion ratios, and
unresolved package references. XML is parsed with entity-safe `defusedxml`.

## Local OCR

The Tesseract backend executes an argv list without a shell. It verifies the binary, version, and
requested language packs before first use. Nonzero exit codes, timeout, malformed TSV, or nonfinite coordinates raise explicit errors.
An empty OCR result is recorded as `ocr_returned_no_words`. The page uses source `none`, remains
visible, and is marked unacceptable in QA; it does not masquerade as an OCR-backed searchable page.

## LLM review

LLM review is explicit opt-in and downstream of conversion.

- `command` provider: invokes a user-selected local command with JSON on stdin.
- `openai-compatible` provider: accepts only HTTPS endpoints whose hostname appears in
  `llm_allowed_hosts`.
- URL userinfo is rejected.
- redirects are rejected.
- only bounded snippets from anomalous pages are sent.
- images, PDF bytes, complete pages, and complete books are not sent.
- the API key is read from the configured environment variable only for request construction.
- the key is never included in QA, logs, command arguments, or exception messages.
- response bytes, list length, field length, status values, page identity, and snippet identity are
  validated.
- the model cannot modify EPUB files; suggestions remain annotations.

A local command has the operating-system permissions of the invoking user. Review the command as
you would any executable.

## Debug evidence

Debug output is disabled by default. `--debug-dir` must name a path that does not yet exist; the
converter never clears or reuses it. The directory contains bounded text samples, hashes,
configuration evidence, and page thumbnails derived from the input document. It can therefore be
sensitive and must be reviewed before sharing. It is not added to the EPUB, sent to an LLM, or
included in the publication UUID. Existing directories and symbolic-link ancestors are rejected.

## Structural analysis

Running-header/footer and automatic-TOC analysis are deterministic local operations over selected
word boxes. They make no network calls. Header/footer suppression changes searchable overlay words
only; visible page pixels remain authoritative and unchanged. Full candidate text can appear in
the local QA/debug evidence, subject to the same handling requirements as other OCR samples.

## Threat boundary

The project does not sandbox MuPDF, Pillow, Tesseract, or an opted-in local reviewer. Process
untrusted documents inside an OS/container security boundary appropriate to the deployment.

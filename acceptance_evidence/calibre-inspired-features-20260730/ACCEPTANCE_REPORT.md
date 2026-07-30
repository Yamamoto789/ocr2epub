# Calibre-inspired feature acceptance report

Date: 2026-07-30

Status: **PASS WITH LIMITATIONS**

## Scope and licensing boundary

This change independently implements general conversion ideas that are also useful in
Calibre: conservative running-header/footer cleanup for the searchable overlay, staged
debug evidence, bookmark-first/heuristic TOC generation, output profiles, stronger EPUB
contracts, and honest accessibility metadata.

No Calibre source, tests, strings, comments, or data were copied. The visual PDF page
remains authoritative; searchable text is an overlay and never causes illustrations,
page furniture, or original layout to be removed.

## Baseline handoff to ChatGPT Pro

- Git baseline: `8f76e5c6e0663be95584914b3f3ea89dcc919ac9`
- Source ZIP: `calibre-features-source-8f76e5c.zip`
- Size: 2,988,084 bytes
- SHA-256:
  `05003FAEA7A6F9A9F230CB977EF4387D0CF8A822817986614AD8B35E997AFD1B`
- ZIP was built from the Git baseline, excluded credentials/runtime/build/input data,
  passed ZIP integrity/path checks, and produced no credential finding in the
  pre-upload scan.

ChatGPT Pro conversations:

- Initial project design:
  https://chatgpt.com/c/6a6a4124-67d8-83ec-8be7-b34bd6e76160
- OCR validation:
  https://chatgpt.com/c/6a6b12a2-b714-83ec-995d-92242e23931a
- Calibre-inspired implementation and correction:
  https://chatgpt.com/c/6a6b3a34-2eb4-83ec-a403-8cca1afcee0c

## Implemented changes

- Added `custom`, `archive`, `standard`, and `mobile` effective output profiles.
- Added conservative cross-page header/footer detection that only removes repeated
  searchable overlay words. The visual page image is never modified.
- Added bookmark-first TOC behavior and deterministic heuristic TOC fallback when a PDF
  has no bookmarks. Low-confidence candidates do not invent chapters.
- Added opt-in, append-safe debug evidence for inspect/selected/rendered/packaged stages.
  Debug settings do not affect EPUB UUIDs or bytes.
- Expanded internal EPUB validation for decoded image dimensions, IDs and fragments,
  media types, CSS/resource references, fixed-layout invariants, accessibility metadata,
  and pagebreak semantics.
- Added accurate EPUB accessibility metadata and accessible pagebreak labels without
  claiming OCR is human-proofread or that illustrations have descriptions.
- Added a PSM 11 sparse-text retry only when the configured primary Tesseract PSM
  returns no words. QA records every attempt and whether the retry recovered words.
- Added focused and end-to-end tests and updated CLI help, README, architecture, design,
  security/privacy documentation, and example configuration.
- Bumped the local package version to `0.2.0`.

## ChatGPT Pro review and required corrections

The first Pro delivery was not accepted unchanged:

1. It emitted `role="doc-pagebreak"`. Official EPUBCheck 5.3.0 rejected that value with
   `RSC-005`. Pro was given the exact error and corrected its generated XHTML, checker,
   tests, and documentation to retain `epub:type="pagebreak"`, a unique ID, and an
   accessible label without that DPUB role.
2. It initially described source ZIP, patch, and wheel artifacts but did not expose the
   three files as downloadable attachments. Pro was required to attach them and provide
   new sizes and SHA-256 values.

The corrected attachments were downloaded and independently verified:

- Source ZIP: 3,092,331 bytes,
  `49AF008970D8F1AA3A3F75780347860BDEA5D9A9D6C7DD1B676A7D5C9E454C23`
- Unified diff: 826,975 bytes,
  `AB8E718B14996A1CE6E8DFA75E94E23B8C5CD1ADE084685FDC68ED18009E13C6`
- Wheel: 68,077 bytes,
  `58497439780A71688774EBE9355C7119175B404D164BE4A262CFAEEA6C84612C`

The source ZIP has 161 unique members under one top-level directory, no unsafe paths,
no duplicate entries, valid CRCs, and no credential scan finding. The corrected patch
applied cleanly to an isolated worktree at the declared baseline. Its complete suite
passed locally with real Tesseract available: `53 passed`.

The project implementation committed from this workspace is the independently reviewed
local implementation, not a blind replacement by the Pro archive. It additionally
contains the sparse-text OCR retry and the real-book fixes proven below.

## Independent automated gates

- Repository quality gate: 0 findings
- Ruff: pass
- Black format check: pass, 34 files unchanged
- Strict Mypy over `src tests`: pass, 32 source files
- `compileall` over `src tests tools`: pass
- Pytest with real Tesseract visible: 55 passed, 0 skipped
- Coverage: 76% overall
- Wheel build/install and installed CLI smoke conversion: pass
- Local wheel: 67,116 bytes,
  `034A6D9A4D0330F036C32E44F03FB477DC041C0D8A73A8E6657B583B7CF8D6B1`

## Real 1,232-page PDF validation

Input:

- 45,802,070 bytes, 1,232 pages
- SHA-256:
  `A918F84664DD7B3379CDF952D629C3F5DFFA8D5E2F498DACFB53BDE7A6341FDB`

Final EPUB:

- `tmp/full-book-calibre-features-final.epub`
- 310,944,465 bytes
- SHA-256:
  `AAF8109588D26919D9238D5D08A3B6E86FF32566F1073B67C215A658F32CCAC7`
- 1,232 spine/page documents and 1,232 referenced page images
- 46,993 coordinate text spans
- 66 PDF bookmark TOC entries
- Text sources: 1,204 embedded pages, 2 OCR pages, 26 visually blank/no-text pages
- Primary OCR attempts: 2; sparse-text retries: 1; recovered pages: 1
- Internal contract: valid, 0 errors
- Internal warnings: exactly 26 pages with no searchable spans; all are visually blank
- Official EPUBCheck 5.3.0:
  0 fatal / 0 error / 0 warning / 0 info

QA JSON:

- 4,011,619 bytes
- SHA-256:
  `A5243A584B016C55C0C2006D1636F4A4A938492C98FC2844BCD8FF21E376D91E`

EPUBCheck JSON:

- 1,502,325 bytes
- SHA-256:
  `AB8742D4761FE9549CB7E80736F77395F26EC2EDA0B3583DC8D022E50AE68991`

## Visual and OCR acceptance

The EPUB is fixed-layout: each page uses the source page raster as its visual layer and
an absolute-positioned transparent text overlay. Original page 1 and page 100 were
independently rendered from both PDF and EPUB at 955 x 1477 pixels. Aspect-ratio delta
was zero; mean absolute RGB differences were 2.0137 and 6.0794 on a 0-255 scale.
Inspection found the same layout, illustrations, footnotes, and margins.

The second-volume cover on source page 638 returned zero words under PSM 3. The bounded
PSM 11 retry recovered two coordinate words and recorded mean confidence 70.2733 and
quality 0.6283. The page remains honestly flagged below threshold; the full visual cover
is preserved regardless of OCR.

## Limitations and residual risks

- OCR text is not human ground truth. Exact quotation, names, dates, citations, and
  footnotes must be checked against the visible page.
- The optional LLM path remains snippet-only and was not enabled for the full-book build.
  It reviews evidence and never rewrites EPUB text or bounding boxes automatically.
- Hardware readers and every EPUB application were not exhaustively tested. Official
  EPUBCheck and local visual rendering passed, but device-specific behavior remains.
- The page-638 sparse cover text is recovered but remains low confidence.
- No deployment, database migration, production configuration change, feature
  activation, or real-user-data operation was performed.

# Architecture

## Data flow

```text
PDFSource
  -> embedded PageText
  -> quality assessment
  -> optional local OCR PageText
  -> selected PageText
  -> repeated-margin filtering
  -> paragraph reconstruction
  -> reflowable XHTML

PDFSource
  -> cover / independent-illustration / fallback classification
  -> selected PageImageAsset values only
  -> responsive XHTML figures

XHTML + images + navigation + OPF
  -> deterministic EPUB ZIP
  -> internal contract validation
  -> atomic EPUB + QA commit
```

## Components

- `pdf.py`: streaming PDF access, embedded text extraction, blank-page measurements, OCR renders,
  selective image classification, and retained-image rendering.
- `ocr/`: OCR backends. `tesseract.py` is the local Tesseract backend with TSV-to-PDF
  coordinate parsing. `llm_vision.py` is the `LLMVisionOCRBackend` that drives any LLM
  vision endpoint through a pluggable, auto-selected provider. `llm/` holds the public
  extension point: `LLMOCRProvider` (subclass + `register_provider` to plug in your own
  API), built-in `OpenAICompatibleProvider` and `AnthropicProvider`, image encoding, and
  `text_to_word_boxes` synthesis. The `OCRBackend` interface in `base.py` is the
  pluggable contract shared by Tesseract and the LLM backend.
- `layout/`: optional CPU layout detection (`PaddleLayoutDetector` wrapping PaddleOCR
  PicoDet). Produces `LayoutRegion` boxes (figure/table/seal) in PDF points; the
  converter routes figure regions to precise illustration crops and table regions to
  the LLM OCR backend, merging overlaps. `LayoutDetector` in `base.py` is the pluggable
  contract; `none` keeps the legacy heuristic illustration path.
- `quality.py`: per-page text scoring and embedded/OCR selection.
- `structure.py`: repeated running-text removal and fallback TOC heading detection.
- `epub.py`: paragraph reconstruction, reflowable XHTML, navigation, OPF, and deterministic ZIP
  packaging.
- `checks.py`: safe EPUB parsing and ZIP/package/text/resource contract validation.
- `converter.py`: orchestration, QA evidence, staging, validation, and paired atomic commit.

## Memory model

The source document remains open, but full-resolution images are page-local. OCR rasters are
deleted immediately after recognition. Body pages with usable text do not produce final
full-resolution page renders. Lightweight `PageText` word boxes remain available for cross-page
running-text and TOC analysis.

## Image policy

The first source page is the primary cover. Later pages with at most five selected words are also
treated as internal covers only when a low-resolution probe shows unusually dense, high-entropy
visual content. Ordinary title pages do not pass this threshold.

Independent illustration candidates must be axis-aligned, cover 3–72% of the page, and meet
minimum width and height ratios. Near-duplicate candidates are collapsed. Accepted regions are
rendered as clipped JPEG or PNG assets. A full-page scan on a page with usable text is rejected as
an illustration.

## Reflowable XHTML

Each spine document contains:

- an anchored section that is the direct TOC target;
- zero or more responsive figures;
- one `text-content` container with a source value of `embedded`, `ocr`, or `none`;
- ordinary paragraphs reconstructed from selected word blocks.

No source-PDF page list, visible page-number marker, SVG page background, fixed viewport, absolute
word coordinates, invisible text, or one-image-per-page invariant is used.

## Validation

The validator uses safe XML parsing, rejects unsafe paths and remote resources, verifies manifest
and spine consistency, decodes referenced images, checks alternative text, confirms reflowable
metadata and real body characters, validates navigation targets, and tests ZIP CRCs.

The conversion is considered successful only after this contract passes and the staged EPUB and QA
files are fsynced and committed.

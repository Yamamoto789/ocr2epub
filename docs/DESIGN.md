# Design

## Product intent

The converter produces a reflowable EPUB 3 book. Embedded PDF text or OCR output is stored as
ordinary visible XHTML characters, not as a transparent layer over page screenshots.

The image policy is deliberately selective:

- retain the publication cover;
- detect visually rich internal covers, such as the second cover in a combined-volume PDF;
- crop substantial, independently placed raster illustrations;
- retain a full page only when it is nonblank and neither embedded extraction nor OCR recovered
  usable text;
- never classify the full-page scan behind usable OCR text as an illustration.

This policy prevents a scanned book from becoming an EPUB containing one image per source page.

## Conversion pipeline

1. Validate input, output, and configuration.
2. Extract embedded words and their PDF reading-order fields.
3. Assess text quality and run local Tesseract only for unacceptable nonblank pages.
4. Select the better text candidate and retain the complete per-page decision in QA.
5. Remove only repeated header/footer lines that recur across enough pages.
6. Group selected words by block and line, then reconstruct XHTML paragraphs.
7. Classify and render only cover, illustration, or necessary fallback images.
8. Build navigation from PDF bookmarks or conservative heading detection.
9. Package deterministic EPUB 3 and run the internal contract validator before atomic commit.

## Text reconstruction

PDFs do not contain ebook paragraphs directly. Word boxes are grouped by source block and line,
then ordered by vertical position, horizontal position, and extraction order. CJK boundaries are
joined without injected Latin spaces. Latin boundaries receive spaces, and a simple lowercase
line-continuation rule repairs end-of-line hyphenation.

The output is intentionally plain: an anchored section, optional figures, and a `text-content`
container with paragraphs. Source PDF page numbers are not exposed. TOC entries link directly to
the section anchors. Readers can resize, search, select, copy, and navigate the text.

## Image classification

A publication page may have zero or more retained images with one of three roles:

- `cover`: the first source page or a later visually rich, very-low-text cover;
- `illustration`: an independently placed, axis-aligned image covering a meaningful but not
  page-filling area;
- `fallback`: a nonblank page for which no usable text was recovered.

On scan-derived PDFs, every page often exposes exactly one image covering the entire page. Once
usable text exists, that image is treated as the OCR source and omitted. The converter does not
duplicate the scan merely because an illustration may be baked into it; automatic extraction is
limited to regions that can be separated confidently.

## EPUB contract

The generated package requires:

- EPUB 3.0 package metadata and `rendition:layout=reflowable`;
- one XHTML spine item per selected source page;
- exactly one anchored section and one text container per spine document;
- no source-PDF `page-list` or visible page-break number;
- visible text for `embedded` and `ocr` sources;
- no text for a `none` source;
- every referenced image and stylesheet to be manifested, local, decodable, and type-consistent;
- alternative text on every retained image;
- deterministic ZIP ordering and an uncompressed first `mimetype` member.

## Failure and privacy boundaries

Tesseract runs locally. Optional LLM review receives only bounded text snippets and never rewrites
the EPUB automatically. Conversion stages EPUB and QA outputs, validates the EPUB, fsyncs both,
and installs them with rollback protection. Missing OCR dependencies, invalid EPUB structure, or
write failures do not replace an existing successful output pair.

## Known limits

- Paragraph and heading reconstruction is heuristic.
- Tesseract is the only implemented OCR backend.
- Illustrations inseparably baked into a full-page scan may be omitted rather than causing every
  body page to be duplicated as an image.
- Tables, mathematical notation, handwriting, and complex multi-column reading order may require
  additional semantic reconstruction.

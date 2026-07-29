# Third-party notices

This repository contains original `ocr2epub` source under the Apache License 2.0. It does not vendor the dependencies listed below; normal installation resolves them separately under their own terms.

| Component | Role | Declared/runtime license note |
|---|---|---|
| PyMuPDF | PDF parsing, text/image extraction, rendering | Dual licensed under GNU AGPL 3.0 or an Artifex commercial license. Users and distributors must select and comply with an applicable PyMuPDF license. The installed distribution's `COPYING` file is reproduced in `THIRD_PARTY_LICENSES/PyMuPDF-COPYING`. |
| Pillow | Image decoding, metrics, and encoding | HPND-style Pillow license. |
| defusedxml | Defensive XML parsing in the EPUB checker | Python Software Foundation license. |
| Pydantic | Strict optional LLM response schemas | MIT license. |
| Tesseract OCR | External local OCR executable | Apache License 2.0. Not bundled. Traineddata files may carry their own notices. |
| Leptonica | Image processing used by Tesseract | BSD-style license. Not bundled directly by this project. |
| pytest / pytest-cov | Development and test tooling | MIT license. Development-only. |
| Ruff | Optional formatter/static checker | MIT license. Development-only. |
| Black | Optional formatter | MIT license. Development-only. |
| mypy | Optional type checker | MIT license. Development-only. |
| EPUBCheck | Optional external EPUB conformance check | BSD-style license. Not bundled. |

The installed PyMuPDF package reports: `Dual Licensed - GNU AFFERO GPL 3.0 or Artifex Commercial License`. Apache-2.0 licensing of this repository does not replace or weaken obligations imposed by PyMuPDF or any other dependency.

No model weights, OCR traineddata, fonts, test books, API credentials, or user data are included in the project archive.

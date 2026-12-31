# OCR2EPUB v0.4.0 — distribution notices

The project's own source files retain the Apache License 2.0 in LICENSE. The combined desktop application including PyMuPDF is distributed under GNU AGPL version 3. The full text is in THIRD_PARTY_LICENSES/AGPL-3.0.txt. Third-party components retain their original licenses. The application is provided without warranty.

## Source and build instructions

- [Tagged application source and build scripts](https://github.com/Yamamoto789/ocr2epub/tree/v0.4.0) · [Source archive](https://github.com/Yamamoto789/ocr2epub/archive/refs/tags/v0.4.0.tar.gz) · [Build instructions](https://github.com/Yamamoto789/ocr2epub/blob/v0.4.0/desktop/BUILD.md).
- [Release and SHA-256 manifest](https://github.com/Yamamoto789/ocr2epub/releases/tag/v0.4.0). Download the corresponding [PyMuPDF 1.28.2 source](https://github.com/Yamamoto789/ocr2epub/releases/download/v0.4.0/pymupdf-1.28.2.tar.gz) and [MuPDF 1.28.2 source](https://github.com/Yamamoto789/ocr2epub/releases/download/v0.4.0/mupdf-1.28.2-source.tar.gz) from the same release. Upstream archives are unmodified. The Python binding and native PDF engine are from Artifex Software.
- Third-party package versions are recorded in desktop/mac-versions.txt and desktop/windows-versions.txt. Python distribution metadata and available license files are under runtime's site-packages. The Windows embedded distribution includes its own LICENSE.txt. The Mac runtime includes lib/python3.12/LICENSE.txt.
- The desktop archives include the application source and trained data. A Git checkout excludes the trained data and model weights. For a rebuild, copy the app/resource and app/.models folders from an extracted release to the project root, or obtain the same files from the sources below.

## Included data and libraries

- [Tesseract](https://tesseract-ocr.github.io/) and tessdata_fast (eng, chi_sim, chi_tra, chi_sim_vert, chi_tra_vert), Apache-2.0. The desktop binding is [tesserocr 2.13.0](https://pypi.org/project/tesserocr/2.13.0/) with Leptonica. The source CLI can also use a system Tesseract installation.
- [BERT base Chinese](https://huggingface.co/google-bert/bert-base-chinese), Apache-2.0, via [Xenova's ONNX conversion](https://huggingface.co/Xenova/bert-base-chinese/tree/18b8e1c8e40928dbaa1f7e7f49a4c64c94f6785b). The two files are onnx/model_quantized.onnx and vocab.txt. See LOCAL-PROOF.md. ONNX Runtime is MIT licensed.
- CPython (PSF), Streamlit (Apache-2.0), NumPy (BSD), pandas (BSD), PyArrow (Apache-2.0), Pillow (HPND), defusedxml (PSF), Pydantic (MIT) and the packages listed in the platform manifests. PyObjC bridges to system Vision on macOS.
- On Windows the launcher checks for the Microsoft Visual C++ Redistributable x64 installed on the system. No separate copy of the msvc-runtime wheel is included.
- The independent browser demo uses PDF.js, Tesseract.js, Tesseract.js Core and fflate. Its own notices and licenses ship in notices.txt and lib/wasm.

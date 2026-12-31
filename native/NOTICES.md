# OCR2EPUB Next offline components

The desktop source is covered by the repository LICENSE. The Next native packages use PDFium (BSD and bundled dependencies), Tesseract and tessdata_fast (Apache 2.0), Leptonica, ONNX Runtime (MIT), the Xenova quantized Chinese BERT model (Apache 2.0, revision 18b8e1c8e40928dbaa1f7e7f49a4c64c94f6785b), Rust crates listed in both Cargo lock files and the web components in package-lock.json. macOS uses system Vision. Windows uses the WebView2 loader and requires the WebView2 and VC++ x64 runtimes. See adjacent license files. These test builds are for local evaluation. Review dependency notices, code signing and platform testing before public distribution.

The normalization table in engine/src/proof/unicode15.txt is derived from Unicode 15.0 data. Copyright Unicode, Inc. See Unicode-3.0.txt for the Unicode License v3.

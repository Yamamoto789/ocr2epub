# OCR2EPUB Next offline components

The desktop source is covered by the repository LICENSE. The Next native packages use PDFium (BSD and bundled dependencies), Tesseract and tessdata_fast (Apache 2.0), Leptonica, ONNX Runtime (MIT), the Xenova quantized Chinese BERT model (Apache 2.0, revision 18b8e1c8e40928dbaa1f7e7f49a4c64c94f6785b), Rust crates listed in both Cargo lock files and the web components in package-lock.json. macOS uses system Vision, Core ML and Accelerate. The optional Windows hardware backend uses the Microsoft DirectML runtime and ONNX Runtime DirectML 1.24.4, packaged separately from the default ONNX Runtime. Windows uses the WebView2 loader and requires the WebView2 and VC++ x64 runtimes. See adjacent license files. These test builds are for local evaluation. Review dependency notices, code signing and platform testing before public distribution.

The normalization table in engine/src/proof/unicode15.txt is derived from Unicode 15.0 data. Copyright Unicode, Inc. See Unicode-3.0.txt for the Unicode License v3.

The local P2 preview includes modified, quantized ONNX exports of the UER Chinese RoBERTa masked language models [L-4 H-512](https://huggingface.co/uer/chinese_roberta_L-4_H-512/tree/f22b50972cc3cf472c6cdfdd71ca2635dfbd434c) and [L-6 H-768](https://huggingface.co/uer/chinese_roberta_L-6_H-768/tree/e6dae13fcd4eece031be29472ad85c9b7a95625c). The upstream model cards do not specify a redistribution license for these weights. These local evaluation files are separate from the Apache-licensed BERT model. Check permissions before redistribution.

P4 uses ureq, rustls, ring and webpki-roots for optional visual review. See engine/Cargo.lock for exact dependency versions. DeepSeek-OCR and DeepSeek-OCR 2 weights are not bundled. Model runtimes and remote services are selected by the user and have separate terms.

P5 uses ab_glyph, ab_glyph_rasterizer and owned_ttf_parser (Apache-2.0), plus ttf-parser (MIT or Apache-2.0). It reads installed fonts locally. No system fonts are distributed with the application.

P9 uses lopdf 0.38.0 (MIT) for incremental PDF outline updates. See lopdf-MIT.txt.

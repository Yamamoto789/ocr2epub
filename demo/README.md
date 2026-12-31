# OCR2EPUB 單頁試用

在瀏覽器內使用 PDF.js、Tesseract.js 和 WebAssembly 把單頁 PDF 或圖片辨識成文字，校對後用 fflate 產生 EPUB 3。選擇多頁 PDF 時可以切換要辨識的頁面。只處理目前這一頁，載入下一頁前請先匯出。語言包與程式由同一個靜態網站提供。這個版本不讀本機路徑，不使用雲端 OCR 或桌面服務。

使用 Node.js 22.13+，先準備專案的 resource/tessdata_fast 下的 chi_sim、chi_tra 和 eng 三個 traineddata 檔案。在 demo 目錄執行以下命令。

```sh
npm install --ignore-scripts
npm run build
```

將新建的 dist 目錄內容部署到 HTTPS 靜態網站，保留 .nojekyll。不要部署專案根目錄。伺服器需支援 .mjs 與 .wasm 的標準 MIME。試用頁需要現代瀏覽器、Web Worker 和 WebAssembly，無需 API 金鑰。測試時可先辨識內建英文範例，在文字中加入 & 和 <，下載後檢查 EPUB 首個項目為未壓縮的 mimetype，並確認特殊符號在閱讀器內正常顯示。

# OCR2EPUB 本機桌面版

Mac 請將 OCR2EPUB.app 解壓後雙擊，適用 Apple Silicon、macOS 15.8 以上。
Windows 10／11 x64 請將整個 ZIP 解壓至較短的路徑，再雙擊 OCR2EPUB.exe。請保留旁邊的 app 和 runtime。
若 Windows 提示缺少執行階段，請先安裝 Microsoft Visual C++ Redistributable x64，再啟動。
https://aka.ms/vs/17/release/vc_redist.x64.exe

Mac 使用本機臨時簽章，未經 Apple 公證。Windows 未簽章。

瀏覽器會開啟本機頁面。先選 PDF 和主要語言，抽樣檢查後轉換整本書。
完成後可開啟側欄的「原頁校對與本機語言模型」，核對建議後再匯出。
Mac 自動模式使用 Apple Vision 和 Tesseract，Windows 使用兩輪 Tesseract。
中文校對使用內附的量化 BERT。關閉分頁後服務仍在運作，請先按「結束本機服務」。
上傳副本、輸出與快取保存在 ~/Library/Application Support/OCR2EPUB 或 %LOCALAPPDATA%\OCR2EPUB。
保留需要的輸出和校對決定後再自行清理。不要把本機服務轉發到網路。

## 套件驗證

Mac 在終端機執行 `./OCR2EPUB.app/Contents/MacOS/OCR2EPUB --self-test`。
Windows 在解壓資料夾用 PowerShell 執行
`(Start-Process .\OCR2EPUB.exe -ArgumentList '--self-test' -PassThru -Wait).ExitCode`。
傳回 0 表示合成掃描 PDF、EPUB、校對、模型及兩個畫面通過測試。
若失敗，可從解壓資料夾執行 `.\runtime\python.exe -B .\app\desktop_entry.py --self-test` 看錯誤。

## 相依元件

桌面套件含 CPython、Streamlit、PyMuPDF、Tesseract、Leptonica、tesserocr、
tessdata_fast 中英文資料、ONNX Runtime 和 Xenova/bert-base-chinese 量化模型。
各元件授權分別適用，請參閱套件內的 LICENSE、THIRD_PARTY_LICENSES 與各 dist-info。
含 PyMuPDF 的整合桌面程式依 GNU AGPL v3 提供，原始碼與建置說明隨版本公開。
https://github.com/Yamamoto789/ocr2epub/releases/tag/v0.4.0
請參閱 app 內 THIRD_PARTY_NOTICES.md 及 THIRD_PARTY_LICENSES/AGPL-3.0.txt。

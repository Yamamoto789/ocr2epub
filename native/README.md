# OCR2EPUB Next · 0.5.0-alpha.2

Next 是可與 v0.4.0 並存的 Tauri 2 桌面版。正式建置會將 React 與 TypeScript 前端嵌入執行檔，使用系統 WebView，不需啟動 Streamlit、連上網站或另裝 Python。原本的 CLI、網頁試用版與桌面版仍可單獨使用。

## 使用

- Apple Silicon 需 macOS 15.8 或更新版本。解壓縮後啟動 `OCR2EPUB Next.app`。本機測試版只有 ad-hoc 簽名，未經 Apple 公證。
- Windows 10 / 11 x64 需要 WebView2 Runtime 和 Visual C++ x64 Runtime。解壓縮整個目錄後啟動 `OCR2EPUB Next.exe`，保留相鄰的引擎目錄及 DLL。測試版未簽章。
- 拖入一份 PDF 或按「選擇 PDF」，設定書名、繁中、簡中或英文，選整本或輸入頁碼，例如 `1-5,8,12`。支援本機 Tesseract，Mac 預設使用 Apple Vision。關閉「重新辨識文字」會優先沿用可用的 PDF 文字層。
- 「多輪校對報告」限整本書。選用 Apple Vision 時會比對兩種 Vision 解析度和兩種 Tesseract 設定。單用 Tesseract 時會比對兩種 Tesseract 設定。中文會再以離線 BERT 評分。完成後按差異可查看原頁，每批顯示 30 筆。候選字需由人判斷，這版不會套用修改。
- 預設輸出到文件目錄下的 OCR2EPUB。每次會建立獨立子目錄。請閱讀最終的 `書名.epub`，另有中間版本 `書名.base.epub`、驗收報告及選用的 `proof/proof.json`。校對失敗時會保留已轉好的 EPUB 並提示。
- 停止會中止目前的工作程序，未完成的目錄可能包含中間檔。重新選擇相同的 PDF 和辨識設定即可重用已快取的頁面。輸出和快取可能含有書稿文字，請選擇合適的本機目錄。若系統把「文件」同步至雲端，請自行改選非同步目錄。

## 並行處理與模型精度

- 「並行程序上限」預設為自動。依作業系統提供的可用邏輯核心數取一半，最少一個、最多四個。介面在自動模式下會讓少於八頁的文件或輸入單一頁碼的任務依序執行。低記憶體電腦可手動選 1。這個設定限制同時執行的工作程序數，模型內部仍可使用多個執行緒。
- 開啟「重新辨識文字」並選 Tesseract 時，Rust 先把所選頁碼交錯分給不同程序，每個程序獨立開啟 PDF 並重用自己的 Tesseract 實例。智慧選字仍由原先的轉檔流程判斷是否進行 OCR，避免預先辨識不需要的頁面。
- 啟用多輪校對時，Rust 會在 EPUB 產生後並行安排 Tesseract 300 和 400 DPI、選用的 Vision 360 DPI 及 BERT。Vision 288 DPI 會優先重用轉檔結果。多程序進度按各工作完成比例加總，並非預計剩餘時間。快取接近完整時可跳過並行準備。最後依頁序驗證快取、補跑遺漏或失敗的頁面並產生報告。若校對仍失敗，可保留已轉好的 EPUB。
- 「BERT 批次大小」只在中文多輪校對顯示。預設 1 沿用既有計算方式。2 至 4 將同一個文字視窗內的多組遮罩合併推理。量化模型的輸出可能改變，亦可能耗用更多記憶體或變慢。不同批次大小各自快取。命令列與 Python 可使用環境變數 `OCR2EPUB_BERT_BATCH`。桌面版由視窗設定決定。
- 若要測量首次速度，請使用新目錄。若要測量重跑，保持 PDF、書名、辨識設定及快取目錄不變。校對報告的 scans 統計來自最後驗證階段，包含同次工作預先寫入的頁面。下方基準程式的 preparation 則列出預先執行的各項工作與耗時。並行工作時間彼此重疊，請用最末筆 elapsed 作為全程秒數。

## 程式邊界

`src/main.tsx` 負責預覽、狀態與校對清單。Rust 的 `src-tauri/src/main.rs` 與 `src-tauri/src/scheduler.rs` 管理檔案選擇、工作程序、取消、進度通道和上一次輸出的校對資料。每次只容許一項工作。執行檔與引擎位置由 Rust 決定。前端沒有通用 shell 或檔案系統權限。

`worker.py` 從標準輸入接收一個 UTF-8 JSON 請求，以 `OCR2EPUB:` 為行首回傳 JSON 進度、結果或錯誤。僅開放本機引擎。沿用專案的 PDF 解析、OCR、EPUB 產生器及語言模型。轉檔和校對共用同一個逐頁快取，依 PDF 摘要和引擎參數區分。快取位於 Tauri 本機應用程式資料目錄的 `com.yamamoto789.ocr2epub.next/cache`。預覽每次只會渲染所選的一頁。

## 開發與測試

在專案根目錄準備 Python 3.12 的 `.venv`，安裝 Node 22.12+、Rust stable、平台建置工具及 Tesseract（含需要的語言資料）。Windows 使用 MSVC 工具鏈。開發模式的中文校對需按 [模型說明](../LOCAL-PROOF.md) 備妥 `.models/bert-base-chinese`。

```sh
python -m venv .venv
.venv/bin/python -m pip install -e '.[local-lm,dev]'
.venv/bin/python -m pytest tests/test_native_worker.py
cd native
npm ci
npm run tauri dev
```

Windows 將 `.venv/bin/python` 換成 `.venv\Scripts\python.exe`。開發時 Vite 只綁定 127.0.0.1 的 1420 埠。關閉開發版後可在 native 目錄建置。

```sh
npm run build
cargo test --manifest-path src-tauri/Cargo.toml --locked --release --features custom-protocol
cargo build --manifest-path src-tauri/Cargo.toml --locked --release --features custom-protocol
```

## 離線打包

將對應平台原始 v0.4.0 ZIP 放到指定的 base 目錄。打包腳本會驗證 SHA-256，取用可攜式執行環境、字庫、BERT 模型及第三方聲明，排除舊版 Streamlit 介面和大型表格套件，並放入目前版本的 Python 程式。使用空白輸出目錄。以下各自在對應平台執行，若有設定 CARGO_TARGET_DIR 請調整執行檔路徑。

```sh
python package.py --platform macos --base ../../OCR2EPUB-v0.4.0 --binary src-tauri/target/release/ocr2epub-native --out ../../next-mac
"../../next-mac/OCR2EPUB Next.app/Contents/MacOS/ocr2epub-native" --self-test
```

```powershell
python package.py --platform windows --base ../../OCR2EPUB-v0.4.0 --binary src-tauri/target/release/ocr2epub-native.exe --out ../../next-win
$process = Start-Process -FilePath "../../next-win/OCR2EPUB Next/OCR2EPUB Next.exe" -ArgumentList "--self-test" -PassThru -Wait
if ($process.ExitCode -ne 0) { throw "Desktop self-test failed" }
```

`--self-test` 啟動實際 WebView，在系統暫存目錄中新建 `ocr2epub-test-<pid>`，建立合成英文掃描 PDF、預覽、以內附的 Tesseract 轉檔、驗證兩頁 EPUB 和校對資料並自動退出。測試檔留供診斷。公開發行前另需在兩個平台驗證解壓縮後的實際套件、簽章及第三方授權與原始碼附件。詳見 [第三方說明](../THIRD_PARTY_NOTICES.md)。

## 使用相同 Rust 排程測速

在 native 目錄執行以下命令，使用受信任的打包版 engine 及本機 JSON。Mac 的 engine 在 App 的 Contents/Resources 下，Windows 則在執行檔旁邊。請使用絕對路徑，將輸入、輸出和日誌留在版本庫外。

```sh
cargo run --manifest-path src-tauri/Cargo.toml --locked --release --features custom-protocol --example benchmark -- "/path/to/engine" "/path/to/request.json"
```

```json
{
  "action": "convert",
  "path": "/path/to/sample.pdf",
  "folder": "/path/to/output",
  "cache": "/path/to/cache",
  "options": {
    "engine": "tesseract", "language": "zh-Hant", "title": "測速",
    "force": true, "proof": true, "pages": "all", "workers": 4, "batch": 1
  }
}
```

這個範例直接呼叫 Rust 排程器，不計入視窗操作，也不套用介面的短文件判斷。workers 為 0 時採用 CPU 自動上限，1 時走單程序。最後一行 result 包含輸出路徑、驗收狀態及校對警告。完整校對應確認 warning 為 null、review 為數字，再比對 EPUB 雜湊值和 proof.json 的 issues 及 coverage。

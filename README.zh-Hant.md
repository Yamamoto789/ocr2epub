# ocr2epub

[English README → README.md](README.md)

`ocr2epub` 是一個 Python 3.11+ 的轉換工具（命令列 + Streamlit 圖形介面），把 PDF 書籍轉成可重排的 EPUB 3 電子書。內嵌文字或 OCR 文字都會輸出為真正可選取的 XHTML 字元。整頁掃描圖不會被塞進正文頁：只有封面、獨立放置的大幅插圖、以及必要的無文字備援頁會以圖片形式保留。

掃描書推薦使用 **LLM 視覺 OCR** 引擎（`--ocr-backend llm-vision`）：由 DeepSeek-OCR（本地 Ollama / vLLM 或雲端 Novita）、Claude、GPT-4o 或 Gemini 逐頁轉寫，識別率遠高於傳統本機 OCR；CPU 版面偵測找到的表格區域會被抽取成結構化的 Markdown 表格。圖形介面預設就是這個引擎。完全離線的 Tesseract 後端仍然保留，作為內容絕不能離開本機時的備選引擎。

工具同時支援帶有可用內嵌文字的 PDF 和純掃描圖 PDF。內嵌文字會逐頁評分，只有空白、損壞、低品質或缺少座標的頁面才會落到所設定的 OCR 後端。

## 核心保證

- EPUB 3 可重排版式（`rendition:layout=reflowable`）。
- 真正的 XHTML 段落，而不是透明座標覆蓋層。
- 保留封面與獨立插圖，但不會把每張掃描頁都打包進去。
- 只有非空白頁確實沒有可用內嵌文字與 OCR 文字時，才落到整頁圖片備援。
- 逐頁記錄內嵌文字品質判定與 OCR 備援證據。
- 機器可讀的 JSON QA 報告：雜湊、指標、異常、文字來源、契約檢查結果。
- 記憶體受控：一次只處理一頁 PDF；僅保留輕量字框做跨頁結構分析。
- 保守移除重複頁眉頁腳。
- 導覽以 PDF 書籤優先，無書籤時用確定性的標題偵測。
- archive / standard / mobile 三種具名圖片設定檔，外加可選的分階段除錯證據目錄。
- 分階段、契約檢查、fsync 落盤的輸出，EPUB/QA 成對回滾保護。
- 可選的 LLM 審閱需明確開啟，只送片段、schema 驗證、絕不自動改動原文。
- 一般轉換不需要伺服器、資料庫、遙測、瀏覽器狀態、雲端帳號或 API key。

## 環境需求

- Python 3.11 或更新版本。
- `pyproject.toml` 中宣告的 Python 相依套件。
- 使用 Tesseract 後端時：`PATH` 上要有 Tesseract 5.x 及所需語言檔（`eng`、`chi_sim`、`chi_tra` 等）。

長時間轉換前先驗證環境：

```bash
ocr2epub doctor --ocr-languages chi_tra+eng
```

## 安裝

```bash
python -m venv .venv
# Linux/macOS: . .venv/bin/activate
# Windows PowerShell: .venv\Scripts\Activate.ps1
python -m pip install .
```

開發用完整依賴：

```bash
python -m pip install '.[dev]'
```

## 快速開始（推薦路徑：本地 Ollama + DeepSeek-OCR）

最省事的全本機方案：不需要 API key、有顯卡自動加速、內容不離開電腦。安裝 [Ollama](https://ollama.com) 0.13.0+ 並拉取模型（一次即可）：

```bash
winget install Ollama.Ollama   # 或到 ollama.com 下載
ollama pull deepseek-ocr:3b
```

然後轉換：

```bash
ocr2epub convert input.pdf output.epub \
  --ocr-backend llm-vision \
  --ocr-llm-endpoint http://127.0.0.1:11434/v1/chat/completions \
  --ocr-llm-model deepseek-ocr:3b \
  --force-ocr \
  --language zh-Hant
```

QA 報告預設寫在 EPUB 旁邊（`output.qa.json`）。

長時間轉換可加 `--ocr-cache-dir 目錄` 開啟**斷點續轉**：每辨識完一頁立即寫入快取，中斷後重跑同一條命令會直接沿用已辨識的頁面，不再重複呼叫 OCR。快取鍵涵蓋輸入 PDF 雜湊與所有影響辨識的設定，快取命中的輸出與重新辨識逐位元組一致。圖形介面預設開啟此功能（快取放在 `tmp/ocr-cache`）。

先抽幾頁試轉，不必等整本書：

```bash
ocr2epub convert input.pdf smoke.epub \
  --pages 1,9,100,800 \
  --ocr-backend llm-vision \
  --ocr-llm-endpoint http://127.0.0.1:11434/v1/chat/completions \
  --ocr-llm-model deepseek-ocr:3b \
  --force-ocr --language zh-Hant
```

檢查 PDF 能力與逐頁內嵌文字品質：

```bash
ocr2epub inspect input.pdf --output inspection.json
```

驗證既有 EPUB 的內部契約（ZIP、OPF、導覽、可重排文字、資源、路徑安全）：

```bash
ocr2epub check output.epub --output epub-contract.json
```

也可以使用範例設定檔（命令列參數會覆蓋 TOML 值）：

```bash
ocr2epub convert input.pdf output.epub --config examples/config.toml
```

## 圖形介面（Streamlit）

安裝 UI 依賴並啟動本機介面（Windows 也可以直接雙擊 `啟動UI.bat`）：

```powershell
python -m pip install ".[ui]"
python -m streamlit run streamlit_app.py
```

瀏覽器打開 `http://127.0.0.1:8501` 後：

1. 上傳 PDF 或填寫本機路徑。
2. OCR 引擎預設「本機 DeepSeek-OCR」（經 Ollama 執行，免費、不需要 API key、內容不離開電腦）。另兩個選項是「雲端 DeepSeek-OCR」（Novita，快得多，需先設定 `NOVITA_API_KEY` 環境變數）與「離線 Tesseract」。
3. 其餘設定通常不用動。要接其他服務（OpenAI、Claude、Gemini、本地 vLLM）時，在「進階設定」裡改 endpoint 與模型即可；書名、作者、解析度、圖片品質、目錄來源、版面偵測也都在那裡。
4. 先點「執行抽樣測試」（預設只轉第 1–5 頁）確認效果，再點「轉換完整書籍」。轉換過程會顯示進度與預計剩餘時間。
5. 完成後直接下載 EPUB、QA 報告與驗收報告；疑似 OCR 錯字會列在頁面下方。

按鈕下方永遠有一行說明頁面圖片的去向：本機執行時顯示內容不離開這台電腦，雲端時顯示實際上傳的主機名稱。

UI 工作檔案隔離在 `tmp/ui-jobs`，只綁定 localhost，停用 Streamlit 遙測，LLM「審閱」保持關閉；選擇本地 Ollama 時書籍內容完全不離開本機，選擇雲端服務時頁面圖片只會送往你指定的那一個 endpoint。

## LLM 視覺 OCR 後端

`llm-vision` 後端可對接任何 LLM 視覺 endpoint，傳輸層可插拔並自動選擇。頁面圖片以 base64 上傳給模型，回傳文字會合成字框，讓下游可重排管線照常運作。

內建兩種傳輸層，依 endpoint/模型自動選擇：

- `openai` — 任何 OpenAI 相容 chat completions endpoint：本地 Ollama / vLLM 跑 DeepSeek-OCR、雲端 Novita DeepSeek-OCR、OpenAI GPT-4o/mini、Google Gemini（OpenAI 相容模式）、OpenRouter。
- `anthropic` — Claude Messages API（`api.anthropic.com`），複雜版面表現最佳。

省略模型時會自動選擇（如 `api.anthropic.com` → `claude-sonnet-4-5`、`api.novita.ai` → `deepseek/deepseek-ocr-2`）；隨時可用 `--ocr-llm-model` 覆蓋，`--ocr-llm-provider openai|anthropic` 可強制指定傳輸層（預設 `auto`）。

本地 vLLM 跑 DeepSeek-OCR-2（讀序最佳）：

```bash
ocr2epub convert input.pdf output.epub \
  --ocr-backend llm-vision \
  --ocr-llm-endpoint http://127.0.0.1:8000/v1/chat/completions \
  --ocr-llm-model deepseek-ai/DeepSeek-OCR-2 \
  --language zh-Hant
```

雲端 Novita DeepSeek-OCR（約每千頁 $0.05）。API key 放在具名環境變數，HTTPS host 需明確列入白名單：

```bash
export NOVITA_API_KEY=sk-...
ocr2epub convert input.pdf output.epub \
  --ocr-backend llm-vision \
  --ocr-llm-endpoint https://api.novita.ai/v3/openai/chat/completions \
  --ocr-llm-api-key-env NOVITA_API_KEY \
  --ocr-llm-allowed-hosts api.novita.ai \
  --language zh-Hant
```

Anthropic Claude（由 host 自動偵測，模型預設 claude-sonnet-4-5）：

```bash
export ANTHROPIC_API_KEY=sk-ant-...
ocr2epub convert input.pdf output.epub \
  --ocr-backend llm-vision \
  --ocr-llm-endpoint https://api.anthropic.com/v1/messages \
  --ocr-llm-api-key-env ANTHROPIC_API_KEY \
  --ocr-llm-allowed-hosts api.anthropic.com \
  --language zh-Hant
```

長時間轉換前先驗證後端：

```bash
ocr2epub doctor --ocr-backend llm-vision \
  --ocr-llm-endpoint http://127.0.0.1:11434/v1/chat/completions \
  --ocr-llm-model deepseek-ocr:3b
```

接自己的 API：繼承 `ocr2epub.ocr.llm.LLMOCRProvider`（實作 `transcribe`），呼叫 `register_provider("your-name", YourProvider)`，再用 `--ocr-llm-provider your-name` 選用。注意：遠端 endpoint 必須用 HTTPS 且明確列入 host 白名單；localhost 可用 HTTP 且不需要 API key。過大的頁面圖片會先縮到 `--ocr-llm-max-image-edge`（預設 1568px）再上傳。OCR 專用視覺模型即使被要求輸出純文字，也常混入 Markdown 標記或內部特殊 token；整頁轉寫路徑會自動清除這些明確標記（表格路徑刻意保留原始 Markdown）。因為 LLM OCR 回傳的文字沒有逐字座標，依位置移除頁邊行與插圖裁切在此後端會退化為啟發式；導覽建議依賴 PDF 書籤。`openai-vision` 為向後相容別名，強制使用 OpenAI 相容傳輸層。

## 版面偵測（混合 OCR）

含表格與示意圖的掃描書，可開啟 CPU 版面偵測，在 OCR 前低成本找出這些區域並精準分流：

- **figure** 區域裁切為精準插圖（取代舊的啟發式插圖偵測）；
- **table** 區域送 LLM OCR 用表格提示詞轉寫，回傳的 Markdown 解析成結構化 XHTML `<table>`（可搜尋、可複製、可重排）。加 `--layout-retain-tables` 可同時保留表格圖片（預設由結構表取代圖片）；
- 重疊區域（例如大圖中含小表格）會合併，不會重複輸出。

版面偵測用 PicoDet（PaddleOCR PP-Structure）在 CPU 上執行，約每頁 17 毫秒，不需要 GPU。先安裝可選 extra：

```powershell
python -m pip install '.[layout]'
```

再與 LLM OCR 後端組合（表格 → LLM、插圖 → 精準裁切、正文 → 既有管線）：

```bash
ocr2epub convert input.pdf output.epub \
  --ocr-backend llm-vision \
  --ocr-llm-endpoint http://127.0.0.1:11434/v1/chat/completions \
  --ocr-llm-model deepseek-ocr:3b \
  --layout-backend paddle --layout-model PicoDet-S_layout_3cls \
  --force-ocr --language zh-Hant
```

`--layout-backend none`（預設）沿用舊的啟發式插圖路徑。可用 `ocr2epub doctor --layout-backend paddle` 驗證。注意：PaddlePaddle 3.3.0 在 CPU 上有 oneDNN 回歸問題，`[layout]` extra 已鎖定 `paddlepaddle==3.2.2` 避開。

**23 類模型**：`--layout-model PP-DocLayout-S`（或 `-L`）偵測 23 種版面類別（標題、公式、頁眉、頁腳、圖說等）而非 3 種。插圖與表格的處理不變；頁眉頁腳區域會被精準移除（取代啟發式重複偵測），標題區域記錄在 QA 中供日後目錄使用。正文、公式與圖說照常走文字管線。

**並發**：表格抽取會把每個表格區域並行送給 LLM，上限 `--ocr-llm-max-concurrency`（預設 4），多表格頁面一輪就能完成。

## 頁面決策管線

對每個選中的頁面，轉換器會：

1. 用 PyMuPDF 抽取內嵌文字與字框；
2. 評分 Unicode 品質、資訊量、重複文字、OCR 式損壞、字框有效性；
3. 只在可能需要 OCR 時檢查低解析度點陣圖，避免把視覺空白頁送去 OCR；
4. 只在必要時呼叫 OCR 後端（Tesseract 主分割回零字時才用稀疏文字 PSM 11 重試，並把圖片像素映回 PDF 點）；
5. 依品質與嚴重度選擇內嵌或 OCR 文字，兩份決策記錄都保留在 QA 中；
6. 分類保留圖片：第一頁與視覺豐富的內頁封面保留，獨立放置的大幅圖片區域裁切為插圖；
7. 跨頁比對選中文字，保守剔除重複出現的頁邊行；
8. 用 PDF 書籤（無書籤時用確定性的高信心標題）建立導覽；
9. 按閱讀順序重建文字塊為普通可重排 XHTML 段落；
10. 確定性打包 EPUB 並在提交前做內部驗證。

非空白的純圖片頁不可能悄悄變成「成功的無文字 EPUB」。缺 Tesseract 或語言檔會產生可操作的錯誤並保留既有輸出。若 OCR 後端確實回傳零字，只有該頁以圖片保留（來源 `none`），QA 記錄 `ocr_returned_no_words`，不會偽造空的 `ocr` 文字層。

## 可重排文字表示

選中的字框按 PDF 區塊與行分組，依閱讀順序合併成 XHTML 段落。中日韓文字直接相連不加人工空格；拉丁文字保留詞間空格並修復簡單的行尾連字號。結果是可見、可選取、可縮放、可搜尋、可複製、可重排的文字。

已有可用文字的頁面，其整頁掃描圖不會被當成「插圖」重複打包。封面響應式渲染。數位排版的 PDF 中，覆蓋足夠版面的獨立圖片區域會被裁切保留。插圖與正文烙在同一張掃描點陣圖裡且無法可靠分離時，不會整頁照抄。

### 文字結構

預設 `--running-text-mode auto` 下，只有正規化文字、垂直邊界區域、粗略水平對齊在足夠多頁面上重複出現的行才會從正文剔除。純數字頁碼跨頁正規化。正文、低頻頁邊文字與變動標籤都保留，QA 記錄每個簽名與移除字數。`--running-text-mode off` 可停用。

`--toc-mode auto` 優先使用有效的 PDF 書籤，沒有書籤時才用章節模式、相對字框高度、置中程度與頁面位置為短標題行評分，低於 `--toc-confidence-threshold` 的候選不會晉升。`bookmarks` 停用備援偵測；`none` 不建立結構目錄，只留必要的書名備援項。

### 輸出設定檔與除錯證據

`--output-profile custom` 保留顯式圖片設定。具名設定檔控制封面、插圖與備援圖片的渲染：

| 設定檔 | DPI | JPEG 品質 | 用途 |
| --- | ---: | ---: | --- |
| `archive` | 180 | 92 | 高保真本機封存 |
| `standard` | 144 | 85 | 一般閱讀器 |
| `mobile` | 110 | 78 | 較小的行動裝置副本 |

設定檔不影響可重排正文。

`--debug-dir 新目錄` 顯式寫出有界的 `inspect`、`selected`、`rendered`、`packaged` 證據。路徑必須不存在，且永不被刪除或打包。內含文字樣本與頁面縮圖，分享前請先檢查。開啟它不改變 EPUB 的 UUID 或位元組。

## QA 報告

JSON 報告使用 schema 1.2 版，內容包括：

- 輸入路徑、位元組數、SHA-256、頁數、metadata、書籤數；
- 公開轉換設定與選中頁碼；
- 產生器與 OCR 後端版本；
- 逐頁的內嵌/OCR/選中評分與文字來源；
- 字元與詞數、Unicode 異常、信心值、備援原因；
- Tesseract PSM 嘗試記錄、選中 PSM、稀疏重試是否找回文字；
- 視覺空白指標；
- 保留圖片的數量、角色、策略、尺寸、位元組、媒體類型與 SHA-256；
- 短文字樣本與全選中文字的 SHA-256；
- 重複頁邊簽名/移除計數與目錄來源/候選；
- 輸出設定檔與生效的圖片設定；
- 可選的除錯證據位置與揭露警告；
- 可選的結構化 LLM 審閱記錄；
- 內部 EPUB 契約錯誤、警告與統計。

報告只儲存 API key 的環境變數名稱，絕不儲存 key 值本身。

## 可選的 LLM 審閱

LLM 審閱預設關閉，轉換不需要它。它只檢查已被標記頁面的短片段，不會送出圖片、整頁、整本書或憑證。

本機命令 provider 從標準輸入讀取一個 JSON 請求，必須回傳文件規定的 JSON schema：

```bash
ocr2epub convert input.pdf output.epub \
  --llm-provider command \
  --llm-command 'local-reviewer --json' \
  --llm-max-pages 10 \
  --llm-snippet-characters 240
```

遠端 OpenAI 相容 provider 需要顯式 HTTPS host 白名單，API key 從具名環境變數讀取。拒絕重新導向。localhost 可用 HTTP。無效、不完整、過大或無界的回應會降級為 QA 錯誤記錄，絕不改寫 EPUB 文字。

## 可重現性與原子性

出版品 UUID 由輸入 SHA-256 與影響輸出的設定推導。ZIP 成員順序、時間戳、壓縮設定與 JSON 排序皆為確定性。相同輸入、設定、依賴版本與 OCR 後端版本下，輸出應逐位元組一致。

EPUB 與 QA 先寫到同目錄暫存路徑，EPUB 在提交前做內部驗證。既有輸出先移到回滾檔，QA 先安裝、EPUB 後安裝。提交失敗時移除新安裝的檔案，並在檔案系統支援原子替換的範圍內還原先前輸出。

## 測試

```bash
python -m compileall -q src tests
PYTHONPATH=src python tools/quality_gate.py --root .
python -m ruff check .
python -m black --check src tests
python -m mypy src tests
python -m pytest -ra
python -m pytest --cov=ocr2epub --cov-report=term-missing
```

會呼叫真實外部 OCR 的測試標記為 `integration`。純圖片 E2E 夾具會先驗證其 PDF 沒有內嵌文字，再斷言選中文字由 Tesseract 提供。單元測試同時覆蓋輸出回滾、確定性 EPUB 打包、路徑穿越拒絕、manifest/spine/導覽一致性、重複頁邊保守性、自動目錄門檻、設定檔尺寸、除錯確定性、無障礙 metadata、LLM 隱私邊界、插圖裁切與 TSV 座標縮放。

建議額外用 `epubcheck`（5.3.0 或其他現行版本）做外部一致性檢查：

```bash
epubcheck output.epub
```

## 已知限制

- `llm-vision` 後端回傳的文字沒有逐字座標，依位置的頁邊行移除與插圖裁切在此後端退化為啟發式；閱讀順序與段落重建仍然正確。
- 加密 PDF 會被拒絕。
- 段落重建是啟發式的，因為 PDF 與 OCR 字框並未編碼完整的電子書語義。
- 自動目錄偵測偏保守，標題排版特殊的書可能停留在書名備援；PDF 書籤仍是首選。
- 與正文烙在同一張整頁掃描圖裡的插圖，只有能被可靠分離時才會保留；轉換器不會為了不漏圖而把每張掃描頁都複製一遍。
- 不做幾何去彎曲、手寫辨識或頁面語言自動偵測。
- 複雜向量插圖不會重建為 EPUB 向量圖。
- 外部 `epubcheck` 與內建契約驗證器是兩回事。

架構與取捨見 [docs/DESIGN.md](docs/DESIGN.md)，依賴授權見 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。

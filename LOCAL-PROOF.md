# 本機中文校對與移機

[Mac 和 Windows 桌面版](https://github.com/Yamamoto789/ocr2epub/releases/latest) 已包含 Python、OCR 語言包及中文模型。桌面版請直接解壓並依照[啟動說明](desktop/README.md)操作。以下安裝步驟供原始碼使用者參考，請先依本文下方說明準備模型。

## 首次安裝

建議使用 64 位元 Python 3.12 和 Tesseract 5。請先讓系統找得到 tesseract 命令。Windows 也會檢查標準安裝位置。若已設定 TESSDATA_PREFIX，該位置須包含 chi_sim、chi_tra 和 eng。第一次安裝需要連網取得 Python 依賴，安裝完成後可在本機離線校對。不要把其他機器的 .venv 複製過來。

在解壓後的資料夾內執行以下命令。Windows 使用 PowerShell。

```powershell
py -3.12 run_proof.py --install
py -3.12 run_proof.py
```

macOS 和 Linux 使用終端機。

```bash
python3.12 run_proof.py --install
python3.12 run_proof.py
```

安裝會在專案內建立 .venv，並檢查 BERT 實際推論和三種語言資料。之後可用 --check 重做檢查。Windows 可雙擊 Start-Proof.bat，Mac 可用「啟動本機校對.command」。命令列不依賴雙擊執行權限。

## 操作

1. 使用本機 Apple Vision 或 Tesseract 將全書轉成 EPUB。使用其他雲端辨識功能可能會外傳頁面，私人書稿請只選本機引擎。
2. 在左側欄切換「原頁校對與本機語言模型」。剛完成的轉換會帶入路徑。也可手動選擇同一本原始 PDF、本工具輸出的完整 EPUB 和新的校對資料夾。只支援一頁對一頁的純段落版。
3. 選原書語言。勾選「加入本機中文 BERT 校對」。auto 模式在 macOS 會用 Vision 和 Tesseract 四輪，其他系統只用 Tesseract 兩輪。沒有 Vision 的 Mac 請選 portable。兩種模式的 OCR 不同，結果也可能不同。
4. 先看「優先看模型疑點」並比對原頁，專有名詞、作者用字、數字、長段和圖片請另核。按「儲存修改」或「保留原文」，在側欄匯出成新資料夾。
5. 繼續校對時請帶上原始 PDF、原始 EPUB、proof.json 和 decisions.json。可以改變路徑，檔案內容必須一致。匯出的新版 EPUB 不能替代原輸入。快取只在重算時需要。

## 命令列

在已啟用的虛擬環境下執行。舊版校對紀錄僅在有相同原書的前次報告時才使用 carry-proof。

```bash
python -m ocr2epub proofread input.pdf book.epub review --language zh-Hans --profile auto --model-dir .models/bert-base-chinese
python -m ocr2epub carry-proof book.epub old-review review
python -m ocr2epub apply-proof book.epub review new-edition
```

## 模型範圍與來源

採用 [Xenova/bert-base-chinese](https://huggingface.co/Xenova/bert-base-chinese/tree/18b8e1c8e40928dbaa1f7e7f49a4c64c94f6785b) 的量化 ONNX 與詞表。從純原始碼安裝時，將該版本的 onnx/model_quantized.onnx 和 vocab.txt 放在 .models/bert-base-chinese 同一層。程式會核對兩個檔案的 SHA-256，沒有執行時遠端下載或備援服務。ONNX Runtime 使用 CPU。模型不會依賴 Apple Intelligence、Ollama 或 API 金鑰。

按原 EPUB 字元位置，分七輪遮蔽有間隔的漢字，每字在自己的上下文中被預測一次。另對 OCR 提出的單字缺口做條件預測。缺口預測無法證明該處真的漏字。模型提示只用於選取核對位置，不會寫入正文。簡繁體共用中文模型，實書驗證使用簡體。圖像頁、非漢字、跨段內容與表格無法以此方法保證正確。報告與快取含私人內容，請勿公開。

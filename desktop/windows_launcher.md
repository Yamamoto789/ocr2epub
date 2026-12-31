# OCR2EPUB.exe 啟動器

`windows_launcher.c` 是 Windows x64 免安裝包的原生啟動器，本身不含 HTTP、UI 或模型邏輯。

## 編譯

```sh
zig cc -target x86_64-windows-gnu -municode -Wl,--subsystem,windows -O2 -s \
    desktop/windows_launcher.c -o OCR2EPUB.exe
```

原始碼是 UTF-8，內含中文字串。

## 封裝目錄

```text
<任意資料夾>\
  OCR2EPUB.exe
  runtime\pythonw.exe
  app\desktop_entry.py
```

啟動器只依 EXE 自己的位置組出絕對路徑，不看 PATH 或目前目錄，實際執行：

```text
"<資料夾>\runtime\pythonw.exe" -B "<資料夾>\app\desktop_entry.py" [--self-test]
```

工作目錄是 `<資料夾>\app`。子程序的環境會移除 `PYTHONHOME` 與 `PYTHONPATH`，避免電腦上其他 Python 的設定影響內建版本。其餘環境變數照舊。

## 行為

| 情況 | 一般啟動 | `--self-test` |
| --- | --- | --- |
| 子程序結束碼 0 | 安靜結束，回傳 0 | 回傳 0 |
| 子程序結束碼非 0 | 顯示結束碼訊息，回傳原碼 | 不顯示視窗，回傳原碼 |
| 啟動器自身失敗 | 顯示中英文錯誤訊息，回傳 125 | 寫入 stderr（UTF-8），回傳 125 |
| stdin、stdout、stderr | 不傳給子程序 | 傳給子程序 |

啟動器自身失敗包括檔案缺漏、資料夾路徑過長、無法啟動、無法取得結果，以及 `--self-test` 以外的參數。把檔案拖到 EXE 上也算不支援的參數。

## `desktop_entry.py` 要配合的事

- 正常關閉時回傳 0。若已自行顯示錯誤，也請回傳 0，否則使用者會再看到一次啟動器的訊息。
- 不要用 125 當結束碼。
- 自我測試輸出中文時，自行把 stdout 設為 UTF-8，否則在英文 Windows 上轉向輸出可能引發 `UnicodeEncodeError`。
- 若 `runtime` 是含 `._pth` 的 Python embeddable 版，Python 不會自動把 `app` 加入 `sys.path`，需在 `._pth` 或程式中加入。

## 執行自我測試

這是 GUI 程式，命令列不會自動等它結束，要明確等待：

```powershell
$p = Start-Process .\OCR2EPUB.exe -ArgumentList '--self-test' -Wait -PassThru
$p.ExitCode
```

在 `cmd` 使用 `start /wait "" OCR2EPUB.exe --self-test`，再看 `%ERRORLEVEL%`。

## 限制

- 資料夾路徑最長 238 個字元。所有路徑都限制在 Windows 的 `MAX_PATH`（260）以內，超過時顯示訊息並回傳 125。
- 沒有逾時機制，自動化環境需自行設定上限。
- 強制結束 `OCR2EPUB.exe` 不會連帶關閉 `pythonw.exe`。
- 可用一般捷徑（`.lnk`）啟動。以符號連結啟動時，會以連結所在的資料夾為準。
- EXE 未簽章，也沒有圖示與版本資訊。

公開版啟動前會在系統目錄檢查 msvcp140.dll 與 msvcp140_1.dll。缺少時會顯示 Microsoft 官方下載網址，並以 125 結束。自我測試保留無對話框的行為。

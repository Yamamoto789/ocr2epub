<#
.SYNOPSIS
    ocr2epub 啓動脚本：建虛擬環境、安裝依賴、檢查後端、執行混合（版面偵測 + LLM OCR）轉換，或啟動 Streamlit UI。

.DESCRIPTION
    - 自動建立/重用 .venv，並安裝 ocr2epub 與所需 extras。
    - 依 -Mode 選擇 OCR 來源：local（本地 vLLM DeepSeek-OCR-2）/ novita（雲端 DeepSeek）/ claude（雲端 Claude）/ tesseract（離線基線）。
    - 先跑 doctor 檢查，再執行轉換（或加 -Ui 啟動圖形介面）。

.PARAMETER InputPdf
    要轉換的 PDF 路徑（-Ui 時可省略）。

.PARAMETER OutputEpub
    輸出 EPUB 路徑；省略時用輸入檔名 + .epub。

.PARAMETER Mode
    OCR 來源：local | novita | claude | tesseract。預設 local。

.PARAMETER Layout
    是否啟用 CPU 版面偵測：on | off。預設 on。

.PARAMETER Language
    主要語言，如 zh-Hant / zh-Hans / en。預設 zh-Hant。

.PARAMETER OcrLanguages
    Tesseract 語言，如 chi_tra+eng。預設 chi_tra+chi_sim+eng。

.PARAMETER Ui
    啟動 Streamlit 本機圖形介面（設為 $true 時忽略轉換相關參數）。

.EXAMPLE
    .\start.ps1 -InputPdf book.pdf -Mode novita
    .\start.ps1 -InputPdf book.pdf -Mode local -Layout on
    .\start.ps1 -InputPdf book.pdf -Mode tesseract -Layout off
    .\start.ps1 -Ui
#>

param(
    [string]$InputPdf = "",
    [string]$OutputEpub = "",
    [ValidateSet("local", "novita", "claude", "tesseract")][string]$Mode = "local",
    [ValidateSet("on", "off")][string]$Layout = "on",
    [string]$Language = "zh-Hant",
    [string]$OcrLanguages = "chi_tra+chi_sim+eng",
    [switch]$Ui
)

$ErrorActionPreference = "Stop"
$Root = $PSScriptRoot
if (-not $Root) { $Root = Get-Location }
Set-Location $Root

function Read-Secret([string]$Prompt) {
    $sec = Read-Host $Prompt -AsSecureString
    [System.Net.NetworkCredential]::new("", $sec).Password
}

# 1) 虛擬環境
if (-not (Test-Path .venv)) {
    Write-Host "建立虛擬環境 .venv ..." -ForegroundColor Cyan
    py -m venv .venv
}
$py = ".\.venv\Scripts\python.exe"
if (-not (Test-Path $py)) {
    throw "找不到 .venv\Scripts\python.exe；請確認 Python 已安裝，或改用 'py -m venv .venv' 建立。"
}

# 2) 安裝依賴（已安裝則跳過，節省時間）
$needInstall = $false
& $py -c "import ocr2epub" 2>$null
if ($LASTEXITCODE -ne 0) { $needInstall = $true }
if ($Ui -and -not (Test-Path .venv\Scripts\streamlit.exe)) { $needInstall = $true }
if ($Layout -eq "on" -and -not (Test-Path .venv\Lib\site-packages\paddleocr)) { $needInstall = $true }
if ($needInstall) {
    Write-Host "安裝 ocr2epub + 依賴（首次較慢）..." -ForegroundColor Cyan
    $extras = "dev"
    if ($Layout -eq "on") { $extras += ",layout" }
    if ($Ui) { $extras += ",ui" }
    & $py -m pip install -e ".[$extras]" --quiet
} else {
    Write-Host "依賴已就緒。" -ForegroundColor DarkGray
}

# 3) 啟動 UI 模式
if ($Ui) {
    Write-Host "`n啟動 Streamlit 本機介面（http://127.0.0.1:8501）..." -ForegroundColor Cyan
    & $py -m streamlit run streamlit_app.py
    return
}

# 4) 轉換模式：參數檢查
if (-not $InputPdf) {
    throw "請提供 -InputPdf，或加 -Ui 啟動圖形介面。"
}
if (-not (Test-Path $InputPdf)) {
    throw "找不到輸入 PDF：$InputPdf"
}
if (-not $OutputEpub) {
    $OutputEpub = [IO.Path]::GetFileNameWithoutExtension((Get-Item $InputPdf).Name) + ".epub"
}

$ocrBackend = "tesseract"
$llmEndpoint = ""
$llmModel = ""
$apiKeyEnv = "OPENAI_API_KEY"
$allowedHosts = ""

switch ($Mode) {
    "local" {
        $ocrBackend = "llm-vision"
        $llmEndpoint = "http://127.0.0.1:8000/v1/chat/completions"
        $llmModel = "deepseek-ai/DeepSeek-OCR-2"
        Write-Host "模式：本地 vLLM（DeepSeek-OCR-2）。請先在另一個視窗啟動伺服器：" -ForegroundColor Yellow
        Write-Host "  vllm serve deepseek-ai/DeepSeek-OCR-2 --port 8000 --trust-remote-code"
    }
    "novita" {
        $ocrBackend = "llm-vision"
        $llmEndpoint = "https://api.novita.ai/v3/openai/chat/completions"
        $llmModel = "deepseek/deepseek-ocr-2"
        $apiKeyEnv = "NOVITA_API_KEY"
        $allowedHosts = "api.novita.ai"
        if (-not $env:NOVITA_API_KEY) {
            $env:NOVITA_API_KEY = Read-Secret "輸入 NOVITA_API_KEY"
        }
    }
    "claude" {
        $ocrBackend = "llm-vision"
        $llmEndpoint = "https://api.anthropic.com/v1/messages"
        $llmModel = "claude-sonnet-4-5"
        $apiKeyEnv = "ANTHROPIC_API_KEY"
        $allowedHosts = "api.anthropic.com"
        if (-not $env:ANTHROPIC_API_KEY) {
            $env:ANTHROPIC_API_KEY = Read-Secret "輸入 ANTHROPIC_API_KEY"
        }
    }
    "tesseract" {
        Write-Host "模式：離線 Tesseract（不使用 LLM）" -ForegroundColor Green
    }
}

# 5) doctor 檢查
Write-Host "`n檢查後端 ..." -ForegroundColor Cyan
$doctorArgs = @("doctor", "--ocr-backend", $ocrBackend, "--ocr-languages", $OcrLanguages)
if ($ocrBackend -eq "llm-vision") {
    $doctorArgs += @(
        "--ocr-llm-endpoint", $llmEndpoint,
        "--ocr-llm-model", $llmModel,
        "--ocr-llm-api-key-env", $apiKeyEnv,
        "--ocr-llm-allowed-hosts", $allowedHosts
    )
}
& $py -m ocr2epub @doctorArgs
if ($Layout -eq "on") {
    & $py -m ocr2epub doctor --layout-backend paddle --layout-model PicoDet-S_layout_3cls
}

# 6) 轉換
$layoutBackend = if ($Layout -eq "on") { "paddle" } else { "none" }
$convertArgs = @(
    "convert", $InputPdf, $OutputEpub,
    "--language", $Language,
    "--ocr-backend", $ocrBackend,
    "--ocr-languages", $OcrLanguages,
    "--layout-backend", $layoutBackend,
    "--output-profile", "standard",
    "--progress", "human",
    "--overwrite"
)
if ($ocrBackend -eq "llm-vision") {
    $convertArgs += @(
        "--ocr-llm-endpoint", $llmEndpoint,
        "--ocr-llm-model", $llmModel,
        "--ocr-llm-api-key-env", $apiKeyEnv,
        "--ocr-llm-allowed-hosts", $allowedHosts
    )
}

Write-Host "`n開始轉換 ..." -ForegroundColor Cyan
& $py -m ocr2epub @convertArgs
Write-Host "`n完成：$OutputEpub" -ForegroundColor Green

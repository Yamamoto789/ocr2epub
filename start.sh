#!/usr/bin/env bash
# ocr2epub 啓動脚本（bash 版）：建虛擬環境、安裝依賴、檢查後端、執行混合（版面偵測 + LLM OCR）轉換，或啟動 Streamlit UI。
#
# 用法：
#   ./start.sh book.pdf                       # 預設 local（本地 vLLM DeepSeek-OCR-2）
#   MODE=novita ./start.sh book.pdf            # 雲端 DeepSeek（要 NOVITA_API_KEY）
#   MODE=claude ./start.sh book.pdf out.epub  # 雲端 Claude（要 ANTHROPIC_API_KEY）
#   MODE=tesseract ./start.sh book.pdf      # 離線 Tesseract 基線
#   LAYOUT=off ./start.sh book.pdf           # 關閉版面偵測
#   UI=1 ./start.sh                          # 啟動 Streamlit 圖形介面
set -e
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT"

INPUT_PDF="${1:-}"
OUTPUT_EPUB="${2:-}"
MODE="${MODE:-local}"
LAYOUT="${LAYOUT:-on}"
LANGUAGE="${LANGUAGE:-zh-Hant}"
OCR_LANGUAGES="${OCR_LANGUAGES:-chi_tra+chi_sim+eng}"
UI="${UI:-0}"

# 1) 虛擬環境
if [ ! -d .venv ]; then
    echo "建立虛擬環境 .venv ..."
    python3 -m venv .venv 2>/dev/null || py -m venv .venv
fi
if [ -x .venv/bin/python ]; then
    PY=.venv/bin/python
elif [ -x .venv/Scripts/python.exe ]; then
    PY=.venv/Scripts/python.exe
else
    echo "找不到 .venv 的 python（請確認已用 python3/py 建好虛擬環境）" >&2
    exit 1
fi

# 2) 安裝依賴（已安裝則跳過）
if ! "$PY" -c "import ocr2epub" >/dev/null 2>&1; then
    echo "安裝 ocr2epub + 依賴（首次較慢）..."
    extras="dev"
    [ "$LAYOUT" = "on" ] && extras="$extras,layout"
    [ "$UI" = "1" ] && extras="$extras,ui"
    "$PY" -m pip install -e ".[$extras]" -q
else
    echo "依賴已就緒。"
fi

# 3) 啟動 UI 模式
if [ "$UI" = "1" ]; then
    echo "啟動 Streamlit 本機介面（http://127.0.0.1:8501）..."
    exec "$PY" -m streamlit run streamlit_app.py
fi

# 4) 轉換模式：參數檢查
if [ -z "$INPUT_PDF" ]; then
    echo "請提供 PDF 路徑，或設 UI=1 啟動圖形介面。" >&2
    exit 1
fi
if [ ! -f "$INPUT_PDF" ]; then
    echo "找不到輸入 PDF：$INPUT_PDF" >&2
    exit 1
fi
[ -z "$OUTPUT_EPUB" ] && OUTPUT_EPUB="$(basename "${INPUT_PDF%.*}").epub"

OCR_BACKEND="tesseract"
LLM_ENDPOINT=""
LLM_MODEL=""
API_KEY_ENV="OPENAI_API_KEY"
ALLOWED_HOSTS=""

case "$MODE" in
    local)
        OCR_BACKEND="llm-vision"
        LLM_ENDPOINT="http://127.0.0.1:8000/v1/chat/completions"
        LLM_MODEL="deepseek-ai/DeepSeek-OCR-2"
        echo "模式：本地 vLLM（DeepSeek-OCR-2）。請先在另一個視窗啟動伺服器："
        echo "  vllm serve deepseek-ai/DeepSeek-OCR-2 --port 8000 --trust-remote-code"
        ;;
    novita)
        OCR_BACKEND="llm-vision"
        LLM_ENDPOINT="https://api.novita.ai/v3/openai/chat/completions"
        LLM_MODEL="deepseek/deepseek-ocr-2"
        API_KEY_ENV="NOVITA_API_KEY"
        ALLOWED_HOSTS="api.novita.ai"
        [ -z "${NOVITA_API_KEY:-}" ] && export NOVITA_API_KEY="$(read -s -p '輸入 NOVITA_API_KEY: ')"
        ;;
    claude)
        OCR_BACKEND="llm-vision"
        LLM_ENDPOINT="https://api.anthropic.com/v1/messages"
        LLM_MODEL="claude-sonnet-4-5"
        API_KEY_ENV="ANTHROPIC_API_KEY"
        ALLOWED_HOSTS="api.anthropic.com"
        [ -z "${ANTHROPIC_API_KEY:-}" ] && export ANTHROPIC_API_KEY="$(read -s -p '輸入 ANTHROPIC_API_KEY: ')"
        ;;
    tesseract)
        echo "模式：離線 Tesseract（不使用 LLM）"
        ;;
    *)
        echo "未知模式：$MODE（可選 local / novita / claude / tesseract）" >&2
        exit 1
        ;;
esac

# 5) doctor 檢查
echo "檢查後端 ..."
DOCTOR_ARGS=(doctor --ocr-backend "$OCR_BACKEND" --ocr-languages "$OCR_LANGUAGES")
if [ "$OCR_BACKEND" = "llm-vision" ]; then
    DOCTOR_ARGS+=(--ocr-llm-endpoint "$LLM_ENDPOINT" --ocr-llm-model "$LLM_MODEL"
    DOCTOR_ARGS+=(--ocr-llm-api-key-env "$API_KEY_ENV" --ocr-llm-allowed-hosts "$ALLOWED_HOSTS")
fi
"$PY" -m ocr2epub "${DOCTOR_ARGS[@]}"
[ "$LAYOUT" = "on" ] && "$PY" -m ocr2epub doctor --layout-backend paddle --layout-model PicoDet-S_layout_3cls

# 6) 轉換
LAYOUT_BACKEND="paddle"
[ "$LAYOUT" = "off" ] && LAYOUT_BACKEND="none"
CONVERT_ARGS=(convert "$INPUT_PDF" "$OUTPUT_EPUB"
CONVERT_ARGS+=(--language "$LANGUAGE" --ocr-backend "$OCR_BACKEND" --ocr-languages "$OCR_LANGUAGES")
CONVERT_ARGS+=(--layout-backend "$LAYOUT_BACKEND" --output-profile standard --progress human --overwrite)
if [ "$OCR_BACKEND" = "llm-vision" ]; then
    CONVERT_ARGS+=(--ocr-llm-endpoint "$LLM_ENDPOINT" --ocr-llm-model "$LLM_MODEL")
    CONVERT_ARGS+=(--ocr-llm-api-key-env "$API_KEY_ENV" --ocr-llm-allowed-hosts "$ALLOWED_HOSTS")
fi

echo "開始轉換 ..."
"$PY" -m ocr2epub "${CONVERT_ARGS[@]}"
echo "完成：$OUTPUT_EPUB"

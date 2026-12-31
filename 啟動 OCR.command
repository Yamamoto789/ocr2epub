#!/bin/bash
set -eu
cd "$(dirname "$0")"
if [ ! -x .venv/bin/python ]; then
    echo '請先依 README.zh-Hant.md 安裝 .venv 與 UI 依賴。'
    exit 1
fi
exec .venv/bin/python -m streamlit run streamlit_app.py --server.address 127.0.0.1 --server.headless false --browser.gatherUsageStats false

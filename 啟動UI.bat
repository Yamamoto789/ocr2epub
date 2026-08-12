@echo off
chcp 65001 >nul
cd /d "%~dp0"

rem 確保虛擬環境存在
if not exist ".venv\Scripts\python.exe" (
    echo 建立 .venv ...
    py -m venv .venv
)

rem 確保 streamlit 已安裝（首次較慢）
".venv\Scripts\python.exe" -c "import streamlit" 2>nul
if errorlevel 1 (
    echo 安裝 Streamlit 與依賴（首次較慢）...
    ".venv\Scripts\python.exe" -m pip install -e ".[ui,dev]" -q
)

echo 啟動 Streamlit 本機介面（http://127.0.0.1:8501）...
".venv\Scripts\python.exe" -m streamlit run streamlit_app.py
pause

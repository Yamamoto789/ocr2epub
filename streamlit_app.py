from __future__ import annotations

import importlib.util
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import streamlit as st

from ocr2epub import __version__
from ocr2epub.config import ConversionConfig, TocMode
from ocr2epub.ui_workflow import (
    WorkflowResult,
    create_job_directory,
    inspect_pdf,
    load_json,
    run_conversion_workflow,
    safe_output_stem,
    save_uploaded_pdf,
    validate_page_expression,
)

st.set_page_config(
    page_title="ocr2epub 本機轉換器",
    page_icon=":material/menu_book:",
    layout="wide",
)

PROJECT_ROOT = Path(__file__).resolve().parent
JOBS_ROOT = PROJECT_ROOT / "tmp" / "ui-jobs"

st.session_state.setdefault("last_result", None)
st.session_state.setdefault("source_mode", "上傳 PDF")

ENGINE_LOCAL = "本機 DeepSeek-OCR"
ENGINE_CLOUD = "雲端 DeepSeek-OCR"
ENGINE_TESSERACT = "離線 Tesseract"

# One entry per engine choice offered in the UI. Any other endpoint/model
# combination the library supports (OpenAI, Claude, Gemini, vLLM, ...) is
# reachable by overriding endpoint/model under 進階設定.
ENGINES: dict[str, dict[str, str]] = {
    ENGINE_LOCAL: {
        "endpoint": "http://127.0.0.1:11434/v1/chat/completions",
        "model": "deepseek-ocr:3b",
        "api_key_env": "OPENAI_API_KEY",
    },
    ENGINE_CLOUD: {
        "endpoint": "https://api.novita.ai/v3/openai/chat/completions",
        "model": "deepseek/deepseek-ocr-2",
        "api_key_env": "NOVITA_API_KEY",
    },
    ENGINE_TESSERACT: {"endpoint": "", "model": "", "api_key_env": "OPENAI_API_KEY"},
}


def _host_of(endpoint: str) -> str:
    """HTTPS host allow-list entry implied by an endpoint the user typed themselves."""

    host = (urlsplit(endpoint).hostname or "").strip().lower()
    return "" if host in {"localhost", "127.0.0.1", "::1"} else host


def _format_duration(seconds: float) -> str:
    seconds = max(0, int(round(seconds)))
    if seconds >= 3600:
        return f"{seconds // 3600} 小時 {seconds % 3600 // 60} 分"
    if seconds >= 60:
        return f"{seconds // 60} 分 {seconds % 60} 秒"
    return f"{seconds} 秒"


def _language_settings(label: str) -> tuple[str, str]:
    mapping = {
        "繁體中文": ("zh-Hant", "chi_tra+eng"),
        "簡體中文": ("zh-Hans", "chi_sim+eng"),
        "繁簡混合": ("zh-Hant", "chi_tra+chi_sim+eng"),
        "英文": ("en", "eng"),
    }
    return mapping[label]


def _result_from_state(payload: dict[str, Any] | None) -> WorkflowResult | None:
    if payload is None:
        return None
    return WorkflowResult(
        job_directory=Path(payload["job_directory"]),
        input_pdf=Path(payload["input_pdf"]),
        base_epub=Path(payload["base_epub"]),
        final_epub=Path(payload["final_epub"]),
        qa_report=Path(payload["qa_report"]),
        refine_report=Path(payload["refine_report"]),
        acceptance_report=Path(payload["acceptance_report"]),
        acceptance=payload["acceptance"],
    )


def _store_result(result: WorkflowResult) -> None:
    st.session_state["last_result"] = {
        "job_directory": str(result.job_directory),
        "input_pdf": str(result.input_pdf),
        "base_epub": str(result.base_epub),
        "final_epub": str(result.final_epub),
        "qa_report": str(result.qa_report),
        "refine_report": str(result.refine_report),
        "acceptance_report": str(result.acceptance_report),
        "acceptance": result.acceptance,
    }


st.title("PDF 轉可重排 EPUB")
st.caption(f"保留可選取文字、封面與插圖，建立可跳轉的目錄。ocr2epub {__version__}")

source_mode = st.segmented_control(
    "PDF 來源",
    ["上傳 PDF", "本機路徑"],
    key="source_mode",
    selection_mode="single",
)
uploaded_pdf = None
local_path = ""
if source_mode == "上傳 PDF":
    uploaded_pdf = st.file_uploader(
        "選擇 PDF",
        type="pdf",
        max_upload_size=2048,
        help="檔案只會寫入本機 tmp/ui-jobs 工作目錄。",
    )
else:
    local_path = st.text_input(
        "PDF 完整路徑",
        placeholder=r"C:\Books\book.pdf",
        key="local_pdf_path",
    )

engine_name = st.segmented_control(
    "OCR 引擎",
    list(ENGINES),
    default=ENGINE_LOCAL,
    key="ocr_engine",
    help=(
        "本機：DeepSeek-OCR 經 Ollama 執行，免費、內容不離開電腦。"
        "雲端：同款模型但快得多，需要 API key。"
        "Tesseract：完全離線的傳統 OCR，錯字較多。"
    ),
)
engine_name = engine_name or ENGINE_LOCAL
engine = ENGINES[engine_name]
llm_enabled = engine_name != ENGINE_TESSERACT

with st.form("conversion_settings"):
    main_left, main_right = st.columns(2)
    with main_left:
        output_name = st.text_input("輸出書名", value="converted-book")
        language_label = st.selectbox("主要語言", ["繁體中文", "簡體中文", "繁簡混合", "英文"])
    with main_right:
        sample_pages = st.text_input(
            "抽樣頁碼",
            value="1-5",
            help="只在「執行抽樣測試」時使用，例如 1-5,113,169。",
        )
        resume_enabled = st.checkbox(
            "斷點續轉（中斷後自動接續）",
            value=True,
            help="每頁 OCR 結果快取在 tmp/ocr-cache；換書或改 OCR 設定會自動重新辨識。",
        )

    with st.expander("進階設定", icon=":material/tune:"):
        st.caption("預設值適用於大多數掃描書，通常不需要修改。")

        meta_left, meta_right = st.columns(2)
        with meta_left:
            publication_title = st.text_input("書籍標題（選填）")
        with meta_right:
            author = st.text_input("作者（選填）")

        if llm_enabled:
            conn_left, conn_right = st.columns(2)
            with conn_left:
                ocr_llm_endpoint = st.text_input(
                    "OCR endpoint",
                    value=engine["endpoint"],
                    key=f"endpoint_{engine_name}",
                    help="OpenAI-compatible 或 Anthropic Messages URL。改這裡即可接任何服務。",
                )
            with conn_right:
                ocr_llm_model = st.text_input(
                    "模型", value=engine["model"], key=f"model_{engine_name}"
                )
            ocr_llm_api_key_env = st.text_input(
                "API key 環境變數名稱",
                value=engine["api_key_env"],
                key=f"key_env_{engine_name}",
                help="本機端點不需要。金鑰只從環境變數讀取，不會寫入任何設定檔。",
            )
        else:
            ocr_llm_endpoint = ""
            ocr_llm_model = ""
            ocr_llm_api_key_env = "OPENAI_API_KEY"

        quality_left, quality_right = st.columns(2)
        with quality_left:
            ocr_dpi = st.select_slider(
                "OCR 解析度", options=[300, 350, 400, 450, 500], value=300
            )
            ocr_mode = st.segmented_control(
                "文字來源",
                ["全新 OCR", "智能選擇"],
                default="全新 OCR",
                help="掃描書用全新 OCR；智能選擇會保留品質合格的 PDF 內建文字。",
            )
        with quality_right:
            output_profile = st.selectbox(
                "圖片品質",
                ["standard", "archive", "mobile"],
                format_func={
                    "standard": "標準",
                    "archive": "高品質封存",
                    "mobile": "行動裝置",
                }.get,
            )
            toc_mode_label = st.selectbox(
                "目錄來源", ["自動", "只用 PDF 書籤", "不建立章節目錄"]
            )

        layout_available = importlib.util.find_spec("paddleocr") is not None
        layout_enabled = st.checkbox(
            "版面偵測：抽取表格與插圖（本機 CPU）",
            value=llm_enabled and layout_available,
            disabled=not layout_available,
            help=(
                "未安裝時可執行 python -m pip install \".[layout]\""
                if not layout_available
                else "PicoDet 在本機 CPU 找出表格與示意圖，表格會轉成可搜尋的結構化表格。"
            ),
        )
        running_text = st.checkbox("移除重複頁眉與頁腳", value=True)

        tesseract_psm = 3
        layout_model = "PicoDet-S_layout_3cls"
        layout_threshold = 0.5
        layout_retain_tables = False
        ocr_llm_max_concurrency = 4

    with st.container(horizontal=True, horizontal_alignment="right"):
        sample_submitted = st.form_submit_button("執行抽樣測試", icon=":material/science:")
        full_submitted = st.form_submit_button(
            "轉換完整書籍", type="primary", icon=":material/play_arrow:"
        )

ocr_llm_allowed_hosts = _host_of(ocr_llm_endpoint) if llm_enabled else ""
if llm_enabled and not ocr_llm_allowed_hosts:
    st.caption(":material/lock: 本機執行，書籍內容不會離開這台電腦。")
elif llm_enabled:
    st.caption(f":material/cloud_upload: 頁面圖片會上傳至 {ocr_llm_allowed_hosts}。")
else:
    st.caption(":material/computer: 離線 Tesseract，不使用任何網路服務。")

if sample_submitted or full_submitted:
    status = st.status("準備轉換…", expanded=True)
    progress_bar = st.progress(0, text="等待頁面處理")
    try:
        job_directory = create_job_directory(
            JOBS_ROOT,
            label=safe_output_stem(output_name),
        )
        if source_mode == "上傳 PDF":
            if uploaded_pdf is None:
                raise ValueError("請先選擇 PDF 檔案。")
            input_pdf = save_uploaded_pdf(
                uploaded_pdf.getvalue(),
                job_directory / "source.pdf",
            )
        else:
            if not local_path.strip():
                raise ValueError("請輸入 PDF 完整路徑。")
            input_pdf = Path(local_path.strip()).expanduser().resolve()

        source_info = inspect_pdf(input_pdf)
        page_expression = sample_pages.strip() if sample_submitted else "all"
        selected_pages = validate_page_expression(
            page_expression,
            page_count=int(source_info["pages"]),
        )
        language, ocr_languages = _language_settings(language_label)
        toc_mode: TocMode
        if toc_mode_label == "自動":
            toc_mode = "auto"
        elif toc_mode_label == "只用 PDF 書籤":
            toc_mode = "bookmarks"
        else:
            toc_mode = "none"
        config = ConversionConfig(
            title=publication_title.strip() or None,
            author=author.strip() or None,
            language=language,
            page_expression=page_expression,
            output_profile=output_profile,
            running_text_mode="auto" if running_text else "off",
            toc_mode=toc_mode,
            ocr_backend="llm-vision" if llm_enabled else "tesseract",
            ocr_languages=ocr_languages,
            ocr_dpi=ocr_dpi,
            tesseract_psm=tesseract_psm,
            ocr_llm_endpoint=ocr_llm_endpoint.strip() or None,
            ocr_llm_model=ocr_llm_model.strip() or None,
            ocr_llm_api_key_env=ocr_llm_api_key_env.strip() or "OPENAI_API_KEY",
            ocr_llm_allowed_hosts=ocr_llm_allowed_hosts.strip(),
            ocr_llm_max_concurrency=ocr_llm_max_concurrency,
            ocr_cache_dir=str(PROJECT_ROOT / "tmp" / "ocr-cache") if resume_enabled else None,
            layout_backend="paddle" if layout_enabled else "none",
            layout_model=layout_model,
            layout_threshold=layout_threshold,
            layout_retain_tables=layout_retain_tables,
            force_ocr=ocr_mode == "全新 OCR",
            overwrite=True,
            llm_provider="none",
        ).validate()
        if ocr_llm_allowed_hosts:
            st.warning(
                f"頁面與表格圖片會上傳至 {ocr_llm_allowed_hosts}。請確認內容非敏感。",
                icon=":material/cloud_upload:",
            )
        status.write(f"來源：{source_info['pages']} 頁；本次處理 {len(selected_pages)} 頁。")
        if llm_enabled:
            status.write(f"OCR：{ocr_llm_model.strip() or '自動選模型'}，{ocr_dpi} DPI。")
        else:
            status.write(f"OCR：Tesseract {ocr_languages}，{ocr_dpi} DPI。")

        progress_state = {"last_bucket": -1, "started_at": time.monotonic()}

        def update_progress(event: dict[str, Any]) -> None:
            ordinal = int(event["ordinal"])
            total = int(event["selected_count"])
            fraction = ordinal / total
            elapsed = time.monotonic() - progress_state["started_at"]
            eta_text = ""
            if ordinal >= 1 and ordinal < total:
                remaining = (elapsed / ordinal) * (total - ordinal)
                eta_text = f" · 預計剩餘 {_format_duration(remaining)}"
            elif ordinal >= total:
                eta_text = f" · 共耗時 {_format_duration(elapsed)}"
            progress_bar.progress(
                fraction,
                text=f"第 {ordinal}/{total} 頁 · PDF 頁 {event['page_number']}{eta_text}",
            )
            bucket = int(fraction * 20)
            if bucket != progress_state["last_bucket"]:
                status.write(
                    f"{fraction:.0%} · PDF 頁 {event['page_number']} · "
                    f"文字來源 {event['source']}{eta_text}"
                )
                progress_state["last_bucket"] = bucket

        stem = safe_output_stem(output_name)
        if sample_submitted:
            stem = f"{stem}-sample"
        workflow_result = run_conversion_workflow(
            input_pdf=input_pdf,
            job_directory=job_directory,
            output_stem=stem,
            config=config,
            progress=update_progress,
        )
        _store_result(workflow_result)
        progress_bar.progress(1.0, text="轉換與自動驗收完成")
        status.update(
            label="轉換完成",
            state="complete",
            expanded=False,
        )
        st.toast("EPUB 已完成", icon=":material/check_circle:")
    except Exception as exc:
        progress_bar.empty()
        status.write(str(exc))
        status.update(label="轉換失敗", state="error", expanded=True)
        st.error(str(exc), icon=":material/error:")

recent_result = _result_from_state(st.session_state.get("last_result"))
if recent_result is not None and recent_result.final_epub.exists():
    acceptance = (
        load_json(recent_result.acceptance_report)
        if recent_result.acceptance_report.exists()
        else recent_result.acceptance
    )
    conversion_summary = acceptance.get("conversion_summary", {})
    refinement = acceptance.get("refinement", {})
    symbol_scan = acceptance.get("symbol_scan", {})

    st.subheader("最近一次結果")
    metric_columns = st.columns(4)
    metric_columns[0].metric(
        "處理頁數",
        conversion_summary.get("selected_pages", refinement.get("pages", "—")),
    )
    mean_confidence = conversion_summary.get("mean_ocr_confidence")
    metric_columns[1].metric(
        "平均 OCR 信心",
        f"{mean_confidence:.1f}" if isinstance(mean_confidence, (int, float)) else "—",
    )
    metric_columns[2].metric(
        "目錄項目",
        refinement.get("toc_entries", "—"),
    )
    metric_columns[3].metric(
        "高風險字元",
        symbol_scan.get("high_risk_count", "—"),
    )

    if acceptance.get("passed"):
        st.success("結構與文字自動驗收均通過。", icon=":material/check_circle:")
    elif acceptance.get("structural_passed"):
        st.warning(
            "EPUB 結構已通過，但偵測到疑似 OCR 符號錯字；未自動全域替換，請查看下方候選。",
            icon=":material/warning:",
        )
    else:
        st.error("EPUB 結構驗收未通過，請查看驗收 JSON。", icon=":material/error:")

    with st.container(horizontal=True):
        st.download_button(
            "下載 EPUB",
            data=recent_result.final_epub.read_bytes(),
            file_name=recent_result.final_epub.name,
            mime="application/epub+zip",
            type="primary",
            icon=":material/download:",
        )
        st.download_button(
            "下載 QA",
            data=recent_result.qa_report.read_bytes(),
            file_name=recent_result.qa_report.name,
            mime="application/json",
            icon=":material/download:",
        )
        st.download_button(
            "下載驗收報告",
            data=recent_result.acceptance_report.read_bytes(),
            file_name=recent_result.acceptance_report.name,
            mime="application/json",
            icon=":material/download:",
        )

    examples = symbol_scan.get("examples", [])
    if examples:
        with st.expander(
            f"疑似 OCR 符號候選（顯示 {len(examples)} 筆）",
            icon=":material/bug_report:",
        ):
            st.dataframe(
                examples,
                column_config={
                    "page": st.column_config.NumberColumn("PDF 頁"),
                    "category": st.column_config.TextColumn("類別"),
                    "symbol": st.column_config.TextColumn("字元"),
                    "context": st.column_config.TextColumn("上下文", width="large"),
                },
                hide_index=True,
                width="stretch",
                key="symbol_candidates",
            )
    st.caption(f"工作目錄：{recent_result.job_directory}")

from __future__ import annotations

from pathlib import Path
from typing import Any

import streamlit as st

from ocr2epub import __version__
from ocr2epub.config import ConversionConfig, TocMode
from ocr2epub.ui_workflow import (
    WorkflowResult,
    check_ocr_environment,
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
st.session_state.setdefault("ocr_check", None)
st.session_state.setdefault("source_mode", "上傳 PDF")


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


with st.sidebar:
    st.header("執行環境")
    st.caption(f"ocr2epub {__version__} · 離線模式")
    if st.button("檢查 OCR", icon=":material/health_and_safety:", width="stretch"):
        try:
            st.session_state["ocr_check"] = check_ocr_environment("chi_tra+chi_sim+eng")
        except Exception as exc:
            st.session_state["ocr_check"] = {"error": str(exc)}
    ocr_check = st.session_state.get("ocr_check")
    if ocr_check:
        if "error" in ocr_check:
            st.error(str(ocr_check["error"]), icon=":material/error:")
        else:
            st.badge("OCR 可用", icon=":material/check:", color="green")
            st.caption(
                f"{ocr_check.get('version', 'Tesseract')}  \n"
                f"模型：{', '.join(ocr_check.get('requested_languages', []))}"
            )
    st.caption("預設全程本機離線執行；LLM OCR 與版面偵測為選用，啟用 LLM OCR 時表格圖片會上傳至你指定的 API。")

st.title("PDF 轉可重排 EPUB")
st.caption("保留可選取文字、封面與有效插圖，建立可直接跳轉的目錄。")

with st.container(horizontal=True):
    st.badge("本機 OCR", icon=":material/computer:", color="blue")
    st.badge("繁簡英模型", icon=":material/translate:", color="violet")
    st.badge("自動驗收", icon=":material/fact_check:", color="green")
    st.badge("不使用 LLM", icon=":material/shield:", color="gray")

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

with st.form("conversion_settings"):
    st.subheader("轉換設定")
    left, middle, right = st.columns(3)
    with left:
        output_name = st.text_input(
            "輸出書名",
            value="converted-book",
            help="用於產生 EPUB 檔名；書籍 metadata 可另外設定。",
        )
        publication_title = st.text_input("書籍標題（選填）")
        author = st.text_input("作者（選填）")
    with middle:
        language_label = st.selectbox(
            "主要語言",
            ["繁體中文", "簡體中文", "繁簡混合", "英文"],
        )
        ocr_mode = st.segmented_control(
            "文字來源",
            ["全新 OCR", "智能選擇"],
            default="全新 OCR",
            help="掃描書建議全新 OCR；智能選擇會保留品質合格的 PDF 內建文字。",
        )
        output_profile = st.selectbox(
            "圖片品質",
            ["standard", "archive", "mobile"],
            format_func={
                "standard": "標準",
                "archive": "高品質封存",
                "mobile": "行動裝置",
            }.get,
        )
    with right:
        ocr_dpi = st.select_slider(
            "OCR 解析度",
            options=[300, 350, 400, 450, 500],
            value=400,
            help="較高解析度較慢，但通常有助於小字和標點。",
        )
        sample_pages = st.text_input(
            "抽樣頁碼",
            value="1-5",
            help="例如 1-5,113,169。抽樣轉換只處理這些頁。",
        )
        tesseract_psm = st.selectbox(
            "頁面分割模式",
            [3, 6, 11],
            format_func={
                3: "3 · 自動頁面",
                6: "6 · 單一文字區塊",
                11: "11 · 稀疏文字",
            }.get,
        )

    with st.expander("進階結構設定", icon=":material/tune:"):
        structure_left, structure_right = st.columns(2)
        with structure_left:
            running_text = st.checkbox("移除重複頁眉與頁腳", value=True)
        with structure_right:
            toc_mode_label = st.selectbox(
                "目錄來源",
                ["自動", "只用 PDF 書籤", "不建立章節目錄"],
            )

    with st.expander("LLM 與版面偵測（選用）", icon=":material/auto_awesome:"):
        st.caption(
            "預設為離線 Tesseract。啟用 LLM OCR 或版面偵測會改變隱私邊界：LLM OCR 會把頁面"
            "圖片上傳到你指定的 API；版面偵測在本機 CPU 執行，不上傳內容。"
        )
        llm_enabled = st.checkbox("啟用 LLM OCR（表格結構抽取）", value=False)
        if llm_enabled:
            llm_cols = st.columns(2)
            with llm_cols[0]:
                ocr_llm_endpoint = st.text_input(
                    "LLM OCR endpoint",
                    value="https://api.novita.ai/v3/openai/chat/completions",
                    help="OpenAI-compatible 或 Anthropic Messages URL",
                )
            with llm_cols[1]:
                ocr_llm_model = st.text_input(
                    "LLM OCR 模型",
                    value="deepseek/deepseek-ocr-2",
                    help="留空則依 endpoint 自動選（Claude→claude-sonnet-4-5、Novita→deepseek/deepseek-ocr-2）",
                )
            llm_key_cols = st.columns(2)
            with llm_key_cols[0]:
                ocr_llm_api_key_env = st.text_input(
                    "API key 環境變數名稱", value="NOVITA_API_KEY"
                )
            with llm_key_cols[1]:
                ocr_llm_allowed_hosts = st.text_input(
                    "允許的 HTTPS host", value="api.novita.ai"
                )
            ocr_llm_max_concurrency = st.slider("表格抽取並發數", 1, 16, 4)
        else:
            ocr_llm_endpoint = ""
            ocr_llm_model = ""
            ocr_llm_api_key_env = "OPENAI_API_KEY"
            ocr_llm_allowed_hosts = ""
            ocr_llm_max_concurrency = 4
        layout_enabled = st.checkbox("啟用版面偵測（CPU，找表格/示意圖）", value=False)
        if layout_enabled:
            layout_cols = st.columns(2)
            with layout_cols[0]:
                layout_model = st.selectbox(
                    "版面模型",
                    ["PicoDet-S_layout_3cls", "PP-DocLayout-S", "PP-DocLayout-L"],
                    format_func={
                        "PicoDet-S_layout_3cls": "PicoDet-S · 3 類（快）",
                        "PP-DocLayout-S": "PP-DocLayout-S · 23 類（快）",
                        "PP-DocLayout-L": "PP-DocLayout-L · 23 類（精）",
                    }.get,
                )
            with layout_cols[1]:
                layout_threshold = st.slider("偵測信心門檻", 0.3, 0.9, 0.5, 0.05)
            layout_retain_tables = st.checkbox("同時保留表格圖與結構表", value=False)
        else:
            layout_model = "PicoDet-S_layout_3cls"
            layout_threshold = 0.5
            layout_retain_tables = False

    with st.container(horizontal=True, horizontal_alignment="right"):
        sample_submitted = st.form_submit_button(
            "執行抽樣測試",
            icon=":material/science:",
        )
        full_submitted = st.form_submit_button(
            "轉換完整書籍",
            type="primary",
            icon=":material/play_arrow:",
        )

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
            layout_backend="paddle" if layout_enabled else "none",
            layout_model=layout_model,
            layout_threshold=layout_threshold,
            layout_retain_tables=layout_retain_tables,
            force_ocr=ocr_mode == "全新 OCR",
            overwrite=True,
            llm_provider="none",
        ).validate()
        if llm_enabled:
            st.warning(
                "已啟用 LLM OCR：表格圖片會上傳至你指定的 API。請確認內容非敏感。",
                icon=":material/cloud_upload:",
            )
        status.write(f"來源：{source_info['pages']} 頁；本次處理 {len(selected_pages)} 頁。")
        status.write(f"OCR：{ocr_languages}，{ocr_dpi} DPI，PSM {tesseract_psm}。")

        progress_state = {"last_bucket": -1}

        def update_progress(event: dict[str, Any]) -> None:
            ordinal = int(event["ordinal"])
            total = int(event["selected_count"])
            fraction = ordinal / total
            progress_bar.progress(
                fraction,
                text=f"第 {ordinal}/{total} 頁 · PDF 頁 {event['page_number']}",
            )
            bucket = int(fraction * 20)
            if bucket != progress_state["last_bucket"]:
                status.write(
                    f"{fraction:.0%} · PDF 頁 {event['page_number']} · "
                    f"文字來源 {event['source']}"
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

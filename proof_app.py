"""Local proof desk. Run with Streamlit on the loopback interface only."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pymupdf
import streamlit as st

from ocr2epub.errors import Ocr2EpubError
from ocr2epub.proof import Record, proofread, read_pages
from ocr2epub.proof_apply import apply_review, load_review, manual_flag, revise, save_review
from ocr2epub.util import sha256_file

LABEL = {
    "priority": "優先核對",
    "model": "模型新增",
    "manual": "手動標記",
    "number": "數字與單位",
    "long": "長段差異",
    "single": "其他文字",
    "punctuation": "標點",
}
SOURCE = {
    "bert": "中文 BERT",
    "vision": "Vision 288",
    "zoom": "Vision 360",
    "tesseract": "Tesseract 300",
    "detail": "Tesseract 400",
    "dash_check": "破折號檢查",
}


SIGNALS = {
    "ocr_agrees": "模型與其他 OCR 讀法一致",
    "possible_gap": "模型支持補字候選",
    "context_only": "模型建議另外核對",
    "supports_original": "模型傾向原文",
    "uncertain": "模型無法判定",
}


def original(pdf: Path, item: Record, entire: bool) -> bytes:
    with pymupdf.open(pdf) as doc:
        page = doc[item["page"] - 1]
        clip = page.rect
        if not entire and item["box"]:
            _, top, _, bottom = item["box"]
            clip = clip & pymupdf.Rect(0, top - 28, clip.width, bottom + 28)
        scale = min(4, 1800 / max(clip.width, clip.height))
        return bytes(page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), clip=clip).tobytes("png"))


def desk(pdf: Path, epub: Path, folder: Path) -> None:
    report, review = load_review(folder)
    if sha256_file(pdf) != report["pdf_sha256"] or sha256_file(epub) != report["epub_sha256"]:
        st.error("原檔與校對紀錄不符。請選取產生報告時的 PDF 和 EPUB。")
        return
    choices = review["choices"]
    total = len(report["issues"])
    st.caption(epub.name)
    st.progress(
        len(choices) / max(1, total),
        text=f"已核對 {len(choices):,} / {total:,} 處 · 差異數不代表錯字數",
    )
    if report["summary"].get("missing_readings"):
        st.warning("有文字頁缺少辨識結果，請查閱 proof.json 的 missing_readings。")
    with st.sidebar:
        st.header("匯出新版本")
        destination = st.text_input("新資料夾", str(folder / "修訂版"))
        if st.button("匯出 EPUB 和 Markdown", disabled=not choices):
            audit = apply_review(epub, folder, Path(destination).expanduser())
            st.success(f"已匯出 {audit['changed']} 處修改。尚未核對的文字保留原樣。")
        st.caption("單人離線校對。每筆決定存入 decisions.json，原書會保留。")
    signal = "全部"
    if report["summary"].get("model"):
        signal = st.selectbox(
            "本機模型篩選", ["全部", "優先看模型疑點", *SIGNALS.values(), "未評分"]
        )
        st.caption("中文 BERT 只評估單字上下文。數字、長段、漏字和圖片仍需對照原頁。")
    col1, col2, col3 = st.columns([2, 2, 1])
    status = col1.selectbox("進度", ["待核對", "已核對", "全部"])
    category = col2.selectbox("差異類型", ["全部", *LABEL.values()])
    page = col3.number_input("頁碼（0 為全部）", 0, report["summary"]["pages"], 0)
    if page and st.checkbox("核對全頁並標記其他錯漏"):
        pages = read_pages(epub)
        st.image(original(pdf, {"page": page}, True), width="stretch")
        blocks = pages[page]
        if not blocks:
            st.info("此頁只保留影像。")
        else:
            pos = st.selectbox(
                "原書段落", range(len(blocks)), format_func=lambda j: f"{j + 1}　{blocks[j][:30]}"
            )
            block = blocks[pos]
            st.text(block)
            offset = st.number_input("起點（段首為 0）", 0, len(block), 0)
            limit = len(block) - offset
            size = st.number_input("原文字數（補字填 0）", 0, limit, 0) if limit else 0
            start = sum(len(b) + 1 for b in blocks[:pos]) + offset
            flag = manual_flag(pages, page, start, start + size)
            st.text(flag["before"] + "【" + (flag["original"] or "空缺") + "】" + flag["after"])
            if st.button("加入待核對清單"):
                if any(x["id"] == flag["id"] for x in report["issues"]):
                    st.info("這個位置已在清單中。")
                else:
                    save_review(
                        folder, {**review, "manual": [*review.get("manual", []), flag]}, review
                    )
                    st.rerun()
    query = st.text_input("搜尋原文、前後文或候選字")
    pool = {
        i["id"]: i
        for i in report["issues"]
        if (status == "全部" or (i["id"] in choices) == (status == "已核對"))
        and (not page or i["page"] == page)
        and (
            signal == "全部"
            or signal == SIGNALS.get(i.get("lm", {}).get("signal", ""), "未評分")
            or (
                signal == "優先看模型疑點"
                and i.get("lm", {}).get("signal") in {"context_only", "ocr_agrees", "possible_gap"}
            )
        )
        and (category == "全部" or LABEL[i["category"]] == category)
        and (
            query in i["before"] + i["original"] + i["after"]
            or any(query in s for s in i["options"].values())
        )
    }
    if not pool:
        st.info("目前條件下沒有差異。可更改篩選條件或從側欄匯出。")
        return

    def label(k: str) -> str:
        i = pool[k]
        return f"第 {i['page']} 頁 · {LABEL[i['category']]} · {i['before'][-8:]}【{i['original'][:18] or '空缺'}】{i['after'][:8]}  ·  {k}"

    key = st.selectbox(f"選取疑點（{len(pool):,} 處）", list(pool), format_func=label)
    item = pool[key]
    full = st.checkbox("顯示整頁")
    st.image(original(pdf, item, full), width="stretch")
    st.caption("上方為 PDF 原圖，定位可能有偏差。下方為原始 EPUB 及各次辨識的不同讀法。")
    st.text(item["before"] + "【" + (item["original"] or "空缺") + "】" + item["after"])
    if item["options"]:
        st.text(
            "  ·  ".join(f"{SOURCE[name]}  {v or '空缺'}" for name, v in item["options"].items())
        )
        st.caption(
            f"相鄰詞組在全書的累計次數　原文 {item['support'][0]}　候選「{item['candidate']}」 {item['support'][1]}。僅供參考。"
        )
    if "lm" in item:
        evidence = item["lm"]
        st.text(f"{SIGNALS[evidence['signal']]} · 模型預測「{evidence['top']}」")
        st.caption("模型只提供線索，不會自動修改。專有名詞、雙關語和作者用字請以原圖為準。")
    old = choices.get(key, {})
    if not item["editable"]:
        st.warning("此差異跨段，只能確認保留。")
    with st.form(f"issue-{review['proof_sha256']}-{key}"):
        value = st.text_input(
            "核對後的文字（清空代表刪除）",
            old.get("text", item["original"]),
            disabled=not item["editable"],
        )
        note = st.text_input("核對說明", old.get("note", ""))
        a, b, c = st.columns(3)
        change = a.form_submit_button("儲存修改", type="primary", disabled=not item["editable"])
        keep = b.form_submit_button("保留原文")
        undo = c.form_submit_button("撤回決定", disabled=key not in choices)
    if change or keep or undo:
        updated = choices.copy()
        if undo:
            updated.pop(key, None)
        else:
            updated[key] = {"text": item["original"] if keep else value, "note": note}
        next_review = {**review, "choices": updated}
        revise(read_pages(epub), report, next_review)
        save_review(folder, next_review, review)
        st.rerun()


def main() -> None:
    st.title("原頁校對")
    recent = st.session_state.get("last_result") or {}
    with st.sidebar:
        st.header("本機檔案")
        pdf = Path(
            st.text_input("PDF", os.getenv("PROOF_PDF", recent.get("input_pdf", "")))
        ).expanduser()
        epub = Path(
            st.text_input("EPUB", os.getenv("PROOF_EPUB", recent.get("final_epub", "")))
        ).expanduser()
        folder = Path(
            st.text_input(
                "校對資料夾",
                os.getenv(
                    "PROOF_DIR", str(Path(recent["job_directory"]) / "proof") if recent else ""
                ),
            )
        ).expanduser()
    if not pdf.is_file() or not epub.is_file() or folder == Path("."):
        st.info("請在側欄填入原始 PDF、章節版 EPUB 和校對資料夾的路徑。")
        return
    if not (folder / "proof.json").is_file():
        language = st.selectbox("原書語言", ["zh-Hans", "zh-Hant", "en"])
        profile = st.selectbox(
            "辨識模式",
            ["auto", "portable", "mac"] if sys.platform == "darwin" else ["auto", "portable"],
            format_func={
                "auto": "自動依作業系統選擇",
                "portable": "跨平台 · Tesseract 兩輪",
                "mac": "macOS · Vision 和 Tesseract 四輪",
            }.get,
        )
        model_dir = None
        if language != "en" and st.checkbox(
            "加入本機中文 BERT 校對",
            value=Path(".models/bert-base-chinese/model_quantized.onnx").is_file(),
        ):
            model_dir = Path(
                st.text_input("本機模型資料夾", ".models/bert-base-chinese")
            ).expanduser()
        if not st.button("開始本機辨識與校對"):
            return
        bar = st.progress(0)

        def update(engine: str, n: int, total: int) -> None:
            bar.progress(n / total, text=f"{SOURCE.get(engine, '逐頁比對')}　{n} / {total}")

        proofread(
            pdf,
            epub,
            folder,
            language=language,
            progress=update,
            profile=profile,
            model_dir=model_dir,
        )
        st.rerun()
    desk(pdf, epub, folder)


def run_desk() -> None:
    try:
        main()
    except (OSError, ValueError, Ocr2EpubError, KeyError) as exc:
        st.error(str(exc))


if __name__ == "__main__":
    st.set_page_config(page_title="原頁校對", layout="centered")
    run_desk()

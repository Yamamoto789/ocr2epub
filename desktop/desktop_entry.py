"""Entry point for the two portable applications. No package installation at runtime."""

from __future__ import annotations

import contextlib
import os
import secrets
import socket
import sys
import tempfile
import threading
import time
import traceback
import webbrowser
from http.client import HTTPConnection
from pathlib import Path

ROOT = Path(__file__).resolve().parent
HOST = "127.0.0.1"


def self_test(tmp: Path) -> None:
    import pymupdf
    from streamlit.testing.v1 import AppTest

    from ocr2epub.config import ConversionConfig
    from ocr2epub.converter import convert_pdf
    from ocr2epub.local_lm import ChineseBert
    from ocr2epub.ocr import create_ocr_backend
    from ocr2epub.proof import proofread, read_pages

    pdf = tmp / "sample.pdf"
    epub = tmp / "sample.epub"
    with pymupdf.open() as document:
        page = document.new_page(width=460, height=270)
        for y in range(50, 220, 40):
            page.insert_text((28, y), "Local reading and testing", fontsize=22)
        bitmap = page.get_pixmap(matrix=pymupdf.Matrix(2, 2))
    with pymupdf.open() as document:
        page = document.new_page(width=460, height=270)
        page.insert_image(page.rect, pixmap=bitmap)
        document.save(pdf)
    langs = "chi_sim+chi_tra+chi_sim_vert+chi_tra_vert+eng"
    create_ocr_backend("tesseract", languages=langs, psm=3).check()
    cfg = ConversionConfig(ocr_backend="tesseract", ocr_languages="eng", force_ocr=True)
    convert_pdf(pdf, epub, config=cfg)
    if "reading" not in " ".join(read_pages(epub)[1]).lower():
        raise RuntimeError("Missing OCR text in EPUB")
    proofread(pdf, epub, tmp / "proof", language="en", profile="auto")
    if not ChineseBert(ROOT / ".models/bert-base-chinese").predict("中文校對"):
        raise RuntimeError("No Chinese model predictions")
    ui = AppTest.from_file(str(ROOT / "streamlit_app.py"), default_timeout=25).run()
    if ui.exception:
        raise RuntimeError(str(ui.exception))
    ui.toggle(key="proof_mode").set_value(True).run()
    if ui.exception or ui.title[0].value != "原頁校對":
        raise RuntimeError(str(ui.exception))
    print("PASS: OCR, EPUB, proof passes, ONNX, conversion and proofreading screens")


def open_when_ready(port: int, route: str) -> None:
    for _ in range(300):
        client = HTTPConnection(HOST, port, timeout=1)
        try:
            client.request("GET", f"/{route}/_stcore/health")
            if client.getresponse().status == 200:
                webbrowser.open(f"http://{HOST}:{port}/{route}/")
                return
        except OSError:
            pass
        finally:
            client.close()
        time.sleep(0.1)


def serve() -> None:
    from streamlit.web import bootstrap

    with socket.socket() as sock:
        sock.bind((HOST, 0))
        port = sock.getsockname()[1]
    route = secrets.token_hex(16)
    options = {
        "server_address": HOST,
        "server_port": port,
        "server_baseUrlPath": route,
        "server_headless": True,
        "server_fileWatcherType": "none",
        "browser_gatherUsageStats": False,
        "browser_serverAddress": HOST,
        "browser_serverPort": port,
        "global_developmentMode": False,
    }
    bootstrap.load_config_options(options)
    threading.Thread(target=open_when_ready, args=(port, route), daemon=True).start()
    bootstrap.run(str(ROOT / "streamlit_app.py"), False, [], options)


def main() -> None:
    os.chdir(ROOT)
    sys.path[:0] = [str(ROOT), str(ROOT / "src")]
    os.environ["OCR2EPUB_DESKTOP"] = "1"
    os.environ.pop("TESSDATA_PREFIX", None)
    if sys.argv[1:] == ["--self-test"]:
        with tempfile.TemporaryDirectory() as work:
            os.environ["OCR2EPUB_DATA"] = work
            self_test(Path(work))
        return
    parent = (
        Path(os.environ["LOCALAPPDATA"])
        if os.name == "nt"
        else Path.home() / "Library/Application Support"
    )
    data = parent / "OCR2EPUB"
    data.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.environ["OCR2EPUB_DATA"] = str(data)
    try:
        serve()
    except Exception:
        (data / "startup-error.log").write_text(traceback.format_exc(), encoding="utf-8")
        raise


if __name__ == "__main__":
    # pythonw.exe may have no console streams.
    with contextlib.ExitStack() as stack:
        if sys.stdout is None or sys.stderr is None:
            sink = stack.enter_context(open(os.devnull, "w", encoding="utf-8"))
            if sys.stdout is None:
                stack.enter_context(contextlib.redirect_stdout(sink))
            if sys.stderr is None:
                stack.enter_context(contextlib.redirect_stderr(sink))
        main()

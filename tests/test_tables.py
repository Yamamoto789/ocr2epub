from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from ocr2epub.epub import EpubTableEntry, _table_xhtml
from ocr2epub.ocr.llm_vision import LLMVisionOCRBackend
from ocr2epub.tables import parse_markdown_table, to_epub_table


def _user_message(body: dict[str, Any]) -> dict[str, Any]:
    """The user turn, wherever it sits: OCR-specialist models get no system turn."""

    return next(message for message in body["messages"] if message["role"] == "user")


urllib_request_type = Any


def test_parse_markdown_table_basic() -> None:
    raw = "| 列1 | 列2 |\n|---|---|\n| a | b |\n| c | d |"
    parsed = parse_markdown_table(raw)
    assert parsed is not None
    assert parsed.header == ("列1", "列2")
    assert parsed.rows == (("a", "b"), ("c", "d"))


def test_parse_markdown_table_strips_code_fence_and_prose() -> None:
    raw = "Here is the table:\n```markdown\n| H1 | H2 |\n|---|---|\n| x | y |\n```\nDone."
    parsed = parse_markdown_table(raw)
    assert parsed is not None
    assert parsed.header == ("H1", "H2")
    assert parsed.rows == (("x", "y"),)


def test_parse_markdown_table_returns_none_when_no_table() -> None:
    assert parse_markdown_table("just some prose\nno table here") is None
    assert parse_markdown_table("") is None
    # a single row without a separator is not a table
    assert parse_markdown_table("| a | b |") is None


def test_parse_markdown_table_drops_trailing_empty_row() -> None:
    raw = "| H |\n|---|\n| 1 |\n| 2 |\n|  |"
    parsed = parse_markdown_table(raw)
    assert parsed is not None
    assert parsed.rows == (("1",), ("2",))


def test_to_epub_table_carries_id_and_caption() -> None:
    parsed = parse_markdown_table(
        "| H1 | H2 |\n|---|---|\n| a | b |",
    )
    assert parsed is not None
    entry = to_epub_table(parsed, table_id="table-000001-01")
    assert entry.table_id == "table-000001-01"
    assert entry.header == ("H1", "H2")
    assert entry.rows == (("a", "b"),)


def test_table_xhtml_renders_thead_tbody_and_escapes_cells() -> None:
    entry = EpubTableEntry(
        table_id="table-000001-01",
        caption="Results",
        header=("H1", "H2"),
        rows=(("a", "b"), ("<x>", "d")),
    )
    xhtml = _table_xhtml(entry)
    assert '<table id="table-000001-01">' in xhtml
    assert "<caption>Results</caption>" in xhtml
    assert "<thead>" in xhtml and "<th>H1</th>" in xhtml
    assert "<tbody>" in xhtml and "<td>a</td>" in xhtml
    assert "&lt;x&gt;</td>" in xhtml  # cell content is HTML-escaped


def test_table_xhtml_omits_caption_and_header_when_empty() -> None:
    entry = EpubTableEntry(
        table_id="t1",
        caption="",
        header=(),
        rows=(("a", "b"),),
    )
    xhtml = _table_xhtml(entry)
    assert "<caption>" not in xhtml
    assert "<thead>" not in xhtml
    assert "<td>a</td>" in xhtml


class _FakeResponse:
    def __init__(self, payload: bytes) -> None:
        self._payload = payload
        self._read = False

    def read(self, limit: int = -1) -> bytes:
        if self._read:
            return b""
        self._read = True
        return self._payload if limit < 0 else self._payload[:limit]

    def __enter__(self) -> _FakeResponse:
        return self

    def __exit__(self, *args: object) -> None:
        return None


class _FakeOpener:
    def __init__(self, payload: bytes) -> None:
        self._payload = payload
        self.last_request: urllib_request_type | None = None

    def open(self, request: urllib_request_type, timeout: float | None = None) -> _FakeResponse:
        self.last_request = request
        return _FakeResponse(self._payload)


def _patch_opener(monkeypatch: pytest.MonkeyPatch, content: str) -> _FakeOpener:
    import urllib.request

    payload = {"choices": [{"message": {"content": content}}]}
    opener = _FakeOpener(json.dumps(payload).encode("utf-8"))

    def fake_build_opener(*handlers: object) -> _FakeOpener:
        return opener

    monkeypatch.setattr(urllib.request, "build_opener", fake_build_opener)
    return opener


def _make_image(path: Path) -> None:
    from PIL import Image

    Image.new("RGB", (40, 30), color="white").save(path, format="PNG")


def test_transcribe_text_uses_custom_prompt_and_returns_raw(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    table_md = "| H1 | H2 |\n|---|---|\n| a | b |"
    opener = _patch_opener(monkeypatch, table_md)
    image = tmp_path / "table.png"
    _make_image(image)
    backend = LLMVisionOCRBackend(
        endpoint="http://127.0.0.1:8000/v1/chat/completions",
        model="deepseek-ai/DeepSeek-OCR-2",
    )
    raw = backend.transcribe_text(image, prompt="transcribe as markdown table")
    assert raw == table_md
    body = json.loads(opener.last_request.data.decode("utf-8"))  # type: ignore[union-attr]
    # The custom prompt is sent as the user text content, not the default OCR prompt.
    assert _user_message(body)["content"][0]["text"] == "transcribe as markdown table"

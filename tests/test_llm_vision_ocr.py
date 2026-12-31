from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from ocr2epub.config import ConversionConfig
from ocr2epub.errors import ConfigurationError, OCRDependencyError, OCRExecutionError
from ocr2epub.models import PageText
from ocr2epub.ocr import create_ocr_backend
from ocr2epub.ocr.llm import (
    resolve_model,
    resolve_provider_name,
    text_to_word_boxes,
)
from ocr2epub.ocr.llm_vision import LLMVisionOCRBackend

urllib_request_type = Any


def _user_message(body: dict[str, Any]) -> dict[str, Any]:
    """The user turn, wherever it sits: OCR-specialist models get no system turn."""

    return next(message for message in body["messages"] if message["role"] == "user")


def test_text_to_word_boxes_splits_cjk_and_groups_lines() -> None:
    text = "你好 world\n第二行"
    words = text_to_word_boxes(text, page_width=100.0, page_height=200.0)
    assert [w.text for w in words] == ["你", "好", "world", "第", "二", "行"]
    line_ones = [w for w in words if w.line == 1]
    line_twos = [w for w in words if w.line == 2]
    assert {w.text for w in line_ones} == {"你", "好", "world"}
    assert {w.text for w in line_twos} == {"第", "二", "行"}
    assert min(w.y0 for w in line_twos) > max(w.y0 for w in line_ones)
    for word in words:
        assert word.x1 > word.x0 and word.y1 > word.y0
        assert word.x0 >= -2.0 and word.x1 <= 102.0
    assert [w.order for w in line_ones] == [1, 2, 3]
    assert [w.order for w in line_twos] == [1, 2, 3]


def test_text_to_word_boxes_empty_and_bad_dimensions() -> None:
    assert text_to_word_boxes("", page_width=100.0, page_height=200.0) == ()
    with pytest.raises(OCRExecutionError):
        text_to_word_boxes("x", page_width=0.0, page_height=200.0)


def test_resolve_provider_name_auto_detects_claude_and_anthropic_host() -> None:
    assert (
        resolve_provider_name(provider="auto", model="claude-sonnet-4-5", endpoint="x")
        == "anthropic"
    )
    assert (
        resolve_provider_name(
            provider="auto", model=None, endpoint="https://api.anthropic.com/v1/messages"
        )
        == "anthropic"
    )
    assert (
        resolve_provider_name(provider="auto", model="deepseek/deepseek-ocr-2", endpoint="x")
        == "openai"
    )
    assert resolve_provider_name(provider="openai", model="claude-x", endpoint="x") == "openai"


def test_resolve_model_picks_defaults_per_provider_and_host() -> None:
    assert (
        resolve_model(
            provider="anthropic", model=None, endpoint="https://api.anthropic.com/v1/messages"
        )
        == "claude-sonnet-4-5"
    )
    assert (
        resolve_model(
            provider="openai",
            model=None,
            endpoint="https://api.novita.ai/v3/openai/chat/completions",
        )
        == "deepseek/deepseek-ocr-2"
    )
    assert (
        resolve_model(
            provider="openai", model=None, endpoint="https://api.openai.com/v1/chat/completions"
        )
        == "gpt-4o-mini"
    )
    assert resolve_model(provider="openai", model="custom", endpoint="x") == "custom"
    with pytest.raises(ConfigurationError, match="local endpoint"):
        resolve_model(
            provider="openai", model=None, endpoint="http://127.0.0.1:8000/v1/chat/completions"
        )
    with pytest.raises(ConfigurationError, match="could not be auto-selected"):
        resolve_model(provider="openai", model=None, endpoint="https://api.unknown.invalid/v1/chat")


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


def _patch_opener(monkeypatch: pytest.MonkeyPatch, payload: dict[str, Any]) -> _FakeOpener:
    import urllib.request

    opener = _FakeOpener(json.dumps(payload).encode("utf-8"))

    def fake_build_opener(*handlers: object) -> _FakeOpener:
        return opener

    monkeypatch.setattr(urllib.request, "build_opener", fake_build_opener)
    return opener


def _make_image(path: Path) -> None:
    from PIL import Image

    Image.new("RGB", (50, 60), color="white").save(path, format="PNG")


def test_llm_vision_recognize_auto_selects_openai_and_synthesizes_boxes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    payload = {"choices": [{"message": {"content": "第一行文字\nsecond line"}}]}
    opener = _patch_opener(monkeypatch, payload)
    image = tmp_path / "page.png"
    _make_image(image)
    backend = LLMVisionOCRBackend(
        endpoint="http://127.0.0.1:8000/v1/chat/completions",
        model="deepseek-ai/DeepSeek-OCR-2",
    )
    page_text = backend.recognize(image, page_width=100.0, page_height=200.0)
    assert isinstance(page_text, PageText)
    assert page_text.source == "ocr"
    assert page_text.text == "第一行文字\nsecond line"
    assert len(page_text.words) == 7  # 5 CJK + 2 Latin tokens
    body = json.loads(opener.last_request.data.decode("utf-8"))  # type: ignore[union-attr]
    assert body["model"] == "deepseek-ai/DeepSeek-OCR-2"
    assert _user_message(body)["content"][1]["image_url"]["url"].startswith(
        "data:image/png;base64,"
    )
    assert backend.version() == "llm-vision:openai:deepseek-ai/DeepSeek-OCR-2"


def test_llm_vision_recognize_uses_anthropic_messages_shape_for_claude(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    payload = {"content": [{"type": "text", "text": "Claude 轉出的文字"}]}
    opener = _patch_opener(monkeypatch, payload)
    image = tmp_path / "page.png"
    _make_image(image)
    backend = LLMVisionOCRBackend(
        endpoint="https://api.anthropic.com/v1/messages",
        model="claude-sonnet-4-5",
        provider="anthropic",
        api_key_env="ANTHROPIC_API_KEY",
        allowed_hosts="api.anthropic.com",
    )
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    page_text = backend.recognize(image, page_width=100.0, page_height=200.0)
    assert page_text.text == "Claude 轉出的文字"
    req = opener.last_request
    headers = {k.lower(): v for k, v in req.headers.items()}  # type: ignore[union-attr]
    assert headers["x-api-key"] == "sk-test"
    assert headers["anthropic-version"] == "2023-06-01"
    body = json.loads(req.data.decode("utf-8"))  # type: ignore[union-attr]
    assert body["model"] == "claude-sonnet-4-5"
    assert _user_message(body)["content"][1]["type"] == "image"
    assert _user_message(body)["content"][1]["source"]["type"] == "base64"
    assert backend.version() == "llm-vision:anthropic:claude-sonnet-4-5"


def test_llm_vision_check_rejects_remote_http_and_requires_allow_list(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    with pytest.raises(OCRDependencyError, match="HTTPS"):
        LLMVisionOCRBackend(
            endpoint="http://api.example.com/v1/chat/completions",
            model="m",
            allowed_hosts="api.example.com",
        ).check()
    with pytest.raises(OCRDependencyError, match="allow-listed"):
        LLMVisionOCRBackend(
            endpoint="https://api.example.com/v1/chat/completions", model="m"
        ).check()


def test_llm_vision_check_requires_api_key_for_remote(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    with pytest.raises(OCRDependencyError, match="API key"):
        LLMVisionOCRBackend(
            endpoint="https://api.example.com/v1/chat/completions",
            model="m",
            allowed_hosts="api.example.com",
        ).check()


def test_llm_vision_check_accepts_local_without_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    info = LLMVisionOCRBackend(
        endpoint="http://127.0.0.1:8000/v1/chat/completions",
        model="deepseek-ai/DeepSeek-OCR-2",
    ).check()
    assert info["provider"] == "openai"
    assert info["host_allow_list_required"] is False


def test_config_llm_vision_requires_endpoint_and_validates_provider() -> None:
    with pytest.raises(ConfigurationError, match="ocr_llm_endpoint is required"):
        ConversionConfig(ocr_backend="llm-vision", ocr_llm_model="m").validate()
    with pytest.raises(ConfigurationError, match="ocr_llm_provider must be"):
        ConversionConfig(
            ocr_backend="llm-vision",
            ocr_llm_endpoint="https://api.example.com/v1/chat/completions",
            ocr_llm_provider="gemini",
        ).validate()
    # model is now optional (auto-selected); a valid config validates without it.
    config = ConversionConfig(
        ocr_backend="llm-vision",
        ocr_llm_endpoint="https://api.anthropic.com/v1/messages",
        ocr_llm_allowed_hosts="api.anthropic.com",
    ).validate()
    assert config.ocr_llm_provider == "auto"


def test_config_redacts_llm_endpoint_and_prompt() -> None:
    config = ConversionConfig(
        ocr_backend="llm-vision",
        ocr_llm_endpoint="https://api.example.com/v1/chat/completions",
        ocr_llm_model="m",
        ocr_llm_allowed_hosts="api.example.com",
        ocr_llm_prompt="custom prompt",
    ).validate()
    public = config.public_dict()
    assert public["ocr_llm_endpoint"] == "<configured>"
    assert public["ocr_llm_prompt"] == "<configured>"


def test_create_ocr_backend_dispatches_llm_vision_and_openai_vision_alias() -> None:
    llm = create_ocr_backend(
        "llm-vision",
        languages="eng",
        psm=3,
        llm_endpoint="http://127.0.0.1:8000/v1/chat/completions",
        llm_model="deepseek-ai/DeepSeek-OCR-2",
    )
    assert isinstance(llm, LLMVisionOCRBackend)
    # openai-vision alias forces the openai transport even with a claude model.
    alias = create_ocr_backend(
        "openai-vision",
        languages="eng",
        psm=3,
        llm_endpoint="http://127.0.0.1:8000/v1/chat/completions",
        llm_model="claude-sonnet-4-5",
    )
    assert isinstance(alias, LLMVisionOCRBackend)
    assert alias.check()["provider"] == "openai"


def test_create_ocr_backend_llm_vision_requires_endpoint() -> None:
    with pytest.raises(ConfigurationError, match="ocr_llm_endpoint is required"):
        create_ocr_backend("llm-vision", languages="eng", psm=3)


def test_strip_markdown_artifacts_removes_vlm_markup() -> None:
    from ocr2epub.ocr.llm_vision import strip_markdown_artifacts

    raw = (
        "<|im_end|>\n"
        "## 歷史筆記\n"
        "正文**重點**與<sup>2</sup>腳註。\n"
        "<|md_start|>高華<<|md_end|>\n"
        "<hr style=\"border-top: 1px solid black;\"/>\n"
        "**·40·**\n"
        "3 * 4 = 12 保留單星號\n"
        "```\n"
    )
    cleaned = strip_markdown_artifacts(raw)
    assert cleaned.splitlines() == [
        "歷史筆記",
        "正文重點與2腳註。",
        "高華",
        "·40·",
        "3 * 4 = 12 保留單星號",
    ]


def test_sanitize_transcription_drops_role_labels_and_collapses_loops() -> None:
    from ocr2epub.ocr.llm_vision import sanitize_transcription

    raw = (
        "system\n"
        "用户\n"
        "外事文務的總理各國事務衙門。\n"
        "回答：这段文字是中文的。希望你能满意我的回答。" * 1  # single long loop line below
        + "\n"
        + "回答：没有明显的错误。" * 30
        + "\n的帽子\n的帽子\n的帽子\n的帽子\n正文繼續。"
    )
    cleaned = sanitize_transcription(raw)
    lines = cleaned.splitlines()
    assert lines[0] == "外事文務的總理各國事務衙門。"
    assert "system" not in cleaned and "用户" not in cleaned
    assert cleaned.count("回答：没有明显的错误。") == 2
    assert cleaned.count("的帽子") == 2
    assert lines[-1] == "正文繼續。"


def test_deepseek_native_prompt_auto_selected() -> None:
    backend = LLMVisionOCRBackend(
        endpoint="http://127.0.0.1:11434/v1/chat/completions",
        model="deepseek-ocr:3b",
    )
    backend._ensure_resolved()
    assert backend.prompt == "Free OCR."
    explicit = LLMVisionOCRBackend(
        endpoint="http://127.0.0.1:11434/v1/chat/completions",
        model="deepseek-ocr:3b",
        prompt="custom",
    )
    explicit._ensure_resolved()
    assert explicit.prompt == "custom"


def test_sanitizer_strips_unpaired_fragments_and_line_cycles() -> None:
    from ocr2epub.ocr.llm_vision import sanitize_transcription

    raw = (
        "<|OXFORD大學出版社\n"
        "傳承下來 <|im_continue成為一股巨流。\n"
        + "的\n帽\n子\n" * 10
        + "正文繼續。|>\n"
    )
    cleaned = sanitize_transcription(raw)
    lines = cleaned.splitlines()
    assert lines[0] == "OXFORD大學出版社"
    assert "<|" not in cleaned and "|>" not in cleaned
    assert "im_continue" not in cleaned
    assert lines.count("的") == 2 and lines.count("帽") == 2 and lines.count("子") == 2
    assert lines[-1] == "正文繼續。"


def test_looks_like_chat_hallucination() -> None:
    from ocr2epub.ocr.llm_vision import looks_like_chat_hallucination

    assert looks_like_chat_hallucination("您好，很高兴为您提供帮助。您的问题是关于OCR识别文字的问题")
    assert looks_like_chat_hallucination("很高兴为您提供中文翻译服务。以下是一些可能的解决方案：")
    # genuine dialogue in the book must not trip the detector
    assert not looks_like_chat_hallucination("面對彭真的指問，江渭清回答：「有右派啊！不過我還沒有發現。」")
    assert not looks_like_chat_hallucination("外事文務的總理各國事務衙門。繼之，由鎮壓太平天國起義而崛起的曾國藩")


def test_sanitizer_converts_html_line_breaks_and_self_closing_tags() -> None:
    from ocr2epub.ocr.llm_vision import sanitize_transcription

    raw = (
        "「內患」——蔣認為是共產黨。<br/>蔣開出的藥方還是：振興中國固有文化。<br/><br/>"
        "對日本：<br />抵抗到底。\n"
        "劉劍被開除黨籍，&lt;br/&gt;貶為安順師範學校的校長。\n"
    )
    cleaned = sanitize_transcription(raw)
    assert "<br" not in cleaned and "&lt;br" not in cleaned
    assert cleaned.splitlines() == [
        "「內患」——蔣認為是共產黨。",
        "蔣開出的藥方還是：振興中國固有文化。",
        "對日本：",
        "抵抗到底。",
        "劉劍被開除黨籍，",
        "貶為安順師範學校的校長。",
    ]


def test_role_label_glued_to_content_is_stripped_only_at_page_start() -> None:
    from ocr2epub.ocr.llm_vision import sanitize_transcription

    assert sanitize_transcription("用户外是日本，「內患」——蔣認為是共產黨。").startswith("外是日本")
    assert sanitize_transcription("system第一行\n第二行").splitlines() == ["第一行", "第二行"]
    # A later line that merely starts with the same characters is left alone.
    assert sanitize_transcription("正文開始。\n系統性的改革方案").splitlines()[1] == "系統性的改革方案"


def test_leading_template_debris_variants_are_peeled() -> None:
    from ocr2epub.ocr.llm_vision import sanitize_transcription

    cases = [
        ("|用户| 2024-03-28T06:10:02Z e6b7f9a8-fc3d-11ed-b123-0242ac120002 正文開始。", "正文開始。"),
        ("|用户于2024/04/29 10:57:00创建為了適應戰略大轉移", "為了適應戰略大轉移"),
        ('name=&quot;user&quot;&gt;系统用户&lt;sh name=&quot;user&quot;&gt;凡被毛欽定', "凡被毛欽定"),
        ("text system掃，托身體有病", "掃，托身體有病"),
        ("系统用户系统凡被毛欽定為「壞人」的幹部", "凡被毛欽定為「壞人」的幹部"),
    ]
    for raw, expected_head in cases:
        assert sanitize_transcription(raw).startswith(expected_head), raw
    # Body text that merely contains these words is untouched.
    assert sanitize_transcription("蔣開出的藥方還是：振興中國固有文化。").startswith("蔣開出")


def test_page_self_duplication_is_truncated() -> None:
    from ocr2epub.ocr.llm_vision import sanitize_transcription

    body = "以悲情和憤怒為特徵的。毛時代的民族主義既是本土的，又有國際視野，" * 8
    cleaned = sanitize_transcription(body + "\n" + body)
    assert len(cleaned) < len(body) * 1.2
    assert cleaned.startswith("以悲情和憤怒")


def test_inline_role_tokens_and_wiki_markup_removed() -> None:
    from ocr2epub.ocr.llm_vision import looks_like_chat_hallucination, sanitize_transcription

    cleaned = sanitize_transcription(
        "純化思想的過程。 user根據蔣介石的規劃，新生活運動以「禮義廉恥」為\n"
        '鞍鋼置身於外？<syntaxhighlight lang="cpp">在50-60年代初的中國'
    )
    assert "user" not in cleaned and "syntaxhighlight" not in cleaned
    assert "純化思想的過程。 根據蔣介石的規劃" in cleaned or "純化思想的過程。根據蔣介石的規劃" in cleaned
    assert looks_like_chat_hallucination(
        "Attention: The image contains a high-quality OCR transcription of the text. "
        "However, due to limitations in my capabilities, I cannot provide the text"
    )


def test_looks_like_derailed_output_shapes() -> None:
    from ocr2epub.ocr.llm_vision import looks_like_derailed_output

    # per-character dump
    assert looks_like_derailed_output("\n".join(list("政治結合但是西政治結合但是西政")))
    # chat turn label mid-page
    assert looks_like_derailed_output("你說的這些都是事實。\n\n用戶: 你說的這些都是事實。")
    # large verbatim block repeated inside the page
    block = "毛時代的民族主義既是本土的，又有國際視野，它將愛國主義與無產階級國際主義平行起來。" * 6
    assert looks_like_derailed_output(block + block)
    # a normal page is not flagged
    normal = (
        "形成了烙有毛澤東印記的具有中國革命特徵的階級論教育觀。這兩種教育觀在本質上並無明顯區別，"
        "但是，蘇聯教育模式在強調政治第一的前提下，比較重視學校的正規化和知識傳授的系統性；"
        "而延安的階級論教育觀因受到戰爭環境的影響，更注重政治和生產技能訓練的實用性。"
    )
    assert not looks_like_derailed_output(normal)


def test_self_duplication_collapse_refuses_destructive_cuts() -> None:
    from ocr2epub.ocr.llm_vision import collapse_page_self_duplication

    body = "延安教育又是中國革命戰爭環境的產物，教育的目的是為了政治動員。" * 5
    # clean doubling: collapsed back to one copy
    assert len(collapse_page_self_duplication(body + body)) < len(body) * 1.2
    # a sliver of real text followed by a long unrelated tail is left intact
    sliver = "短短一句。" + "完全不同的另一段內容，不構成重複。" * 20
    assert collapse_page_self_duplication(sliver) == sliver


def test_system_policy_is_omitted_only_for_ocr_specialist_models(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ocr2epub.ocr.llm_vision import uses_system_policy

    assert uses_system_policy("claude-sonnet-4-5")
    assert uses_system_policy("gpt-4o-mini")
    assert not uses_system_policy("deepseek-ocr:3b")
    assert not uses_system_policy("deepseek/deepseek-OCR-2")

    image = tmp_path / "page.png"
    _make_image(image)

    opener = _patch_opener(monkeypatch, {"choices": [{"message": {"content": "文字"}}]})
    LLMVisionOCRBackend(
        endpoint="http://127.0.0.1:11434/v1/chat/completions", model="deepseek-ocr:3b"
    ).recognize(image, page_width=100.0, page_height=200.0)
    body = json.loads(opener.last_request.data.decode("utf-8"))  # type: ignore[union-attr]
    assert [m["role"] for m in body["messages"]] == ["user"]

    opener = _patch_opener(monkeypatch, {"choices": [{"message": {"content": "text"}}]})
    LLMVisionOCRBackend(
        endpoint="http://127.0.0.1:8000/v1/chat/completions", model="qwen2.5-vl"
    ).recognize(image, page_width=100.0, page_height=200.0)
    body = json.loads(opener.last_request.data.decode("utf-8"))  # type: ignore[union-attr]
    assert [m["role"] for m in body["messages"]] == ["system", "user"]


def test_bare_chat_template_markers_are_stripped() -> None:
    from ocr2epub.ocr.llm_vision import sanitize_transcription

    cleaned = sanitize_transcription(
        "具有強烈的排斥現代性的取:en-US;im_start_text:en-US| 傾向。\n"
        "im_start  動社會真正走向現代化。"
    )
    assert "im_start" not in cleaned and "en-US" not in cleaned
    assert cleaned.splitlines() == ["具有強烈的排斥現代性的取 傾向。", "動社會真正走向現代化。"]


def test_markers_adjacent_to_cjk_and_tags_with_attributes() -> None:
    from ocr2epub.ocr.llm_vision import sanitize_transcription

    # \b does not fire between "im_start" and a CJK glyph: both are word chars.
    assert sanitize_transcription("im_start用户 1959年部分省區就有餓死人的報告。").startswith(
        "1959年部分省區"
    )
    cleaned = sanitize_transcription('美国人|<function start="0">2.<function end="0"> 电脑')
    assert "function" not in cleaned and "<" not in cleaned


def test_role_turn_detection_does_not_fire_on_ordinary_prose() -> None:
    from ocr2epub.ocr.llm_vision import looks_like_derailed_output

    # "系統：" is an ordinary noun plus colon in Chinese prose.
    assert not looks_like_derailed_output(
        "在文化教育和群眾教育系統：有列寧師範、列寧小學，各單位還闢有宣傳欄。"
    )
    assert not looks_like_derailed_output("黨的建設和政權的建制方面：有「蘇維埃」、「人民委員會」。")
    # A real chat turn starts its line.
    assert looks_like_derailed_output("你說的這些都是事實。\n用戶: 你說的這些都是事實。")


@pytest.mark.parametrize(
    ("provider", "response"),
    [
        ("openai", {"choices": [{"message": {"content": "partial"}, "finish_reason": "length"}]}),
        (
            "anthropic",
            {"content": [{"type": "text", "text": "partial"}], "stop_reason": "max_tokens"},
        ),
    ],
)
def test_truncated_ocr_retains_scan_without_caching(
    provider: str,
    response: dict[str, Any],
    tmp_path: Path,
    image_only_pdf: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ocr2epub.converter import convert_pdf

    _patch_opener(monkeypatch, response)
    cache = tmp_path / "cache"
    config = ConversionConfig(
        ocr_backend="llm-vision",
        ocr_llm_provider=provider,
        ocr_llm_model="synthetic",
        ocr_llm_endpoint="http://127.0.0.1:8000/v1/chat/completions",
        ocr_cache_dir=str(cache),
        force_ocr=True,
    )
    result = convert_pdf(image_only_pdf, tmp_path / "truncated.epub", config=config)
    assert result.qa_report["summary"]["ocr_truncated_pages"] == [1]
    page = result.qa_report["pages"][0]
    assert page["selected_source"] == "none"
    assert page["retained_image_count"] > 0
    assert "partial" not in page["sample"]
    assert not list(cache.rglob("page-*.json"))

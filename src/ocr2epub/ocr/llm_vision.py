from __future__ import annotations

import os
import re
from pathlib import Path
from threading import Lock
from typing import Any
from urllib.parse import urlsplit

from ..errors import OCRDependencyError, OCRExecutionError
from ..models import PageText
from .base import OCRBackend
from .llm import (
    SYSTEM_POLICY,
    LLMOCRProvider,
    LLMOCRRequest,
    LLMOCRResult,
    create_llm_provider,
    encode_image,
    is_local_endpoint,
    resolve_model,
    resolve_provider_name,
    text_to_word_boxes,
)

_DEFAULT_PROMPT = (
    "You are a high-accuracy OCR engine. Transcribe every visible character in the image exactly "
    "as printed, preserving the original reading order and line breaks. Output only the "
    "transcribed text. Do not add explanations, commentary, markdown formatting, or page "
    "headers/footers that are not part of the body. Use a single newline between visual lines."
)

TABLE_PROMPT = (
    "You are a high-accuracy OCR engine specialized in tables. Transcribe the table in the "
    "image as a GitHub-flavored Markdown table. Use the first row as the header row followed "
    "by a separator row (|---|...). Output ONLY the Markdown table, no explanation, no code "
    "fence, no surrounding text. If the image is not a table, output an empty line."
)


_HEADING_PREFIX = re.compile(r"^#{1,6}\s+")
_SPECIAL_TOKEN = re.compile(
    # Full special tokens, then unpaired fragments the model truncated mid-token.
    # Pseudo-tags may carry attributes, e.g. ``<function start="0">``.
    r"<?<\|[^|<>]{1,48}\|>|<seg_\d+>|</?[a-z_]{2,32}(?:\s[^<>]{0,200})?\s*/?>"
    r"|<\|[a-z_]{0,32}|\|>"
)

# Chat-template markers leaked without their <| |> delimiters, sometimes carrying
# locale debris (``取:en-US;im_start_text:en-US|``). These ASCII tokens are never
# book content.
_TEMPLATE_MARKER = re.compile(
    r"(?::[a-z]{2}-[A-Z]{2})?[^\S\n]*[;|]?[^\S\n]*"
    # ASCII-only boundaries: \b fails between "im_start" and an adjacent CJK
    # glyph, because both sides are word characters.
    r"(?<![a-z_])(?:im_start|im_end|endoftext|bos_token|eos_token)(?:_[a-z]+)?(?![a-z_])"
    r"(?::[a-z]{2}-[A-Z]{2})?[^\S\n]*[;|]?",
    re.IGNORECASE,
)

# Line breaks the model emits as HTML instead of newlines, in raw or escaped form.
_LINE_BREAK_TAG = re.compile(r"(?:(?:&lt;|<)\s*br\s*/?\s*(?:&gt;|>)\s*)+", re.IGNORECASE)

# DeepSeek-OCR is trained on short task prompts; generic instruction prompts make it
# occasionally slip into chat mode (emitting role labels and conversational replies).
_DEEPSEEK_NATIVE_PROMPT = "Free OCR."

# Chat-template role labels that leak into transcriptions as standalone lines near the
# top of the output when an OCR-tuned VLM derails into chat mode.
_ROLE_LABEL_LINES = frozenset({"system", "assistant", "user", "用户", "用戶", "系统", "系統"})

_SENTENCE_SPLIT = re.compile(r"(?<=[。！？!?])")
_PAIRED_EMPHASIS = re.compile(r"\*\*(.+?)\*\*|__(.+?)__")
_INLINE_TAGS = re.compile(r"</?(?:sup|sub|b|i|u|em|strong|span)(?:\s[^<>]*)?>", re.IGNORECASE)
_STANDALONE_ARTIFACT = re.compile(r"^(?:```.*|<hr\b[^<>]*/?>|</?(?:html|body|div)[^<>]*>)$")


def strip_markdown_artifacts(text: str) -> str:
    """Remove markdown/HTML markup that OCR-tuned VLMs emit even when asked for plain text.

    DeepSeek-OCR in particular wraps headings in ``#``, bold runs in ``**``, footnote
    markers in ``<sup>`` and separators in ``<hr>`` regardless of the prompt. Only
    unambiguous markup is removed; literal characters that could be page content
    (single asterisks, pipes in tables) are left untouched.
    """

    # ``<br/>`` carries real structure, so it becomes a newline rather than being
    # dropped; escaped forms appear when the model echoes already-escaped markup.
    text = _LINE_BREAK_TAG.sub("\n", text)
    text = _WIKI_MARKUP.sub("", text)
    text = _UUID.sub("", text)
    text = _INLINE_ROLE_TOKEN.sub("", text)
    lines: list[str] = []
    for line in text.splitlines():
        had_content = bool(line.strip())
        line = _SPECIAL_TOKEN.sub("", line)
        # After full <|...|> tokens, so a delimited marker is never left as "<>".
        line = _TEMPLATE_MARKER.sub("", line)
        if had_content and not line.strip():
            # The line was nothing but markup; do not leave a blank behind.
            continue
        stripped = line.strip()
        if _STANDALONE_ARTIFACT.fullmatch(stripped):
            continue
        if not stripped and not lines:
            continue
        line = _HEADING_PREFIX.sub("", line)
        line = _PAIRED_EMPHASIS.sub(lambda m: m.group(1) or m.group(2), line)
        line = _INLINE_TAGS.sub("", line)
        lines.append(line)
    return "\n".join(lines)


_ROLE_LABEL_NOISE = re.compile(r"[^\w㐀-鿿]+")

# Role label glued to the start of a content line together with token debris,
# e.g. ``User|<im_endtext舉，被扣上…``. Strips the label plus any following
# punctuation/ascii-token junk up to the first CJK character or space.
_ROLE_LABEL_PREFIX = re.compile(
    r"^\s*(?:system|assistant|user|用户|用戶|系统|系統)"
    r"(?:[|:：<>\[\]{}]+[a-z_<>|\[\]{}]*)?",
    re.IGNORECASE,
)

# Chat-template debris the model prepends before the real page text: role labels,
# separator punctuation, machine timestamps, UUIDs, attribute fragments, and the
# bare words the template uses around content. Applied only at the page head.
_LEADING_DEBRIS = re.compile(
    r"^\s*(?:"
    r"(?:system|assistant|user|用户|用戶|系统|系統)"
    r"|(?:name\s*=\s*(?:&quot;|[\"'])[a-z_]*(?:&quot;|[\"']))"
    r"|(?:&lt;|&gt;|[|<>\[\]{}\"'/=])"
    r"|(?:\d{4}[-/]\d{2}[-/]\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2})?Z?)?)"
    r"|(?:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})"
    r"|(?:[於于]\s*)|(?:創建|创建)"
    r"|(?:\btext\b|\bcontent\b|\bsh\b)"
    r")",
    re.IGNORECASE,
)


def _strip_leading_template_debris(text: str) -> str:
    """Peel chat-template fragments off the head of a transcription.

    Debris arrives in many shapes (``|用户| 2024-03-28T06:10:02Z <uuid>``,
    ``name="user">系统用户``, ``text system``), so instead of matching each
    variant it is peeled token by token until real content appears. Bounded so a
    page that is nothing but debris cannot loop.
    """

    for _ in range(64):
        match = _LEADING_DEBRIS.match(text)
        if match is None or match.end() == 0:
            break
        text = text[match.end() :]
    return text.lstrip()


def _drop_leading_role_labels(lines: list[str]) -> list[str]:
    """Remove chat-role labels leaked as standalone lines at the top of a page.

    Labels arrive with stray punctuation attached (e.g. ``系統||``), so comparison
    happens after stripping everything that is not a word character or CJK glyph.
    """

    index = 0
    while index < len(lines):
        normalized = _ROLE_LABEL_NOISE.sub("", lines[index]).lower()
        if normalized and normalized not in _ROLE_LABEL_LINES:
            break
        index += 1
    remaining = lines[index:]
    if remaining:
        remaining[0] = _ROLE_LABEL_PREFIX.sub("", remaining[0])
    return remaining


def _collapse_repetition(lines: list[str]) -> list[str]:
    """Collapse degenerate repetition loops (a known VLM failure mode).

    Both whole-line loops and within-line sentence loops are collapsed to two
    occurrences. Legitimate book text repeats a sentence twice at most in
    practice; dozens of identical consecutive sentences are model derailment.
    """

    collapsed: list[str] = []
    previous: str | None = None
    count = 0
    for line in lines:
        key = line.strip()
        if key and key == previous:
            count += 1
        else:
            previous = key or None
            count = 1
        if count <= 2:
            collapsed.append(line)
    collapsed = _collapse_line_cycles(collapsed)
    result: list[str] = []
    for line in collapsed:
        sentences = [part for part in _SENTENCE_SPLIT.split(line) if part]
        kept: list[str] = []
        previous_sentence: str | None = None
        sentence_count = 0
        for sentence in sentences:
            if sentence == previous_sentence:
                sentence_count += 1
            else:
                previous_sentence = sentence
                sentence_count = 1
            if sentence_count <= 2:
                kept.append(sentence)
        result.append("".join(kept))
    return result


def _collapse_line_cycles(lines: list[str], *, max_period: int = 12) -> list[str]:
    """Collapse cyclic line loops (e.g. ``的/帽/子`` repeating char-per-line) to two cycles."""

    result: list[str] = []
    index = 0
    total = len(lines)
    while index < total:
        collapsed_any = False
        for period in range(1, max_period + 1):
            unit = [line.strip() for line in lines[index : index + period]]
            if len(unit) < period or not all(unit):
                continue
            repeats = 1
            while (
                index + (repeats + 1) * period <= total
                and [line.strip() for line in lines[index + repeats * period : index + (repeats + 1) * period]] == unit
            ):
                repeats += 1
            if repeats >= 3:
                result.extend(lines[index : index + 2 * period])
                index += repeats * period
                collapsed_any = True
                break
        if not collapsed_any:
            result.append(lines[index])
            index += 1
    return result


# CJK ideographs plus the CJK/fullwidth punctuation that surrounds them.
_CJKISH = r"[　-〿一-鿿＀-￯]"
_INLINE_ROLE_TOKEN = re.compile(
    # ASCII role words touching CJK text never occur in real book prose.
    rf"(?<={_CJKISH})\s*(?:user|assistant|system)+\s*(?={_CJKISH})"
    rf"|(?<={_CJKISH})\s*(?:user|assistant|system)+\s*$",
    re.IGNORECASE,
)
_WIKI_MARKUP = re.compile(r"</?(?:syntaxhighlight|nowiki|code|pre)(?:\s[^<>]*)?/?>", re.IGNORECASE)
# Machine identifiers the model invents; printed books never contain them.
_UUID = re.compile(r"\b[0-9A-F]{8}-[0-9A-F]{4}-[0-9A-F]{4}-[0-9A-F]{4}-[0-9A-F]{12}\b", re.IGNORECASE)

_CHAT_MARKERS = (
    "Attention: The image",
    "limitations in my capabilities",
    "I cannot provide the text",
    "as an AI",
    "識別Token",
    "识别Token",
    "您好，",
    "很高兴为您",
    "很高興為您",
    "很高兴能为您",
    "为您提供帮助",
    "為您提供幫助",
    "解决方案",
    "请随时提问",
    "請隨時提問",
    "希望这些信息对您有所帮助",
    "希望你能满意我的回答",
    "我无法直接提供",
    "我無法直接提供",
    "以下是一些可能的",
    "您上传的图片",
    "图片中并没有明显的文字",
    "以下為人工智能",
    "以下为人工智能",
)


def _truncate_at_compact_offset(text: str, compact_offset: int) -> str:
    """Cut ``text`` at the position matching an offset into its whitespace-free form."""

    seen = 0
    for index, character in enumerate(text):
        if not character.isspace():
            if seen == compact_offset:
                return text[:index].rstrip()
            seen += 1
    return text


def collapse_page_self_duplication(text: str, *, minimum_block: int = 120) -> str:
    """Truncate a transcription whose tail repeats an earlier passage.

    A derailed model re-transcribes part of the page: sometimes restarting from
    the top, sometimes resuming from the middle. Either way the tail is a copy of
    an earlier region, so the duplicated tail is dropped. A run of
    ``minimum_block`` identical characters never occurs twice in real book text.
    """

    compact = re.sub(r"\s", "", text)
    if len(compact) < minimum_block * 2:
        return text
    head_repeat = compact.find(compact[:minimum_block], minimum_block)
    if head_repeat == -1:
        return text
    # Never let cleanup cost more than it saves: a cut that keeps only a sliver
    # means the text is not a clean doubling, and the page belongs to
    # ``looks_like_derailed_output`` (retry, then image fallback) instead.
    if head_repeat < len(compact) * 0.4:
        return text
    return _truncate_at_compact_offset(text, head_repeat)


# Chat turn labels must start a line: "系統：" and "用戶：" are ordinary nouns
# mid-sentence ("在群眾教育系統：有列寧師範…"), and 系統/系统 is far too common a
# word to treat as a turn marker at all.
_CJK_ROLE_TURN = re.compile(
    r"^[^\S\n]*(?:用戶|用户|助手|assistant|user)[^\S\n]*[:：]", re.IGNORECASE | re.MULTILINE
)


def looks_like_derailed_output(text: str) -> bool:
    """Detect transcriptions that are structurally broken rather than merely dirty.

    Three shapes seen from DeepSeek-OCR on hard pages, none of which can be
    repaired without inventing content: a per-character dump where nearly every
    line holds one glyph, a large verbatim block repeated inside the page, and a
    chat turn label appearing in the middle of the text.
    """

    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if len(lines) >= 15:
        single = sum(1 for line in lines if len(line) == 1)
        if single >= 15 and single > len(lines) * 0.4:
            return True
    if _CJK_ROLE_TURN.search(text):
        return True
    compact = re.sub(r"\s", "", text)
    if len(compact) >= 400:
        middle = compact[len(compact) // 2 : len(compact) // 2 + 150]
        if middle and middle in compact[: len(compact) // 2]:
            return True
    return False


def looks_like_chat_hallucination(text: str) -> bool:
    """Heuristic for a transcription that is a conversational reply, not page text.

    DeepSeek-OCR occasionally answers the page as if it were a support request
    ("您好，很高兴为您提供帮助…"). Real book text never opens with a greeting to
    the reader plus assistant phrasing, so two independent markers (or an opening
    greeting) is treated as derailment.
    """

    head = text.lstrip()[:400]
    if head.startswith("您好"):
        return True
    return sum(1 for marker in _CHAT_MARKERS if marker in head) >= 2


# Sentences the model writes *about* the page instead of transcribing it. Kept
# deliberately narrow: each pattern names the artefact itself ("this text", "this
# image"), so a book that merely discusses machine translation is untouched. The
# 系統 false positive is the standing reminder that a loose pattern silently
# refuses good pages.
_INJECTED_META_SENTENCE = re.compile(
    r"[^。！？\n]*(?:"
    r"[此本][文圖图][本字片]?[为為是][^。\n]{0,12}(?:机器|機器)翻[译譯]"
    r"|(?:机器|機器)翻[译譯][，,][^。\n]{0,20}(?:不准确|不準確|不完整)"
    r"|可能不准确或不完整"
    r"|[以下上]{2}(?:内容|內容)[为為由][^。\n]{0,12}(?:生成|翻[译譯])"
    r")[^。！？\n]*[。！？]?"
)


def strip_injected_meta_sentences(text: str) -> tuple[str, int]:
    """Remove sentences the model added about the transcription, not from the page.

    DeepSeek-OCR sometimes prefixes a page with a disclaimer of its own
    ("此文本为机器翻译，可能不准确或不完整。"). The surrounding transcription is
    usually sound, so the sentence is cut rather than the page discarded.
    """

    cleaned, removed = _INJECTED_META_SENTENCE.subn("", text)
    if not removed:
        return text, 0
    # Cutting a leading sentence can leave the line indented or blank.
    cleaned = "\n".join(line.rstrip() for line in cleaned.splitlines())
    return cleaned.strip("\n"), removed


def sanitize_transcription(text: str) -> str:
    """Full cleanup for page transcriptions from OCR-tuned VLMs.

    Applies markup stripping, drops leaked chat-role labels from the top of the
    page, removes sentences the model wrote about the page, and collapses
    repetition loops.
    """

    stripped = strip_markdown_artifacts(text)
    lines = _drop_leading_role_labels(stripped.splitlines())
    lines = _collapse_repetition(lines)
    joined = _strip_leading_template_debris("\n".join(lines))
    joined, _ = strip_injected_meta_sentences(joined)
    return collapse_page_self_duplication(joined)


def uses_system_policy(model: str | None) -> bool:
    """Whether a system message should accompany the image for this model.

    General instruction-following VLMs (Claude, GPT-4o, Gemini) get the
    prompt-injection policy: they will otherwise obey instructions printed in a
    scanned page. DeepSeek-OCR is not instruction-following in that sense - it is
    a transcription model, and the policy text measurably breaks it: on dense
    pages it responds with chat-template fragments and repetition loops instead
    of the page. Sending no system message is both safe and correct there.
    """

    return not (model and "deepseek-ocr" in model.lower())


def resolve_prompt(*, model: str | None, prompt: str | None) -> str:
    """Return the transcription prompt actually sent for a model.

    Exposed so the OCR result cache can key on the effective prompt: an explicit
    prompt always wins, DeepSeek-OCR models get their native training prompt, and
    everything else gets the generic instruction prompt.
    """

    if prompt is not None:
        return prompt
    if model and "deepseek-ocr" in model.lower():
        return _DEEPSEEK_NATIVE_PROMPT
    return _DEFAULT_PROMPT


class LLMVisionOCRBackend(OCRBackend):
    """LLM vision OCR with pluggable, auto-selected providers.

    Resolves the transport provider from the model/endpoint (or an explicit
    ``provider`` setting): ``anthropic`` for Claude Messages API, ``openai`` for
    any OpenAI-compatible chat completions endpoint (DeepSeek-OCR via Novita or
    local vLLM, OpenAI, Gemini-compat, OpenRouter). The model is auto-selected
    when omitted. Custom providers can be registered via
    :func:`ocr2epub.ocr.llm.register_provider`.
    """

    def __init__(
        self,
        *,
        endpoint: str,
        model: str | None = None,
        provider: str = "auto",
        api_key_env: str = "OPENAI_API_KEY",
        allowed_hosts: str = "",
        prompt: str | None = None,
        detail: str = "high",
        max_output_tokens: int = 4096,
        timeout_seconds: int = 120,
        confidence: float | None = None,
        max_image_edge: int = 1568,
    ) -> None:
        self.endpoint = endpoint
        self.model = model
        self.provider_name = provider
        self.api_key_env = api_key_env
        self.allowed_hosts = _parse_allowed_hosts(allowed_hosts)
        self._explicit_prompt = prompt
        self.prompt = prompt or _DEFAULT_PROMPT
        self.detail = detail
        self.max_output_tokens = max_output_tokens
        self.timeout_seconds = timeout_seconds
        self.confidence = confidence
        self.max_image_edge = max_image_edge
        self._resolved_provider: str | None = None
        self._resolved_model: str | None = None
        self._provider: LLMOCRProvider | None = None
        self._api_key: str | None = None
        self._last_diagnostics: dict[str, Any] = {}
        self._request_lock = Lock()
        self._request_count = 0

    @property
    def name(self) -> str:
        return "llm-vision"

    def version(self) -> str:
        self._ensure_resolved()
        return f"llm-vision:{self._resolved_provider}:{self._resolved_model}"

    def _ensure_resolved(self) -> None:
        if self._provider is not None:
            return
        endpoint = urlsplit(self.endpoint)
        hostname = (endpoint.hostname or "").lower().rstrip(".")
        if endpoint.scheme not in {"http", "https"} or not hostname:
            raise OCRDependencyError("ocr_llm_endpoint must be an absolute http or https URL")
        if endpoint.username or endpoint.password or endpoint.fragment:
            raise OCRDependencyError("ocr_llm_endpoint must not contain credentials or a fragment")
        is_local = is_local_endpoint(self.endpoint)
        if endpoint.scheme == "http" and not is_local:
            raise OCRDependencyError("remote OCR LLM endpoints must use HTTPS")
        if not is_local and hostname not in self.allowed_hosts:
            raise OCRDependencyError(
                "remote OCR LLM endpoint host is not explicitly allow-listed by ocr_llm_allowed_hosts"
            )
        api_key = os.environ.get(self.api_key_env)
        if not is_local and not api_key:
            raise OCRDependencyError(
                f"API key environment variable {self.api_key_env!r} is not set"
            )
        provider_name = resolve_provider_name(
            provider=self.provider_name, model=self.model, endpoint=self.endpoint
        )
        resolved_model = resolve_model(
            provider=provider_name, model=self.model, endpoint=self.endpoint
        )
        provider = create_llm_provider(
            provider_name,
            system_policy=SYSTEM_POLICY if uses_system_policy(resolved_model) else "",
        )
        self._resolved_provider = provider_name
        self._resolved_model = resolved_model
        self._provider = provider
        self._api_key = api_key
        # DeepSeek-OCR responds far more reliably to its native training prompt than
        # to generic instructions (which can flip it into chat mode on hard pages).
        self.prompt = resolve_prompt(model=resolved_model, prompt=self._explicit_prompt)

    def check(self) -> dict[str, object]:
        self._ensure_resolved()
        return {
            "backend": self.name,
            "version": self.version(),
            "provider": self._resolved_provider,
            "endpoint": self.endpoint,
            "model": self._resolved_model,
            "api_key_env": self.api_key_env,
            "detail": self.detail,
            "host_allow_list_required": not is_local_endpoint(self.endpoint),
        }

    def _transcribe(self, request: LLMOCRRequest) -> LLMOCRResult:
        assert self._provider is not None
        # Table crops may run concurrently. Count attempts, including truncated
        # responses, without serializing the provider calls or logging content.
        with self._request_lock:
            self._request_count += 1
        return self._provider.transcribe(request)

    def request_summary(self) -> dict[str, int | bool]:
        with self._request_lock:
            count = self._request_count
        return {
            "ocr_llm_requests": count,
            "ocr_llm_remote": count > 0 and not is_local_endpoint(self.endpoint),
        }

    def recognize(
        self,
        image_path: Path,
        *,
        page_width: float,
        page_height: float,
    ) -> PageText:
        if not image_path.is_file():
            raise OCRExecutionError(f"OCR image does not exist: {image_path}")
        self._ensure_resolved()
        assert self._provider is not None
        assert self._resolved_model is not None
        image_bytes, media_type = encode_image(image_path, max_edge=self.max_image_edge)
        request = LLMOCRRequest(
            image_bytes=image_bytes,
            media_type=media_type,
            prompt=self.prompt,
            model=self._resolved_model,
            max_tokens=self.max_output_tokens,
            detail=self.detail,
            timeout_seconds=self.timeout_seconds,
            api_key=self._api_key,
            endpoint=self.endpoint,
        )
        result = self._transcribe(request)
        text = sanitize_transcription(result.text)
        hallucination_state = None
        if looks_like_chat_hallucination(text) or looks_like_derailed_output(text):
            # One retry: derailment is not fully deterministic. If the retry also
            # derails, emit no text so the page falls back to an image with an
            # ``ocr_returned_no_words`` QA record instead of poisoning the book.
            retry = self._transcribe(request)
            retry_text = sanitize_transcription(retry.text)
            if looks_like_chat_hallucination(retry_text) or looks_like_derailed_output(retry_text):
                text = ""
                hallucination_state = "unrecovered"
            else:
                result = retry
                text = retry_text
                hallucination_state = "recovered_on_retry"
        words = text_to_word_boxes(
            text,
            page_width=page_width,
            page_height=page_height,
            confidence=self.confidence,
        )
        self._last_diagnostics = {
            "provider": result.provider,
            "model": result.model,
            "output_characters": len(text),
            "output_lines": text.count("\n") + 1 if text else 0,
            "synthesized_word_boxes": len(words),
        }
        if hallucination_state is not None:
            self._last_diagnostics["chat_hallucination"] = hallucination_state
        return PageText(
            text=text,
            words=words,
            source="ocr",
            mean_confidence=self.confidence,
        )

    def last_diagnostics(self) -> dict[str, Any]:
        return dict(self._last_diagnostics)

    def transcribe_text(self, image_path: Path, *, prompt: str) -> str:
        """Transcribe an image region with a custom prompt and return raw text only.

        Used for structured extraction (e.g. tables) where the caller wants the model's
        raw reply rather than synthesized word boxes. Reuses the resolved provider/model.
        """

        if not image_path.is_file():
            raise OCRExecutionError(f"OCR image does not exist: {image_path}")
        self._ensure_resolved()
        assert self._provider is not None
        assert self._resolved_model is not None
        image_bytes, media_type = encode_image(image_path, max_edge=self.max_image_edge)
        request = LLMOCRRequest(
            image_bytes=image_bytes,
            media_type=media_type,
            prompt=prompt,
            model=self._resolved_model,
            max_tokens=self.max_output_tokens,
            detail=self.detail,
            timeout_seconds=self.timeout_seconds,
            api_key=self._api_key,
            endpoint=self.endpoint,
        )
        return self._transcribe(request).text


def _parse_allowed_hosts(value: str) -> frozenset[str]:
    return frozenset(host.strip().lower().rstrip(".") for host in value.split(",") if host.strip())

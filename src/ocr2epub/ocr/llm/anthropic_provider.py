from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Any, NoReturn

from ...errors import OCRExecutionError, OCRTruncatedError
from .base import (
    SYSTEM_POLICY,
    LLMOCRProvider,
    LLMOCRRequest,
    LLMOCRResult,
    register_provider,
)
from .images import data_url

_MAX_RESPONSE_BYTES = 8 * 1024 * 1024
_ANTHROPIC_VERSION = "2023-06-01"


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> NoReturn:
        raise OCRExecutionError(f"OCR endpoint redirect refused with HTTP {code}")


class AnthropicProvider(LLMOCRProvider):
    """Anthropic Claude Messages API (``https://api.anthropic.com/v1/messages``).

    Uses the native Messages shape with a base64 ``image`` content block and the
    ``x-api-key`` / ``anthropic-version`` headers. Works with Claude Sonnet/Opus
    vision models for OCR on complex layouts.
    """

    def __init__(self, *, system_policy: str = SYSTEM_POLICY) -> None:
        self.system_policy = system_policy

    @property
    def name(self) -> str:
        return "anthropic"

    def transcribe(self, request: LLMOCRRequest) -> LLMOCRResult:
        body = {
            "model": request.model,
            "max_tokens": request.max_tokens,
            "temperature": 0,
            "system": self.system_policy,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": request.prompt},
                        {
                            "type": "image",
                            "source": {
                                "type": "base64",
                                "media_type": request.media_type,
                                "data": data_url(request.image_bytes, request.media_type).split(
                                    ",", 1
                                )[1],
                            },
                        },
                    ],
                }
            ],
        }
        content = _post(
            request.endpoint,
            body,
            api_key=request.api_key,
            timeout_seconds=request.timeout_seconds,
        )
        return LLMOCRResult(
            text=_strip_code_fence(content).strip(), provider="anthropic", model=request.model
        )


def _post(
    endpoint: str,
    body: dict[str, Any],
    *,
    api_key: str | None,
    timeout_seconds: int,
) -> str:
    headers = {
        "Content-Type": "application/json",
        "anthropic-version": _ANTHROPIC_VERSION,
    }
    if api_key:
        headers["x-api-key"] = api_key
    request = urllib.request.Request(
        endpoint,
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    opener = urllib.request.build_opener(_NoRedirect())
    try:
        with opener.open(request, timeout=timeout_seconds) as response:
            raw = response.read(_MAX_RESPONSE_BYTES + 1)
    except OCRExecutionError:
        raise
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise OCRExecutionError(f"OCR LLM HTTP request failed: {exc}") from exc
    if len(raw) > _MAX_RESPONSE_BYTES:
        raise OCRExecutionError("OCR LLM HTTP response exceeds the 8 MiB safety limit")
    try:
        decoded = json.loads(raw.decode("utf-8", errors="replace"))
    except json.JSONDecodeError as exc:
        raise OCRExecutionError(f"OCR LLM response is not valid JSON: {exc}") from exc
    if decoded.get("stop_reason") in {"max_tokens", "model_context_window_exceeded"}:
        raise OCRTruncatedError("OCR model hit its output limit")
    content = decoded.get("content")
    if not isinstance(content, list) or not content:
        raise OCRExecutionError("OCR LLM response lacks a content array")
    parts: list[str] = []
    for block in content:
        if (
            isinstance(block, dict)
            and block.get("type") == "text"
            and isinstance(block.get("text"), str)
        ):
            parts.append(block["text"])
    if not parts:
        raise OCRExecutionError("OCR LLM response content has no text block")
    return "\n".join(parts)


def _strip_code_fence(value: str) -> str:
    text = value.strip()
    if text.startswith("```") and text.endswith("```"):
        lines = text.splitlines()
        if len(lines) >= 3:
            return "\n".join(lines[1:-1])
    return text


register_provider("anthropic", AnthropicProvider)

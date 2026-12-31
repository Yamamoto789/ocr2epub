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


class OpenAICompatibleProvider(LLMOCRProvider):
    """Any OpenAI-compatible chat completions endpoint.

    Covers local servers (vLLM serving DeepSeek-OCR-2, Ollama serving Qwen2.5-VL)
    and cloud providers (Novita DeepSeek OCR, OpenAI GPT-4o/mini, Google Gemini
    OpenAI-compat, OpenRouter). The image is sent as an ``image_url`` content part.
    """

    def __init__(self, *, system_policy: str = SYSTEM_POLICY) -> None:
        self.system_policy = system_policy

    @property
    def name(self) -> str:
        return "openai"

    def transcribe(self, request: LLMOCRRequest) -> LLMOCRResult:
        messages: list[dict[str, Any]] = []
        if self.system_policy:
            messages.append({"role": "system", "content": self.system_policy})
        body = {
            "model": request.model,
            "temperature": 0,
            "max_tokens": request.max_tokens,
            "messages": messages
            + [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": request.prompt},
                        {
                            "type": "image_url",
                            "image_url": {
                                "url": data_url(request.image_bytes, request.media_type),
                                "detail": request.detail,
                            },
                        },
                    ],
                },
            ],
        }
        content = _post(
            request.endpoint,
            body,
            api_key=request.api_key,
            timeout_seconds=request.timeout_seconds,
        )
        return LLMOCRResult(
            text=_strip_code_fence(content).strip(), provider="openai", model=request.model
        )


def _post(
    endpoint: str,
    body: dict[str, Any],
    *,
    api_key: str | None,
    timeout_seconds: int,
) -> str:
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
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
    try:
        choice = decoded["choices"][0]
        content = choice["message"]["content"]
        if choice.get("finish_reason") == "length":
            raise OCRTruncatedError("OCR model hit its output limit")
    except (KeyError, IndexError, TypeError) as exc:
        raise OCRExecutionError("OCR LLM response lacks choices[0].message.content") from exc
    if not isinstance(content, str):
        raise OCRExecutionError("OCR LLM response content is not a string")
    return content


def _strip_code_fence(value: str) -> str:
    text = value.strip()
    if text.startswith("```") and text.endswith("```"):
        lines = text.splitlines()
        if len(lines) >= 3:
            return "\n".join(lines[1:-1])
    return text


register_provider("openai", OpenAICompatibleProvider)

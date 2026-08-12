from __future__ import annotations

from .anthropic_provider import AnthropicProvider
from .base import (
    SYSTEM_POLICY,
    LLMOCRProvider,
    LLMOCRRequest,
    LLMOCRResult,
    create_llm_provider,
    is_local_endpoint,
    register_provider,
    resolve_model,
    resolve_provider_name,
)
from .images import encode_image, text_to_word_boxes
from .openai_provider import OpenAICompatibleProvider

# Importing the provider modules registers them with the provider registry.
__all__ = [
    "SYSTEM_POLICY",
    "AnthropicProvider",
    "LLMOCRProvider",
    "LLMOCRRequest",
    "LLMOCRResult",
    "OpenAICompatibleProvider",
    "create_llm_provider",
    "encode_image",
    "is_local_endpoint",
    "register_provider",
    "resolve_model",
    "resolve_provider_name",
    "text_to_word_boxes",
]

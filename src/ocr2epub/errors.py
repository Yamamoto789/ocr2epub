from __future__ import annotations


class Ocr2EpubError(Exception):
    """Base class for expected user-facing failures."""


class ConfigurationError(Ocr2EpubError):
    """Invalid configuration or command-line input."""


class PDFError(Ocr2EpubError):
    """Input PDF cannot be processed safely."""


class OCRDependencyError(Ocr2EpubError):
    """A requested OCR backend or language is unavailable."""


class OCRExecutionError(Ocr2EpubError):
    """The OCR backend failed while processing a page."""


class EPUBContractError(Ocr2EpubError):
    """Generated or supplied EPUB violates required contracts."""


class LLMReviewError(Ocr2EpubError):
    """Optional LLM review failed schema, transport, or policy validation."""


class OCRTruncatedError(OCRExecutionError):
    """The provider reported that the transcription hit an output limit."""

from __future__ import annotations

import re
import tomllib
from dataclasses import asdict, dataclass, fields, replace
from pathlib import Path
from typing import Any, Literal, cast
from urllib.parse import urlsplit

from .errors import ConfigurationError

PageProgression = Literal["ltr", "rtl", "default"]
ImageFormat = Literal["jpeg", "png"]
ImageMode = Literal["rgb", "gray"]
ImageSource = Literal["auto", "render"]
LLMProvider = Literal["none", "command", "openai-compatible"]
OutputProfile = Literal["custom", "archive", "standard", "mobile"]
RunningTextMode = Literal["auto", "off"]
TocMode = Literal["auto", "bookmarks", "none"]

_ENVIRONMENT_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


@dataclass(frozen=True, slots=True)
class ConversionConfig:
    title: str | None = None
    author: str | None = None
    language: str = "und"
    page_progression: PageProgression = "ltr"
    page_expression: str = "all"
    image_dpi: int = 144
    image_format: ImageFormat = "jpeg"
    image_mode: ImageMode = "rgb"
    jpeg_quality: int = 85
    image_source: ImageSource = "auto"
    output_profile: OutputProfile = "custom"
    running_text_mode: RunningTextMode = "auto"
    header_margin_ratio: float = 0.08
    footer_margin_ratio: float = 0.08
    running_text_min_pages: int = 4
    running_text_min_fraction: float = 0.25
    toc_mode: TocMode = "auto"
    toc_confidence_threshold: float = 0.68
    debug_directory: str | None = None
    ocr_backend: str = "tesseract"
    ocr_languages: str = "eng"
    ocr_dpi: int = 300
    tesseract_psm: int = 3
    disable_ocr: bool = False
    force_ocr: bool = False
    minimum_text_characters: int = 12
    quality_threshold: float = 0.72
    ocr_improvement_margin: float = 0.03
    blank_check_dpi: int = 36
    blank_ink_fraction: float = 0.0015
    blank_standard_deviation: float = 2.2
    overwrite: bool = False
    llm_provider: LLMProvider = "none"
    llm_command: str | None = None
    llm_endpoint: str | None = None
    llm_model: str | None = None
    llm_api_key_env: str = "OPENAI_API_KEY"
    llm_allowed_hosts: str = ""
    llm_max_pages: int = 20
    llm_snippet_characters: int = 320
    llm_timeout_seconds: int = 60

    def validate(self) -> ConversionConfig:
        if not self.language.strip():
            raise ConfigurationError("language cannot be empty")
        if self.page_progression not in {"ltr", "rtl", "default"}:
            raise ConfigurationError("page_progression must be ltr, rtl, or default")
        if self.image_format not in {"jpeg", "png"}:
            raise ConfigurationError("image_format must be jpeg or png")
        if self.image_mode not in {"rgb", "gray"}:
            raise ConfigurationError("image_mode must be rgb or gray")
        if self.image_source not in {"auto", "render"}:
            raise ConfigurationError("image_source must be auto or render")
        if self.output_profile not in {"custom", "archive", "standard", "mobile"}:
            raise ConfigurationError("output_profile must be custom, archive, standard, or mobile")
        if self.running_text_mode not in {"auto", "off"}:
            raise ConfigurationError("running_text_mode must be auto or off")
        if self.toc_mode not in {"auto", "bookmarks", "none"}:
            raise ConfigurationError("toc_mode must be auto, bookmarks, or none")
        if self.image_dpi < 72 or self.image_dpi > 600:
            raise ConfigurationError("image_dpi must be between 72 and 600")
        if self.ocr_dpi < 100 or self.ocr_dpi > 600:
            raise ConfigurationError("ocr_dpi must be between 100 and 600")
        if self.blank_check_dpi < 18 or self.blank_check_dpi > 150:
            raise ConfigurationError("blank_check_dpi must be between 18 and 150")
        if not 1 <= self.jpeg_quality <= 100:
            raise ConfigurationError("jpeg_quality must be between 1 and 100")
        if not 0.01 <= self.header_margin_ratio <= 0.25:
            raise ConfigurationError("header_margin_ratio must be between 0.01 and 0.25")
        if not 0.01 <= self.footer_margin_ratio <= 0.25:
            raise ConfigurationError("footer_margin_ratio must be between 0.01 and 0.25")
        if self.running_text_min_pages < 2:
            raise ConfigurationError("running_text_min_pages must be at least 2")
        if not 0.05 <= self.running_text_min_fraction <= 1.0:
            raise ConfigurationError("running_text_min_fraction must be between 0.05 and 1.0")
        if not 0.5 <= self.toc_confidence_threshold <= 1.0:
            raise ConfigurationError("toc_confidence_threshold must be between 0.5 and 1.0")
        if not 0.0 <= self.quality_threshold <= 1.0:
            raise ConfigurationError("quality_threshold must be between 0 and 1")
        if not 0.0 <= self.ocr_improvement_margin <= 1.0:
            raise ConfigurationError("ocr_improvement_margin must be between 0 and 1")
        if not 0.0 <= self.blank_ink_fraction <= 1.0:
            raise ConfigurationError("blank_ink_fraction must be between 0 and 1")
        if self.blank_standard_deviation < 0.0 or self.blank_standard_deviation > 128.0:
            raise ConfigurationError("blank_standard_deviation must be between 0 and 128")
        if self.minimum_text_characters < 0:
            raise ConfigurationError("minimum_text_characters cannot be negative")
        if self.tesseract_psm < 0 or self.tesseract_psm > 13:
            raise ConfigurationError("tesseract_psm must be between 0 and 13")
        if self.disable_ocr and self.force_ocr:
            raise ConfigurationError("disable_ocr and force_ocr cannot both be enabled")
        if self.ocr_backend != "tesseract":
            raise ConfigurationError("only the tesseract OCR backend is currently supported")
        if not self.ocr_languages.strip():
            raise ConfigurationError("ocr_languages cannot be empty")
        if self.llm_provider not in {"none", "command", "openai-compatible"}:
            raise ConfigurationError("llm_provider must be none, command, or openai-compatible")
        if self.llm_provider == "command" and not (self.llm_command or "").strip():
            raise ConfigurationError("llm_command is required for llm_provider=command")
        if self.llm_provider == "openai-compatible" and (
            not (self.llm_endpoint or "").strip() or not (self.llm_model or "").strip()
        ):
            raise ConfigurationError(
                "llm_endpoint and llm_model are required for openai-compatible review"
            )
        if self.llm_provider == "openai-compatible":
            endpoint = urlsplit(self.llm_endpoint or "")
            if endpoint.scheme not in {"http", "https"} or not endpoint.hostname:
                raise ConfigurationError("llm_endpoint must be an absolute http or https URL")
            if endpoint.username or endpoint.password or endpoint.query or endpoint.fragment:
                raise ConfigurationError(
                    "llm_endpoint must not contain credentials, query parameters, or a fragment"
                )
        if not _ENVIRONMENT_NAME.fullmatch(self.llm_api_key_env):
            raise ConfigurationError("llm_api_key_env must be a valid environment variable name")
        if self.llm_max_pages < 1 or self.llm_max_pages > 100:
            raise ConfigurationError("llm_max_pages must be between 1 and 100")
        if self.llm_snippet_characters < 32 or self.llm_snippet_characters > 2000:
            raise ConfigurationError("llm_snippet_characters must be between 32 and 2000")
        if self.llm_timeout_seconds < 1 or self.llm_timeout_seconds > 600:
            raise ConfigurationError("llm_timeout_seconds must be between 1 and 600")
        return self

    def resolved(self) -> ConversionConfig:
        """Resolve a named output profile into explicit rendering settings.

        ``custom`` preserves the caller's exact image settings. Named profiles force a
        complete page render so their size/quality promise cannot be bypassed by a large
        embedded raster or lose PDF vector/text overlays.
        """

        presets: dict[OutputProfile, dict[str, Any]] = {
            "custom": {},
            "archive": {
                "image_dpi": 180,
                "image_format": "jpeg",
                "image_mode": "rgb",
                "jpeg_quality": 92,
                "image_source": "render",
            },
            "standard": {
                "image_dpi": 144,
                "image_format": "jpeg",
                "image_mode": "rgb",
                "jpeg_quality": 85,
                "image_source": "render",
            },
            "mobile": {
                "image_dpi": 110,
                "image_format": "jpeg",
                "image_mode": "rgb",
                "jpeg_quality": 78,
                "image_source": "render",
            },
        }
        return replace(self, **presets[self.output_profile]).validate()

    def allowed_llm_hosts(self) -> frozenset[str]:
        return frozenset(
            host.strip().lower().rstrip(".")
            for host in self.llm_allowed_hosts.split(",")
            if host.strip()
        )

    def public_dict(self) -> dict[str, Any]:
        # No API key value is ever stored here; only the environment variable name is retained.
        # Commands and endpoint paths can themselves contain secrets, so QA records only whether
        # those opt-in settings were configured, not their raw values.
        payload = asdict(self)
        if self.llm_command:
            payload["llm_command"] = "<configured>"
        if self.llm_endpoint:
            payload["llm_endpoint"] = "<configured>"
        if self.debug_directory:
            payload["debug_directory"] = "<configured>"
        return payload


def load_toml_config(path: Path) -> ConversionConfig:
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise ConfigurationError(f"cannot read configuration {path}: {exc}") from exc
    section = data.get("conversion", data)
    if not isinstance(section, dict):
        raise ConfigurationError("configuration root must be a table")
    allowed = {item.name for item in fields(ConversionConfig)}
    unknown = sorted(set(section) - allowed)
    if unknown:
        raise ConfigurationError(f"unknown configuration keys: {', '.join(unknown)}")
    try:
        return ConversionConfig(**cast(dict[str, Any], section)).validate()
    except TypeError as exc:
        raise ConfigurationError(f"invalid configuration values: {exc}") from exc


def merge_config(base: ConversionConfig, overrides: dict[str, Any]) -> ConversionConfig:
    clean = {key: value for key, value in overrides.items() if value is not None}
    try:
        return replace(base, **clean).validate()
    except TypeError as exc:
        raise ConfigurationError(f"invalid configuration override: {exc}") from exc

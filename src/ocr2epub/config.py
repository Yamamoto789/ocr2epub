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
    running_text_min_pages: int = 3
    running_text_min_fraction: float = 0.002
    toc_mode: TocMode = "auto"
    toc_confidence_threshold: float = 0.68
    debug_directory: str | None = None
    ocr_backend: str = "tesseract"
    ocr_languages: str = "eng"
    ocr_dpi: int = 300
    # Extra render resolutions retried when a page comes back derailed. A vision OCR
    # model that garbles a page at one resolution often reads it cleanly at another,
    # so re-rendering is far more effective than repeating the identical request.
    ocr_retry_dpis: str = "400,500,350"
    # "auto" reports vertical typesetting in the QA summary without changing how the
    # book is read; "on" also switches to the right-to-left column prompt; "off"
    # skips the probe entirely.
    vertical_text_mode: str = "auto"
    tesseract_psm: int = 3
    disable_ocr: bool = False
    force_ocr: bool = False
    ocr_llm_endpoint: str | None = None
    ocr_llm_model: str | None = None
    ocr_llm_provider: str = "auto"
    ocr_llm_api_key_env: str = "OPENAI_API_KEY"
    ocr_llm_allowed_hosts: str = ""
    ocr_llm_prompt: str | None = None
    ocr_llm_detail: str = "high"
    ocr_llm_max_output_tokens: int = 4096
    ocr_llm_timeout_seconds: int = 120
    ocr_llm_confidence: float | None = None
    ocr_llm_max_image_edge: int = 1568
    ocr_llm_max_concurrency: int = 4
    ocr_cache_dir: str | None = None
    layout_backend: str = "none"
    layout_model: str = "PicoDet-S_layout_3cls"
    layout_dpi: int = 144
    layout_threshold: float = 0.5
    layout_cpu_threads: int = 0
    layout_enable_mkldnn: bool = True
    layout_ignore_seal: bool = True
    layout_retain_tables: bool = False
    # A "table" region larger than this share of the page is the body text block,
    # not a table; it is not sent for table extraction. 1.0 disables the guard.
    layout_table_max_page_fraction: float = 0.55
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
        if not 0.0 < self.layout_table_max_page_fraction <= 1.0:
            raise ConfigurationError(
                "layout_table_max_page_fraction must be greater than 0 and at most 1"
            )
        if self.vertical_text_mode not in {"auto", "on", "off", "columns"}:
            raise ConfigurationError("vertical_text_mode must be auto, on, off, or columns")
        for dpi in self.retry_dpis():
            if dpi < 100 or dpi > 600:
                raise ConfigurationError("ocr_retry_dpis entries must be between 100 and 600")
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
        if not 0.001 <= self.running_text_min_fraction <= 1.0:
            raise ConfigurationError("running_text_min_fraction must be between 0.001 and 1.0")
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
        if self.ocr_backend not in {"tesseract", "apple-vision", "llm-vision", "openai-vision"}:
            raise ConfigurationError(
                "only the tesseract, apple-vision, llm-vision, and openai-vision OCR backends are supported"
            )
        if self.ocr_backend in {"llm-vision", "openai-vision"}:
            if not (self.ocr_llm_endpoint or "").strip():
                raise ConfigurationError(
                    "ocr_llm_endpoint is required for ocr_backend=llm-vision or openai-vision"
                )
            endpoint = urlsplit(self.ocr_llm_endpoint or "")
            if endpoint.scheme not in {"http", "https"} or not endpoint.hostname:
                raise ConfigurationError("ocr_llm_endpoint must be an absolute http or https URL")
            if endpoint.username or endpoint.password or endpoint.query or endpoint.fragment:
                raise ConfigurationError(
                    "ocr_llm_endpoint must not contain credentials, query parameters, or a fragment"
                )
            if self.ocr_llm_provider not in {"auto", "openai", "anthropic"}:
                raise ConfigurationError(
                    "ocr_llm_provider must be auto, openai, or anthropic "
                    "(custom providers bypass this check and are constructed directly)"
                )
            if self.ocr_llm_detail not in {"low", "high", "auto"}:
                raise ConfigurationError("ocr_llm_detail must be low, high, or auto")
            if self.ocr_llm_max_output_tokens < 256 or self.ocr_llm_max_output_tokens > 65536:
                raise ConfigurationError("ocr_llm_max_output_tokens must be between 256 and 65536")
            if self.ocr_llm_timeout_seconds < 1 or self.ocr_llm_timeout_seconds > 600:
                raise ConfigurationError("ocr_llm_timeout_seconds must be between 1 and 600")
            if self.ocr_llm_confidence is not None and not (
                0.0 <= self.ocr_llm_confidence <= 100.0
            ):
                raise ConfigurationError("ocr_llm_confidence must be between 0 and 100 or null")
            if self.ocr_llm_max_image_edge < 0 or self.ocr_llm_max_image_edge > 8192:
                raise ConfigurationError(
                    "ocr_llm_max_image_edge must be between 0 and 8192 (0 disables downscaling)"
                )
            if not _ENVIRONMENT_NAME.fullmatch(self.ocr_llm_api_key_env):
                raise ConfigurationError(
                    "ocr_llm_api_key_env must be a valid environment variable name"
                )
        if self.ocr_llm_max_concurrency < 1 or self.ocr_llm_max_concurrency > 32:
            raise ConfigurationError("ocr_llm_max_concurrency must be between 1 and 32")
        if self.ocr_cache_dir is not None and not self.ocr_cache_dir.strip():
            raise ConfigurationError("ocr_cache_dir must be a non-empty path or null")
        if not self.ocr_languages.strip():
            raise ConfigurationError("ocr_languages cannot be empty")
        if self.layout_backend not in {"none", "paddle"}:
            raise ConfigurationError("layout_backend must be none or paddle")
        if self.layout_backend == "paddle":
            if not self.layout_model.strip():
                raise ConfigurationError("layout_model cannot be empty for layout_backend=paddle")
            if self.layout_dpi < 72 or self.layout_dpi > 600:
                raise ConfigurationError("layout_dpi must be between 72 and 600")
            if not 0.0 <= self.layout_threshold <= 1.0:
                raise ConfigurationError("layout_threshold must be between 0 and 1")
            if self.layout_cpu_threads < 0 or self.layout_cpu_threads > 128:
                raise ConfigurationError(
                    "layout_cpu_threads must be between 0 and 128 (0 = default)"
                )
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

        ``custom`` preserves the caller's exact image settings. Named profiles select
        deterministic settings for retained covers, illustrations, and no-text fallbacks.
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
        settings = presets[self.output_profile]
        # PSM 3 auto-detection can read a single narrow column sideways.
        if (
            self.vertical_text_mode == "columns"
            and self.ocr_backend == "tesseract"
            and self.tesseract_psm == 3
        ):
            settings["tesseract_psm"] = 5
        return replace(self, **settings).validate()

    def allowed_llm_hosts(self) -> frozenset[str]:
        return frozenset(
            host.strip().lower().rstrip(".")
            for host in self.llm_allowed_hosts.split(",")
            if host.strip()
        )

    def retry_dpis(self) -> tuple[int, ...]:
        """Extra render resolutions to retry, in order, skipping the primary ``ocr_dpi``."""

        seen: list[int] = []
        for entry in self.ocr_retry_dpis.split(","):
            entry = entry.strip()
            if not entry:
                continue
            try:
                dpi = int(entry)
            except ValueError:
                raise ConfigurationError(
                    f"ocr_retry_dpis must be a comma-separated list of integers: {entry!r}"
                ) from None
            if dpi != self.ocr_dpi and dpi not in seen:
                seen.append(dpi)
        return tuple(seen)

    def public_dict(self) -> dict[str, Any]:
        # No API key value is ever stored here; only the environment variable name is retained.
        # Commands and endpoint paths can themselves contain secrets, so QA records only whether
        # those opt-in settings were configured, not their raw values.
        payload = asdict(self)
        if self.llm_command:
            payload["llm_command"] = "<configured>"
        if self.llm_endpoint:
            payload["llm_endpoint"] = "<configured>"
        if self.ocr_llm_endpoint:
            payload["ocr_llm_endpoint"] = "<configured>"
        if self.ocr_llm_prompt:
            payload["ocr_llm_prompt"] = "<configured>"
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

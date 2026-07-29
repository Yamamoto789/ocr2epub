from __future__ import annotations

import os
from datetime import UTC, datetime
from pathlib import Path

import pytest

from ocr2epub import util
from ocr2epub.config import ConversionConfig
from ocr2epub.errors import ConfigurationError
from ocr2epub.util import parse_page_expression, safe_epub_member, source_modified_time


def test_parse_page_expression() -> None:
    assert parse_page_expression("1-3,5,3", 8) == (1, 2, 3, 5)
    assert parse_page_expression("all", 3) == (1, 2, 3)
    with pytest.raises(ConfigurationError):
        parse_page_expression("3-1", 5)
    with pytest.raises(ConfigurationError):
        parse_page_expression("0", 5)
    with pytest.raises(ConfigurationError):
        parse_page_expression("6", 5)


def test_safe_epub_member() -> None:
    assert safe_epub_member("OEBPS/pages/page.xhtml").as_posix().endswith("page.xhtml")
    for unsafe in ("../evil", "/absolute", "C:/evil", "a\\b", "a/../b", ""):
        with pytest.raises(ConfigurationError):
            safe_epub_member(unsafe)


def test_source_modified_time_parses_pdf_dates() -> None:
    assert source_modified_time("D:20210714112233+08'00'") == datetime(
        2021, 7, 14, 3, 22, 33, tzinfo=UTC
    )
    assert source_modified_time("D:20210714") == datetime(2021, 7, 14, tzinfo=UTC)
    assert source_modified_time("not-a-date") == datetime(2000, 1, 1, tzinfo=UTC)


def test_config_validation_and_host_allow_list() -> None:
    config = ConversionConfig(llm_allowed_hosts="api.example.com, LOCALHOST")
    assert config.allowed_llm_hosts() == {"api.example.com", "localhost"}
    with pytest.raises(ConfigurationError):
        ConversionConfig(disable_ocr=True, force_ocr=True).validate()
    with pytest.raises(ConfigurationError):
        ConversionConfig(llm_provider="command").validate()
    with pytest.raises(ConfigurationError):
        ConversionConfig(llm_api_key_env="bad-name").validate()


def test_llm_sensitive_configuration_is_rejected_or_redacted() -> None:
    with pytest.raises(ConfigurationError, match="query parameters"):
        ConversionConfig(
            llm_provider="openai-compatible",
            llm_endpoint="https://api.example.com/v1/chat?api_key=secret",
            llm_model="model",
        ).validate()
    config = ConversionConfig(
        llm_provider="command",
        llm_command="reviewer --token secret",
    ).validate()
    assert config.public_dict()["llm_command"] == "<configured>"
    remote = ConversionConfig(
        llm_provider="openai-compatible",
        llm_endpoint="https://api.example.com/v1/chat/completions",
        llm_model="model",
    ).validate()
    assert remote.public_dict()["llm_endpoint"] == "<configured>"


def test_fsync_file_uses_a_writable_descriptor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "durable.bin"
    path.write_bytes(b"before")

    def writable_probe(file_descriptor: int) -> None:
        os.lseek(file_descriptor, 0, os.SEEK_END)
        os.write(file_descriptor, b"-synced")

    monkeypatch.setattr(os, "fsync", writable_probe)
    util.fsync_file(path)
    assert path.read_bytes() == b"before-synced"


def test_fsync_file_propagates_sync_failures(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "durable.bin"
    path.write_bytes(b"content")

    def fail_sync(file_descriptor: int) -> None:
        del file_descriptor
        raise OSError("simulated sync failure")

    monkeypatch.setattr(os, "fsync", fail_sync)
    with pytest.raises(OSError, match="simulated sync failure"):
        util.fsync_file(path)

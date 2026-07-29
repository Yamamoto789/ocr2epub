from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path, PurePosixPath
from typing import Any

from .errors import ConfigurationError

_PAGE_TOKEN = re.compile(r"^(\d+)(?:-(\d+))?$")
_WINDOWS_DRIVE = re.compile(r"^[A-Za-z]:")
_PDF_DATE = re.compile(
    r"^(?:D:)?(?P<year>\d{4})(?P<month>\d{2})?(?P<day>\d{2})?"
    r"(?P<hour>\d{2})?(?P<minute>\d{2})?(?P<second>\d{2})?"
    r"(?P<zone>Z|[+-]\d{2}'?\d{2}'?)?"
)


def sha256_file(path: Path, chunk_size: int = 1024 * 1024) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(chunk_size):
            digest.update(chunk)
    return digest.hexdigest()


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def stable_json_bytes(value: Any) -> bytes:
    return (
        json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True, separators=(",", ": "))
        + "\n"
    ).encode("utf-8")


def write_json(path: Path, value: Any) -> None:
    path.write_bytes(stable_json_bytes(value))


@contextmanager
def staged_path(destination: Path, *, suffix: str = ".partial") -> Iterator[Path]:
    destination.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(
        prefix=f".{destination.name}.", suffix=suffix, dir=destination.parent
    )
    os.close(fd)
    staged = Path(name)
    try:
        yield staged
        fsync_file(staged)
        os.replace(staged, destination)
        fsync_directory(destination.parent)
    except BaseException:
        staged.unlink(missing_ok=True)
        raise


def atomic_write_bytes(destination: Path, payload: bytes) -> None:
    with staged_path(destination) as staged:
        staged.write_bytes(payload)


def fsync_file(path: Path) -> None:
    # Windows implements os.fsync() with the CRT _commit() function, which requires
    # a writable descriptor. Opening read/write is also valid on POSIX and keeps sync
    # failures observable instead of silently weakening the atomic-write guarantee.
    with path.open("r+b") as stream:
        os.fsync(stream.fileno())


def fsync_directory(path: Path) -> None:
    if os.name == "nt":
        return
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        return
    try:
        try:
            os.fsync(fd)
        except OSError:
            return
    finally:
        os.close(fd)


def parse_page_expression(expression: str, page_count: int) -> tuple[int, ...]:
    """Return a strictly increasing tuple of 1-based page numbers."""
    if page_count < 1:
        raise ConfigurationError("input PDF has no pages")
    normalized = expression.strip().lower()
    if normalized in {"", "all", "*"}:
        return tuple(range(1, page_count + 1))
    selected: set[int] = set()
    for raw in normalized.split(","):
        token = raw.strip()
        match = _PAGE_TOKEN.fullmatch(token)
        if not match:
            raise ConfigurationError(f"invalid page token: {token!r}")
        start = int(match.group(1))
        end = int(match.group(2) or start)
        if start > end:
            raise ConfigurationError(f"descending page range is not allowed: {token}")
        if start < 1 or end > page_count:
            raise ConfigurationError(
                f"page range {token} is outside the input range 1-{page_count}"
            )
        selected.update(range(start, end + 1))
    if not selected:
        raise ConfigurationError("page selection is empty")
    return tuple(sorted(selected))


def safe_epub_member(name: str) -> PurePosixPath:
    if not name or "\x00" in name or "\\" in name or _WINDOWS_DRIVE.match(name):
        raise ConfigurationError(f"unsafe EPUB member name: {name!r}")
    path = PurePosixPath(name)
    if path.is_absolute() or any(part in {"", ".", ".."} for part in path.parts):
        raise ConfigurationError(f"unsafe EPUB member name: {name!r}")
    return path


def source_modified_time(metadata_value: str | None) -> datetime:
    """Parse a PDF date string and return a deterministic UTC value on failure."""
    if metadata_value:
        match = _PDF_DATE.match(metadata_value.strip())
        if match:
            values = match.groupdict()
            try:
                year = int(values["year"])
                month = int(values["month"] or 1)
                day = int(values["day"] or 1)
                hour = int(values["hour"] or 0)
                minute = int(values["minute"] or 0)
                second = int(values["second"] or 0)
                zone = values["zone"]
                tz = UTC
                if zone and zone != "Z":
                    sign = 1 if zone[0] == "+" else -1
                    digits = zone[1:].replace("'", "")
                    offset = timedelta(hours=int(digits[:2]), minutes=int(digits[2:4]))
                    tz = timezone(sign * offset)
                return datetime(year, month, day, hour, minute, second, tzinfo=tz).astimezone(UTC)
            except (ValueError, OverflowError):
                pass
    return datetime(2000, 1, 1, tzinfo=UTC)


def zip_datetime(value: datetime) -> tuple[int, int, int, int, int, int]:
    value = value.astimezone(UTC)
    year = min(max(value.year, 1980), 2107)
    second = value.second - (value.second % 2)
    return (year, value.month, value.day, value.hour, value.minute, second)


def xml_datetime(value: datetime) -> str:
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def compact_sample(text: str, limit: int = 240) -> str:
    return " ".join(text.split())[:limit]

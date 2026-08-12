from __future__ import annotations

import re
from dataclasses import dataclass

from .epub import EpubTableEntry

_PIPE_ROW = re.compile(r"^\s*\|.*\|\s*$")
_SEPARATOR = re.compile(r"^\s*\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)*\|?\s*$")


@dataclass(frozen=True, slots=True)
class ParsedTable:
    caption: str
    header: tuple[str, ...]
    rows: tuple[tuple[str, ...], ...]


def parse_markdown_table(text: str, *, caption: str = "") -> ParsedTable | None:
    """Parse a GitHub-flavored Markdown table from raw model output.

    Returns ``None`` if no valid table is found. Tolerates a leading code fence and
    surrounding prose by scanning for the first row that looks like a table row
    followed by a separator row.
    """

    lines = [line.rstrip() for line in text.splitlines()]
    start = _find_table_start(lines)
    if start is None:
        return None
    rows = _collect_rows(lines, start)
    if len(rows) < 2:
        return None
    header = rows[0]
    body = rows[1:]  # rows[1] is the separator, already skipped by _collect_rows
    # _collect_rows skips the separator, so body starts at the first data row
    return ParsedTable(caption=caption, header=header, rows=tuple(body))


def to_epub_table(parsed: ParsedTable, *, table_id: str) -> EpubTableEntry:
    return EpubTableEntry(
        table_id=table_id,
        caption=parsed.caption,
        header=parsed.header,
        rows=parsed.rows,
    )


def _find_table_start(lines: list[str]) -> int | None:
    for index in range(len(lines) - 1):
        if _PIPE_ROW.match(lines[index]) and _SEPARATOR.match(lines[index + 1]):
            return index
    return None


def _collect_rows(lines: list[str], start: int) -> list[tuple[str, ...]]:
    rows: list[tuple[str, ...]] = []
    index = start
    # header
    rows.append(_split_row(lines[index]))
    index += 1
    # separator (skip)
    index += 1
    while index < len(lines) and _PIPE_ROW.match(lines[index]):
        rows.append(_split_row(lines[index]))
        index += 1
    # drop trailing empty rows
    while len(rows) > 1 and not any(cell.strip() for cell in rows[-1]):
        rows.pop()
    return rows


def _split_row(line: str) -> tuple[str, ...]:
    stripped = line.strip()
    if stripped.startswith("|"):
        stripped = stripped[1:]
    if stripped.endswith("|"):
        stripped = stripped[:-1]
    cells = [cell.strip() for cell in stripped.split("|")]
    return tuple(cells)

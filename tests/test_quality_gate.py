from __future__ import annotations

from pathlib import Path

from tools.quality_gate import format_gate, iter_files


def test_iter_files_ignores_only_top_level_work_directories(tmp_path: Path) -> None:
    source_file = tmp_path / "src" / "package" / "resource" / "module.py"
    source_file.parent.mkdir(parents=True)
    source_file.write_text("VALUE = 1\n", encoding="utf-8")

    tmp_file = tmp_path / "tmp" / "third-party.py"
    tmp_file.parent.mkdir()
    tmp_file.write_text("TRAILING = 'ignored'   \n", encoding="utf-8")

    resource_file = tmp_path / "resource" / "epubcheck-output.txt"
    resource_file.parent.mkdir()
    resource_file.write_text("third-party output\r\n", encoding="utf-8")

    relative_files = {path.relative_to(tmp_path).as_posix() for path in iter_files(tmp_path)}

    assert "src/package/resource/module.py" in relative_files
    assert "tmp/third-party.py" not in relative_files
    assert "resource/epubcheck-output.txt" not in relative_files


def test_format_gate_extracts_token_error_line_without_lineno(tmp_path: Path) -> None:
    broken_source = tmp_path / "broken.py"
    broken_source.write_text("value = 1\nunfinished = (\n", encoding="utf-8")

    findings = format_gate(tmp_path, [broken_source])
    token_finding = next(finding for finding in findings if finding.code == "F007")

    assert token_finding.line == 2

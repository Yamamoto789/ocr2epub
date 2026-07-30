#!/usr/bin/env python3
"""Dependency-free formatting, static-analysis, and annotation-resolution gate.

This is intentionally conservative. It complements, but does not claim equivalence to,
Ruff/Black/Mypy. The standard tool configuration remains in pyproject.toml.
"""

from __future__ import annotations

import argparse
import ast
import builtins
import importlib
import inspect
import json
import os
import symtable
import sys
import tokenize
from dataclasses import asdict, dataclass
from pathlib import Path
from types import ModuleType
from typing import Any, get_type_hints

_SOURCE_SUFFIXES = {".py", ".toml", ".md", ".txt", ".json"}
_IGNORED_PARTS = {
    ".git",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".venv",
    "__pycache__",
    "acceptance_evidence",
    "build",
    "dist",
}
_IGNORED_TOP_LEVEL = {"resource", "tmp"}
_BUILTINS = frozenset(dir(builtins)) | frozenset(
    {
        "__builtins__",
        "__cached__",
        "__file__",
        "__loader__",
        "__name__",
        "__package__",
        "__spec__",
    }
)


@dataclass(frozen=True, slots=True)
class Finding:
    gate: str
    path: str
    line: int
    code: str
    message: str


class GateVisitor(ast.NodeVisitor):
    def __init__(self, path: Path) -> None:
        self.path = path
        self.findings: list[Finding] = []
        self.imported: dict[str, int] = {}
        self.loaded: set[str] = set()
        self.exported: set[str] = set()

    def add(self, node: ast.AST, code: str, message: str) -> None:
        self.findings.append(
            Finding("static", self.path.as_posix(), getattr(node, "lineno", 1), code, message)
        )

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            self.imported[alias.asname or alias.name.split(".")[0]] = node.lineno
        self.generic_visit(node)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        if any(alias.name == "*" for alias in node.names):
            self.add(node, "S001", "wildcard import is forbidden")
        if node.module != "__future__":
            for alias in node.names:
                if alias.name != "*":
                    self.imported[alias.asname or alias.name] = node.lineno
        self.generic_visit(node)

    def visit_Name(self, node: ast.Name) -> None:
        if isinstance(node.ctx, ast.Load):
            self.loaded.add(node.id)
        self.generic_visit(node)

    def visit_Assign(self, node: ast.Assign) -> None:
        for target in node.targets:
            if (
                isinstance(target, ast.Name)
                and target.id == "__all__"
                and isinstance(node.value, (ast.List, ast.Tuple))
            ):
                for item in node.value.elts:
                    if isinstance(item, ast.Constant) and isinstance(item.value, str):
                        self.exported.add(item.value)
        self.generic_visit(node)

    def visit_ExceptHandler(self, node: ast.ExceptHandler) -> None:
        if node.type is None:
            self.add(node, "S002", "bare except is forbidden")
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:
        if isinstance(node.func, ast.Name) and node.func.id in {"eval", "exec"}:
            self.add(node, "S003", f"{node.func.id}() is forbidden")
        for keyword in node.keywords:
            if (
                keyword.arg == "shell"
                and isinstance(keyword.value, ast.Constant)
                and keyword.value.value is True
            ):
                self.add(node, "S004", "subprocess shell=True is forbidden")
        self.generic_visit(node)

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._check_function(node)
        self.generic_visit(node)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self._check_function(node)
        self.generic_visit(node)

    def _check_function(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        defaults = [*node.args.defaults, *node.args.kw_defaults]
        for default in defaults:
            if isinstance(default, (ast.List, ast.Dict, ast.Set)):
                self.add(node, "S005", "mutable function default is forbidden")

    def visit_Dict(self, node: ast.Dict) -> None:
        seen: set[tuple[type[object], object]] = set()
        for key in node.keys:
            if not isinstance(key, ast.Constant):
                continue
            marker = (type(key.value), key.value)
            if marker in seen:
                self.add(key, "S006", f"duplicate constant dictionary key: {key.value!r}")
            seen.add(marker)
        self.generic_visit(node)

    def finish(self) -> list[Finding]:
        for name, line in sorted(self.imported.items()):
            if name not in self.loaded and name not in self.exported:
                self.findings.append(
                    Finding(
                        "static",
                        self.path.as_posix(),
                        line,
                        "S007",
                        f"unused import: {name}",
                    )
                )
        return self.findings


def iter_files(root: Path) -> list[Path]:
    files: list[Path] = []
    for path in root.rglob("*"):
        if not path.is_file() or path.suffix.lower() not in _SOURCE_SUFFIXES:
            continue
        relative = path.relative_to(root)
        if relative.parts and relative.parts[0] in _IGNORED_TOP_LEVEL:
            continue
        if any(part in _IGNORED_PARTS or part.endswith(".egg-info") for part in relative.parts):
            continue
        files.append(path)
    return sorted(files)


def _token_error_line(exc: IndentationError | tokenize.TokenError) -> int:
    if isinstance(exc, IndentationError):
        line_number = exc.lineno
        return line_number if isinstance(line_number, int) and line_number > 0 else 1

    location: object = exc.args[1] if len(exc.args) > 1 else None
    if isinstance(location, tuple) and location:
        candidate: object = location[0]
        if isinstance(candidate, int) and candidate > 0:
            return candidate
    return 1


def format_gate(root: Path, files: list[Path]) -> list[Finding]:
    findings: list[Finding] = []
    for path in files:
        raw = path.read_bytes()
        display = path.relative_to(root).as_posix()
        if b"\r" in raw:
            findings.append(Finding("format", display, 1, "F001", "CR/CRLF is forbidden"))
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            findings.append(Finding("format", display, exc.start + 1, "F002", "not UTF-8"))
            continue
        if text and not text.endswith("\n"):
            findings.append(
                Finding("format", display, text.count("\n") + 1, "F003", "no EOF newline")
            )
        for number, line in enumerate(text.splitlines(), 1):
            if line.rstrip(" \t") != line:
                findings.append(Finding("format", display, number, "F004", "trailing whitespace"))
            if "\t" in line:
                findings.append(Finding("format", display, number, "F005", "tab character"))
            if path.suffix == ".py" and len(line) > 100:
                findings.append(
                    Finding(
                        "format",
                        display,
                        number,
                        "F006",
                        f"Python line length {len(line)} exceeds 100",
                    )
                )
        if path.suffix == ".py":
            try:
                list(tokenize.generate_tokens(iter(text.splitlines(keepends=True)).__next__))
            except (IndentationError, tokenize.TokenError) as exc:
                findings.append(
                    Finding("format", display, _token_error_line(exc), "F007", str(exc))
                )
    return findings


def _module_names(table: symtable.SymbolTable) -> set[str]:
    return {
        symbol.get_name()
        for symbol in table.get_symbols()
        if symbol.is_assigned() or symbol.is_imported() or symbol.is_parameter()
    }


def _undefined_globals(
    table: symtable.SymbolTable,
    *,
    module_names: set[str],
    path: str,
) -> list[Finding]:
    findings: list[Finding] = []
    for symbol in table.get_symbols():
        name = symbol.get_name()
        if not symbol.is_referenced() or not symbol.is_global():
            continue
        if name in module_names or name in _BUILTINS:
            continue
        findings.append(
            Finding(
                "static",
                path,
                table.get_lineno() or 1,
                "S008",
                f"unresolved global name in scope {table.get_name()!r}: {name}",
            )
        )
    for child in table.get_children():
        findings.extend(_undefined_globals(child, module_names=module_names, path=path))
    return findings


def static_gate(root: Path, files: list[Path]) -> list[Finding]:
    findings: list[Finding] = []
    for path in files:
        if path.suffix != ".py":
            continue
        display = path.relative_to(root).as_posix()
        source = path.read_text(encoding="utf-8")
        try:
            tree = ast.parse(source, filename=display, type_comments=True)
            table = symtable.symtable(source, display, "exec")
            compile(tree, display, "exec")
        except (SyntaxError, ValueError) as exc:
            findings.append(
                Finding("static", display, getattr(exc, "lineno", 1) or 1, "S000", str(exc))
            )
            continue
        visitor = GateVisitor(Path(display))
        visitor.visit(tree)
        findings.extend(visitor.finish())
        names = _module_names(table)
        findings.extend(_undefined_globals(table, module_names=names, path=display))
    return findings


def _function_annotation_findings(path: Path, tree: ast.AST) -> list[Finding]:
    findings: list[Finding] = []
    display = path.as_posix()
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        parameters = [*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs]
        for parameter in parameters:
            if parameter.arg in {"self", "cls"}:
                continue
            if parameter.annotation is None:
                findings.append(
                    Finding(
                        "type",
                        display,
                        node.lineno,
                        "T001",
                        f"{node.name} parameter {parameter.arg!r} lacks an annotation",
                    )
                )
        if node.args.vararg is not None and node.args.vararg.annotation is None:
            findings.append(
                Finding("type", display, node.lineno, "T001", f"{node.name} *args untyped")
            )
        if node.args.kwarg is not None and node.args.kwarg.annotation is None:
            findings.append(
                Finding("type", display, node.lineno, "T001", f"{node.name} **kwargs untyped")
            )
        if node.returns is None:
            findings.append(
                Finding("type", display, node.lineno, "T002", f"{node.name} return untyped")
            )
    return findings


def _resolve_module_hints(module: ModuleType, display: str) -> list[Finding]:
    findings: list[Finding] = []
    for name, value in vars(module).items():
        if inspect.isfunction(value) and value.__module__ == module.__name__:
            try:
                get_type_hints(value)
            except Exception as exc:
                findings.append(
                    Finding("type", display, 1, "T003", f"{name}: unresolved hints: {exc}")
                )
        if inspect.isclass(value) and value.__module__ == module.__name__:
            try:
                get_type_hints(value)
            except Exception as exc:
                findings.append(
                    Finding("type", display, 1, "T003", f"{name}: unresolved hints: {exc}")
                )
            for method_name, method in vars(value).items():
                if inspect.isfunction(method):
                    try:
                        get_type_hints(method)
                    except Exception as exc:
                        findings.append(
                            Finding(
                                "type",
                                display,
                                1,
                                "T003",
                                f"{name}.{method_name}: unresolved hints: {exc}",
                            )
                        )
    return findings


def type_gate(root: Path, source_files: list[Path]) -> list[Finding]:
    findings: list[Finding] = []
    source_root = root / "src"
    for path in source_files:
        if path.suffix != ".py" or source_root not in path.parents:
            continue
        relative = path.relative_to(root)
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=relative.as_posix())
        findings.extend(_function_annotation_findings(relative, tree))
    sys.path.insert(0, str(source_root))
    try:
        for path in sorted(source_root.rglob("*.py")):
            if path.name == "__init__.py":
                parts = path.parent.relative_to(source_root).parts
            else:
                parts = (*path.parent.relative_to(source_root).parts, path.stem)
            module_name = ".".join(parts)
            if not module_name:
                continue
            try:
                module = importlib.import_module(module_name)
            except Exception as exc:
                findings.append(
                    Finding(
                        "type",
                        path.relative_to(root).as_posix(),
                        1,
                        "T004",
                        f"module import failed: {exc}",
                    )
                )
                continue
            findings.extend(_resolve_module_hints(module, path.relative_to(root).as_posix()))
    finally:
        if sys.path and sys.path[0] == str(source_root):
            sys.path.pop(0)
    return findings


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--json", type=Path)
    args = parser.parse_args()
    root = args.root.resolve()
    files = iter_files(root)
    findings = [
        *format_gate(root, files),
        *static_gate(root, files),
        *type_gate(root, files),
    ]
    payload: dict[str, Any] = {
        "schema_version": "1.0",
        "root": str(root),
        "python": sys.version.split()[0],
        "platform": os.name,
        "files_checked": len(files),
        "python_files_checked": sum(path.suffix == ".py" for path in files),
        "gates": {
            name: {
                "status": "pass" if not any(item.gate == name for item in findings) else "fail",
                "finding_count": sum(item.gate == name for item in findings),
            }
            for name in ("format", "static", "type")
        },
        "limitations": [
            "The type gate verifies annotation completeness and runtime resolution; it does not "
            "perform whole-program type inference equivalent to Mypy or Pyright.",
            "Standard Black/Ruff/Mypy commands remain configured in pyproject.toml and should be "
            "run in ordinary development environments.",
        ],
        "findings": [asdict(item) for item in findings],
    }
    encoded = json.dumps(payload, indent=2, sort_keys=True) + "\n"
    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(encoded, encoding="utf-8")
    print(encoded, end="")
    return 1 if findings else 0


if __name__ == "__main__":
    raise SystemExit(main())

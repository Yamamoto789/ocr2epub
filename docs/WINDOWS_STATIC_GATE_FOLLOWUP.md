# Windows static-gate follow-up

**Date:** 2026-07-30

This follow-up is intentionally limited to the independent Windows acceptance findings. It does
not change PDF conversion, OCR selection, EPUB generation, or LLM-review behavior.

## Corrective changes

- `tools/quality_gate.py` now converts `IndentationError` and `tokenize.TokenError` locations to a
  positive `int` without assuming that `TokenError` exposes `lineno`.
- Top-level `tmp/` and `resource/` work directories are excluded by a bounded, auditable rule.
  Directories with the same names below source trees remain eligible for scanning.
- `tests/test_config_util.py` patches the standard-library `os.fsync` object directly instead of
  reaching through the non-exported `ocr2epub.util.os` module attribute.
- `tests/test_quality_gate.py` covers both bounded top-level exclusion and the no-`lineno`
  `TokenError` path.
- `tools/__init__.py` gives Mypy one canonical module name for `tools.quality_gate` when checking
  `src tests tools` together.
- `.gitignore` now records the same top-level `tmp/` and `resource/` work directories so repository
  tooling that respects Git ignores does not inspect generated third-party material.

## Executed sandbox gates

The raw commands, stdout, stderr, exit codes, versions, and machine-readable summary are stored in
`acceptance_evidence/windows-static-gate-fix-20260730/`.

- Custom quality gate: pass, 42 files and 30 Python files checked, zero findings.
- `compileall`: pass.
- `tabnanny`: pass.
- Ruff 0.16.0 check: pass.
- Ruff 0.16.0 format check: pass.
- Available Black artifact check: pass; its executable reports version
  `0.1.dev1+g423444251`.
- Available Mypy artifact check: pass; its executable reports version
  `2.2.0+dev.d67a13887480ac9a06523139167a4f772c5cb49f`.
- Full pytest suite: 37 passed in 6.91s, including the existing real-Tesseract
  integration test and the two new quality-gate regressions.

No full 1,232-page conversion was run for this static-gate follow-up.

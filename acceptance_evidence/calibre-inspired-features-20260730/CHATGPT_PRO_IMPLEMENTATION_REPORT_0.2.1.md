# ocr2epub 0.2.1 corrective implementation report

## Scope

This patch is a minimal correction to the 0.2.0 implementation. It does not redesign OCR,
profiles, automatic TOC, cleanup, debug capture, packaging, atomic output, or LLM boundaries.

The correction removes `role="doc-pagebreak"` from generated page XHTML. Official EPUBCheck 5.3.0
was reported by the user to reject that role at this location with RSC-005. This environment did not
contain an EPUBCheck executable or JAR, so that external validation result is not represented as an
execution performed here.

## Code and contract changes

- `src/ocr2epub/epub.py` emits one dedicated `epub:type="pagebreak"` marker per page with a stable
  unique `id` and non-empty `aria-label`. It emits no DPUB-ARIA role on that marker.
- `src/ocr2epub/checks.py` no longer requests or recommends `role="doc-pagebreak"`. The generated
  page contract requires exactly one EPUB pagebreak marker, a non-empty identifier, and a non-empty
  accessible label supplied by `aria-label` or `title`.
- `tests/test_extended_contract_accessibility.py` verifies the absent role, retained identifier and
  label, missing-id failure, missing-label failure, and acceptance of a title-only label.
- README, architecture, and design documentation state the same contract and no longer claim the
  removed role is conforming.
- Package version is 0.2.1.

## Tests actually executed here

Environment: Python 3.13.5 on Linux. Tesseract 5.5.0 was available to the existing integration tests.

```text
PYTHONPATH="src:." python -m pytest -ra
53 passed in 3.80s

PYTHONPATH="src:." python tools/quality_gate.py --root .
format: pass
static: pass
type: pass
findings: 0

python -m compileall -q src tests tools
exit 0
```

A deterministic production wheel was built twice with:

```text
SOURCE_DATE_EPOCH=946684800 python -m pip wheel . --no-deps --no-build-isolation
```

The two wheels were byte-identical. The delivered wheel is:

```text
ocr2epub-0.2.1-py3-none-any.whl
68077 bytes
SHA-256 58497439780A71688774EBE9355C7119175B404D164BE4A262CFAEEA6C84612C
```

The wheel was installed into an isolated target directory. Its CLI completed one embedded-text
conversion and one generated image-only force-OCR conversion. Both EPUBs passed the installed
internal checker with zero errors and zero warnings. Inspection of every generated page XHTML in
those smoke outputs confirmed:

- `epub:type="pagebreak"` was present;
- a pagebreak `aria-label` was present;
- `doc-pagebreak` was absent.

## Tools unavailable here

The following modules were not installed:

```text
python -m ruff --version   -> No module named ruff
python -m mypy --version   -> No module named mypy
python -m build --version  -> No module named build
```

Java 21 was present, but no `epubcheck` executable or EPUBCheck JAR was found. EPUBCheck therefore
remains unverified in this environment.

## Independent local evidence supplied by the user

The following results were supplied by the user and were not executed or independently verified in
this environment:

- a real 1,232-page PDF conversion passed the internal contract;
- after removing `role="doc-pagebreak"`, official EPUBCheck 5.3.0 reported 0 fatal, 0 error, and
  0 warning;
- on the second volume cover, Tesseract PSM 3 returned zero words, while a PSM 11 sparse-text retry
  recovered two coordinate words.

No automatic PSM fallback was added in this corrective patch because the requested scope was the
pagebreak conformance defect and delivery completeness. The reported PSM 11 observation remains a
useful future enhancement candidate for sparse covers, with tests required before adoption.

## Explicitly unverified

- the user's real PDF, Windows environment, reader applications, and language packs;
- official EPUBCheck execution in this container;
- Python 3.11 and 3.12;
- thousand-page performance after this patch, although the change does not affect the conversion
  pipeline or resource model;
- Git ancestry, because the supplied source archive contains no Git history.

No commit, push, pull request, deployment, database operation, private repository access, or real
user-data operation was performed. No calibre source, comments, strings, tests, or data were used.

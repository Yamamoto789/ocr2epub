"""Tests for the gold set and its runner. A small script stands in for the engine."""

from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from collections import Counter
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).parent))
import run

WRONG = {
    "id": "a",
    "category": "visual",
    "text": "會議己經結束",
    "offset": 2,
    "candidate": "已",
    "gold": "已",
    "gap": False,
}
CLEAN = {**WRONG, "id": "b", "text": "他自己來", "gold": "己"}
GAP = {
    "id": "c",
    "category": "missing",
    "text": "達成協",
    "offset": 3,
    "candidate": "議",
    "gold": "議",
    "gap": True,
}

# Fails unless the request follows the protocol, then runs the body of the test.
ENGINE = """#!{python} -B
import json, os, sys
assert sys.argv[1:] == ["--benchmark"]
request = sys.stdin.buffer.read()
assert request.endswith(b"\\n") and request.count(b"\\n") == 1
request = json.loads(request)
assert list(request) == ["cases"]
cases, mode = request["cases"], os.environ["OCR2EPUB_ACCEL"]
assert all(sorted(row) == ["candidate", "gap", "offset", "text"] for row in cases)
def reply(results, elapsed_ms=500, model=mode + "-model"):
    print(json.dumps(dict(results=results, elapsed_ms=elapsed_ms, model=model)))
{body}
"""


class GoldSet(unittest.TestCase):
    def setUp(self) -> None:
        self.rows = run.load(run.GOLD)

    def test_every_category_is_balanced(self) -> None:
        self.assertGreaterEqual(len(self.rows), 100)
        counts = Counter((row["category"], run.is_error(row)) for row in self.rows)
        for category in {row["category"] for row in self.rows}:
            self.assertEqual(counts[category, True], counts[category, False], category)

    def test_no_case_is_repeated(self) -> None:
        texts = Counter(row["text"] for row in self.rows)
        self.assertEqual([text for text, count in texts.items() if count > 1], [])

    def test_offsets_that_are_easy_to_get_wrong_are_covered(self) -> None:
        before = [row["text"][: row["offset"]] for row in self.rows]
        self.assertTrue(any(c > "\uffff" for text in before for c in text), "UTF-16 offsets")
        self.assertTrue(any("\n" in text for text in before), "skipped line breaks")
        gaps = [row for row in self.rows if row["gap"]]
        self.assertTrue(any(row["offset"] == 0 for row in gaps))
        self.assertTrue(any(row["offset"] == len(row["text"]) for row in gaps))


class Validation(unittest.TestCase):
    def test_accepts_good_rows(self) -> None:
        for row in (WRONG, CLEAN, GAP, {**GAP, "gold": ""}):
            run.check_row(row)

    def test_rejects_bad_rows(self) -> None:
        bad: dict[str, Any] = {
            "not an object": [],
            "extra field": {**WRONG, "note": ""},
            "missing field": {k: v for k, v in WRONG.items() if k != "gap"},
            "boolean offset": {**WRONG, "offset": True},
            "numeric gap": {**WRONG, "gap": 0},
            "blank id": {**WRONG, "id": " "},
            "negative offset": {**WRONG, "offset": -1},
            "offset at the end": {**WRONG, "offset": len(WRONG["text"])},
            "gap after the end": {**GAP, "offset": 4},
            "no candidate": {**WRONG, "candidate": "", "gold": "己"},
            "long candidate": {**WRONG, "candidate": "已經", "gold": "已經"},
            "same candidate": {**WRONG, "candidate": "己", "gold": "己"},
            "unrelated gold": {**WRONG, "gold": "巳"},
            "empty gold without a gap": {**WRONG, "gold": ""},
            "surrogate": {**WRONG, "text": "\ud842" + WRONG["text"], "offset": 3},
        }
        for name, row in bad.items():
            with self.subTest(name), self.assertRaises(ValueError):
                run.check_row(row)

    def test_offset_counts_scalars(self) -> None:
        row = {**WRONG, "text": "\U00020bb7己經", "offset": 1}
        run.check_row(row)
        self.assertEqual(run.observed(row), "己")

    def test_rejects_bad_answers(self) -> None:
        good = {"results": [True], "elapsed_ms": 1.5, "model": "m"}
        self.assertEqual(run.parse_answer(json.dumps(good), 1), good)
        for change in (
            {"results": [1]},
            {"results": []},
            {"results": None},
            {"elapsed_ms": -1},
            {"elapsed_ms": float("nan")},
            {"elapsed_ms": True},
            {"elapsed_ms": "1"},
            {"model": ""},
            {"model": None},
        ):
            with self.subTest(change), self.assertRaises(run.EngineError):
                run.parse_answer(json.dumps({**good, **change}), 1)
        with self.assertRaises(run.EngineError):
            run.parse_answer("loading\n[true]\n", 1)


class Scores(unittest.TestCase):
    def test_counts_and_ratios(self) -> None:
        rows = [WRONG, WRONG, WRONG, CLEAN, CLEAN]
        scores = run.score(rows, [True, True, False, True, False])
        self.assertEqual((scores["cases"], scores["errors"]), (5, 3))
        self.assertEqual(scores["true_positives"], 2)
        self.assertEqual(scores["false_positives"], 1)
        self.assertEqual(scores["false_negatives"], 1)
        for name in ("precision", "recall", "f1"):
            self.assertAlmostEqual(scores[name], 2 / 3)

    def test_undefined_ratios_are_not_zero(self) -> None:
        silent = run.score([WRONG, CLEAN], [False, False])
        self.assertEqual((silent["precision"], silent["recall"], silent["f1"]), (None, 0, 0))
        clean = run.score([CLEAN], [False])
        self.assertEqual((clean["precision"], clean["recall"], clean["f1"]), (None, None, None))


@unittest.skipIf(os.name == "nt", "the stand-in engine is a script with a shebang")
class Runner(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.gold = self.folder / "gold.jsonl"
        self.write(WRONG, CLEAN, GAP)

    def write(self, *rows: object) -> None:
        self.gold.write_text("".join(json.dumps(row) + "\n" for row in rows), "utf-8")

    def run_engine(self, body: str, *options: str) -> tuple[int, str, str]:
        engine = self.folder / "engine"
        engine.write_text(ENGINE.format(python=sys.executable, body=body), "utf-8")
        engine.chmod(0o755)
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            status = run.main([str(engine), "--gold", str(self.gold), *options])
        return status, out.getvalue(), err.getvalue()

    def test_reports_each_mode(self) -> None:
        body = 'print("loading"); reply([True, mode == "tiny4", False]); print("done")'
        status, out, err = self.run_engine(body, "--json")
        self.assertEqual((status, err), (0, ""))
        cpu, tiny4, tiny6 = json.loads(out)
        self.assertEqual([r["mode"] for r in (cpu, tiny4, tiny6)], ["cpu", "tiny4", "tiny6"])
        self.assertEqual(cpu["model"], "cpu-model")
        self.assertEqual(cpu["cases_per_second"], 6)
        self.assertGreater(cpu["wall_ms"], 0)
        self.assertEqual(cpu["categories"]["visual"]["f1"], 1)
        self.assertEqual(cpu["categories"]["missing"]["recall"], 0)
        self.assertEqual((cpu["false_positive_ids"], cpu["missed_ids"]), ([], ["c"]))
        self.assertEqual(tiny4["false_positive_ids"], ["b"])
        self.assertEqual(tiny4["overall"]["precision"], 0.5)

    def test_table_shows_undefined_values(self) -> None:
        status, out, _ = self.run_engine("reply([False] * 3, 0)", "--modes", "tiny6")
        self.assertEqual(status, 0)
        self.assertIn("tiny6  model=tiny6-model\n- cases/s", out)
        self.assertRegex(out, r"overall +3 +2 +0 +- +0\.0% +0\.0%")

    def test_a_failing_mode_keeps_the_others(self) -> None:
        body = 'if mode == "cpu": sys.exit("no model")\nreply([True, False, True])'
        status, out, err = self.run_engine(body, "--modes", "cpu,tiny4", "--json")
        self.assertEqual(status, 1)
        self.assertEqual(err, "cpu: exit status 1: no model\n")
        self.assertEqual([r["mode"] for r in json.loads(out)], ["tiny4"])

    def test_reports_a_slow_or_absent_engine(self) -> None:
        body = "import time; time.sleep(30)"
        status, _, err = self.run_engine(body, "--modes", "cpu", "--timeout", "0.2")
        self.assertEqual((status, err), (1, "cpu: no answer within 0.2 s\n"))
        with self.assertRaisesRegex(run.EngineError, "cannot start"):
            run.ask(self.folder / "absent", "cpu", [WRONG], 1)

    def test_rejects_bad_input_before_running(self) -> None:
        for modes in ("", "tiny", "cpu,cpu"):
            with self.subTest(modes), self.assertRaises(SystemExit):
                self.run_engine("", "--modes", modes)
        self.write(WRONG, WRONG)
        with self.assertRaisesRegex(ValueError, r"gold\.jsonl:2: duplicate id a"):
            run.load(self.gold)
        err = io.StringIO()
        with contextlib.redirect_stderr(err), self.assertRaises(SystemExit) as caught:
            run.main(["engine", "--gold", str(self.gold)])
        self.assertEqual(caught.exception.code, 2)
        self.assertIn("duplicate id a", err.getvalue())


if __name__ == "__main__":
    unittest.main()

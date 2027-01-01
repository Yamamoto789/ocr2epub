import unittest
from transcripts import digest, distance, score


class TranscriptTest(unittest.TestCase):
    def setUp(self):
        self.pages = [[1, "🌱天\n氣晴期，甲"]]
        self.ref = {"textHash": digest(self.pages), "spans": [
            {"page": 1, "start": 0, "end": 5, "gold": "🌱天氣晴"},
            {"page": 1, "start": 5, "end": 6, "gold": "朗"}]}
        self.audit = {"textHash": digest(self.pages), "applied": 1,
                      "correctedTextHash": digest([[1, "🌱天\n氣晴朗，甲"]]),
                      "edits": [{"page": 1, "start": 5, "end": 6,
                                 "original": "期", "candidate": "朗"}]}

    def test_frozen_unicode_offsets_and_edit_distance(self):
        result = score(self.pages, self.audit, self.ref)
        self.assertEqual((result["characters"], result["errorsBefore"], result["errorsAfter"]), (5, 1, 0))
        self.assertEqual(result["wrongEditRate"], 0)
        self.assertEqual(result["missedRate"], 0)
        self.assertEqual(distance("今天天氣", "今天天氣！"), 1)
        self.assertEqual(distance("甲乙", "乙甲"), 2)
        self.assertEqual(distance("句", ""), 1)

    def test_wrong_and_missing_corrections(self):
        self.ref["spans"][1]["gold"] = "期"
        self.assertEqual(score(self.pages, self.audit, self.ref)["wrongEditRate"], 1)
        self.audit.update(applied=0, edits=[])
        self.assertIsNone(score(self.pages, self.audit, self.ref)["wrongEditRate"])
        self.ref["spans"][1]["gold"] = "朗"
        self.assertEqual(score(self.pages, self.audit, self.ref)["missedRate"], 1)

    def test_incompatible_inputs_do_not_produce_metrics(self):
        for key, value in [("textHash", ""), ("applied", 2), ("correctedTextHash", "bad"),
                           ("edits", self.audit["edits"] * 2)]:
            with self.assertRaises(ValueError):
                score(self.pages, {**self.audit, key: value}, self.ref)
        self.ref["spans"].append(self.ref["spans"][0])
        with self.assertRaises(ValueError):
            score(self.pages, self.audit, self.ref)


if __name__ == "__main__":
    unittest.main()

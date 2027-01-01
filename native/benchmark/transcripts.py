"""Evaluate fixed, independently transcribed spans against the original and correction audit."""
import argparse
import hashlib
import json
from pathlib import Path


def digest(pages):
    data = json.dumps(pages, ensure_ascii=False, separators=(",", ":")).encode()
    return hashlib.sha256(data).hexdigest()


def distance(a, b):
    """Unit-cost Levenshtein distance over Unicode scalar values."""
    if len(a) < len(b):
        a, b = b, a
    row = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        nxt = [i]
        for j, y in enumerate(b, 1):
            nxt.append(min(row[j] + 1, nxt[-1] + 1, row[j - 1] + (x != y)))
        row = nxt
    return row[-1]


def compact(s):
    return "".join(s.split())


def score(pages, audit, reference):
    """Freeze the same offsets for both editions. Never search for a better match after editing."""
    if digest(pages) != reference["textHash"] or reference["textHash"] != audit["textHash"]:
        raise ValueError("different source text")
    original = dict(pages)
    if len(original) != len(pages):
        raise ValueError("duplicate page")
    corrected = {p: list(text) for p, text in pages}
    changes = set()
    for edit in audit["edits"]:
        p, i, c = edit["page"], edit["start"], edit["candidate"]
        if (p not in original or not 0 <= i < len(original[p]) or edit["end"] != i + 1
                or original[p][i] != edit["original"] or not isinstance(c, str)
                or len(c) != 1 or c == edit["original"] or (p, i) in changes):
            raise ValueError("invalid substitution")
        corrected[p][i] = c
        changes.add((p, i))
    if len(changes) != audit["applied"]:
        raise ValueError("incorrect audit count")
    if changes and digest([[p, "".join(corrected[p])] for p, _ in pages]) != audit["correctedTextHash"]:
        raise ValueError("different corrected text")

    covered = set()
    total = before = after = fixes = attempts = wrong = 0
    for item in reference["spans"]:
        p, a, b = item["page"], item["start"], item["end"]
        gold = compact(item["gold"])
        if p not in original or not 0 <= a < b <= len(original[p]) or not gold:
            raise ValueError("invalid reference")
        positions = {(p, i) for i in range(a, b)}
        if positions & covered:
            raise ValueError("overlapping spans")
        covered.update(positions)
        total += len(gold)
        before += distance(compact(original[p][a:b]), gold)
        after += distance(compact("".join(corrected[p][a:b])), gold)
        # Only independently labelled one-to-one substitutions have an
        # unambiguous per-edit verdict, including in repeated passages.
        if b == a + 1 and len(gold) == 1:
            wrong += int(original[p][a] != gold)
            if positions & changes:
                attempts += 1
                fixes += int(corrected[p][a] == gold)
    if total == 0:
        raise ValueError("empty reference")
    return dict(spans=len(reference["spans"]), characters=total, errorsBefore=before,
                errorsAfter=after, cerBefore=before / total, cerAfter=after / total,
                labelledSubstitutions=attempts, correctSubstitutions=fixes,
                labelledErrors=wrong, missedRate=(wrong - fixes) / wrong if wrong else None,
                wrongEditRate=(attempts - fixes) / attempts if attempts else None,
                outOfScopeEdits=len(changes - covered))


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("folder", type=Path)
    cli.add_argument("reference", type=Path)
    args = cli.parse_args()
    print(json.dumps(score(*(json.loads(f.read_bytes()) for f in
                             (args.folder / "pages.json", args.folder / "corrections.json",
                              args.reference))), indent=2))

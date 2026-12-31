# ruff: noqa: RUF001
"""Synthetic tests for the proofreading comparison. No sample here comes from a real book."""

from __future__ import annotations

import random
import time
from dataclasses import FrozenInstanceError, fields

import pytest

from ocr2epub import proof_diff
from ocr2epub.proof_diff import Difference, compare

KINDS = {"replace", "missing", "extra", "punctuation"}


def changes(primary: str, other: str) -> list[tuple[str, str, str]]:
    return [
        (item.kind, primary[item.start : item.end], other[item.other_start : item.other_end])
        for item in checked(primary, other)
    ]


def checked(primary: str, other: str) -> list[Difference]:
    """Compare, then prove the ranges are usable and that nothing outside them differs."""
    found = compare(primary, other)
    position = other_position = 0
    for item in found:
        assert item.kind in KINDS
        assert position <= item.start <= item.end <= len(primary)
        assert other_position <= item.other_start <= item.other_end <= len(other)
        left = primary[item.start : item.end]
        right = other[item.other_start : item.other_end]
        assert left or right
        assert left == left.strip() and right == right.strip()
        assert item.kind != "missing" or (not left and right)
        assert item.kind != "extra" or (left and not right)
        assert item.kind != "replace" or (left and right)
        assert visible(primary[position : item.start]) == visible(
            other[other_position : item.other_start]
        )
        position, other_position = item.end, item.other_end
    assert visible(primary[position:]) == visible(other[other_position:])
    # Callers key differences by their primary range, so no two may share one.
    assert len({(item.start, item.end) for item in found}) == len(found)
    return found


def visible(text: str) -> list[str]:
    return proof_diff._tokenize(text).keys


def test_difference_is_a_frozen_record_with_only_the_agreed_fields() -> None:
    item = Difference(1, 2, 3, 4, "replace")
    assert [field.name for field in fields(item)] == [
        "start",
        "end",
        "other_start",
        "other_end",
        "kind",
    ]
    with pytest.raises(FrozenInstanceError):
        item.start = 0  # type: ignore[misc]


@pytest.mark.parametrize(
    ("primary", "other"),
    [
        ("", ""),
        (" \n\u3000", "\t"),
        ("山路很長", "山路很長"),
        ("山路\n很長", "山 路很\u3000長\n"),
        ("山路\u200b很長", "\ufeff山路很長"),
        ("好,走!(真的?)", "好，走！（真的？）"),
        ("山。「水」、", "山｡｢水｣､"),
        ("占30%", "占30％"),
        ("cafe\u0301", "caf\u00e9"),
    ],
)
def test_layout_and_width_of_punctuation_are_ignored(primary: str, other: str) -> None:
    assert checked(primary, other) == []


@pytest.mark.parametrize(
    ("primary", "other", "expected"),
    [
        ("小明往北走", "小朋往北走", ("replace", "明", "朋")),
        ("民國87年", "民國81年", ("replace", "7", "1")),
        ("第１章", "第1章", ("replace", "１", "1")),
        ("台北", "臺北", ("replace", "台", "臺")),
        ("裏面", "裡面", ("replace", "裏", "裡")),
        ("Ana Lee", "Ana Lea", ("replace", "e", "a")),
        ("abc", "Abc", ("replace", "a", "A")),
        ("\uf900", "\u8c48", ("replace", "\uf900", "\u8c48")),
        ("葛\U000e0100", "葛", ("replace", "葛\U000e0100", "葛")),
        ("雙木成林", "雙木成木木", ("replace", "林", "木木")),
        ("\U00020bb7野家", "吉野家", ("replace", "\U00020bb7", "吉")),
    ],
)
def test_real_character_differences_are_kept(
    primary: str, other: str, expected: tuple[str, str, str]
) -> None:
    assert changes(primary, other) == [expected]


@pytest.mark.parametrize(
    ("primary", "other", "expected"),
    [
        ("好，走", "好。走", ("punctuation", "，", "。")),
        ("好，走", "好走", ("punctuation", "，", "")),
        ("好走", "好，走", ("punctuation", "", "，")),
        ("他想……", "他想…", ("punctuation", "…", "")),
        ("「好」", "“好」", ("punctuation", "「", "“")),
        ("山⋯水", "山…水", ("punctuation", "⋯", "…")),
        ("3.14", "3,14", ("punctuation", ".", ",")),
    ],
)
def test_punctuation_only_differences(
    primary: str, other: str, expected: tuple[str, str, str]
) -> None:
    assert changes(primary, other) == [expected]


@pytest.mark.parametrize(
    ("primary", "other", "expected"),
    [
        ("長3.14尺", "長314尺", ("extra", ".", "")),
        ("長314尺", "長3.14尺", ("missing", "", ".")),
        ("10-12頁", "1012頁", ("extra", "-", "")),
        ("占30％", "占30", ("extra", "％", "")),
    ],
)
def test_punctuation_that_changes_a_number_is_content(
    primary: str, other: str, expected: tuple[str, str, str]
) -> None:
    assert changes(primary, other) == [expected]


def test_neighbouring_characters_and_punctuation_are_reported_separately() -> None:
    assert changes("天，地", "夫。池") == [
        ("replace", "天", "夫"),
        ("punctuation", "，", "。"),
        ("replace", "地", "池"),
    ]


def test_two_single_character_errors_are_not_blurred_together() -> None:
    assert changes("甲乙丙丁戊己庚", "甲丙丁戊辛己庚") == [
        ("extra", "乙", ""),
        ("missing", "", "辛"),
    ]


def test_empty_ranges_have_defined_positions() -> None:
    assert compare("", " 山水 ") == [Difference(0, 0, 1, 3, "missing")]
    assert compare(" 山水 ", "") == [Difference(1, 3, 0, 0, "extra")]
    assert compare("山\n水", "山\n河\n水") == [Difference(1, 1, 2, 3, "missing")]
    assert compare("山水", "山水\n河") == [Difference(2, 2, 3, 4, "missing")]
    assert compare("水", "山水") == [Difference(0, 0, 0, 1, "missing")]


def test_ranges_use_original_offsets_across_ignored_characters() -> None:
    primary = " 山\u200b 路\n\n很  長\u3000"
    other = "山路，很\u3000短"
    assert compare(primary, other) == [
        Difference(5, 5, 2, 3, "punctuation"),
        Difference(10, 11, 5, 6, "replace"),
    ]


LINES = [
    "清晨的渡口沒有一個人。",
    "船夫把繩子繞了三圈。",
    "遠處的燈塔還亮著。",
    "他數了數，一共有27隻水鳥。",
    "風從河面吹過來。",
]


@pytest.mark.parametrize("index", range(len(LINES)))
def test_a_missing_line_is_one_whole_difference(index: int) -> None:
    full = "\n".join(LINES)
    short = "\n".join(LINES[:index] + LINES[index + 1 :])
    assert changes(short, full) == [("missing", "", LINES[index])]
    assert changes(full, short) == [("extra", LINES[index], "")]


def test_a_missing_line_beside_a_wrong_character_stays_separate() -> None:
    primary = "渡口只有一個人\n風從河面吹過來"
    other = "渡口只有一個入\n船夫把繩子繞了三圈\n風從河面吹過來"
    assert changes(primary, other) == [
        ("replace", "人", "入"),
        ("missing", "", "船夫把繩子繞了三圈"),
    ]


def test_repeated_text() -> None:
    line = "一步一步，再一步。"
    assert changes("\n".join([line] * 3), "\n".join([line] * 4)) == [("missing", "", line)]
    assert changes("慢慢慢走", "慢慢走") == [("extra", "慢", "")]
    assert changes("慢慢走走", "慢慢慢走") == [("replace", "走", "慢")]


def test_omission_containing_text_repeated_from_its_surroundings_is_one_gap() -> None:
    page = synthetic_page(random.Random(5), 1500)
    repeated = "渡口沒有一個人在等船"
    omitted = "先生說過" + repeated + "後來又忘了"
    primary = "壹" + page[:700] + repeated + page[700:] + "貳"
    other = "參" + page[:700] + repeated + omitted + page[700:] + "肆"
    kinds = [item.kind for item in checked(primary, other)]
    assert kinds == ["replace", "missing", "replace"]


def synthetic_page(rng: random.Random, length: int) -> str:
    """Random common-block ideographs with punctuation and digits; not meaningful text."""
    pieces: list[str] = []
    while len(pieces) < length:
        pieces += [chr(0x4E00 + int(rng.paretovariate(0.6)) % 4000) for _ in range(12)]
        pieces.append(rng.choice("，。、；！？\n1234567890"))
    return "".join(pieces[:length])


def with_noise(rng: random.Random, text: str, rate: float) -> str:
    result: list[str] = []
    for character in text:
        chance = rng.random() / rate
        if chance < 0.6:
            result.append(chr(0x4E00 + rng.randrange(4000)))
        elif chance < 0.8:
            continue
        else:
            result.append(character + (rng.choice("他，9 ") if chance < 1 else ""))
    return "".join(result)


def test_known_edits_on_a_long_page_are_located_exactly() -> None:
    page = "".join(chr(0x4E00 + index) for index in range(4000))
    other = page[:500] + "鿕" + page[501:1500] + page[1501:2500] + "，" + page[2500:3000]
    other += page[3060:]
    assert compare(page, other) == [
        Difference(500, 501, 500, 501, "replace"),
        Difference(1500, 1501, 1500, 1500, "extra"),
        Difference(2500, 2500, 2499, 2500, "punctuation"),
        Difference(3000, 3060, 3000, 3000, "extra"),
    ]


@pytest.mark.parametrize("alphabet", ["甲乙", "甲乙，。1 \n", "ab\u0301.,１1\u200b\u3000，"])
@pytest.mark.parametrize("small_limits", [False, True])
def test_random_texts_never_hide_a_difference(
    alphabet: str, small_limits: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    if small_limits:
        # Send short texts through the paths otherwise reserved for very long pages.
        monkeypatch.setattr(proof_diff, "_EXACT_CELLS", 12)
        monkeypatch.setattr(proof_diff, "_TABLE_BITS", 40)
    rng = random.Random(20)
    for _ in range(1500):
        primary = "".join(rng.choices(alphabet, k=rng.randrange(25)))
        other = "".join(rng.choices(alphabet, k=rng.randrange(25)))
        checked(primary, other)
        assert checked(primary, primary) == []


@pytest.mark.parametrize("table_bits", [1, 60, 1 << 29])
def test_common_runs_are_a_longest_common_subsequence(
    table_bits: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(proof_diff, "_TABLE_BITS", table_bits)
    rng = random.Random(21)
    for _ in range(400):
        a = rng.choices("甲乙丙", k=rng.randrange(20))
        b = rng.choices("甲乙丙", k=rng.randrange(20))
        runs = proof_diff._common_runs(a, b)
        i = j = 0
        for run_i, run_j, length in runs:
            assert run_i >= i and run_j >= j
            assert a[run_i : run_i + length] == b[run_j : run_j + length]
            i, j = run_i + length, run_j + length
        lengths = [0] * (len(b) + 1)
        for key in a:
            previous = lengths[:]
            for column, candidate in enumerate(b, 1):
                lengths[column] = (
                    previous[column - 1] + 1
                    if key == candidate
                    else max(previous[column], lengths[column - 1])
                )
        assert sum(length for _, _, length in runs) == lengths[-1]


def test_long_pages_stay_fast() -> None:
    rng = random.Random(22)
    page = synthetic_page(rng, 8000)
    separated = [synthetic_page(rng, 390) for _ in range(40)]
    landmarks = ["".join(chr(0x3400 + 8 * n + k) for k in range(8)) for n in range(20)]
    pairs = [
        (page, with_noise(rng, page, 0.1)),
        (page, with_noise(rng, page, 0.5)),
        (page, synthetic_page(rng, 8000)),
        ("甲" * 8000, "甲" * 6000),
        ("甲乙" * 4000, "乙甲丙" * 2600),
        ("甲" * 8000, "乙" * 8000),
        ("".join(rng.choices("甲乙", k=8000)), "".join(rng.choices("甲乙", k=8000))),
        (
            "".join(a + b for a, b in zip(separated[:20], landmarks, strict=True)),
            "".join(a + b for a, b in zip(separated[20:], landmarks, strict=True)),
        ),
    ]
    for primary, other in pairs:
        started = time.perf_counter()
        checked(primary, other)
        # Normally well under one second; the wide margin only catches runaway growth.
        assert time.perf_counter() - started < 20

"""Character alignment between two transcripts of the same page, for proofreading.

The comparison only reports where two readings disagree. It never decides which reading is
right and never returns altered text.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from functools import lru_cache
from itertools import accumulate

# Invisible formatting characters that carry no glyph: soft hyphen, zero-width space, joiners,
# directional marks, word joiner and byte order mark.
_INVISIBLE = frozenset("\u00ad\u200b\u200c\u200d\u200e\u200f\u2060\ufeff")
_LINE_BREAKS = frozenset("\n\r\v\f\x1c\x1d\x1e\x85\u2028\u2029")
# Unicode files these as symbols, but in running text they are dashes, ellipses, rules or quotes.
_PUNCTUATION_SYMBOLS = frozenset("~|`\u00b4\u2500\u2501\u2502\u2503\u22ee\u22ef")
# Unicode files these as punctuation, but losing one changes a value or a name.
_CONTENT_PUNCTUATION = frozenset("%&@#\u2030\u2031")

# Boundary quality, used only to choose between otherwise equivalent gap positions.
_EDGE_LINE = 3
_EDGE_CLAUSE = 2
_EDGE_SPACE = 1

# Affine-gap costs. One substitution costs as much as extending a gap on both sides, so a gap is
# opened only when that realigns several following characters.
_SUBSTITUTE = 16
_SUBSTITUTE_CLASS = 24
_GAP_OPEN = 22
_GAP_EXTEND = 8
_UNREACHABLE = 1 << 60

# Largest region (tokens x tokens) aligned exactly; larger ones are first cut at shared runs.
_EXACT_CELLS = 160_000
_ANCHOR_LENGTHS = (8, 4, 3)
# Bits kept for one bit-parallel table (about 64 MiB); larger inputs are halved first.
_TABLE_BITS = 1 << 29
# A gap this long is an omission of its own, even right beside a substitution.
_LONG_GAP = 8

# Half-open token ranges: (left start, left end, right start, right end).
_Span = tuple[int, int, int, int]
# Matching tokens: (left start, right start, length).
_Run = tuple[int, int, int]


@dataclass(frozen=True, slots=True)
class Difference:
    """One disagreement, as half-open ranges into the two original strings.

    ``kind`` is ``"replace"``, ``"missing"`` (absent from the primary text, ``start == end``),
    ``"extra"`` (absent from the other text, ``other_start == other_end``) or ``"punctuation"``
    (only punctuation differs; either range may be empty).
    """

    start: int
    end: int
    other_start: int
    other_end: int
    kind: str


@dataclass(frozen=True, slots=True)
class _Tokens:
    """Visible characters of one text, each with its range in the original string."""

    keys: list[str]
    starts: list[int]
    ends: list[int]
    punctuation: list[bool]
    edges: list[int]  # quality of the boundary before each token, plus one for the end

    def span(self, first: int, last: int) -> tuple[int, int]:
        if first < last:
            return self.starts[first], self.ends[last - 1]
        position = self.ends[first - 1] if first else 0
        return position, position


def compare(primary: str, other: str) -> list[Difference]:
    """Return the differences between two readings of a page, in reading order.

    Whitespace, invisible formatting characters and the full-width or half-width form of
    punctuation are ignored. Everything else, including digit width and variant ideographs, is
    compared as written. Ranges index the original strings, never overlap, and start and end on
    visible characters; an empty range sits right after the preceding visible character.
    """
    if primary == other:
        return []
    left = _tokenize(primary)
    right = _tokenize(other)
    spans = _settle_gaps(_align(left, right), left, right)
    return [
        _difference(span, punctuation, left, right)
        for span, punctuation in _group(spans, left, right)
    ]


@lru_cache(maxsize=8192)
def _classify(character: str) -> tuple[str, bool, bool]:
    """Return the comparison key, whether it is punctuation, and whether it is a mark."""
    category = unicodedata.category(character)
    key = character
    if category[0] in "PS":
        form, _, code = unicodedata.decomposition(character).partition(" ")
        if form in {"<wide>", "<narrow>"}:
            key = chr(int(code, 16))
            category = unicodedata.category(key)
    punctuation = key in _PUNCTUATION_SYMBOLS or (
        category[0] == "P" and key not in _CONTENT_PUNCTUATION
    )
    return key, punctuation, category[0] == "M"


def _compose(cluster: str) -> str:
    # NFC would also replace compatibility ideographs, whose glyphs may really differ.
    base = cluster[0]
    return unicodedata.normalize("NFC", cluster) if _is_stable(base) else cluster


def _is_stable(character: str) -> bool:
    return unicodedata.normalize("NFC", character) == character


def _tokenize(text: str) -> _Tokens:
    tokens = _Tokens([], [], [], [], [])
    edge = _EDGE_LINE
    clusters: list[int] = []
    for index, character in enumerate(text):
        if character in _INVISIBLE:
            continue
        if character.isspace():
            edge = max(edge, _EDGE_LINE if character in _LINE_BREAKS else _EDGE_SPACE)
            continue
        key, punctuation, mark = _classify(character)
        if mark and tokens.ends and tokens.ends[-1] == index:
            tokens.ends[-1] = index + 1
            if not clusters or clusters[-1] != len(tokens.keys) - 1:
                clusters.append(len(tokens.keys) - 1)
            continue
        tokens.keys.append(key)
        tokens.starts.append(index)
        tokens.ends.append(index + 1)
        tokens.punctuation.append(punctuation)
        tokens.edges.append(edge)
        closes = punctuation and unicodedata.category(key) not in {"Ps", "Pi"}
        edge = _EDGE_CLAUSE if closes else 0
    tokens.edges.append(_EDGE_LINE)
    for token in clusters:
        tokens.keys[token] = _compose(text[tokens.starts[token] : tokens.ends[token]])
    return tokens


def _align(left: _Tokens, right: _Tokens) -> list[_Span]:
    """Return ordered non-matching spans; the tokens between them are equal pairwise."""
    a, b = left.keys, right.keys
    shortest = min(len(a), len(b))
    prefix = 0
    while prefix < shortest and a[prefix] == b[prefix]:
        prefix += 1
    suffix = 0
    while suffix < shortest - prefix and a[-1 - suffix] == b[-1 - suffix]:
        suffix += 1

    regions: list[_Span] = [(prefix, len(a) - suffix, prefix, len(b) - suffix)]
    if _cells(regions[0]) > _EXACT_CELLS:
        a_end, b_end = len(a) - suffix, len(b) - suffix
        runs = [
            (prefix + i, prefix + j, length)
            for i, j, length in _common_runs(a[prefix:a_end], b[prefix:b_end])
        ]
        for minimum in _ANCHOR_LENGTHS:
            regions = [
                piece
                for region in regions
                for piece in (
                    _cut(region, runs, minimum) if _cells(region) > _EXACT_CELLS else [region]
                )
            ]

    spans: list[_Span] = []
    for region in regions:
        if 0 < _cells(region) <= _EXACT_CELLS:
            spans.extend(_align_exactly(region, left, right))
        elif region[0] < region[1] or region[2] < region[3]:
            # One side is empty, or the two sides share nothing worth aligning.
            spans.append(region)
    return spans


def _cells(span: _Span) -> int:
    return (span[1] - span[0]) * (span[3] - span[2])


def _cut(region: _Span, runs: list[_Run], minimum: int) -> list[_Span]:
    i, i_end, j, j_end = region
    pieces: list[_Span] = []
    for run_i, run_j, length in runs:
        inside = i <= run_i and run_i + length <= i_end and j <= run_j and run_j + length <= j_end
        if length >= minimum and inside:
            pieces.append((i, run_i, j, run_j))
            i, j = run_i + length, run_j + length
    pieces.append((i, i_end, j, j_end))
    return pieces


def _common_runs(a: Sequence[str], b: Sequence[str]) -> list[_Run]:
    """Return the runs of one longest common subsequence.

    The row update is bit-parallel, so the cost depends on the lengths alone and repetitive or
    unrelated pages are no slower than similar ones.
    """
    if not a or not b:
        return []
    if len(a) > 1 and len(a) * len(b) > _TABLE_BITS:
        middle = len(a) // 2
        head = _prefix_scores(a[:middle], b)
        tail = _prefix_scores(a[middle:][::-1], b[::-1])
        totals = [score + rest for score, rest in zip(head, reversed(tail), strict=True)]
        cut = totals.index(max(totals))
        later = _common_runs(a[middle:], b[cut:])
        return _common_runs(a[:middle], b[:cut]) + [
            (i + middle, j + cut, length) for i, j, length in later
        ]

    rows = _subsequence_rows(a, b, keep=True)
    runs: list[_Run] = []
    i, j = len(a), len(b)
    while i and j:
        if a[i - 1] == b[j - 1]:
            length = 1
            while length < min(i, j) and a[i - length - 1] == b[j - length - 1]:
                length += 1
            i -= length
            j -= length
            runs.append((i, j, length))
        elif rows[i - 1] >> (j - 1) & 1:
            j -= 1
        else:
            i -= 1
    runs.reverse()
    return runs


def _prefix_scores(a: Sequence[str], b: Sequence[str]) -> list[int]:
    """Return the common subsequence length of ``a`` with every prefix of ``b``."""
    row = _subsequence_rows(a, b, keep=False)[-1]
    bits = format(row, f"0{len(b)}b")
    return list(accumulate((bit == "0" for bit in reversed(bits)), initial=0))


def _subsequence_rows(a: Sequence[str], b: Sequence[str], *, keep: bool) -> list[int]:
    """Return table rows; a clear bit ``j`` means the length grows at column ``j``."""
    positions: dict[str, int] = {}
    for j, key in enumerate(b):
        positions[key] = positions.get(key, 0) | 1 << j
    mask = (1 << len(b)) - 1
    row = mask
    rows: list[int] = []
    for key in a:
        matched = row & positions.get(key, 0)
        row = ((row + matched) | (row - matched)) & mask
        if keep:
            rows.append(row)
    return rows if keep else [row]


def _align_exactly(region: _Span, left: _Tokens, right: _Tokens) -> list[_Span]:
    """Align one region with affine gaps, preferring gaps that cover whole lines or clauses."""
    top, bottom, first, last = region
    a, b = left.keys[top:bottom], right.keys[first:last]
    b_punctuation = right.punctuation[first:last]
    a_edges, b_edges = left.edges[top : bottom + 1], right.edges[first : last + 1]
    width = len(b)
    start_cost = _GAP_OPEN + _GAP_EXTEND

    # Trace flags: 1 = arrive by a right-only gap, 2 = by a left-only gap,
    # 4 and 8 = that gap continues from the previous column or row.
    costs = [0]
    costs += [_GAP_OPEN - b_edges[0] + _GAP_EXTEND * j - b_edges[j] for j in range(1, width + 1)]
    vertical = [_UNREACHABLE] * (width + 1)
    trace: list[bytearray] = []
    for i, key in enumerate(a, 1):
        flags = bytearray(width + 1)
        is_punctuation = left.punctuation[top + i - 1]
        row_start = start_cost - a_edges[i - 1]
        row_edge = a_edges[i]
        diagonal = costs[0]
        cost = _GAP_OPEN - a_edges[0] + _GAP_EXTEND * i - row_edge
        costs[0] = cost
        horizontal = _UNREACHABLE
        for j in range(1, width + 1):
            above = costs[j]
            flag = 0
            horizontal += _GAP_EXTEND
            opened = cost + start_cost - b_edges[j - 1]
            if horizontal <= opened:
                flag = 4
            else:
                horizontal = opened
            down = vertical[j] + _GAP_EXTEND
            opened = above + row_start
            if down <= opened:
                flag |= 8
            else:
                down = opened
            vertical[j] = down

            if key == b[j - 1]:
                cost = diagonal
            elif is_punctuation == b_punctuation[j - 1]:
                cost = diagonal + _SUBSTITUTE
            else:
                cost = diagonal + _SUBSTITUTE_CLASS
            arrival = 0
            if horizontal - b_edges[j] < cost:
                cost = horizontal - b_edges[j]
                arrival = 1
            if down - row_edge < cost:
                cost = down - row_edge
                arrival = 2
            flags[j] = flag | arrival
            costs[j] = cost
            diagonal = above
        trace.append(flags)

    spans: list[_Span] = []
    i, j = len(a), width
    while i and j:
        arrival = trace[i - 1][j] & 3
        i_end, j_end = i, j
        if arrival == 0:
            i -= 1
            j -= 1
            if a[i] == b[j]:
                continue
        elif arrival == 1:
            while trace[i - 1][j] & 4:
                j -= 1
            j -= 1
        else:
            while trace[i - 1][j] & 8:
                i -= 1
            i -= 1
        spans.append((top + i, top + i_end, first + j, first + j_end))
    if i or j:
        spans.append((top, top + i, first, first + j))
    spans.reverse()
    return spans


def _settle_gaps(spans: list[_Span], left: _Tokens, right: _Tokens) -> list[_Span]:
    """Join gaps split by a coincidental match and move each to its most natural position."""
    joined: list[_Span] = []
    for span in spans:
        while joined and (merged := _join(joined[-1], span, left.keys, right.keys)):
            joined.pop()
            span = merged
        joined.append(span)

    settled: list[_Span] = []
    for index, span in enumerate(joined):
        before = settled[-1] if settled else None
        after = joined[index + 1] if index + 1 < len(joined) else None
        settled.append(_slide(span, before, after, left, right))
    return settled


def _join(one: _Span, two: _Span, a: list[str], b: list[str]) -> _Span | None:
    run = two[0] - one[1]
    if one[0] == one[1] and two[0] == two[1]:
        if b[one[2] : one[2] + run] == b[one[3] : two[2]]:
            return two[0], two[1], one[2] + run, two[3]
        if b[two[3] - run : two[3]] == b[one[3] : two[2]]:
            return one[0], one[1], one[2], two[3] - run
    elif one[2] == one[3] and two[2] == two[3]:
        if a[one[0] : one[0] + run] == a[one[1] : two[0]]:
            return one[0] + run, two[1], two[2], two[3]
        if a[two[1] - run : two[1]] == a[one[1] : two[0]]:
            return one[0], two[1] - run, one[2], one[3]
    return None


def _slide(
    span: _Span, before: _Span | None, after: _Span | None, left: _Tokens, right: _Tokens
) -> _Span:
    """Shift a gap across equal tokens to the boundary that best fits lines and clauses."""
    i, i_end, j, j_end = span
    if i < i_end and j < j_end:
        return span
    side, start, end = (right, j, j_end) if i == i_end else (left, i, i_end)
    keys, edges = side.keys, side.edges
    # Stop one token short of a neighbour so that separate differences stay separate.
    backward = max(0, i - before[1] - 1) if before else min(i, j)
    if after:
        forward = max(0, after[0] - i_end - 1)
    else:
        forward = min(len(left.keys) - i_end, len(right.keys) - j_end)

    best = 0
    best_score = edges[start] + edges[end]
    for shift in range(1, backward + 1):
        if keys[start - shift] != keys[end - shift]:
            break
        score = edges[start - shift] + edges[end - shift]
        if score > best_score:
            best, best_score = -shift, score
    for shift in range(1, forward + 1):
        if keys[start + shift - 1] != keys[end + shift - 1]:
            break
        score = edges[start + shift] + edges[end + shift]
        if score >= best_score:
            best, best_score = shift, score
    return i + best, i_end + best, j + best, j_end + best


def _group(spans: list[_Span], left: _Tokens, right: _Tokens) -> list[tuple[_Span, bool]]:
    """Merge touching spans of one class; keep punctuation and long omissions separate."""
    groups: list[tuple[_Span, bool]] = []
    previous_long = False
    for span in spans:
        i, i_end, j, j_end = span
        punctuation = all(left.punctuation[i:i_end]) and all(right.punctuation[j:j_end])
        is_gap = i == i_end or j == j_end
        is_long = is_gap and not punctuation and i_end - i + j_end - j >= _LONG_GAP
        if groups and not is_long and not previous_long:
            last, last_punctuation = groups[-1]
            if last_punctuation == punctuation and last[1] == i and last[3] == j:
                groups[-1] = (last[0], i_end, last[2], j_end), punctuation
                continue
        groups.append((span, punctuation))
        previous_long = is_long
    return groups


def _difference(span: _Span, punctuation: bool, left: _Tokens, right: _Tokens) -> Difference:
    i, i_end, j, j_end = span
    start, end = left.span(i, i_end)
    other_start, other_end = right.span(j, j_end)
    if punctuation and not (
        (i == i_end and _inside_number(left, i)) or (j == j_end and _inside_number(right, j))
    ):
        kind = "punctuation"
    elif i == i_end:
        kind = "missing"
    elif j == j_end:
        kind = "extra"
    else:
        kind = "replace"
    return Difference(start, end, other_start, other_end, kind)


def _inside_number(tokens: _Tokens, index: int) -> bool:
    """Tell whether punctuation absent here would leave two digits run together."""
    return (
        0 < index < len(tokens.keys)
        and tokens.keys[index - 1].isdecimal()
        and tokens.keys[index].isdecimal()
    )

"""Canonical word keys and field predicates for verified search.

Boundaries are located in the unmodified unit before normalizing a whole word.
This preserves the address of a decomposed letter or expanding case fold.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
import re
import unicodedata
from typing import Iterator, Mapping


APOSTROPHES = str.maketrans({"’": "'", "‘": "'"})
ASCII_WORDS = re.compile(r"[A-Za-z0-9]+(?:['-][A-Za-z0-9]+)*")
_ASCII_PATTERNS = re.compile(r"[A-Za-z0-9*?]+(?:['-][A-Za-z0-9*?]+)*")
FIELDS = frozenset({"role", "kind", "bates", "collection", "date", "from", "to", "speaker"})
_BATES = re.compile(r"(.*?)([0-9]{1,64})\Z")
_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}\Z")


def canonical(value: str, sensitive: bool = False) -> str:
    if value.isascii():
        return value if sensitive else value.casefold()
    value = unicodedata.normalize("NFC", value).translate(APOSTROPHES)
    return value if sensitive else unicodedata.normalize("NFC", value.casefold())


def word_ranges(text: str, *, patterns=False, budget_check=None) -> Iterator[tuple[int, int]]:
    """Half-open character offsets. Only query tokens admit wildcard operators."""
    if text.isascii():
        expression = _ASCII_PATTERNS if patterns else ASCII_WORDS
        if budget_check is not None:
            budget_check()
        for ordinal, match in enumerate(expression.finditer(text)):
            if budget_check is not None and ordinal % 1024 == 0:
                budget_check()
            yield match.span()
        return
    start = None
    for index, char in enumerate(text):
        if budget_check is not None and index % 4096 == 0:
            budget_check()
        if char.isalnum() or (patterns and char in "*?"):
            if start is None:
                start = index
        elif start is not None:
            if unicodedata.category(char).startswith("M"):
                continue
            if char in "'’‘-" and index + 1 < len(text):
                if text[index + 1].isalnum() or (patterns and text[index + 1] in "*?"):
                    continue
            yield start, index
            start = None
    if start is not None:
        yield start, len(text)


def words(text: str, sensitive: bool = False, *, patterns=False, budget_check=None) -> tuple[str, ...]:
    return tuple(canonical(text[i:j], sensitive)
                 for i, j in word_ranges(text, patterns=patterns, budget_check=budget_check))


def glob(pattern: str, value: str) -> bool:
    """Match a single canonical word or field. No regular expression backtracking."""
    if "*" not in pattern and "?" not in pattern:
        return pattern == value
    pos = offset = 0
    star = -1
    retry = 0
    while offset < len(value):
        if pos < len(pattern) and pattern[pos] == "*":
            star, retry = pos, offset
            pos += 1
        elif pos < len(pattern) and pattern[pos] in ("?", value[offset]):
            pos += 1
            offset += 1
        elif star >= 0:
            pos = star + 1
            retry += 1
            offset = retry
        else:
            return False
    return not pattern[pos:].strip("*")


def bates_number(value: str) -> tuple[str, int]:
    match = _BATES.fullmatch(value)
    if not match or (match[1] and match[1][-1].isdigit()):
        raise ValueError("Use a Bates prefix followed by up to 64 digits")
    return match[1], int(match[2])


def _matches_interval(pattern: str, prefix: str, low: str, high: str) -> bool:
    """Intersect a glob with a printed numeric interval in bounded space.

    The state tracks the wildcard position and whether the chosen digits
    still touch each bound. A 64-digit range cannot cause enumeration.
    """
    if len(low) != len(high):
        # Width changes are meaningful only for ordinary unpadded numbers.
        if low.startswith("0") or high.startswith("0"):
            return False
        return any(_matches_interval(pattern, prefix,
                                     low if width == len(low) else "1" + "0" * (width - 1),
                                     high if width == len(high) else "9" * width)
                   for width in range(len(low), len(high) + 1))
    pattern = re.sub(r"\*+", "*", pattern)
    states = {(0, True, True)}
    for offset, (first, last) in enumerate(zip(prefix + low, prefix + high, strict=True)):
        following = set()
        for pos, at_low, at_high in states:
            if pos == len(pattern):
                continue
            left = first if at_low or offset < len(prefix) else "0"
            right = last if at_high or offset < len(prefix) else "9"
            for code in range(ord(left), ord(right) + 1):
                char = chr(code)
                lower, upper = at_low and char == first, at_high and char == last
                step = pos
                if pattern[pos] == "*":
                    following.add((pos, lower, upper))
                    step += 1
                if step < len(pattern) and pattern[step] in ("?", char):
                    following.add((step + 1, lower, upper))
        if not following:
            return False
        states = following
    return any(not pattern[pos:].strip("*") for pos, _, _ in states)


@dataclass(frozen=True)
class Field:
    name: str
    value: str
    bounds: tuple[str, int, int] | None = None

    @classmethod
    def parse(cls, name: str, value: str, sensitive: bool) -> Field:
        name = name.lower()
        if name not in FIELDS:
            raise ValueError("Choose a supported source field")
        if not value or value.strip() != value:
            raise ValueError("Specify a nonempty field value without outer whitespace")
        value = canonical(value, sensitive)
        if name == "date":
            try:
                if not _DATE.fullmatch(value):
                    raise ValueError
                date.fromisoformat(value)
            except ValueError:
                raise ValueError("Use a valid calendar date in YYYY-MM-DD form") from None
        if name == "bates" and ".." in value:
            if value.count("..") != 1 or any(mark in value for mark in "*?"):
                raise ValueError("Use two Bates numbers for a range")
            start, end = value.split("..")
            prefix, low = bates_number(start)
            other, high = bates_number(end)
            if prefix != other or high < low:
                raise ValueError("Use increasing Bates numbers with the same prefix")
            return cls(name, value, (prefix, low, high))
        return cls(name, value)

    def matches(self, fields: Mapping, sensitive: bool) -> bool:
        entries = fields.get(self.name, ())
        if isinstance(entries, str):
            entries = (entries,)
        for item in entries:
            value = canonical(item, sensitive)
            if self.name == "bates" and "–" in value:
                if self._overlaps(value):
                    return True
                continue
            if self.bounds is not None:
                prefix, low, high = self.bounds
                try:
                    actual, number = bates_number(value)
                except ValueError:
                    continue
                if actual == prefix and low <= number <= high:
                    return True
            elif glob(self.value, value):
                return True
        return False

    def _overlaps(self, produced: str) -> bool:
        """Compare inclusive produced ranges without enumerating absent labels."""
        left, _, right = produced.partition("–")
        if self.bounds is None and (glob(self.value, left) or glob(self.value, right)):
            return True
        try:
            prefix, lo = bates_number(left)
            last, hi = bates_number(right)
            if prefix != last or lo > hi:
                return False
            if self.bounds is None:
                if "*" in self.value or "?" in self.value:
                    return _matches_interval(self.value, prefix, left[len(prefix):], right[len(prefix):])
                wanted, start = bates_number(self.value)
                end = start
            else:
                wanted, start, end = self.bounds
        except ValueError:
            return False
        return prefix == wanted and lo <= end and start <= hi

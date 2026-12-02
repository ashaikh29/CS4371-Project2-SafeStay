"""Checks applied to every LLM-written text before a user sees it (Tasks 2, 5 and 8).

number_check: every number in the text must appear in the data rows that were sent to the
              LLM (or in a short list of allowed context numbers such as the years).
              Numbers written as words ("eleven", "a hundred") count too, and comparisons
              the LLM would have to compute ("twice", "half") are never allowed.
wording_check: the text must describe places responsibly ("reported incidents"), never as
               dangerous, unsafe or safe.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Iterable

import numpy as np
import pandas as pd

# 1,244.7 | 1244.7 | 11.8 | 5 ... A number glued to letters ("5th", "A1") is not read.
# Minus signs are not read either (no figure in our data is negative), so "2022-2024"
# gives 2022 and 2024.
_NUMBER = re.compile(r"(?<![\w.])(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)(?![\w])")

_NUMBER_WORDS = {
    "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
    "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13,
    "fourteen": 14, "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18,
    "nineteen": 19, "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60,
    "seventy": 70, "eighty": 80, "ninety": 90, "hundred": 100, "thousand": 1000,
    "million": 1_000_000, "dozen": 12,
}
# Words that state a computed comparison; the data never contains these, so they always fail.
_COMPARISON_WORDS = ["twice", "double", "doubled", "triple", "tripled", "half", "quadruple"]
_WORD = re.compile(r"(?<![\w-])(" + "|".join(list(_NUMBER_WORDS) + _COMPARISON_WORDS)
                   + r")(?![\w-])", re.IGNORECASE)

BANNED_PHRASES = [
    "dangerous", "unsafe", "crime-ridden", "crime ridden", "sketchy", "high-crime",
    "bad neighbourhood", "bad neighborhood", "bad area", "no-go", "ghetto",
]
# Whole words only, so "SafeStay" or "safety" are not caught.
_BANNED_WORDS = re.compile(r"\b(safe|safer|safest)\b", re.IGNORECASE)


@dataclass
class CheckResult:
    passed: bool
    numbers_found: list[str] = field(default_factory=list)
    unsupported: list[str] = field(default_factory=list)
    banned_phrases: list[str] = field(default_factory=list)
    other: list[str] = field(default_factory=list)   # e.g. "empty reply", "too long"

    def problems(self) -> str:
        parts = []
        if self.unsupported:
            parts.append("numbers not in the data: " + ", ".join(self.unsupported))
        if self.banned_phrases:
            parts.append("wording not allowed: " + ", ".join(self.banned_phrases))
        parts.extend(self.other)
        return "; ".join(parts) or "none"


def extract_numbers(text: str) -> list[str]:
    """All numbers written with digits in text, as they appear (e.g. '1,244.7')."""
    return [m.group(1) for m in _NUMBER.finditer(text)]


def _number_tokens(text: str) -> list[tuple[int, str, float | None]]:
    """(position, as written, value) for every number in digits or words, in text order.
    value is None for comparison words such as "twice"."""
    tokens = [(m.start(), m.group(1), _to_float(m.group(1))) for m in _NUMBER.finditer(text)]
    for m in _WORD.finditer(text):
        word = m.group(1)
        tokens.append((m.start(), word, _NUMBER_WORDS.get(word.lower())))
    return sorted(tokens)


def allowed_values(rows: pd.DataFrame | Iterable[dict],
                   extra: Iterable[float] = ()) -> set[float]:
    """Every numeric value in the rows, plus extra context numbers."""
    df = _as_frame(rows)
    values = {float(v) for v in extra}
    for col in df.columns:
        for v in df[col]:
            values.update(_cell_numbers(v))
    return values


def _as_frame(rows) -> pd.DataFrame:
    return rows if isinstance(rows, pd.DataFrame) else pd.DataFrame(list(rows))


def _cell_numbers(v) -> set[float]:
    if isinstance(v, (bool, np.bool_)):
        return set()
    if pd.api.types.is_number(v):
        return set() if math.isnan(float(v)) else {float(v)}
    if isinstance(v, str):  # numbers inside text cells, e.g. "Top 5"
        return {float(n.replace(",", "")) for n in extract_numbers(v)}
    return set()


def _to_float(number_text: str) -> float:
    return float(number_text.replace(",", ""))


def _matches(x: float, allowed: set[float]) -> bool:
    return any(abs(x - a) < 1e-9 for a in allowed)


def _entity_pattern(names: Iterable[str]) -> re.Pattern:
    """Regex finding any of the names; spaces, hyphens and slashes are interchangeable
    ("Haight Ashbury" = "Haight-Ashbury"), longest names first ("Presidio Heights"
    before "Presidio")."""
    parts = []
    for name in sorted(set(names), key=len, reverse=True):
        words = re.split(r"[\s\-/]+", name.strip())
        parts.append(r"[\s\-/]+".join(re.escape(w) for w in words if w))
    return re.compile(r"(?<!\w)(" + "|".join(parts) + r")(?!\w)", re.IGNORECASE)


def number_check(text: str, rows, extra: Iterable[float] = (),
                 entity_column: str | None = "neighbourhood") -> CheckResult:
    """Pass only if every number in text comes from the rows (or from extra).

    If the rows have an entity_column (e.g. neighbourhood), the check is row-aware: a
    number written after a neighbourhood is mentioned must be one of THAT neighbourhood's
    values. So "Tenderloin ... 11 percent" fails when Tenderloin's share is 11.1, even if
    another row happens to contain 11.0. Numbers before any name is mentioned may match
    any row. Numbers in extra (such as the years) are allowed everywhere.
    """
    df = _as_frame(rows)
    extra_values = {float(v) for v in extra}
    all_values = allowed_values(df, extra_values)
    tokens = _number_tokens(text)
    found = [t[1] for t in tokens]

    if not entity_column or entity_column not in df.columns:
        unsupported = [n for _, n, x in tokens
                       if x is None or not _matches(x, all_values)]
        return CheckResult(passed=not unsupported, numbers_found=found,
                           unsupported=unsupported)

    # Values belonging to each entity (an entity can appear in several rows).
    by_entity: dict[str, set[float]] = {}
    for _, row in df.iterrows():
        key = str(row[entity_column]).lower()
        vals = by_entity.setdefault(key, set())
        for col in df.columns:
            if col != entity_column:
                vals.update(_cell_numbers(row[col]))
    canonical = {re.sub(r"[\s\-/]+", " ", k): k for k in by_entity}
    mentions = [(m.start(), canonical[re.sub(r"[\s\-/]+", " ", m.group(1).lower())])
                for m in _entity_pattern(df[entity_column].astype(str)).finditer(text)]
    # Numbers that are part of a name are not figures (none of our names has digits today).
    name_spans = [range(m.start(), m.end())
                  for m in _entity_pattern(df[entity_column].astype(str)).finditer(text)]

    unsupported = []
    for pos, written, x in tokens:
        if any(pos in span for span in name_spans):
            continue
        if x is None:  # "twice", "half", ...: a computed comparison
            unsupported.append(f'"{written}"')
            continue
        if _matches(x, extra_values):
            continue
        current = [e for p, e in mentions if p < pos]
        allowed = by_entity[current[-1]] if current else all_values
        if not _matches(x, allowed):
            who = f" (for {current[-1].title()})" if current else ""
            unsupported.append(written + who)
    return CheckResult(passed=not unsupported, numbers_found=found, unsupported=unsupported)


def wording_check(text: str) -> list[str]:
    lower = text.lower()
    found = [p for p in BANNED_PHRASES if p in lower]
    found += sorted({m.group(1).lower() for m in _BANNED_WORDS.finditer(text)})
    return found


def check_text(text: str, rows, extra: Iterable[float] = ()) -> CheckResult:
    """Number check plus wording check; the text may be shown only if this passes."""
    result = number_check(text, rows, extra)
    result.banned_phrases = wording_check(text)
    result.passed = result.passed and not result.banned_phrases and bool(text.strip())
    if not text.strip():
        result.other.append("empty reply")
    return result

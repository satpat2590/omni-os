"""Read a routine's schedule out of the words a person types.

"Go to the gym 3 times a week" is a routine, not a one-off task due today. Dharma treats cadence
as its own axis, separate from what the activity is: the Soul Tree classifier decides growth or
errand from the activity, and this module decides one-off or routine from the schedule words.

Only explicit, unambiguous phrases count. Anything this module can't express as a structured
``Routine`` (monthly, "every few days") is left alone and the task stays one-off.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass

from .routines import Routine

_NUMBERS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
    "once": 1, "twice": 2, "thrice": 3,
}
_NUM = r"(\d{1,3}|one|two|three|four|five|six|seven)"
_DAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
_DAY = r"(?:mon|tue|tues|wed|thu|thur|thurs|fri|sat|sun)(?:day)?s?"
_DAYS_PLURAL = r"(?:mon|tues|wednes|thurs|fri|satur|sun)days"
# "daily"/"nightly"/"weekly" schedule a task only as an adverb ("meditate daily", "floss nightly
# before bed"), not as an adjective ("the nightly job", "daily gratitude", "weekly review").
_ADVERB_END = r"(?=\s*(?:$|[.,;:!)]|\b(?:at|before|after|for|in|from|until|with|by|around)\b))"


@dataclass(frozen=True)
class Inferred:
    routine: Routine
    phrase: str


def _num(token: str) -> int:
    return int(token) if token.isdigit() else _NUMBERS[token.casefold()]


def local_timezone() -> str:
    """The home time zone for a new routine: ATMA_TIMEZONE, else this Mac's zone, else UTC."""
    configured = os.environ.get("ATMA_TIMEZONE", "").strip()
    if configured:
        return configured
    try:
        target = os.path.realpath("/etc/localtime")
        marker = "zoneinfo/"
        if marker in target:
            return target.split(marker, 1)[1]
    except OSError:
        pass
    return "UTC"


def _day_index(word: str) -> int | None:
    word = word.casefold().rstrip("s")
    for i, day in enumerate(_DAYS):
        if day.startswith(word[:3]):
            return i
    return None


# (pattern, builder) in priority order. Each builder gets the match and returns (kind, count).
_RULES: list[tuple[re.Pattern[str], object]] = [
    (re.compile(r"\bevery\s+other\s+day\b", re.I), lambda m: ("interval", 2)),
    (re.compile(rf"\bevery\s+{_NUM}\s+days\b", re.I), lambda m: ("interval", _num(m.group(1)))),
    (re.compile(rf"\b(?:every|each)\s+(?:single\s+)?(?:day|morning|evening|night|afternoon)\b|\b(?:daily|nightly){_ADVERB_END}|\beveryday\b", re.I),
     lambda m: ("interval", 1)),
    (re.compile(rf"\b{_NUM}\s*(?:x|times?)\s*(?:a|per|each|/)\s*week\b|\b{_NUM}x\s*/\s*w(?:ee)?k\b", re.I),
     lambda m: ("weekly", _num(m.group(1) or m.group(2)))),
    (re.compile(r"\b(once|twice|thrice)\s+(?:a|per|each)\s+week\b", re.I), lambda m: ("weekly", _num(m.group(1)))),
    (re.compile(rf"\b{_NUM}\s+days?\s+(?:a|per|each)\s+week\b", re.I), lambda m: ("weekly", _num(m.group(1)))),
    (re.compile(r"\b(?:every|each|on)\s+weekdays?\b|\bweekdays\b", re.I), lambda m: ("weekly", 5)),
    # "every Tuesday" or "on Tuesdays" repeat; "on Tuesday" is a due day, not a routine.
    (re.compile(rf"\b(?:every|each)\s+({_DAY}(?:\s*(?:,|and|&|/)\s*{_DAY})*)\b|\bon\s+({_DAYS_PLURAL}(?:\s*(?:,|and|&|/)\s*{_DAYS_PLURAL})*)\b", re.I),
     lambda m: ("weekly", len({_day_index(d) for d in re.findall(_DAY, m.group(1) or m.group(2), re.I)} - {None}) or None)),
    (re.compile(rf"\b(?:every|each)\s+week\b|\bweekly{_ADVERB_END}", re.I), lambda m: ("weekly", 1)),
]


def infer(title: str, description: str | None = None, *, timezone: str | None = None) -> Inferred | None:
    """The routine a task's words ask for, or None when they name no clear schedule."""
    for text in (title or "", description or ""):
        for pattern, build in _RULES:
            match = pattern.search(text)
            if not match:
                continue
            kind, count = build(match)  # type: ignore[operator]
            if not count:
                continue
            try:
                routine = Routine(kind=kind, count=count, timezone=timezone or local_timezone())
            except ValueError:
                try:
                    routine = Routine(kind=kind, count=count, timezone="UTC")
                except ValueError:
                    continue  # e.g. "8 times a week": no structured routine can hold it
            return Inferred(routine, match.group(0).strip())
    return None


def strip(title: str, phrase: str | None) -> str:
    """The title without its schedule words, for classifying the activity itself."""
    if not phrase:
        return title
    out = re.sub(re.escape(phrase), " ", title, count=1, flags=re.I)
    out = re.sub(r"\s{2,}", " ", out).strip(" ,;-")
    return out or title

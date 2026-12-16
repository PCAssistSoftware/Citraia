"""Writing things the way they are said: dates, money, abbreviations and symbols, for the voice.

A text-to-speech model reads what it is given. "16 Dec. 2026" comes out as "sixteen deck", "R&D" as nonsense, and
"pp. 12-15" as the letters p p. ``speakable`` rewrites one line of plain text into words the voice says well; the
shape of the text (what is a sentence, where lines end) is left alone, so it can be applied line by line.

Python ideas used here: compiled regular expressions kept at module level, and ``re.sub`` with a function to decide
each replacement (a date is only a date if the numbers can be one).
"""

from __future__ import annotations

import re

_MONTHS = (
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)
_MONTH_NUMBER = {
    "jan": 1,
    "feb": 2,
    "mar": 3,
    "apr": 4,
    "jun": 6,
    "jul": 7,
    "aug": 8,
    "sep": 9,
    "sept": 9,
    "oct": 10,
    "nov": 11,
    "dec": 12,
}

# 16/12/2026 or 16.12.2026 (day first, as in the UK; month first only when the second number cannot be a month).
_NUMERIC_DATE = re.compile(r"(?<![\w/.])(\d{1,2})[/.](\d{1,2})[/.](\d{4})(?![\w/])")
_ISO_DATE = re.compile(r"(?<![\w-])(\d{4})-(\d{2})-(\d{2})(?![\w-])")
_MONTH_ABBREVIATION = re.compile(
    r"\b(Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sept|Sep|Oct|Nov|Dec)\.?(?=\s+\d{1,4}\b)"  # Dec 16, Dec. 2026
    r"|(?<=\d\s)(Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sept|Sep|Oct|Nov|Dec)\b"  # 16 Dec (a full stop after it stays)
)
_VERSION = re.compile(r"(?<![\w.])\d+(?:\.\d+){2,}(?![\w])")  # 0.3.47 or 192.168.0.1: say each dot
_MONEY = re.compile(
    r"([$£€])\s?(\d[\d,]*)(?:\.(\d+))?(?:\s(thousand|million|billion|trillion)\b|(k|K|m|M|bn|BN|b|B)\b)?"
)
_RANGE = re.compile(r"(?<![\w.-])(\d{1,4})\s?[-–]\s?(\d{1,4})(?![\w-])")

_CURRENCY = {
    "$": (("dollar", "dollars"), ("cent", "cents")),
    "£": (("pound", "pounds"), ("penny", "pence")),
    "€": (("euro", "euros"), ("cent", "cents")),
}
_MAGNITUDE = {"k": "thousand", "m": "million", "bn": "billion", "b": "billion"}

_ABBREVIATIONS = [
    (re.compile(r"\be\.g\.,?", re.IGNORECASE), "for example,"),
    (re.compile(r"\bi\.e\.,?", re.IGNORECASE), "that is,"),
    (re.compile(r"\betc\.(?=\s+[A-Z]|\s*$)"), "and so on."),
    (re.compile(r"\betc\."), "and so on"),
    (re.compile(r"\bvs\.?(?=\s)", re.IGNORECASE), "versus"),
    (re.compile(r"\bapprox\.", re.IGNORECASE), "approximately"),
    (re.compile(r"\bpp\.(?=\s*\d)"), "pages"),
    (re.compile(r"\bp\.(?=\s*\d)"), "page"),
    (re.compile(r"\bch\.(?=\s*\d)", re.IGNORECASE), "chapter"),
    (re.compile(r"\bfig\.(?=\s*\d)", re.IGNORECASE), "figure"),
    (re.compile(r"\bNo\.(?=\s*\d)"), "number"),
]


def _date(day: int, month: int, year: str, original: str) -> str:
    if 1 <= day <= 31 and 1 <= month <= 12:
        return f"{day} {_MONTHS[month - 1]} {year}"
    return original


def _numeric_date(match: re.Match[str]) -> str:
    first, second = int(match[1]), int(match[2])
    day, month = (first, second) if second <= 12 else (second, first)
    return _date(day, month, match[3], match[0])


def _iso_date(match: re.Match[str]) -> str:
    return _date(int(match[3]), int(match[2]), match[1], match[0])


def _month_name(match: re.Match[str]) -> str:
    word = match[1] or match[2]
    return _MONTHS[_MONTH_NUMBER[word.lower()] - 1]


def _money(match: re.Match[str]) -> str:
    (one, many), (cent_one, cent_many) = _CURRENCY[match[1]]
    whole, fraction = match[2], match[3]
    magnitude = match[4] or _MAGNITUDE.get((match[5] or "").lower(), "")
    if magnitude:
        number = whole + ("." + fraction if fraction else "")
        return f"{number} {magnitude.lower()} {many}"
    if fraction and len(fraction) == 2:  # $1,234.56 is said as dollars and cents
        units, cents = int(whole.replace(",", "") or 0), int(fraction)
        parts = []
        if units:
            parts.append(f"{whole} {one if units == 1 else many}")
        if cents:
            parts.append(f"{cents} {cent_one if cents == 1 else cent_many}")
        return " and ".join(parts) or f"0 {many}"
    number = whole + ("." + fraction if fraction else "")
    return f"{number} {one if number == '1' else many}"


def _range(match: re.Match[str]) -> str:
    first, second = match[1], match[2]
    # Pages and years ("12-15", "1999-2004", "3-10"): the same number of digits (or one more after a single digit),
    # counting up. The groups of a phone number differ in length.
    same_size = len(first) == len(second) or (len(first) == 1 and len(second) == 2)
    if same_size and int(first) < int(second):
        return f"{first} to {second}"
    return match[0]


def speakable(line: str) -> str:
    """One line of plain text with dates, money, abbreviations and symbols turned into words."""
    line = _NUMERIC_DATE.sub(_numeric_date, line)
    line = _ISO_DATE.sub(_iso_date, line)
    line = _MONTH_ABBREVIATION.sub(_month_name, line)
    line = _MONEY.sub(_money, line)
    line = _VERSION.sub(lambda m: m[0].replace(".", " point "), line)
    line = _RANGE.sub(_range, line)
    for pattern, words in _ABBREVIATIONS:
        line = pattern.sub(words, line)
    line = re.sub(r"\b([CF])#", r"\1 sharp", line)
    line = re.sub(r"\bC\+\+", "C plus plus", line)
    line = re.sub(r"(?<!\w)\.NET\b", "dot net", line)
    line = re.sub(r"(?<=\w)\s?&\s?(?=\w)|\s&\s", " and ", line)
    line = re.sub(
        r"\b(about|around|roughly|approximately)\s+~(?=\d)", r"\1 ", line, flags=re.IGNORECASE
    )
    line = re.sub(r"~(?=\d)", "about ", line)
    line = re.sub(r"\band/or\b", "and or", line, flags=re.IGNORECASE)
    line = re.sub(
        r"\bCitraia\b", "Sitray-uh", line, flags=re.IGNORECASE
    )  # how the app's name is said
    line = re.sub(r"#(?=\d)", "number ", line)
    line = re.sub(r"\b24/7\b", "24 7", line)
    line = re.sub(r"(?<=[A-Za-z0-9])_(?=[A-Za-z0-9])", " ", line)  # read_aloud: two words
    line = re.sub(r"\s[—–-]\s|(?<=\w)[—–](?=\w)", ", ", line)  # a dash is a short pause
    return re.sub(r"\s+", " ", line).strip()

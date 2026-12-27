"""Serbest metindeki tarihleri tanır (Türkçe ve İngilizce ay adları, sayısal biçimler, "halen").

CV içe aktarımı tarih aralıklarını buradan okur; ATS denetimi aynı tanıyıcıyla biçim tutarlılığına bakar.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass

_MONTH_NAMES: tuple[tuple[str, ...], ...] = (
    ("ocak", "oca", "january", "jan"),
    ("şubat", "subat", "şub", "sub", "february", "feb"),
    ("mart", "mar", "march"),
    ("nisan", "nis", "april", "apr"),
    ("mayıs", "mayis", "may"),
    ("haziran", "haz", "june", "jun"),
    ("temmuz", "tem", "july", "jul"),
    ("ağustos", "agustos", "ağu", "agu", "august", "aug"),
    ("eylül", "eylul", "eyl", "september", "sept", "sep"),
    ("ekim", "eki", "october", "oct"),
    ("kasım", "kasim", "kas", "november", "nov"),
    ("aralık", "aralik", "ara", "december", "dec"),
)
_MONTH_INDEX: dict[str, int] = {
    name: index for index, names in enumerate(_MONTH_NAMES, start=1) for name in names
}
_MONTH_ALT = "|".join(sorted(_MONTH_INDEX, key=len, reverse=True))
_YEAR = r"(?:19[5-9]\d|20\d{2})"

# Sıra önemlidir: ay adlı ve sayısal biçimler yalın yıldan önce denenir.
_DATE_RE = re.compile(
    rf"(?<![\w/.])(?:"
    rf"(?P<mon>{_MONTH_ALT})\.?,?\s+(?P<y1>{_YEAR})"
    rf"|(?:[0-3]?\d[./-])?(?P<m2>0?[1-9]|1[0-2])\s?[./-]\s?(?P<y2>{_YEAR})"
    rf"|(?P<y3>{_YEAR})[./-](?P<m3>0[1-9]|1[0-2])"
    rf"|(?P<y4>{_YEAR})"
    rf")(?![\w/])",
    re.IGNORECASE,
)
_PRESENT_RE = re.compile(
    r"^\s*(?:halen|hâlâ|hala|devam\s+ediyor|devam|günümüz|gunumuz|şu\s+an|su\s+an|present|current|now|"
    r"today|ongoing)\b",
    re.IGNORECASE,
)
_SEPARATOR_RE = re.compile(r"^\s*(?:[-–—‐‑/]+|to|until|till|ile)\s*", re.IGNORECASE)

STYLE_MONTH_NAME = "month_name"
STYLE_NUMERIC = "numeric"
STYLE_YEAR = "year"
STYLE_LABELS: dict[str, str] = {
    STYLE_MONTH_NAME: "ay adıyla (Mart 2022)",
    STYLE_NUMERIC: "sayıyla (03/2022)",
    STYLE_YEAR: "yalnız yıl (2022)",
}


@dataclass(frozen=True, slots=True)
class FoundDate:
    value: str  # YYYY ya da YYYY-AA
    style: str
    start: int
    end: int


@dataclass(frozen=True, slots=True)
class FoundRange:
    start: str
    #: Boşsa "sürüyor" demektir.
    end: str
    span: tuple[int, int]
    ongoing: bool = False
    style: str = STYLE_YEAR


def _month_number(name: str) -> int | None:
    # "NİSAN".lower() noktalı i'yi iki karaktere açar; birleşen nokta atılır.
    key = name.lower().replace("i\u0307", "i")
    return _MONTH_INDEX.get(key) or _MONTH_INDEX.get(key.replace("ı", "i"))


def _from_match(match: re.Match[str]) -> FoundDate | None:
    if match.group("mon"):
        month = _month_number(match.group("mon"))
        if month is None:
            return None
        return FoundDate(f"{match.group('y1')}-{month:02d}", STYLE_MONTH_NAME, match.start(), match.end())
    if match.group("m2"):
        value = f"{match.group('y2')}-{int(match.group('m2')):02d}"
        return FoundDate(value, STYLE_NUMERIC, match.start(), match.end())
    if match.group("y3"):
        value = f"{match.group('y3')}-{match.group('m3')}"
        return FoundDate(value, STYLE_NUMERIC, match.start(), match.end())
    return FoundDate(match.group("y4"), STYLE_YEAR, match.start(), match.end())


def find_dates(text: str) -> list[FoundDate]:
    """Metindeki tüm tarihler, geçiş sırasıyla."""
    found = (_from_match(match) for match in _DATE_RE.finditer(text or ""))
    return [date for date in found if date is not None]


def find_range(line: str) -> FoundRange | None:
    """Satırdaki ilk tarih aralığı: `Mar 2022 – Halen`, `2019-2021`, `03/2020 - 06/2022`."""
    found = find_dates(line)
    for index, first in enumerate(found):
        rest = line[first.end :]
        separator = _SEPARATOR_RE.match(rest)
        if separator is None:
            continue
        after = first.end + separator.end()
        present = _PRESENT_RE.match(line[after:])
        if present is not None:
            return FoundRange(
                first.value, "", (first.start, after + present.end()), ongoing=True, style=first.style
            )
        if index + 1 < len(found) and found[index + 1].start == after:
            second = found[index + 1]
            return FoundRange(first.value, second.value, (first.start, second.end), style=first.style)
    return None


def range_styles(text: str) -> Counter[str]:
    """Metindeki tarih aralıklarının biçimlere göre sayısı (tutarlılık denetimi için).

    Yalnız aralıklar sayılır; telefon ya da belge numarasındaki dört haneli sayılar tarih sanılmasın.
    """
    ranges = (find_range(line) for line in (text or "").splitlines())
    return Counter(found.style for found in ranges if found is not None)


def months_between(start: str, end: str) -> int | None:
    """İki `YYYY[-AA]` değeri arasındaki ay farkı; ay yoksa yılın başı/sonu varsayılmaz, None döner."""
    if len(start) < 7 or len(end) < 7:
        return None
    return (int(end[:4]) - int(start[:4])) * 12 + int(end[5:7]) - int(start[5:7])

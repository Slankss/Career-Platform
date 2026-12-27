"""Yapıştırılan serbest metinden ilan üretir (ağ ve veritabanı yok).

Unvan ve şirket kestirilir, metnin tamamı açıklama olur. Kestirim yanlışsa kullanıcı düzeltir; bu
yüzden kurallar tutucudur: emin olunmayan alan boş bırakılır.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from app.core.errors import DomainError
from app.core.text import fold, normalize_ws
from app.integrations.job_sources import _common as common
from app.integrations.job_sources import normalize
from app.integrations.job_sources.base import NormalizedJob

SOURCE = "manual"
MIN_CHARS = 30
MAX_CHARS = 100_000
_MAX_TITLE = 140
_TITLE_LABEL_RE = re.compile(
    r"^\s*(?:pozisyon|pozisyon ad[ıi]|i[şs] unvan[ıi]|unvan|ilan ba[şs]l[ıi][ğg][ıi]|job title|position|"
    r"role|title)\s*[:：]\s*(.+)$",
    re.I,
)
_COMPANY_LABEL_RE = re.compile(
    r"^\s*(?:[şs]irket|firma|kurum|i[şs]veren|company|employer|organi[sz]ation)\s*(?:ad[ıi])?\s*[:：]\s*(.+)$",
    re.I,
)
_LOCATION_LABEL_RE = re.compile(
    r"^\s*(?:konum|lokasyon|yer|[şs]ehir|[çc]al[ıi][şs]ma yeri|location|city)\s*[:：]\s*(.+)$", re.I
)
_SPLIT_RE = re.compile(r"\s+(?:@|at|\||[-–—])\s+")
_URL_RE = re.compile(r"https?://\S+", re.I)
_HEAD_LINES = 8
_MAX_TITLE_WORDS = 12
_MAX_PLACE = 80
_MAX_PLACE_WORDS = 8
#: Noktayla biten son sözcük bundan kısaysa kısaltmadır ("Şti.", "Inc.", "Corp."), cümle sonu değil.
_MAX_ABBREVIATION = 4
#: İlan metinlerinin başında sık görülen bölüm başlıkları; unvan ya da şirket adı değildir.
_HEADINGS: frozenset[str] = frozenset(
    fold(heading)
    for heading in (
        "Hakkımızda", "Biz kimiz", "Şirket hakkında", "Pozisyon hakkında", "İş tanımı", "İş ilanı",
        "İlan detayı", "Genel nitelikler", "Aranan nitelikler", "Genel nitelikler ve iş tanımı",
        "About us", "About the company", "About the role", "About the job", "Who we are", "The role",
        "Job description", "Job posting", "Overview", "Description",
    )
)  # fmt: skip
_TYPE_ONLY_RE = re.compile(
    r"(?:tam zamanli|yari zamanli|full[- ]?time|part[- ]?time|staj|internship|freelance|sozlesmeli|contract|"
    r"remote|uzaktan|hibrit|hybrid|on[- ]?site)(?:\s*[-–/,|]\s*(?:tam zamanli|yari zamanli|full[- ]?time|"
    r"part[- ]?time|remote|uzaktan|hibrit|hybrid|on[- ]?site))*"
)


def job_from_text(
    text: str | None,
    *,
    url: str | None = None,
    title: str | None = None,
    company: str | None = None,
    location: str | None = None,
) -> NormalizedJob:
    """Yapıştırılan ilan metninden `NormalizedJob` döndürür.

    `title`, `company`, `location` verilirse kestirim yerine onlar kullanılır. Metin çok kısaysa ya da
    unvan bulunamıyorsa Türkçe iletili `DomainError` fırlatır.
    """
    body = normalize.squeeze_lines((text or "")[:MAX_CHARS])
    if len(body) < MIN_CHARS:
        raise DomainError("İlan metni çok kısa. İlanın tamamını yapıştırın.", code="text_too_short")
    lines = [line for line in body.split("\n") if line]
    guess = guess_fields(lines)
    final_title = normalize_ws(title) or guess.title
    if not final_title:
        raise DomainError("İlanın unvanı bulunamadı. Unvanı elle yazın.", code="title_missing")
    final_company = normalize_ws(company) or guess.company
    final_location = normalize_ws(location) or guess.location
    link = normalize.strip_tracking(url) or _first_url(body)
    job = common.build_job(
        SOURCE,
        job_id=normalize.stable_id(final_title, final_company, body[:2000]),
        url=link,
        title=final_title,
        company=final_company,
        location=final_location,
        text=body,
        allow_missing_url=True,
        **common.free_text_hints(final_title, body, final_location),
    )
    if job is None:  # unvan ve kimlik yukarıda güvenceye alındı; yine de sessizce None dönülmez
        raise DomainError("İlan metni işlenemedi.", code="text_invalid")
    return job


@dataclass(frozen=True, slots=True)
class Guess:
    """Metnin baş kısmından kestirilen alanlar; emin olunmayan alan boştur."""

    title: str = ""
    company: str = ""
    location: str = ""


def guess_title_company(lines: list[str]) -> tuple[str, str]:
    """Satırlardan (unvan, şirket) kestirir; emin olunmayan alan boş döner."""
    guess = guess_fields(lines)
    return guess.title, guess.company


def guess_fields(lines: list[str]) -> Guess:
    """Unvan, şirket ve konumu kestirir: önce etiketli satırlar ("Pozisyon: ..."), sonra baştaki ilk
    unvana benzeyen satır ve onu izleyen şirket/konum satırları."""
    title = _labelled(lines, _TITLE_LABEL_RE)
    company = _labelled(lines, _COMPANY_LABEL_RE)
    location = _labelled(lines, _LOCATION_LABEL_RE)
    if not title:
        head = [line for line in lines[:_HEAD_LINES] if not _URL_RE.fullmatch(line)]
        index = next((i for i, line in enumerate(head) if _is_title_line(line)), None)
        if index is not None:
            title, tail = _split_title(head[index])
            following = [tail] if tail else head[index + 1 : index + 3]
            for position, line in enumerate(following):
                if not location and _is_place_line(line):
                    location = line
                elif not company and position == 0 and _is_company_line(line):
                    company = line
    return Guess(normalize_ws(title)[:300], normalize_ws(company)[:200], normalize_ws(location)[:300])


def _split_title(line: str) -> tuple[str, str]:
    """`"Unvan @ Şirket"`, `"Unvan - Konum"` -> (unvan, ek); ayraç yoksa ek boştur."""
    parts = _SPLIT_RE.split(line, maxsplit=1)
    if len(parts) == 2 and _is_short_name(parts[1]):
        return parts[0], parts[1]
    return line, ""


def _is_title_line(line: str) -> bool:
    """Satır unvan olabilir mi? Kısa; etiket, bölüm başlığı, cümle, konum ya da çalışma türü değil."""
    if len(line) > _MAX_TITLE or len(line.split()) > _MAX_TITLE_WORDS or not any(ch.isalpha() for ch in line):
        return False
    if _is_label_line(line) or _ends_sentence(line):
        return False
    name = _split_title(line)[0]
    folded = fold(name)
    return folded not in _HEADINGS and not _TYPE_ONLY_RE.fullmatch(folded) and not _is_place_line(name)


def _is_place_line(line: str) -> bool:
    if len(line) > _MAX_PLACE or len(line.split()) > _MAX_PLACE_WORDS:
        return False
    place = normalize.parse_location(line)
    return bool(place.country or place.city)


def _ends_sentence(value: str) -> bool:
    """Satır cümle gibi mi bitiyor? "A.Ş.", "Ltd. Şti.", "Inc." gibi kısaltmalar cümle sonu değildir."""
    if value.endswith(("!", "?", ":", "：")):
        return True
    if not value.endswith("."):
        return False
    last = value.split()[-1][:-1]
    return "." not in last and len(last) > _MAX_ABBREVIATION


def _labelled(lines: list[str], pattern: re.Pattern[str]) -> str:
    for line in lines[:40]:
        match = pattern.match(line)
        if match and len(match.group(1)) <= _MAX_TITLE:
            return normalize_ws(match.group(1))
    return ""


def _is_label_line(line: str) -> bool:
    return any(p.match(line) for p in (_TITLE_LABEL_RE, _COMPANY_LABEL_RE, _LOCATION_LABEL_RE))


def _is_short_name(value: str) -> bool:
    return 1 < len(value) <= 60 and len(value.split()) <= 6 and not _ends_sentence(value)


def _is_company_line(line: str) -> bool:
    """Satır şirket adı gibi mi? Kısa, cümle değil, konum ya da çalışma biçimi değil."""
    if not _is_short_name(line) or _is_label_line(line):
        return False
    place = normalize.parse_location(line)
    if place.country or place.city or place.remote:
        return False
    return normalize.employment_type(line) is None and fold(line) not in _HEADINGS


def _first_url(body: str) -> str:
    match = _URL_RE.search(body)
    return normalize.strip_tracking(match.group(0).rstrip(".,)")) if match else ""

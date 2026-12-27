"""Yayınlamadan önce kişisel bilgilerin bulunması ve silinmesi: ad soyad, e-posta, telefon, adres.

Yayınlanan ön yazıyı bütün kullanıcılar görür. Otomatik temizlik en sık rastlanan biçimleri yakalar;
her şeyi yakalayamayacağı için arayüz kullanıcıdan metni bir kez de kendisinin okumasını ister.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from app.core.enums import Language

KIND_NAME = "name"
KIND_EMAIL = "email"
KIND_PHONE = "phone"
KIND_ADDRESS = "address"
KINDS: tuple[str, ...] = (KIND_NAME, KIND_EMAIL, KIND_PHONE, KIND_ADDRESS)

KIND_LABELS: dict[str, str] = {
    KIND_NAME: "ad soyad",
    KIND_EMAIL: "e-posta adresi",
    KIND_PHONE: "telefon numarası",
    KIND_ADDRESS: "adres satırı",
}
PLACEHOLDERS: dict[Language, dict[str, str]] = {
    Language.TR: {
        KIND_NAME: "[ad soyad]",
        KIND_EMAIL: "[e-posta]",
        KIND_PHONE: "[telefon]",
        KIND_ADDRESS: "[adres]",
    },
    Language.EN: {
        KIND_NAME: "[name]",
        KIND_EMAIL: "[email]",
        KIND_PHONE: "[phone]",
        KIND_ADDRESS: "[address]",
    },
}

MIN_NAME_LENGTH = 3
MIN_ADDRESS_PART_LENGTH = 5
MIN_PHONE_DIGITS = 10
MAX_PHONE_DIGITS = 15

_EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_PHONE_RE = re.compile(r"(?<![\w+])\+?\(?\d[\d ().\-/]{7,}\d(?!\w)")
_ADDRESS_LINE_RE = re.compile(
    r"\b(?:mah(?:allesi)?|cad(?:desi)?|sok(?:ak|ağı)?|bulvarı|blv|apartmanı|street|avenue)\b\.?"
    r"|\b(?:no|daire|kat)\s*[:.]\s*\d+",
    re.IGNORECASE,
)
#: Adres satırı kısadır; uzun bir paragrafta geçen "cadde" sözcüğü yüzünden paragraf silinmez.
MAX_ADDRESS_LINE_LENGTH = 100


@dataclass(frozen=True, slots=True)
class PersonalInfo:
    """Aranacak kişiye özgü değerler (CV'den ve hesap adından gelir)."""

    names: tuple[str, ...] = ()
    #: Sokak adresi ve posta kodu gibi açık adres parçaları; şehir adı bilerek dahil değildir.
    address_parts: tuple[str, ...] = ()


@dataclass(slots=True)
class RedactionResult:
    text: str
    counts: dict[str, int] = field(default_factory=lambda: dict.fromkeys(KINDS, 0))

    @property
    def total(self) -> int:
        return sum(self.counts.values())

    def summary(self) -> str:
        """ "2 e-posta adresi, 1 telefon numarası" biçiminde sayılı özet; bulgu yoksa boş metin."""
        return ", ".join(f"{count} {KIND_LABELS[kind]}" for kind, count in self.counts.items() if count)


def _literal_re(values: tuple[str, ...], minimum: int) -> re.Pattern[str] | None:
    cleaned = sorted(
        {value.strip() for value in values if len(value.strip()) >= minimum}, key=len, reverse=True
    )
    if not cleaned:
        return None
    body = "|".join(r"\s+".join(re.escape(part) for part in value.split()) for value in cleaned)
    return re.compile(rf"(?<!\w)(?:{body})(?!\w)", re.IGNORECASE)


def _is_phone(match: re.Match[str]) -> bool:
    digits = sum(char.isdigit() for char in match.group())
    return MIN_PHONE_DIGITS <= digits <= MAX_PHONE_DIGITS


def _replace(pattern: re.Pattern[str] | None, text: str, placeholder: str, accept=None) -> tuple[str, int]:
    if pattern is None:
        return text, 0
    count = 0

    def swap(match: re.Match[str]) -> str:
        nonlocal count
        if accept is not None and not accept(match):
            return match.group()
        count += 1
        return placeholder

    return pattern.sub(swap, text), count


def _redact_address_lines(text: str, placeholder: str) -> tuple[str, int]:
    count = 0
    lines = []
    for line in text.split("\n"):
        short = len(line) <= MAX_ADDRESS_LINE_LENGTH
        if short and placeholder not in line and _ADDRESS_LINE_RE.search(line):
            count += 1
            lines.append(placeholder)
        else:
            lines.append(line)
    return "\n".join(lines), count


def redact(text: str | None, info: PersonalInfo, language: Language = Language.TR) -> RedactionResult:
    """Kişisel bilgileri yer tutucularla değiştirir ve tür başına kaç yer değiştiğini sayar."""
    marks = PLACEHOLDERS.get(language, PLACEHOLDERS[Language.TR])
    result = RedactionResult(text or "")
    steps = (
        (KIND_EMAIL, _EMAIL_RE, None),
        (KIND_PHONE, _PHONE_RE, _is_phone),
        (KIND_NAME, _literal_re(info.names, MIN_NAME_LENGTH), None),
        (KIND_ADDRESS, _literal_re(info.address_parts, MIN_ADDRESS_PART_LENGTH), None),
    )
    for kind, pattern, accept in steps:
        result.text, found = _replace(pattern, result.text, marks[kind], accept)
        result.counts[kind] += found
    result.text, lines = _redact_address_lines(result.text, marks[KIND_ADDRESS])
    result.counts[KIND_ADDRESS] += lines
    return result

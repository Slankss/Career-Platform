"""Şablon değişkenleri: `{{sirket}}`, `{{kisi}}` ... Jinja kullanılmaz; yalnız bilinen adlar değiştirilir."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from app.core.enums import Language
from app.core.profile import get_career_profile
from app.core.text import email_domain, tr_lower
from app.extensions import db
from app.models.company import Company, Contact
from app.models.user import User

#: (ad, arayüz etiketi). Sıra, düzenleyicideki düğme sırasıdır.
VARIABLES: tuple[tuple[str, str], ...] = (
    ("sirket", "Şirket adı"),
    ("kisi", "Kişinin adı"),
    ("alan_adi", "Şirketin alan adı"),
    ("sehir", "Şirketin şehri"),
    ("ad_soyad", "Adınız ve soyadınız"),
    ("unvan", "Hedef unvanınız"),
)
VARIABLE_NAMES = frozenset(name for name, _ in VARIABLES)
#: Değeri kullanıcının profilinden gelen değişkenler: boşsa gönderim başlamadan uyarılır.
PROFILE_VARIABLES = frozenset({"ad_soyad", "unvan"})

_VARIABLE_RE = re.compile(r"\{\{\s*([^{}\s][^{}]*?)\s*\}\}")
_TEAM_SUFFIX = {Language.TR: "{} ekibi", Language.EN: "{} team"}


@dataclass(frozen=True, slots=True)
class Rendered:
    subject: str
    body: str
    #: Tanınmayan değişken adları (metinde olduğu gibi bırakılır).
    unknown: tuple[str, ...] = ()
    #: Tanınan ama değeri boş olan değişkenler.
    empty: tuple[str, ...] = ()

    @property
    def ok(self) -> bool:
        return not self.unknown and not self.empty


@dataclass(slots=True)
class _Collector:
    values: dict[str, str]
    unknown: list[str] = field(default_factory=list)
    empty: list[str] = field(default_factory=list)

    def replace(self, match: re.Match[str]) -> str:
        name = tr_lower(match.group(1))
        if name not in VARIABLE_NAMES:
            if name not in self.unknown:
                self.unknown.append(name)
            return match.group(0)
        value = self.values.get(name, "")
        if not value and name not in self.empty:
            self.empty.append(name)
        return value


def used_variables(*texts: str) -> list[str]:
    """Metinlerde geçen değişken adları (küçük harf, ilk geçiş sırasıyla, tekil)."""
    seen: dict[str, None] = {}
    for text in texts:
        for match in _VARIABLE_RE.finditer(text or ""):
            seen.setdefault(tr_lower(match.group(1)), None)
    return list(seen)


def unknown_variables(*texts: str) -> list[str]:
    return [name for name in used_variables(*texts) if name not in VARIABLE_NAMES]


def sender_values(user_id: int) -> dict[str, str]:
    """Gönderenin kendi bilgileri: ad soyad (hesaptan) ve hedef unvan (kariyer profilinden)."""
    user = db.session.get(User, user_id)
    titles = get_career_profile(user_id).target_titles
    return {
        "ad_soyad": (user.display_name if user else "").strip(),
        "unvan": (titles[0] if titles else "").strip(),
    }


def build_context(
    sender: dict[str, str],
    company: Company | None,
    contact: Contact | None = None,
    *,
    to_email: str = "",
    language: Language | str = Language.TR,
) -> dict[str, str]:
    """Bir alıcı için değişken değerleri. Kişi adı yoksa "<şirket> ekibi" kullanılır."""
    company_name = (company.name if company else "").strip()
    try:
        team = _TEAM_SUFFIX[Language(language)]
    except ValueError:
        team = _TEAM_SUFFIX[Language.TR]
    contact_name = (contact.name if contact else "").strip()
    domain = (company.domain if company else "") or email_domain(
        to_email or (contact.email if contact else "")
    )
    return {
        "sirket": company_name,
        "kisi": contact_name or (team.format(company_name) if company_name else ""),
        "alan_adi": domain or "",
        "sehir": ((company.city if company else "") or "").strip(),
        **sender,
    }


def render(subject: str, body: str, context: dict[str, str]) -> Rendered:
    """Konu ve gövdedeki değişkenleri yerine koyar; tanınmayan ve boş kalanları raporlar."""
    collector = _Collector(values=context)
    rendered_subject = _VARIABLE_RE.sub(collector.replace, subject or "")
    rendered_body = _VARIABLE_RE.sub(collector.replace, body or "")
    return Rendered(
        subject=" ".join(rendered_subject.split()),
        body=rendered_body,
        unknown=tuple(collector.unknown),
        empty=tuple(collector.empty),
    )

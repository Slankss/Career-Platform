"""Düzenleyicideki canlı doluluk ipuçları: neyin eksik olduğunu ve hangi bölümde düzeltileceğini söyler.

İpuçları öneridir, puan değildir; "kaç denetimden kaçı tamam" sayısı dışında bir not verilmez.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field

from app.modules.cv.schema import ResumeData

_NUMBER_RE = re.compile(r"\d")
SUMMARY_MIN = 120
SUMMARY_MAX = 900
MIN_SKILLS = 5


@dataclass(frozen=True, slots=True)
class Hint:
    code: str
    section: str
    message: str
    level: str = "warn"


@dataclass(slots=True)
class Completeness:
    hints: list[Hint] = field(default_factory=list)
    total: int = 0

    @property
    def passed(self) -> int:
        return self.total - len(self.hints)


def bullets_of(model: ResumeData) -> list[str]:
    """Deneyim, gönüllülük ve projelerdeki tüm maddeler."""
    items = [*model.work, *model.volunteer, *model.projects]
    return [bullet for item in items for bullet in item.highlights]


def without_numbers(bullets: list[str]) -> list[str]:
    return [bullet for bullet in bullets if not _NUMBER_RE.search(bullet)]


def _summary(model: ResumeData) -> str | None:
    length = len(model.basics.summary)
    if not length:
        return "Özet yok. Kim olduğunuzu ve ne aradığınızı iki üç cümleyle yazın."
    if length < SUMMARY_MIN:
        return "Özet çok kısa; en güçlü iki üç yanınızı ekleyin."
    if length > SUMMARY_MAX:
        return "Özet uzun; beş altı satırı geçmesin."
    return None


def _work_bullets(model: ResumeData) -> str | None:
    empty = sum(1 for item in model.work if not item.highlights)
    return f"{empty} deneyimde madde yok; yaptığınız işi maddelerle anlatın." if empty else None


def _work_dates(model: ResumeData) -> str | None:
    missing = sum(1 for item in model.work if not item.startDate)
    return f"{missing} deneyimde başlangıç tarihi yok." if missing else None


def _numbers(model: ResumeData) -> str | None:
    bullets = bullets_of(model)
    plain = without_numbers(bullets)
    if len(bullets) < 3 or len(plain) * 2 <= len(bullets):
        return None
    return f"{len(bullets)} maddenin {len(plain)} tanesinde sayı yok; sonucu rakamla göstermeyi deneyin."


def _skills(model: ResumeData) -> str | None:
    count = sum(len(group.keywords) for group in model.skills)
    if not count:
        return "Beceri eklenmemiş."
    return (
        f"Yalnız {count} beceri var; ilanlarda aranan araç ve yöntemleri ekleyin."
        if count < MIN_SKILLS
        else None
    )


_Check = tuple[str, str, Callable[[ResumeData], str | None], str]

_CHECKS: tuple[_Check, ...] = (
    ("name", "basics", lambda m: None if m.basics.name else "Ad soyad eksik.", "error"),
    ("email", "basics", lambda m: None if m.basics.email else "E-posta adresi eksik.", "error"),
    ("phone", "basics", lambda m: None if m.basics.phone else "Telefon numarası eksik.", "warn"),
    ("label", "basics", lambda m: None if m.basics.label else "Unvan satırı boş.", "info"),
    ("summary", "summary", _summary, "warn"),
    (
        "experience",
        "work",
        lambda m: (
            None if m.work or m.projects or m.volunteer else "Deneyim, proje ya da gönüllü çalışma yok."
        ),
        "warn",
    ),
    ("work_bullets", "work", _work_bullets, "warn"),
    ("work_dates", "work", _work_dates, "warn"),
    ("numbers", "work", _numbers, "info"),
    ("education", "education", lambda m: None if m.education else "Eğitim bilgisi eklenmemiş.", "info"),
    ("skills", "skills", _skills, "warn"),
)


def evaluate(model: ResumeData) -> Completeness:
    result = Completeness(total=len(_CHECKS))
    for code, section, check, level in _CHECKS:
        message = check(model)
        if message:
            result.hints.append(Hint(code, section, message, level))
    return result

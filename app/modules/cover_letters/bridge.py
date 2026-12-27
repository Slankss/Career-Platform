"""Başka modüllere açılan ince kapılar.

Ön yazı modülü CV, ilan, başvuru ve ayar modüllerine yalnız buradan ulaşır. Çağrılar gerçektir: karşı
modülün sözleşme işlevi (ARCHITECTURE bölüm 8) adını değiştirirse burada `AttributeError` oluşur ve
`tests/modules/cover_letters/test_bridge.py` kırılır; sessiz bir yedeğe düşülmez.
"""

from __future__ import annotations

import re
from typing import Any

from app.core.enums import Language
from app.models.job import JobPosting

DEFAULT_ACCENT = "#111111"
DEFAULT_FONTS: tuple[str, ...] = ("Libertinus Serif",)
_HEX_COLOR_RE = re.compile(r"#[0-9a-fA-F]{6}")

#: Bu modülün başka modüllerde çağırdığı adlar: (modül yolu, nitelik). Testler hepsinin var olduğunu ve
#: çağrılabildiğini doğrular; buraya eklenmeyen bir ad kapıdan çağrılmaz.
CONTRACT: tuple[tuple[str, str], ...] = (
    ("app.modules.cv.service", "default_resume"),
    ("app.modules.cv.service", "resume_plain_text"),
    ("app.modules.cv.service", "resume_skills"),
    ("app.modules.cv.schema", "load"),
    ("app.modules.cv.pdf", "font_for"),
    ("app.modules.cv.pdf", "accent_for"),
    ("app.modules.jobs.service", "job_requirements"),
    ("app.modules.applications.service", "update_application"),
    ("app.modules.settings.service", "document_language"),
)


def default_resume_data(user_id: int) -> dict[str, Any] | None:
    """Kullanıcının temel CV'sinin verisi; CV yoksa None."""
    from app.modules.cv import service as cv_service

    resume = cv_service.default_resume(user_id)
    data = resume.data if resume is not None else None
    return dict(data) if isinstance(data, dict) and data else None


def _walk_text(value: Any, lines: list[str]) -> None:
    if isinstance(value, dict):
        for item in value.values():
            _walk_text(item, lines)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _walk_text(item, lines)
    elif isinstance(value, (str, int, float)) and not isinstance(value, bool) and str(value).strip():
        lines.append(str(value).strip())


def resume_text(data: dict[str, Any]) -> str:
    """CV'nin düz metni (iddia denetimi ve LLM girdisi için).

    CV modülü hiçbir satır üretmezse (tanımadığı biçimde eski bir veri) ham değerler satır satır
    verilir; iddia denetiminin karşılaştıracağı bir gövde her zaman olsun diye.
    """
    from app.modules.cv import service as cv_service

    text = str(cv_service.resume_plain_text(data) or "")
    if text.strip():
        return text
    lines: list[str] = []
    _walk_text(data, lines)
    return "\n".join(lines)


def resume_skills(data: dict[str, Any], user_id: int) -> list[str]:
    """CV'deki beceri adları (CV modülünün sözleşme işlevi)."""
    from app.modules.cv import service as cv_service

    return [str(name) for name in cv_service.resume_skills(data) if name]


def job_requirements(job: JobPosting) -> dict[str, Any]:
    """İlanın aradıkları: `{"skills": [...], "text": ...}` (ilanlar modülünün sözleşme işlevi)."""
    from app.modules.jobs import service as jobs_service

    result = jobs_service.job_requirements(job)
    names = [str(name) for name in result.get("skills") or [] if name]
    return {"skills": names, "text": str(result.get("text") or "")}


def attach_to_application(user_id: int, application_id: int, cover_letter_id: int | None) -> None:
    """Başvurunun ön yazısını başvurular modülünün servisiyle yazar (tabloya doğrudan yazılmaz)."""
    from app.modules.applications import service as applications_service

    applications_service.update_application(user_id, application_id, cover_letter_id=cover_letter_id)


def document_language(user_id: int) -> Language:
    """Yeni ön yazının varsayılan dili: Ayarlar > Genel'deki belge dili."""
    from app.modules.settings import service as settings_service

    value = settings_service.document_language(user_id)
    return Language(value) if value in set(Language) else Language.TR


def cv_style(user_id: int) -> tuple[str, tuple[str, ...]]:
    """Temel CV'nin vurgu rengi ve yazı tipleri; ön yazı PDF'i CV ile aynı görünsün diye."""
    from app.modules.cv import pdf as cv_pdf
    from app.modules.cv import schema as cv_schema

    data = default_resume_data(user_id)
    if data is None:
        return DEFAULT_ACCENT, DEFAULT_FONTS
    meta = cv_schema.load(data).meta
    fonts = tuple(str(name) for name in cv_pdf.font_for(meta.font).families)
    accent = str(cv_pdf.accent_for(meta.accent))
    # Renk Typst'e `rgb(...)` olarak gider; beklenen biçimde değilse derlemeyi bozmasın.
    return (accent if _HEX_COLOR_RE.fullmatch(accent) else DEFAULT_ACCENT), fonts or DEFAULT_FONTS

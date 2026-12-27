"""Başka modüllere açılan ince kapılar.

Mülakat modülü ilan, şirket ve başvuru verisine yalnız buradaki işlevlerle, karşı modülün servis
işlevleri üzerinden ulaşır; başka modülün tablosuna doğrudan yazmaz (docs/ARCHITECTURE.md bölüm 4 ve 8):

- `jobs.service.job_requirements(job)`
- `companies.service.company_brief / open_jobs_for / create_note / update_note`
- `applications.service.add_event / timeline_events` ve `applications.timeline.present`

Karşı modüller döngüsel içe aktarma olmasın diye işlev içinde içe aktarılır.
"""

from __future__ import annotations

from typing import Any

from flask import url_for
from werkzeug.routing import BuildError

from app.core.errors import DomainError
from app.core.tenancy import owned
from app.extensions import db
from app.models.company import Company
from app.models.job import JobPosting
from app.web import endpoint_exists


def safe_url(endpoint: str, **values: Any) -> str | None:
    """Uç kayıtlıysa adresi, değilse None (bağlantı gizlenir)."""
    if not endpoint_exists(endpoint):
        return None
    try:
        return url_for(endpoint, **{key: value for key, value in values.items() if value is not None})
    except BuildError:
        return None


def company_brief(user_id: int, company_id: int) -> dict[str, Any]:
    """Şirket özeti (ad, alan adı, şehir, açıklama, araçlar...); başkasının şirketi 404."""
    from app.modules.companies import service as companies

    return dict(companies.company_brief(user_id, company_id))


def open_jobs(user_id: int, company: Company, limit: int = 8) -> list[JobPosting]:
    """Şirketin kullanıcıya görünen açık ilanları."""
    from app.modules.companies import service as companies

    return list(companies.open_jobs_for(user_id, company, limit=limit))


def save_company_note(
    user_id: int, company_id: int, title: str, body: str, source_url: str | None, note_id: int | None = None
) -> int | None:
    """Araştırma notunu şirketler modülüne yazdırır; var olan not güncellenir.

    Şirketler modülü notu kabul etmezse (ör. geçersiz kaynak adresi) None döner; araştırma metni
    yine de sette saklanır.
    """
    from app.models.company import CompanyNote
    from app.modules.companies import service as companies

    existing = (
        db.session.scalar(owned(CompanyNote, user_id).where(CompanyNote.id == note_id))
        if note_id is not None
        else None
    )
    try:
        if existing is not None:
            return int(companies.update_note(user_id, existing.id, title, body, source_url).id)
        return int(companies.create_note(user_id, company_id, title, body, source_url).id)
    except DomainError:
        db.session.rollback()
        return None


def job_requirements(job: JobPosting) -> dict[str, Any]:
    """İlanın aradıkları: `{"skills": [...], "text": ...}` (sözleşme: `jobs.service.job_requirements`)."""
    from app.modules.jobs import service as jobs

    return dict(jobs.job_requirements(job))


def add_application_event(user_id: int, application_id: int, kind: str, data: dict[str, Any]) -> None:
    """Başvurunun zaman çizelgesine olay yazar (sözleşme: `applications.service.add_event`)."""
    from app.modules.applications import service as applications

    applications.add_event(user_id, application_id, kind, data)


def application_timeline(
    user_id: int, application_id: int, tz: str | None, limit: int = 12
) -> list[dict[str, Any]]:
    """Başvurunun son olayları, `ui.timeline` öğeleri olarak."""
    from app.modules.applications import service as applications
    from app.modules.applications import timeline

    events = applications.timeline_events(user_id, application_id, limit=limit)
    return list(timeline.present(events, tz))

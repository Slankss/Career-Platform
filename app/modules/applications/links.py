"""Başka modüllerin sayfalarına bağlantılar.

Uç adları sözleşmedeki sabit adlardır (docs/ARCHITECTURE.md bölüm 8); sorgu parametreleri karşı ucun
okuduğu adlardır (`ats.new?job_id=&version_id=`, `cv.tailor/<id>?job_id=`,
`cover_letters.new?job_id=&application_id=&company_id=`, `interviews.new_set?application_id=...`).
Bir uç kayıtlı değilse bağlantı gizlenir, sayfa bozulmaz; adların doğruluğunu
`tests/modules/applications/test_integration.py` kayıtlı uçlara karşı denetler.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from flask import url_for
from werkzeug.routing import BuildError

from app.models.application import Application, Interview
from app.models.cover_letter import CoverLetter
from app.models.cv import ResumeVersion
from app.models.job import JobPosting
from app.web import endpoint_exists


def safe_url(endpoint: str, **values: Any) -> str | None:
    """Uç kayıtlıysa adresi, değilse None. Değeri None olan parametreler adrese yazılmaz."""
    if not endpoint_exists(endpoint):
        return None
    try:
        return url_for(endpoint, **{key: value for key, value in values.items() if value is not None})
    except BuildError:
        return None


def record_url(
    endpoints: tuple[str, ...], record_id: int | None, names: tuple[str, ...] = ("id",)
) -> str | None:
    """Kayıt sayfası: verilen uç ve yol parametresi adlarından ilk kurulabilen adres."""
    if record_id is None:
        return None
    for endpoint in endpoints:
        for name in names:
            url = safe_url(endpoint, **{name: record_id})
            # Parametre adı tutmadıysa değer sorgu dizgesine düşer; o adres kaydı göstermez.
            if url is not None and "?" not in url:
                return url
    return None


def interview_day_urls(interviews: Iterable[Interview]) -> dict[int, str]:
    """Mülakat kimliği -> görüşme günü sayfası (`interviews.day`): hazırlık özeti ve değerlendirme."""
    urls: dict[int, str] = {}
    for interview in interviews:
        url = safe_url("interviews.day", interview_id=interview.id)
        if url is not None:
            urls[interview.id] = url
    return urls


def detail_links(
    application: Application,
    version: ResumeVersion | None,
    letter: CoverLetter | None,
    tailor_resume_id: int | None = None,
    *,
    job: JobPosting | None,
) -> dict[str, str | None]:
    """Başvuru sayfasındaki modüller arası bağlantılar (olmayan uç için değer None).

    `tailor_resume_id`: "CV'yi ilana göre uyarla" adımında kopyalanacak CV (bağlı sürümün CV'si ya da
    kullanıcının temel CV'si). CV yoksa bağlantı gösterilmez.

    `job`: `service.visible_job` sonucu. İlan artık görünmüyorsa (None) kimliği hiçbir bağlantıya
    yazılmaz: karşı uçlar görünmeyen ilan için 404 verir.
    """
    job_id, company_id = (job.id if job is not None else None), application.company_id
    resume_id = version.resume_id if version is not None else None
    return {
        # ATS denetimi gönderilen sürümü (yoksa kullanıcının varsayılan kaynağını) ilanla karşılaştırır.
        "ats_new": safe_url("ats.new", job_id=job_id, version_id=version.id if version is not None else None),
        "cv_tailor": safe_url("cv.tailor", id=tailor_resume_id, job_id=job_id)
        if tailor_resume_id is not None
        else None,
        "company": record_url(("companies.detail",), company_id),
        "job": record_url(("jobs.detail",), job_id),
        "resume": record_url(("cv.edit",), resume_id, ("id",)),
        "resume_version": record_url(("cv.version_detail",), version.id if version is not None else None),
        "cover_letter": record_url(("cover_letters.detail",), letter.id if letter is not None else None),
        "cover_letter_new": safe_url(
            "cover_letters.new", job_id=job_id, application_id=application.id, company_id=company_id
        ),
        "question_set_new": safe_url(
            "interviews.new_set", application_id=application.id, job_id=job_id, company_id=company_id
        ),
        "reminder_new": safe_url(
            "reminders.new",
            application_id=application.id,
            company_id=company_id,
            next=url_for("applications.detail", id=application.id),
        ),
    }

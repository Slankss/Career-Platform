"""Canlı arama: anahtarlı arama kaynakları (Jooble, Adzuna, Careerjet ...) kullanıcının isteğiyle sorgulanır.

Sonuçlar ortak kataloğa toplu yazılmaz (kaynakların kullanım koşulu); arama işinin sonucunda tutulur ve
kullanıcı yalnız açıkça kaydettiği ilanı, kaynağın atfıyla birlikte, özel ilanı olarak saklar.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from flask import current_app
from sqlalchemy import select

from app.core import http, prefs
from app.core.enums import TaskStatus
from app.core.errors import DomainError, NotFoundError
from app.core.text import normalize_ws
from app.core.timeutil import parse_iso, utcnow
from app.extensions import db
from app.integrations import job_sources
from app.integrations.job_sources import normalize
from app.integrations.job_sources.base import JobProvider, JobQuery, NormalizedJob
from app.models import TaskRun
from app.models.job import JobPosting
from app.modules.jobs import polling, service

TASK_KIND = "jobs.live_search"
MAX_PER_SOURCE = 30
MAX_KEYWORD_CHARS = 120
#: Sonuç iş kaydında tutulduğu için açıklama kısaltılır; tam metin için ilana gidilir.
RESULT_TEXT_CHARS = 3000
#: Aynı kullanıcının art arda aramaları arasındaki en kısa süre (kaynakların günlük kotasını korur).
COOLDOWN_SECONDS = 20
LAST_SEARCH_PREF = "jobs.live_last_at"
_DATE_FIELDS = ("posted_at", "expires_at")

Log = Callable[[str, str], None]


@dataclass(frozen=True, slots=True)
class LiveSource:
    provider: JobProvider
    ready: bool
    message: str


def live_sources() -> list[LiveSource]:
    """Canlı arama kaynakları ve kullanılabilirlik durumları."""
    sources: list[LiveSource] = []
    for provider in job_sources.list_providers(mode="live_search"):
        if not polling.get_state(provider).enabled:
            sources.append(LiveSource(provider, False, polling.SKIP_MESSAGES["disabled"]))
        elif not polling.has_key(provider):
            sources.append(LiveSource(provider, False, polling.SKIP_MESSAGES[polling.STATUS_NEEDS_KEY]))
        else:
            sources.append(LiveSource(provider, True, "Hazır."))
    db.session.commit()
    return sources


def check_cooldown(user_id: int) -> None:
    last = parse_iso(prefs.get_pref(user_id, LAST_SEARCH_PREF))
    if last is not None and utcnow() - last < timedelta(seconds=COOLDOWN_SECONDS):
        raise DomainError(
            f"Art arda arama yapılamıyor. {COOLDOWN_SECONDS} saniye sonra yeniden deneyin.",
            code="live_cooldown",
            status_code=429,
        )


def clean_keywords(value: str | None) -> list[str]:
    text = normalize_ws(value)[:MAX_KEYWORD_CHARS]
    return [text] if text else []


# --- Sonuçların saklanması --------------------------------------------------------------------------


def serialize(job: NormalizedJob) -> dict[str, Any]:
    """İş kaydında saklanacak sade biçim: ham veri ve HTML atılır, açıklama kısaltılır."""
    data = dataclasses.asdict(job)
    text = job.description_text or normalize.html_to_text(job.description_html)
    data["description_text"] = text[:RESULT_TEXT_CHARS]
    data["is_snippet"] = bool(job.is_snippet or len(text) > RESULT_TEXT_CHARS)
    data["description_html"] = ""
    data["raw"] = {}
    # Sonuç sayfası bu adresleri bağlantı olarak çizer: yalnız http(s) adresi kalır.
    data["url"] = normalize.http_url(job.url)
    data["apply_url"] = normalize.http_url(job.apply_url) or None
    for name in _DATE_FIELDS:
        value = data.get(name)
        data[name] = value.isoformat() if isinstance(value, datetime) else None
    return data


def deserialize(data: dict[str, Any]) -> NormalizedJob:
    names = {item.name for item in dataclasses.fields(NormalizedJob)}
    values = {key: value for key, value in data.items() if key in names}
    for name in _DATE_FIELDS:
        values[name] = parse_iso(values.get(name)) if values.get(name) else None
    return NormalizedJob(**values)


# --- Arama ------------------------------------------------------------------------------------------


def _query_source(provider: JobProvider, query: JobQuery) -> tuple[list[NormalizedJob], str | None]:
    state = polling.get_state(provider)
    try:
        jobs = provider.fetch(query=query, credentials=polling.credentials_for(provider), target=None)
        jobs = [job for job in jobs if isinstance(job, NormalizedJob)][:MAX_PER_SOURCE]
        error = None
    except (http.HttpError, DomainError) as exc:
        jobs, error = [], str(getattr(exc, "message", None) or "Kaynağa ulaşılamadı.")
    except Exception as exc:
        current_app.logger.exception("Canlı arama kaynağı beklenmeyen hata verdi: %s", provider.name)
        jobs, error = [], f"Beklenmeyen hata: {type(exc).__name__}"
    state.last_run_at = utcnow()
    state.last_status = polling.STATUS_ERROR if error else polling.STATUS_OK
    state.last_error = error[: polling.MAX_ERROR_CHARS] if error else None
    if error is None:
        state.fetched_count = len(jobs)
    db.session.commit()
    return jobs, error


def run_search(
    user_id: int,
    *,
    keywords: str,
    location: str | None = None,
    country: str | None = None,
    remote_only: bool = False,
    sources: Sequence[str] = (),
    log: Log = lambda _message, _level="info": None,
    is_cancelled: Callable[[], bool] = lambda: False,
) -> dict[str, Any]:
    """Hazır canlı arama kaynaklarını sorgular ve sonucu (saklamadan) döner. Ağ isteği yapar."""
    words = clean_keywords(keywords)
    if not words:
        raise DomainError("Aramak için bir unvan ya da anahtar sözcük yazın.", code="live_empty")
    query = JobQuery(
        keywords=tuple(words),
        location=normalize_ws(location)[:120] or None,
        country=(country or "").strip().upper()[:2] or None,
        remote_only=bool(remote_only),
        limit=MAX_PER_SOURCE,
    )
    wanted = set(sources)
    ready = [s for s in live_sources() if s.ready and (not wanted or s.provider.name in wanted)]
    if not ready:
        raise DomainError(
            "Kullanılabilir canlı arama kaynağı yok. Kaynak anahtarlarını yönetici ekler.",
            code="live_no_source",
        )
    prefs.set_pref(user_id, LAST_SEARCH_PREF, utcnow().isoformat())
    results: list[dict[str, Any]] = []
    errors: list[str] = []
    for source in ready:
        if is_cancelled():
            break
        jobs, error = _query_source(source.provider, query)
        if error is not None:
            errors.append(f"{source.provider.label}: {error}")
            log(f"{source.provider.label}: {error}", "error")
            continue
        log(f"{source.provider.label}: {len(jobs)} sonuç.", "info")
        results.extend(serialize(job) for job in jobs)
    return {
        "query": {"keywords": words[0], "location": query.location or "", "remote_only": query.remote_only},
        "jobs": results,
        "errors": errors,
    }


def get_run(user_id: int, run_id: int) -> TaskRun:
    """Kullanıcının canlı arama işi; başkasının işi ya da başka türde iş 404."""
    run = db.session.get(TaskRun, run_id)
    if run is None or run.user_id != user_id or run.kind != TASK_KIND:
        raise NotFoundError("Arama bulunamadı.")
    return run


def run_results(run: TaskRun) -> list[dict[str, Any]]:
    if run.status != TaskStatus.DONE:
        return []
    jobs = (run.result or {}).get("jobs")
    return [item for item in jobs if isinstance(item, dict)] if isinstance(jobs, list) else []


def stored_keys(user_id: int, results: Sequence[dict[str, Any]]) -> dict[tuple[str, str], int]:
    """Bu sonuçlardan kullanıcının daha önce kaydettikleri: (kaynak, kimlik) -> ilan kimliği."""
    ids = [str(item.get("source_job_id") or "") for item in results]
    if not ids:
        return {}
    stmt = select(JobPosting.source, JobPosting.source_job_id, JobPosting.id).where(
        JobPosting.owner_user_id == user_id, JobPosting.source_job_id.in_(ids)
    )
    return {(source, source_job_id): job_id for source, source_job_id, job_id in db.session.execute(stmt)}


def save_result(user_id: int, run_id: int, index: int) -> JobPosting:
    """Arama sonucundaki tek bir ilanı, kaynağın atfıyla, kullanıcının özel ilanı olarak kaydeder."""
    results = run_results(get_run(user_id, run_id))
    if not 0 <= index < len(results):
        raise NotFoundError("Sonuç bulunamadı.")
    job = service.store_private_job(user_id, deserialize(results[index]))
    service.save_job(user_id, job.id)
    return job

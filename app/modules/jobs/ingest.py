"""İlan içe alma: kaynaklardan gelen `NormalizedJob` kayıtlarını `JobPosting` tablosuna yazar."""

from __future__ import annotations

import json
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from app.core import skills as skill_dictionary
from app.core.enums import (
    EmploymentType,
    JobStatus,
    SalaryPeriod,
    Seniority,
    TrEligible,
    WorkplaceType,
)
from app.core.text import normalize_company_name, normalize_ws
from app.core.timeutil import ensure_utc, utcnow
from app.extensions import db
from app.integrations import job_sources
from app.integrations.job_sources import email_alerts, normalize
from app.integrations.job_sources.base import NormalizedJob
from app.models import Company
from app.models.job import JobPosting

CHUNK_SIZE = 400
MAX_RAW_CHARS = 20_000
MAX_SKILLS = 60
MAX_TAGS = 30
MAX_ERRORS = 20
#: Yalnız sahibinin özel ilanı olarak saklanabilen kaynaklar (kullanıcının posta kutusundan gelir).
OWNER_ONLY_SOURCES: frozenset[str] = frozenset(email_alerts.ALERT_SOURCES.values())

#: Var olan kayıtla karşılaştırılan (kaynak değiştirirse güncellenen) sütunlar.
CONTENT_FIELDS: tuple[str, ...] = (
    "url", "apply_url", "title", "title_norm", "company_name", "company_name_norm", "location_raw",
    "country", "city", "workplace_type", "tr_eligible", "employment_type", "seniority", "salary_min",
    "salary_max", "salary_currency", "salary_period", "description_html", "description_text", "is_snippet",
    "skills", "tags", "posted_at", "expires_at", "dedupe_hash", "attribution",
)  # fmt: skip


#: Ayrıntı sayfasından gelen alanlar: özet kayıt bunları düşüremez (bkz. `_apply`). `dedupe_hash` şehir ve
#: çalışma biçiminden türetilir; onlar korunurken özetin eksik bilgiyle hesapladığı değer yazılmaz.
_DETAIL_FIELDS = frozenset({"description_html", "description_text", "is_snippet", "skills", "dedupe_hash"})
_BLANK_ENUMS = frozenset({"unknown", ""})


def _is_blank(value: Any) -> bool:
    if value is None or value == "" or value == [] or value == {}:
        return True
    return str(getattr(value, "value", "x")) in _BLANK_ENUMS


@dataclass(slots=True)
class IngestStats:
    """Bir içe alma turunun özeti."""

    created: int = 0
    updated: int = 0
    unchanged: int = 0
    #: Yeni eklenen, ama ortak katalogda başka bir kaynaktaki eşiyle (`dedupe_hash`) gruplanan kayıtlar.
    #: Kayıt saklanır (kaynağı kapanınca izlenebilsin diye); listede grubun yalnız ilk kaydı gösterilir.
    duplicates: int = 0
    #: Zorunlu alanı eksik ya da geçersiz olduğu için atlananlar.
    skipped: int = 0
    errors: list[str] = field(default_factory=list)
    #: Bu turda eklenen ya da güncellenen kayıtların kimlikleri (çağıran kaydı açmak için kullanır).
    job_ids: list[int] = field(default_factory=list)

    @property
    def total(self) -> int:
        return self.created + self.updated + self.unchanged + self.duplicates + self.skipped


# --- Alan temizliği ---------------------------------------------------------------------------------


def _enum[E: StrEnum](enum_cls: type[E], value: Any, default: E | None = None) -> E | None:
    try:
        return enum_cls(str(value).strip().lower()) if value else default
    except ValueError:
        return default


def _amount(value: Any) -> int | None:
    try:
        number = int(float(value))
    except (TypeError, ValueError, OverflowError):
        return None
    return number if 0 < number < 2**31 else None


def _moment(value: Any, *, not_after: datetime | None = None) -> datetime | None:
    if not isinstance(value, datetime):
        return None
    moment = ensure_utc(value)
    # Kaynağın saat hatası ilanı "gelecekte yayınlanmış" göstermesin.
    return min(moment, not_after) if not_after is not None else moment


def _clip_list(values: Iterable[Any], limit: int, length: int) -> list[str]:
    result: list[str] = []
    for value in values:
        text = normalize_ws(str(value))[:length] if isinstance(value, str) else ""
        if text and text not in result:
            result.append(text)
    return result[:limit]


def _skills(job: NormalizedJob, text: str) -> list[str]:
    """Kanonik beceriler. Kaynak kanonik ad verdiyse metin yeniden taranmaz (toplu çekimde pahalıdır)."""
    given = _clip_list(job.skills, MAX_SKILLS, 120)
    if given and all(skill_dictionary.canonical(name) == name for name in given):
        return given
    return normalize.skill_names(job.title, text, tags=[*given, *job.tags], limit=MAX_SKILLS)


def _raw(job: NormalizedJob) -> dict[str, Any]:
    try:
        size = len(json.dumps(job.raw, default=str))
    except (TypeError, ValueError):
        return {}
    return dict(job.raw) if size <= MAX_RAW_CHARS else {}


def _attribution(job: NormalizedJob) -> str | None:
    provider = job_sources.get(job.source)
    text = normalize_ws(job.attribution or getattr(provider, "attribution", None) or "")
    return text[:200] or None


def clean_values(job: NormalizedJob, now: datetime) -> dict[str, Any] | None:
    """`NormalizedJob` -> sütun değerleri; zorunlu alan eksikse None. HTML burada yeniden temizlenir."""
    source = normalize_ws(job.source)[:40]
    source_job_id = normalize_ws(job.source_job_id)[:200]
    title = normalize_ws(job.title)[:300]
    if not source or not source_job_id or not title:
        return None
    html = normalize.clean_html(job.description_html)
    text = normalize.squeeze_lines(job.description_text) or normalize.html_to_text(html)
    text = text[: normalize.MAX_DESCRIPTION_CHARS]
    company = normalize_ws(job.company_name)[:200]
    city = normalize_ws(job.city or "")[:100] or None
    workplace = _enum(WorkplaceType, job.workplace_type, WorkplaceType.UNKNOWN)
    country = (job.country or "").strip().upper()
    currency = (job.salary_currency or "").strip().upper()
    salary_min, salary_max = _amount(job.salary_min), _amount(job.salary_max)
    has_salary = salary_min is not None or salary_max is not None
    return {
        "source": source,
        "source_job_id": source_job_id,
        "url": normalize.http_url(job.url) or None,
        "apply_url": normalize.http_url(job.apply_url) or None,
        "title": title,
        "title_norm": normalize.normalize_title(title)[:300],
        "company_name": company,
        "company_name_norm": normalize_company_name(company)[:200],
        "location_raw": normalize_ws(job.location_raw)[:300],
        "country": country if len(country) == 2 and country.isalpha() else None,
        "city": city,
        "workplace_type": workplace,
        "tr_eligible": _enum(TrEligible, job.tr_eligible, TrEligible.UNKNOWN),
        "employment_type": _enum(EmploymentType, job.employment_type),
        "seniority": _enum(Seniority, job.seniority),
        "salary_min": salary_min,
        "salary_max": salary_max,
        "salary_currency": currency if has_salary and len(currency) == 3 and currency.isalpha() else None,
        "salary_period": _enum(SalaryPeriod, job.salary_period) if has_salary else None,
        "description_html": html or normalize.text_to_html(text),
        "description_text": text,
        "is_snippet": bool(job.is_snippet),
        "skills": _skills(job, text),
        "tags": _clip_list(job.tags, MAX_TAGS, 60),
        "posted_at": _moment(job.posted_at, not_after=now),
        "expires_at": _moment(job.expires_at),
        "dedupe_hash": normalize.dedupe_hash(company, title, city, workplace.value if workplace else None),
        "attribution": _attribution(job),
        "raw": _raw(job),
    }


# --- Yazma ------------------------------------------------------------------------------------------


def _owner_filter(owner_user_id: int | None) -> Any:
    column = JobPosting.owner_user_id
    return column.is_(None) if owner_user_id is None else column == owner_user_id


def _existing(owner_user_id: int | None, source: str, source_job_ids: Sequence[str]) -> dict[str, JobPosting]:
    """Aynı sahip altındaki var olan kayıtlar. Başka sahibin kaydı hiçbir koşulda dönmez."""
    found: dict[str, JobPosting] = {}
    for start in range(0, len(source_job_ids), CHUNK_SIZE):
        chunk = source_job_ids[start : start + CHUNK_SIZE]
        stmt = select(JobPosting).where(
            _owner_filter(owner_user_id), JobPosting.source == source, JobPosting.source_job_id.in_(chunk)
        )
        found.update({row.source_job_id: row for row in db.session.scalars(stmt)})
    return found


def _twin_hashes(hashes: set[str], source: str) -> set[str]:
    """Ortak katalogda başka bir kaynaktan açık eşi bulunan özetler."""
    if not hashes:
        return set()
    stmt = select(JobPosting.dedupe_hash).where(
        JobPosting.owner_user_id.is_(None),
        JobPosting.status == JobStatus.OPEN,
        JobPosting.source != source,
        JobPosting.dedupe_hash.in_(hashes),
    )
    return {value for value in db.session.scalars(stmt) if value}


def _company_ids(owner_user_id: int | None, names: set[str]) -> dict[str, int]:
    """Özel ilanı kullanıcının kendi şirket kaydına bağlamak için ad -> kimlik. Ortak ilan bağlanmaz."""
    if owner_user_id is None or not names:
        return {}
    stmt = select(Company.name_norm, Company.id).where(
        Company.user_id == owner_user_id, Company.name_norm.in_(names)
    )
    return {row[0]: row[1] for row in db.session.execute(stmt)}


def _apply(row: JobPosting, values: dict[str, Any]) -> bool:
    """Değişen içerik alanlarını yazar; bir şey değiştiyse True."""
    changed = False
    # Ayrıntısı daha önce alınmış ilan, sonraki taramada yalnız özet olarak gelirse (kaynak her turda
    # sınırlı sayıda ayrıntı çeker) kayıtlı açıklama özetle ezilmez.
    keep_detail = bool(values["is_snippet"]) and not row.is_snippet and bool(row.description_text)
    for name in CONTENT_FIELDS:
        if keep_detail and (name in _DETAIL_FIELDS or _is_blank(values[name])):
            # Liste satırı ülke, son başvuru, çalışma türü gibi alanları taşımaz: boş gelen değer,
            # ayrıntıdan alınmış dolu değeri silmez.
            continue
        if getattr(row, name) != values[name]:
            setattr(row, name, values[name])
            changed = True
    if changed:
        row.raw = values["raw"]
    return changed


def _touch(row: JobPosting, values: dict[str, Any], now: datetime, board_id: int | None) -> bool:
    """Var olan kaydı günceller; değiştiyse True. Kullanıcının özel ilanının içeriğine dokunulmaz."""
    row.last_seen_at = now
    if row.owner_user_id is not None:
        return False
    changed = _apply(row, values)
    if row.status != JobStatus.OPEN:
        row.status = JobStatus.OPEN
        changed = True
    if board_id is not None and row.board_id != board_id:
        row.board_id = board_id
    return changed


def _prepare(jobs: Sequence[NormalizedJob], stats: IngestStats, now: datetime) -> dict[str, dict[str, Any]]:
    """Temiz değerler; kaynağa göre gruplanır, tur içinde tekilleştirilir: `{kaynak: {kimlik: değerler}}`."""
    grouped: dict[str, dict[str, Any]] = {}
    for job in jobs:
        values = clean_values(job, now) if isinstance(job, NormalizedJob) else None
        if values is None:
            stats.skipped += 1
            continue
        bucket = grouped.setdefault(values["source"], {})
        if values["source_job_id"] in bucket:
            stats.skipped += 1
            continue
        bucket[values["source_job_id"]] = values
    return grouped


def _write_source(
    source: str,
    rows: dict[str, dict[str, Any]],
    owner_user_id: int | None,
    board_id: int | None,
    stats: IngestStats,
    now: datetime,
) -> None:
    existing = _existing(owner_user_id, source, list(rows))
    new_values = [values for key, values in rows.items() if key not in existing]
    twins = (
        _twin_hashes({v["dedupe_hash"] for v in new_values if v["dedupe_hash"]}, source)
        if owner_user_id is None
        else set()
    )
    companies = _company_ids(owner_user_id, {v["company_name_norm"] for v in new_values})
    touched: list[JobPosting] = []
    for key, values in rows.items():
        row = existing.get(key)
        if row is not None:
            if _touch(row, values, now, board_id):
                stats.updated += 1
                touched.append(row)
            else:
                stats.unchanged += 1
            continue
        row = JobPosting(
            owner_user_id=owner_user_id,
            board_id=board_id if owner_user_id is None else None,
            company_id=companies.get(values["company_name_norm"]),
            first_seen_at=now,
            last_seen_at=now,
            status=JobStatus.OPEN,
            **values,
        )
        db.session.add(row)
        touched.append(row)
        if values["dedupe_hash"] in twins:
            stats.duplicates += 1
        else:
            stats.created += 1
    db.session.flush()
    stats.job_ids.extend(row.id for row in touched)


def upsert_jobs(
    jobs: list[NormalizedJob], owner_user_id: int | None = None, *, board_id: int | None = None
) -> IngestStats:
    """İlanları ekler ya da günceller; arama anahtarı (`owner_user_id`, `source`, `source_job_id`).

    `owner_user_id` boşsa kayıtlar ortak kataloğa girer; doluysa o kullanıcının özel ilanı olur.
    Var olan kayıt yalnız aynı sahip altında aranır: başka kullanıcının özel ilanı ya da ortak
    katalogdaki eşi asla güncellenmez (veritabanında sahibe göre iki ayrı benzersiz dizin vardır).
    Kullanıcının var olan özel ilanı yeniden gelirse içeriği ezilmez (elle düzenlemiş olabilir);
    yalnız `last_seen_at` ilerler. Açıklama HTML'i nh3 ile yeniden temizlenir, beceriler
    `core.skills` ile çıkarılır. `board_id` ortak katalog kaydını şirket panosuna bağlar. Commit eder.
    """
    stats = IngestStats()
    now = utcnow()
    if owner_user_id is None:
        # Bir kullanıcının posta kutusundan çıkan ilan ortak kataloğa (başka kullanıcılara) asla yazılmaz.
        personal = [job for job in jobs if getattr(job, "source", None) in OWNER_ONLY_SOURCES]
        if personal:
            jobs = [job for job in jobs if getattr(job, "source", None) not in OWNER_ONLY_SOURCES]
            stats.skipped += len(personal)
            stats.errors.append("E-posta uyarısından gelen ilanlar ortak kataloğa yazılamaz; atlandı.")
    grouped = _prepare(jobs, stats, now)
    try:
        for source, rows in grouped.items():
            _write_source(source, rows, owner_user_id, board_id, stats, now)
        db.session.commit()
    except IntegrityError:
        # Aynı kaynağı iki süreç aynı anda yazdıysa bu tur bırakılır; sonraki tur kaldığı yerden sürer.
        db.session.rollback()
        failed = stats.total
        stats.created = stats.updated = stats.unchanged = stats.duplicates = 0
        stats.skipped = failed
        stats.job_ids.clear()
        stats.errors.append("Kayıtlar başka bir işlemle çakıştı; bu tur atlandı.")
    return stats


# --- Kapatma ----------------------------------------------------------------------------------------


def _close(*conditions: Any) -> int:
    """Koşula uyan açık ORTAK ilanları kapatır. Özel ilanlar hiçbir zaman kendiliğinden kapanmaz."""
    result = db.session.execute(
        update(JobPosting)
        .where(JobPosting.owner_user_id.is_(None), JobPosting.status == JobStatus.OPEN, *conditions)
        .values(status=JobStatus.CLOSED)
        .execution_options(synchronize_session=False)
    )
    db.session.commit()
    db.session.expire_all()
    return int(result.rowcount or 0)


def close_missing_from_board(board_id: int, seen_job_ids: Iterable[str]) -> int:
    """Pano tam listesini verir: listede artık olmayan ilanlar kapanmıştır."""
    seen = set(seen_job_ids)
    stmt = select(JobPosting.id, JobPosting.source_job_id).where(
        JobPosting.owner_user_id.is_(None),
        JobPosting.board_id == board_id,
        JobPosting.status == JobStatus.OPEN,
    )
    gone = [job_id for job_id, source_job_id in db.session.execute(stmt) if source_job_id not in seen]
    closed = 0
    for start in range(0, len(gone), CHUNK_SIZE):
        closed += _close(JobPosting.id.in_(gone[start : start + CHUNK_SIZE]))
    return closed


def close_stale_on_board(board_id: int, not_seen_since: datetime) -> int:
    """Listesi üst sınırda kesilen pano: tam liste bilinmez, yalnız uzun süredir görülmeyenler kapanır."""
    return _close(
        JobPosting.owner_user_id.is_(None),
        JobPosting.board_id == board_id,
        JobPosting.last_seen_at < not_seen_since,
    )


def close_stale(source: str, not_seen_since: datetime) -> int:
    """Toplu beslemeler yalnız son ilanları verebilir: uzun süredir görülmeyenler kapatılır."""
    return _close(
        JobPosting.source == source, JobPosting.board_id.is_(None), JobPosting.last_seen_at < not_seen_since
    )


def close_expired(now: datetime | None = None) -> int:
    """Son başvuru tarihi geçmiş ilanları kapatır."""
    return _close(JobPosting.expires_at.is_not(None), JobPosting.expires_at < (now or utcnow()))

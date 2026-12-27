"""Başvurular iş kuralları. Bölüm 8'deki imzalar modüller arası sözleşmedir (docs/ARCHITECTURE.md).

Başka modüller `applications` tablolarına yalnız bu işlevlerle yazar.
"""

from __future__ import annotations

import copy
import logging
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import func, select
from sqlalchemy.orm import selectinload

from app.core import events, files, prefs
from app.core import notify as notifications
from app.core.enums import (
    APPLICATION_CLOSED_STAGES,
    APPLICATION_PIPELINE,
    ApplicationChannel,
    ApplicationStage,
    EventSource,
    InterviewKind,
    InterviewOutcome,
    MessageStatus,
    status_meta,
)
from app.core.errors import DomainError
from app.core.tenancy import get_owned_or_404, get_visible_or_404, owned, visible
from app.core.text import fold, normalize_company_name, normalize_ws, tr_sort_key
from app.core.timeutil import day_bounds, ensure_utc, utcnow
from app.extensions import db
from app.models.application import Application, ApplicationEvent, ApplicationSnapshot, Interview
from app.models.company import Company
from app.models.cover_letter import CoverLetter
from app.models.cv import ResumeVersion
from app.models.job import JobPosting
from app.models.outreach import OutreachMessage

logger = logging.getLogger(__name__)

RULES_PREF_KEY = "applications.rules"
TIMELINE_LIMIT = 200
DOCUMENT_CHOICE_LIMIT = 100
COMPANY_SUGGESTION_LIMIT = 300
_JOB_CHUNK = 500

_S = ApplicationStage
#: Yanıt beklenen aşamalar: yalnız bunlardan "Yanıt yok" durumuna geçilir.
AWAITING_STAGES: tuple[ApplicationStage, ...] = (_S.APPLIED, _S.SCREENING, _S.INTERVIEW)
#: Panoda "sonuçlandı" sayılan ve toplu arşivlenebilen aşamalar.
FINISHED_STAGES: tuple[ApplicationStage, ...] = (_S.ACCEPTED, _S.REJECTED, _S.WITHDRAWN, _S.NO_RESPONSE)
_CAN_ACCEPT = frozenset({_S.INTERVIEW, _S.OFFER})
_CAN_REJECT = frozenset({_S.APPLIED, _S.SCREENING, _S.INTERVIEW, _S.OFFER, _S.NO_RESPONSE})
_NOT_APPLIED_YET = frozenset({_S.SAVED, _S.PREPARING, _S.WITHDRAWN})


class EventKind(StrEnum):
    """Zaman çizelgesi olay türleri. Başka modüller kendi türünü de ekleyebilir (genel satır görünür)."""

    CREATED = "created"
    STAGE_CHANGED = "stage_changed"
    NOTE = "note"
    EMAIL_SENT = "email_sent"
    REPLY_RECEIVED = "reply_received"
    INTERVIEW_SCHEDULED = "interview_scheduled"
    INTERVIEW_UPDATED = "interview_updated"
    INTERVIEW_REMOVED = "interview_removed"
    #: Mülakat sonrası değerlendirme; `interviews` modülü `add_event` ile yazar.
    INTERVIEW_DEBRIEF = "interview_debrief"
    REMINDER_CREATED = "reminder_created"
    REMINDER_DONE = "reminder_done"
    SNAPSHOT = "snapshot"
    DOCUMENT_LINKED = "document_linked"
    ARCHIVED = "archived"
    UNARCHIVED = "unarchived"
    NO_RESPONSE_SUGGESTED = "no_response_suggested"


# --- Otomatik kurallar (tercih) -------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Rules:
    """Kullanıcının otomatik kural tercihleri (`Preference "applications.rules"`)."""

    follow_up_enabled: bool = True
    follow_up_days: int = 7
    no_response_days: int = 21
    no_response_auto: bool = False
    reply_moves_to_screening: bool = False


def _days(value: Any, default: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return number if 1 <= number <= 365 else default


def get_rules(user_id: int) -> Rules:
    raw = prefs.get_pref(user_id, RULES_PREF_KEY, {})
    raw = raw if isinstance(raw, dict) else {}
    defaults = Rules()
    return Rules(
        follow_up_enabled=bool(raw.get("follow_up_enabled", defaults.follow_up_enabled)),
        follow_up_days=_days(raw.get("follow_up_days"), defaults.follow_up_days),
        no_response_days=_days(raw.get("no_response_days"), defaults.no_response_days),
        no_response_auto=bool(raw.get("no_response_auto", defaults.no_response_auto)),
        reply_moves_to_screening=bool(raw.get("reply_moves_to_screening", defaults.reply_moves_to_screening)),
    )


def set_rules(user_id: int, rules: Rules) -> Rules:
    for days in (rules.follow_up_days, rules.no_response_days):
        if not 1 <= int(days) <= 365:
            raise DomainError("Gün sayısı 1 ile 365 arasında olmalı.", code="rules_days")
    prefs.set_pref(user_id, RULES_PREF_KEY, asdict(rules))
    return rules


# --- Yardımcılar ----------------------------------------------------------------------------------


def parse_stage(value: Any) -> ApplicationStage:
    try:
        return ApplicationStage(str(value))
    except ValueError:
        raise DomainError("Bilinmeyen başvuru aşaması.", code="stage_unknown") from None


def parse_channel(value: Any) -> ApplicationChannel:
    try:
        return ApplicationChannel(str(value))
    except ValueError:
        raise DomainError("Bilinmeyen başvuru kanalı.", code="channel_unknown") from None


def _clip(value: Any, length: int) -> str:
    return normalize_ws(str(value or ""))[:length]


def clean_url(value: Any) -> str | None:
    """Yalnız http/https bağlantı saklanır (`javascript:` gibi şemalar bağlantı olarak çizilmesin)."""
    text = str(value or "").strip()
    if not text:
        return None
    parts = urlsplit(text)
    if parts.scheme not in ("http", "https") or not parts.netloc or len(text) > 1000:
        raise DomainError(
            "Bağlantı http:// ya da https:// ile başlayan geçerli bir adres olmalı.", code="url"
        )
    return text


def safe_url(value: Any) -> str | None:
    """Başka modülden (ilan kaydı) gelen bağlantı: http/https değilse hiç saklanmaz, hata da verilmez."""
    try:
        return clean_url(value)
    except DomainError:
        return None


def _aware(value: datetime | None) -> datetime | None:
    return ensure_utc(value) if value is not None else None


def implies_applied(stage: ApplicationStage) -> bool:
    """Bu aşamaya gelen başvuru yapılmış sayılır mı? (Kaydedildi, Hazırlanıyor ve Çekildim sayılmaz.)"""
    return stage not in _NOT_APPLIED_YET


def allowed_targets(current: ApplicationStage) -> tuple[ApplicationStage, ...]:
    """`current` aşamasından geçilebilecek aşamalar (pano menüsü ve doğrulama aynı listeyi kullanır).

    Ana hat içinde ileri-geri serbesttir (kullanıcı düzeltme yapabilsin). Kısıtlar: "Kabul" yalnız mülakat
    ya da tekliften sonra; "Reddedildi" başvuru yapıldıktan sonra; "Yanıt yok" yalnız yanıt beklenen
    aşamalardan; reddedilmiş ya da çekilmiş başvuru önce ana hatta geri alınır.
    """
    targets = [
        stage
        for stage in APPLICATION_PIPELINE
        if stage != current and (stage != _S.ACCEPTED or current in _CAN_ACCEPT)
    ]
    if current in _CAN_REJECT:
        targets.append(_S.REJECTED)
    if current not in (_S.WITHDRAWN, _S.REJECTED):
        targets.append(_S.WITHDRAWN)
    if current in AWAITING_STAGES:
        targets.append(_S.NO_RESPONSE)
    return tuple(targets)


def _validate_transition(old: ApplicationStage, new: ApplicationStage) -> None:
    if old == new:
        raise DomainError("Başvuru zaten bu aşamada.", code="stage_unchanged")
    if new not in allowed_targets(old):
        old_label = status_meta("application_stage", old).label
        new_label = status_meta("application_stage", new).label
        raise DomainError(
            f"«{old_label}» aşamasındaki başvuru doğrudan «{new_label}» aşamasına alınamaz.",
            code="stage_transition",
        )


def _new_event(
    application: Application,
    kind: str,
    data: dict[str, Any] | None = None,
    source: str = EventSource.MANUAL,
    occurred_at: datetime | None = None,
) -> ApplicationEvent:
    kind = str(kind).strip()
    if not kind or len(kind) > 40:
        raise DomainError("Geçersiz olay türü.", code="event_kind")
    try:
        source_enum = EventSource(str(source))
    except ValueError:
        raise DomainError("Bilinmeyen olay kaynağı.", code="event_source") from None
    event = ApplicationEvent(
        application_id=application.id,
        user_id=application.user_id,
        kind=kind,
        data=dict(data or {}),
        source=source_enum,
        occurred_at=_aware(occurred_at) or utcnow(),
    )
    db.session.add(event)
    return event


def get_application(user_id: int, application_id: int) -> Application:
    return get_owned_or_404(Application, application_id, user_id)


def visible_job(user_id: int, application: Application) -> JobPosting | None:
    """Başvurunun bağlı olduğu ilan; kullanıcı ilanı artık göremiyorsa (yayından kalktıysa) None.

    `Application.job` ilişkisi görünürlük süzgeci uygulamaz; ilan her yerde bu işlevle okunur. Aksi
    halde yayından kaldırılan ilanın sahibinin sonradan yazdığı özel metin başvuru sahibine sızar.
    """
    if application.job_id is None:
        return None
    return db.session.scalars(visible(JobPosting, user_id).where(JobPosting.id == application.job_id)).first()


def visible_job_sources(user_id: int, applications: list[Application]) -> dict[int, str]:
    """İlan kimliği -> kaynak anahtarı; yalnız kullanıcının hâlâ görebildiği ilanlar için (toplu okuma)."""
    job_ids = sorted({application.job_id for application in applications if application.job_id})
    sources: dict[int, str] = {}
    for start in range(0, len(job_ids), _JOB_CHUNK):
        rows = db.session.execute(
            visible(JobPosting, user_id)
            .where(JobPosting.id.in_(job_ids[start : start + _JOB_CHUNK]))
            .with_only_columns(JobPosting.id, JobPosting.source)
        )
        sources.update({job_id: source for job_id, source in rows if source})
    return sources


# --- Şirket çözümleme -----------------------------------------------------------------------------


def resolve_company(user_id: int, name: str | None) -> Company | None:
    """Ada göre kullanıcının şirketini bulur; yoksa şirketler modülüne oluşturtur. Ad boşsa None.

    Şirket tablosuna yalnız `companies.service.find_or_create_company` yazar (commit etmez; kayıt
    başvuruyla aynı işlemde saklanır).
    """
    from app.modules.companies import service as companies_service

    name = normalize_ws(name)
    name_norm = normalize_company_name(name)
    if not name_norm:
        return None
    existing = db.session.scalars(
        owned(Company, user_id).where(Company.name_norm == name_norm).order_by(Company.id)
    ).first()
    if existing is not None:
        return existing
    return companies_service.find_or_create_company(user_id, name, commit=False)


# --- Oluşturma ve güncelleme ----------------------------------------------------------------------

_TEXT_LIMITS = {"location": 200, "salary_note": 200, "next_action": 300, "referrer": 200, "company_name": 200}
_CREATE_FIELDS = frozenset(
    {*_TEXT_LIMITS, "source_url", "notes", "next_action_at", "resume_version_id", "cover_letter_id"}
    | {"applied_at", "source"}
)
_UPDATE_FIELDS = (_CREATE_FIELDS - {"source"}) | {"title", "company_id", "job_id", "channel"}


def _check_documents(user_id: int, resume_version_id: int | None, cover_letter_id: int | None) -> None:
    if resume_version_id is not None:
        get_owned_or_404(ResumeVersion, resume_version_id, user_id)
    if cover_letter_id is not None:
        get_owned_or_404(CoverLetter, cover_letter_id, user_id)


def _clean_title(title: Any) -> str:
    cleaned = _clip(title, 300)
    if not cleaned:
        raise DomainError("Başvurunun unvanı boş olamaz.", code="title_empty")
    return cleaned


def _apply_fields(application: Application, fields: dict[str, Any]) -> None:
    """Doğrulanmış serbest alanları başvuruya yazar (kimlik alanları çağıran tarafından denetlenmiştir)."""
    for name, limit in _TEXT_LIMITS.items():
        if name in fields:
            setattr(application, name, _clip(fields[name], limit))
    if "notes" in fields:
        application.notes = str(fields["notes"] or "").strip()
    if "source_url" in fields:
        application.source_url = clean_url(fields["source_url"])
    for name in ("next_action_at", "applied_at"):
        if name in fields:
            setattr(application, name, _aware(fields[name]))
    for name in ("resume_version_id", "cover_letter_id"):
        if name in fields:
            setattr(application, name, fields[name])


def create_application(
    user_id: int,
    *,
    title: str,
    company_id: int | None = None,
    job_id: int | None = None,
    channel: str = "other",
    stage: str = "saved",
    **fields: Any,
) -> Application:
    """Başvuru oluşturur, `application_created` olayını yayar.

    `fields`: company_name, source_url, location, salary_note, notes, next_action, next_action_at, referrer,
    resume_version_id, cover_letter_id, applied_at ve olayın kaynağı için `source`.
    """
    unknown = set(fields) - _CREATE_FIELDS
    if unknown:
        raise TypeError(f"Bilinmeyen başvuru alanı: {', '.join(sorted(unknown))}")
    source = fields.pop("source", EventSource.MANUAL)
    stage_enum, channel_enum = parse_stage(stage), parse_channel(channel)
    job = get_visible_or_404(JobPosting, job_id, user_id) if job_id is not None else None
    if company_id is not None:
        # Şirket kaydı sonradan silinirse başvuruda adı kalsın diye ad ayrıca saklanır.
        fields["company_name"] = get_owned_or_404(Company, company_id, user_id).name
    _check_documents(user_id, fields.get("resume_version_id"), fields.get("cover_letter_id"))

    now = utcnow()
    application = Application(
        user_id=user_id,
        title=_clean_title(title),
        company_id=company_id,
        job_id=job.id if job is not None else None,
        channel=channel_enum,
        stage=stage_enum,
        stage_changed_at=now,
    )
    if job is not None:
        _prefill_from_job(application, job, user_id)
    _apply_fields(application, fields)
    if application.applied_at is None and implies_applied(stage_enum):
        application.applied_at = now
    db.session.add(application)
    db.session.flush()
    _new_event(
        application, EventKind.CREATED, {"stage": stage_enum.value, "channel": channel_enum.value}, source
    )
    db.session.commit()
    if stage_enum == _S.APPLIED:
        _snapshot_quietly(user_id, application.id)
    events.emit(events.application_created, user_id=user_id, application_id=application.id)
    return application


def _prefill_from_job(application: Application, job: JobPosting, user_id: int) -> None:
    application.source_url = safe_url(job.apply_url) or safe_url(job.url)
    application.location = _clip(job.location_raw, 200)
    if application.company_id is None:
        linked = job.company_id is not None and db.session.scalar(
            select(Company.id).where(Company.id == job.company_id, Company.user_id == user_id)
        )
        if linked:
            application.company_id = job.company_id
        else:
            application.company_name = _clip(job.company_name, 200)


def update_application(user_id: int, application_id: int, **fields: Any) -> Application:
    """Başvurunun düzenlenebilir alanlarını günceller (aşama `change_stage` ile değişir)."""
    unknown = set(fields) - _UPDATE_FIELDS
    if unknown:
        raise TypeError(f"Bilinmeyen başvuru alanı: {', '.join(sorted(unknown))}")
    application = get_application(user_id, application_id)
    before = (application.resume_version_id, application.cover_letter_id)
    if "title" in fields:
        application.title = _clean_title(fields["title"])
    if "channel" in fields:
        application.channel = parse_channel(fields["channel"])
    if fields.get("company_id") is not None:
        fields["company_name"] = get_owned_or_404(Company, fields["company_id"], user_id).name
    if "company_id" in fields:
        application.company_id = fields["company_id"]
    if fields.get("job_id") is not None:
        get_visible_or_404(JobPosting, fields["job_id"], user_id)
    if "job_id" in fields:
        application.job_id = fields["job_id"]
    _check_documents(user_id, fields.get("resume_version_id"), fields.get("cover_letter_id"))
    _apply_fields(application, fields)
    _log_document_changes(application, before)
    db.session.commit()
    return application


def _log_document_changes(application: Application, before: tuple[int | None, int | None]) -> None:
    resume_before, letter_before = before
    if application.resume_version_id and application.resume_version_id != resume_before:
        _new_event(
            application,
            EventKind.DOCUMENT_LINKED,
            {"document": "resume_version", "id": application.resume_version_id},
        )
    if application.cover_letter_id and application.cover_letter_id != letter_before:
        _new_event(
            application,
            EventKind.DOCUMENT_LINKED,
            {"document": "cover_letter", "id": application.cover_letter_id},
        )


def delete_application(user_id: int, application_id: int) -> None:
    """Başvuruyu geçmişi, mülakatları, arşiv kayıtları ve bağlı hatırlatmalarıyla siler."""
    application = get_application(user_id, application_id)
    stored = db.session.scalars(
        select(ApplicationSnapshot.resume_pdf).where(
            ApplicationSnapshot.application_id == application.id,
            ApplicationSnapshot.user_id == user_id,
            ApplicationSnapshot.resume_pdf.is_not(None),
        )
    ).all()
    db.session.delete(application)
    db.session.commit()
    for name in stored:
        files.delete(user_id, "snapshots", name)


def delete_counts(user_id: int, application_id: int) -> dict[str, int]:
    """Başvuruyla birlikte silinecek kayıtların gerçek sayıları (silme onayında gösterilir)."""
    from app.models.reminder import Reminder

    application = get_application(user_id, application_id)

    def count(model: Any) -> int:
        stmt = select(func.count()).select_from(model)
        return int(
            db.session.scalar(stmt.where(model.user_id == user_id, model.application_id == application.id))
            or 0
        )

    return {
        "events": count(ApplicationEvent),
        "interviews": count(Interview),
        "snapshots": count(ApplicationSnapshot),
        "reminders": count(Reminder),
    }


# --- Aşama, olay, not -----------------------------------------------------------------------------


def change_stage(
    user_id: int, application_id: int, new_stage: str, source: str = "manual", note: str | None = None
) -> Application:
    """Aşamayı değiştirir, olay kaydı ekler, `application_stage_changed` olayını yayar.

    Geçiş `allowed_targets` ile doğrulanır. Başvuru yapılmış sayılan bir aşamaya ilk gelişte
    `applied_at` dolar; "Başvuruldu" aşamasında başvuru anı arşivi kendiliğinden alınır.
    """
    application = get_application(user_id, application_id)
    new = parse_stage(new_stage)
    old = application.stage
    _validate_transition(old, new)
    now = utcnow()
    application.stage = new
    application.stage_changed_at = now
    if application.applied_at is None and implies_applied(new):
        application.applied_at = now
    data: dict[str, Any] = {"old": old.value, "new": new.value}
    if note and note.strip():
        data["note"] = note.strip()[:2000]
    _new_event(application, EventKind.STAGE_CHANGED, data, source)
    db.session.commit()
    if new == _S.APPLIED:
        _snapshot_quietly(user_id, application.id)
    events.emit(
        events.application_stage_changed,
        user_id=user_id,
        application_id=application.id,
        old=old.value,
        new=new.value,
        source=str(source),
    )
    return application


def add_event(
    user_id: int,
    application_id: int,
    kind: str,
    data: dict[str, Any] | None = None,
    source: str = "manual",
    occurred_at: datetime | None = None,
) -> ApplicationEvent:
    """Başvurunun zaman çizelgesine olay ekler."""
    application = get_application(user_id, application_id)
    event = _new_event(application, kind, data, source, occurred_at)
    db.session.commit()
    return event


def add_note(user_id: int, application_id: int, text: str) -> ApplicationEvent:
    body = str(text or "").strip()
    if not body:
        raise DomainError("Not boş olamaz.", code="note_empty")
    return add_event(user_id, application_id, EventKind.NOTE, {"text": body[:5000]})


def timeline_events(user_id: int, application_id: int, limit: int = TIMELINE_LIMIT) -> list[ApplicationEvent]:
    """En yeni olay başta olacak şekilde başvurunun olayları."""
    stmt = (
        owned(ApplicationEvent, user_id)
        .where(ApplicationEvent.application_id == application_id)
        .order_by(ApplicationEvent.occurred_at.desc(), ApplicationEvent.id.desc())
        .limit(limit)
    )
    return list(db.session.scalars(stmt))


def has_pending_no_response_suggestion(user_id: int, application: Application) -> bool:
    """Son aşama değişiminden sonra "yanıt yok" önerisi yapılmış ve başvuru hâlâ bekliyor mu?"""
    if application.stage != _S.APPLIED:
        return False
    kinds = set(
        db.session.scalars(
            select(ApplicationEvent.kind).where(
                ApplicationEvent.user_id == user_id,
                ApplicationEvent.application_id == application.id,
                ApplicationEvent.kind.in_((EventKind.NO_RESPONSE_SUGGESTED, EventKind.REPLY_RECEIVED)),
                ApplicationEvent.occurred_at > application.stage_changed_at,
            )
        )
    )
    # Öneriden sonra yanıt geldiyse başvuru artık "yanıtsız" değildir.
    return EventKind.NO_RESPONSE_SUGGESTED in kinds and EventKind.REPLY_RECEIVED not in kinds


def _event_in_current_wait(kind: EventKind) -> Any:
    """Başvurunun son aşama değişiminden sonra `kind` türünde olay var mı? (ilişkili alt sorgu)

    Olay hep aşama değişiminden sonra yazılır; eşit an önceki bekleyişe aittir.
    """
    return (
        select(ApplicationEvent.id)
        .where(
            ApplicationEvent.application_id == Application.id,
            ApplicationEvent.kind == kind,
            ApplicationEvent.occurred_at > Application.stage_changed_at,
        )
        .exists()
    )


# --- Arşivleme (panodan kaldırma) -----------------------------------------------------------------


def archive_application(user_id: int, application_id: int) -> Application:
    application = get_application(user_id, application_id)
    if application.archived_at is None:
        application.archived_at = utcnow()
        _new_event(application, EventKind.ARCHIVED)
        db.session.commit()
    return application


def unarchive_application(user_id: int, application_id: int) -> Application:
    application = get_application(user_id, application_id)
    if application.archived_at is not None:
        application.archived_at = None
        _new_event(application, EventKind.UNARCHIVED)
        db.session.commit()
    return application


def _finished_on_board(user_id: int) -> Any:
    return owned(Application, user_id).where(
        Application.archived_at.is_(None), Application.stage.in_(FINISHED_STAGES)
    )


def count_finished_on_board(user_id: int) -> int:
    """Panoda duran sonuçlanmış başvuru sayısı (toplu arşivleme onayında gösterilir)."""
    stmt = select(func.count()).select_from(_finished_on_board(user_id).subquery())
    return int(db.session.scalar(stmt) or 0)


def archive_finished(user_id: int) -> int:
    """Sonuçlanmış (kabul, ret, çekildim, yanıt yok) başvuruları panodan arşive taşır."""
    now = utcnow()
    rows = list(db.session.scalars(_finished_on_board(user_id)))
    for application in rows:
        application.archived_at = now
        _new_event(application, EventKind.ARCHIVED, source=EventSource.MANUAL)
    db.session.commit()
    return len(rows)


# --- Outreach bağlantısı --------------------------------------------------------------------------


def get_or_create_for_outreach(user_id: int, company_id: int) -> Application:
    """Şirket için `cold_email` kanallı başvuruyu döner; yoksa oluşturur (şirket başına tek kayıt)."""
    company = get_owned_or_404(Company, company_id, user_id)
    existing = db.session.scalars(
        owned(Application, user_id)
        .where(Application.company_id == company.id, Application.channel == ApplicationChannel.COLD_EMAIL)
        .order_by(Application.id)
    ).first()
    if existing is not None:
        return existing
    return create_application(
        user_id,
        title="Doğrudan başvuru",
        company_id=company.id,
        channel=ApplicationChannel.COLD_EMAIL,
        stage=_S.PREPARING,
        source=EventSource.OUTREACH,
    )


def event_exists(user_id: int, application_id: int, kind: str, message_id: int | None) -> bool:
    """Aynı ileti için aynı tür olay zaten yazılmış mı? (Olay iki kez yayılırsa satır çoğalmasın.)"""
    if message_id is None:
        return False
    rows = db.session.scalars(
        select(ApplicationEvent.data).where(
            ApplicationEvent.user_id == user_id,
            ApplicationEvent.application_id == application_id,
            ApplicationEvent.kind == kind,
        )
    )
    return any((data or {}).get("message_id") == message_id for data in rows)


def record_outreach_sent(user_id: int, company_id: int, message_id: int | None) -> Application:
    """Gönderilen e-postayı şirketin başvurusuna işler; henüz başvurulmadıysa "Başvuruldu" yapar."""
    application = get_or_create_for_outreach(user_id, company_id)
    message = _outreach_message(user_id, message_id)
    # İleti açtığı başvuruya bağlanır (arşiv doğru iletiyi bulsun). Olay yinelense de bağ tamamlanır.
    if message is not None and message.application_id != application.id:
        message.application_id = application.id
    if event_exists(user_id, application.id, EventKind.EMAIL_SENT, message_id):
        db.session.commit()
        return application
    data: dict[str, Any] = {"message_id": message_id}
    if message is not None:
        data.update(to_email=message.to_email, subject=message.subject)
    occurred = message.sent_at if message is not None and message.sent_at else None
    add_event(user_id, application.id, EventKind.EMAIL_SENT, data, EventSource.OUTREACH, occurred)
    # Şirket başına tek kayıt olduğu için yeni e-posta eski kayda düşer: arşivdeyse panoya döner,
    # "yanıt yok" diye kapatılmışsa bekleyiş yeniden başlar. Reddedilmiş ya da çekilmiş kayda dokunulmaz.
    if application.archived_at is not None:
        unarchive_application(user_id, application.id)
    if application.stage in (_S.SAVED, _S.PREPARING, _S.NO_RESPONSE):
        change_stage(user_id, application.id, _S.APPLIED, EventSource.OUTREACH)
    return application


def record_outreach_reply(
    user_id: int,
    company_id: int,
    message_id: int | None,
    *,
    reply_at: datetime | None = None,
    from_email: str | None = None,
    subject: str | None = None,
) -> Application:
    """Gelen yanıtı işler. "Başvuruldu" aşamasındaki başvuru tercih açıksa "Ön görüşme"ye taşınır,
    kapalıysa kullanıcıya bunu öneren bir bildirim yazılır.

    Yanıt geldiğine göre "yanıt gelmedi, takip et" hatırlatmasının anlamı kalmaz: başvuru "Başvuruldu"
    aşamasında kalsa da bekleyen otomatik takip hatırlatması kapatılır. Aynı ileti için olay ikinci kez
    gelirse hiçbir şey yapılmaz.
    """
    application = get_or_create_for_outreach(user_id, company_id)
    if event_exists(user_id, application.id, EventKind.REPLY_RECEIVED, message_id):
        return application
    data = {"message_id": message_id, "from_email": from_email or "", "subject": subject or ""}
    add_event(user_id, application.id, EventKind.REPLY_RECEIVED, data, EventSource.OUTREACH, reply_at)
    if application.stage == _S.APPLIED and get_rules(user_id).reply_moves_to_screening:
        # Aşama değişimi takip hatırlatmasını zaten kaldırır (hatırlatmalar modülünün abonesi).
        change_stage(user_id, application.id, _S.SCREENING, EventSource.OUTREACH)
    elif application.stage in (_S.APPLIED, _S.NO_RESPONSE):
        _resolve_follow_up(user_id, application.id)
        notifications.notify(
            user_id,
            "applications.reply",
            f"Yanıt geldi: {application.company_label or application.title}",
            "Başvuruyu «Ön görüşme» aşamasına taşımak isteyebilirsiniz.",
            notifications.site_path("applications.detail", id=application.id),
        )
        db.session.commit()
    return application


def _resolve_follow_up(user_id: int, application_id: int) -> None:
    """Bekleyen otomatik takip hatırlatmasını kapatır (hatırlatmalar modülünün servisi üzerinden)."""
    from app.modules.reminders import service as reminders_service

    reminders_service.resolve_follow_up(user_id, application_id)


def _outreach_message(user_id: int, message_id: int | None) -> OutreachMessage | None:
    if message_id is None:
        return None
    return db.session.scalars(owned(OutreachMessage, user_id).where(OutreachMessage.id == message_id)).first()


# --- Başvuru anı arşivi ---------------------------------------------------------------------------


def create_snapshot(user_id: int, application_id: int) -> ApplicationSnapshot:
    """Başvuru anı arşivi: ilan metni, CV sürümü ve ön yazının değişmez kopyası."""
    application = get_application(user_id, application_id)
    version = _resume_version(user_id, application.resume_version_id)
    return _store_snapshot(application, version, _snapshot_content(user_id, application, version))


def _snapshot_content(
    user_id: int, application: Application, version: ResumeVersion | None
) -> dict[str, Any]:
    """Arşivlenecek içerik (dosya kopyası hariç); aynı içerik yeniden arşivlenmesin diye karşılaştırılır."""
    # İlan görünürlük süzgeciyle okunur: yayından kalkmış ilanın metni arşive kopyalanmaz.
    job = visible_job(user_id, application)
    job_title = application.title or (job.title if job is not None else "")
    company_name = application.company_label or (job.company_name if job is not None else "")
    return {
        "job_title": job_title[:300],
        "company_name": company_name[:200],
        "job_url": application.source_url or (safe_url(job.url) if job is not None else None),
        "job_description_text": (job.description_text if job is not None else "") or "",
        "resume_version_id": version.id if version is not None else None,
        "resume_data": copy.deepcopy(dict(version.data or {})) if version is not None else {},
        "cover_letter_text": _cover_letter_text(user_id, application),
    }


def _store_snapshot(
    application: Application, version: ResumeVersion | None, content: dict[str, Any]
) -> ApplicationSnapshot:
    snapshot = ApplicationSnapshot(
        application_id=application.id,
        user_id=application.user_id,
        resume_pdf=_copy_resume_pdf(application.user_id, version),
        search_norm=fold(f"{content['job_title']} {content['company_name']}")[:520],
        **content,
    )
    db.session.add(snapshot)
    db.session.flush()
    _new_event(application, EventKind.SNAPSHOT, {"snapshot_id": snapshot.id}, EventSource.SYSTEM)
    db.session.commit()
    return snapshot


def _same_as_latest_snapshot(application: Application, content: dict[str, Any]) -> bool:
    latest = db.session.scalars(
        owned(ApplicationSnapshot, application.user_id)
        .where(ApplicationSnapshot.application_id == application.id)
        .order_by(ApplicationSnapshot.created_at.desc(), ApplicationSnapshot.id.desc())
    ).first()
    if latest is None:
        return False
    return all(
        (dict(getattr(latest, name) or {}) if name == "resume_data" else getattr(latest, name)) == value
        for name, value in content.items()
    )


def _snapshot_quietly(user_id: int, application_id: int) -> None:
    """Otomatik arşiv aşama değişimini bozmasın: hata loglanır, yutulur.

    Kart "Başvuruldu"dan çıkıp geri gelirse ve içerik değişmediyse ikinci bir arşiv kaydı açılmaz.
    """
    try:
        application = get_application(user_id, application_id)
        version = _resume_version(user_id, application.resume_version_id)
        content = _snapshot_content(user_id, application, version)
        if not _same_as_latest_snapshot(application, content):
            _store_snapshot(application, version, content)
    except Exception:
        db.session.rollback()
        logger.exception("Başvuru anı arşivi alınamadı (başvuru=%s)", application_id)


def _resume_version(user_id: int, version_id: int | None) -> ResumeVersion | None:
    if version_id is None:
        return None
    return db.session.scalars(owned(ResumeVersion, user_id).where(ResumeVersion.id == version_id)).first()


def _copy_resume_pdf(user_id: int, version: ResumeVersion | None) -> str | None:
    """CV PDF'ini arşiv alanına kopyalar: sürüm silinse ya da yeniden üretilse de gönderilen dosya kalır."""
    if version is None or not version.pdf_file:
        return None
    try:
        data = files.read_bytes(user_id, "resume_pdf", version.pdf_file)
        return files.save_bytes(user_id, "snapshots", data, "cv.pdf").stored_name
    except files.FileError:
        return None


def _cover_letter_text(user_id: int, application: Application) -> str:
    if application.cover_letter_id is not None:
        letter = db.session.scalars(
            owned(CoverLetter, user_id).where(CoverLetter.id == application.cover_letter_id)
        ).first()
        if letter is not None:
            return letter.body or ""
    if application.channel == ApplicationChannel.COLD_EMAIL:
        return _last_outreach_body(user_id, application)
    return ""


def _last_outreach_body(user_id: int, application: Application) -> str:
    """Doğrudan e-posta başvurusunda gönderilen son iletinin metni ön yazı yerine arşivlenir."""
    sent = (
        owned(OutreachMessage, user_id)
        .where(OutreachMessage.status == MessageStatus.SENT)
        .order_by(OutreachMessage.sent_at.desc(), OutreachMessage.id.desc())
    )
    message = db.session.scalars(sent.where(OutreachMessage.application_id == application.id)).first()
    if message is None and application.company_id is not None:
        # Bağ yazılmadan önce gönderilmiş iletiler şirket üzerinden bulunur. Başka bir başvuruya bağlı
        # ileti buraya düşmez: aynı şirkette iki doğrudan başvuru varsa metinler karışmaz.
        message = db.session.scalars(
            sent.where(
                OutreachMessage.company_id == application.company_id,
                OutreachMessage.application_id.is_(None),
            )
        ).first()
    return (message.body or "") if message is not None else ""


def get_snapshot(user_id: int, snapshot_id: int) -> ApplicationSnapshot:
    return get_owned_or_404(ApplicationSnapshot, snapshot_id, user_id)


def snapshots_query(user_id: int, q: str | None = None) -> Any:
    """Arşiv kayıtları (en yeni başta); `q` unvan ve şirket adında Türkçe duyarsız arar."""
    stmt = owned(ApplicationSnapshot, user_id).options(selectinload(ApplicationSnapshot.application))
    for term in fold(q).split():
        stmt = stmt.where(ApplicationSnapshot.search_norm.contains(term, autoescape=True))
    return stmt.order_by(ApplicationSnapshot.created_at.desc(), ApplicationSnapshot.id.desc())


def application_snapshots(user_id: int, application_id: int) -> list[ApplicationSnapshot]:
    stmt = (
        owned(ApplicationSnapshot, user_id)
        .where(ApplicationSnapshot.application_id == application_id)
        .order_by(ApplicationSnapshot.created_at.desc(), ApplicationSnapshot.id.desc())
    )
    return list(db.session.scalars(stmt))


def resume_text(data: dict[str, Any]) -> str:
    """Arşivlenen CV verisinin düz metni (`cv.service.resume_plain_text`, sözleşme bölüm 8)."""
    from app.modules.cv import service as cv_service

    return cv_service.resume_plain_text(data)


# --- Mülakatlar -----------------------------------------------------------------------------------


def _parse_interview(kind: Any, outcome: Any, duration: Any) -> tuple[InterviewKind, InterviewOutcome, int]:
    try:
        kind_enum, outcome_enum = InterviewKind(str(kind)), InterviewOutcome(str(outcome))
    except ValueError:
        raise DomainError("Bilinmeyen mülakat türü ya da sonucu.", code="interview_enum") from None
    try:
        minutes = int(duration)
    except (TypeError, ValueError):
        minutes = 0
    if not 5 <= minutes <= 1440:
        raise DomainError("Süre 5 dakika ile 24 saat arasında olmalı.", code="interview_duration")
    return kind_enum, outcome_enum, minutes


def _sync_interview_reminder(user_id: int, interview_id: int) -> None:
    """Mülakatın otomatik hatırlatmasını günceller (hatırlatmalar modülünün servisi üzerinden)."""
    from app.modules.reminders import service as reminders_service

    reminders_service.sync_interview_reminder(user_id, interview_id)


def schedule_interview(
    user_id: int,
    application_id: int,
    *,
    scheduled_at: datetime,
    duration_minutes: int = 60,
    kind: str = InterviewKind.VIDEO,
    location: str = "",
    notes: str = "",
    outcome: str = InterviewOutcome.PENDING,
) -> Interview:
    """Mülakat ekler, zaman çizelgesine yazar, `interview_scheduled` olayını yayar."""
    application = get_application(user_id, application_id)
    kind_enum, outcome_enum, minutes = _parse_interview(kind, outcome, duration_minutes)
    interview = Interview(
        application_id=application.id,
        user_id=user_id,
        scheduled_at=ensure_utc(scheduled_at),
        duration_minutes=minutes,
        kind=kind_enum,
        location=_clip(location, 300),
        notes=str(notes or "").strip(),
        outcome=outcome_enum,
    )
    db.session.add(interview)
    db.session.flush()
    _new_event(application, EventKind.INTERVIEW_SCHEDULED, _interview_data(interview))
    db.session.commit()
    events.emit(
        events.interview_scheduled,
        user_id=user_id,
        interview_id=interview.id,
        application_id=application.id,
    )
    return interview


def _interview_data(interview: Interview) -> dict[str, Any]:
    return {
        "interview_id": interview.id,
        "kind": interview.kind.value,
        "scheduled_at": interview.scheduled_at.isoformat(),
        "duration_minutes": interview.duration_minutes,
        "outcome": interview.outcome.value,
    }


def get_interview(user_id: int, interview_id: int) -> Interview:
    return get_owned_or_404(Interview, interview_id, user_id)


def update_interview(
    user_id: int,
    interview_id: int,
    *,
    scheduled_at: datetime,
    duration_minutes: int,
    kind: str,
    location: str = "",
    notes: str = "",
    outcome: str = InterviewOutcome.PENDING,
) -> Interview:
    interview = get_interview(user_id, interview_id)
    kind_enum, outcome_enum, minutes = _parse_interview(kind, outcome, duration_minutes)
    new_time = ensure_utc(scheduled_at)
    rescheduled = new_time != interview.scheduled_at
    changed = rescheduled or outcome_enum != interview.outcome
    interview.scheduled_at = new_time
    interview.duration_minutes = minutes
    interview.kind = kind_enum
    interview.location = _clip(location, 300)
    interview.notes = str(notes or "").strip()
    interview.outcome = outcome_enum
    if changed:
        data = {**_interview_data(interview), "rescheduled": rescheduled}
        _new_event(interview.application, EventKind.INTERVIEW_UPDATED, data)
    db.session.commit()
    _sync_interview_reminder(user_id, interview.id)
    if rescheduled:
        events.emit(
            events.interview_scheduled,
            user_id=user_id,
            interview_id=interview.id,
            application_id=interview.application_id,
        )
    return interview


def delete_interview(user_id: int, interview_id: int) -> int:
    """Mülakatı siler (otomatik hatırlatması yabancı anahtarla birlikte gider). Başvuru kimliğini döner."""
    interview = get_interview(user_id, interview_id)
    application_id = interview.application_id
    _new_event(interview.application, EventKind.INTERVIEW_REMOVED, _interview_data(interview))
    db.session.delete(interview)
    db.session.commit()
    return application_id


def application_interviews(user_id: int, application_id: int) -> list[Interview]:
    stmt = (
        owned(Interview, user_id)
        .where(Interview.application_id == application_id)
        .order_by(Interview.scheduled_at.desc())
    )
    return list(db.session.scalars(stmt))


# --- "Yanıt yok" kuralı ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class NoResponseResult:
    marked: int = 0
    suggested: int = 0


def stale_applications(
    user_id: int, days: int, now: datetime | None = None, *, unsuggested_only: bool = False
) -> list[Application]:
    """`days` gündür "Başvuruldu" aşamasında yanıtsız bekleyen, arşivlenmemiş başvurular.

    Bu bekleyişte yanıt e-postası gelmiş başvuru (kullanıcı aşamayı henüz taşımamış olsa da) yanıtsız
    sayılmaz. `unsuggested_only`: bu bekleyişte "yanıt yok" önerisi yapılmamış olanlar.
    """
    cutoff = (now or utcnow()) - timedelta(days=days)
    stmt = owned(Application, user_id).where(
        Application.stage == _S.APPLIED,
        Application.archived_at.is_(None),
        Application.stage_changed_at <= cutoff,
        ~_event_in_current_wait(EventKind.REPLY_RECEIVED),
    )
    if unsuggested_only:
        stmt = stmt.where(~_event_in_current_wait(EventKind.NO_RESPONSE_SUGGESTED))
    return list(db.session.scalars(stmt.order_by(Application.stage_changed_at)))


def apply_no_response_rule(user_id: int, now: datetime | None = None) -> NoResponseResult:
    """N gündür yanıtsız başvurular: tercih açıksa "Yanıt yok" yapılır, değilse bir kez önerilir."""
    rules = get_rules(user_id)
    if rules.no_response_auto:
        stale = stale_applications(user_id, rules.no_response_days, now)
        for application in stale:
            change_stage(user_id, application.id, _S.NO_RESPONSE, EventSource.SYSTEM)
        return NoResponseResult(marked=len(stale))
    fresh = stale_applications(user_id, rules.no_response_days, now, unsuggested_only=True)
    for application in fresh:
        _new_event(
            application, EventKind.NO_RESPONSE_SUGGESTED, {"days": rules.no_response_days}, EventSource.SYSTEM
        )
    if fresh:
        notifications.notify(
            user_id,
            "applications.no_response",
            f"{len(fresh)} başvuru {rules.no_response_days} gündür yanıtsız",
            "Bu başvuruları «Yanıt yok» olarak işaretleyebilirsiniz.",
            notifications.site_path("applications.list_view", stage=_S.APPLIED.value, sort="oldest"),
        )
    db.session.commit()
    return NoResponseResult(suggested=len(fresh))


def run_no_response_rule() -> NoResponseResult:
    """Periyodik iş: bekleyen başvurusu olan her kullanıcı için kuralı çalıştırır."""
    # Tüm kullanıcıları dolaşan sistem işi: kimlikler burada toplanır, veri kullanıcı başına ayrı sorgulanır.
    user_ids = db.session.scalars(
        select(Application.user_id)
        .where(Application.stage == _S.APPLIED, Application.archived_at.is_(None))
        .distinct()
    ).all()
    marked = suggested = 0
    for user_id in user_ids:
        try:
            result = apply_no_response_rule(user_id)
        except Exception:
            db.session.rollback()
            logger.exception("Yanıt yok kuralı çalışmadı (kullanıcı=%s)", user_id)
            continue
        marked += result.marked
        suggested += result.suggested
    return NoResponseResult(marked=marked, suggested=suggested)


# --- Pano özeti (dashboard yardımcısı) ------------------------------------------------------------


def stage_counts(user_id: int, *, include_archived: bool = False) -> dict[str, int]:
    """Aşama başına başvuru sayısı (her aşama anahtarı vardır)."""
    stmt = select(Application.stage, func.count()).where(Application.user_id == user_id)
    if not include_archived:
        stmt = stmt.where(Application.archived_at.is_(None))
    counts = {stage.value: 0 for stage in ApplicationStage}
    for stage, count in db.session.execute(stmt.group_by(Application.stage)):
        counts[ApplicationStage(stage).value] = int(count)
    return counts


def summary(user_id: int, tz: str | None = None) -> dict[str, Any]:
    """Pano için özet: aşama sayıları, aktif başvuru, son 7 günde başvurulan, yaklaşan mülakat, bugüne
    kadar yapılması gereken "sonraki adım" sayısı ve ana hat sırasıyla (aşama, sayı) listesi."""
    now = utcnow()
    counts = stage_counts(user_id)
    inactive = {stage.value for stage in (*APPLICATION_CLOSED_STAGES, _S.NO_RESPONSE)}
    applied_recent = db.session.scalar(
        select(func.count())
        .select_from(Application)
        .where(Application.user_id == user_id, Application.applied_at >= now - timedelta(days=7))
    )
    upcoming = db.session.scalar(
        select(func.count())
        .select_from(Interview)
        .where(
            Interview.user_id == user_id,
            Interview.scheduled_at >= now,
            Interview.outcome == InterviewOutcome.PENDING,
        )
    )
    _start, end_of_today = day_bounds(tz=tz)
    actions_due = db.session.scalar(
        select(func.count())
        .select_from(Application)
        .where(
            Application.user_id == user_id,
            Application.archived_at.is_(None),
            Application.next_action_at < end_of_today,
            Application.stage.not_in(FINISHED_STAGES),
        )
    )
    return {
        "total": sum(counts.values()),
        "active": sum(count for stage, count in counts.items() if stage not in inactive),
        "by_stage": counts,
        "pipeline": [(stage.value, counts[stage.value]) for stage in APPLICATION_PIPELINE],
        "applied_last_7_days": int(applied_recent or 0),
        "upcoming_interviews": int(upcoming or 0),
        "actions_due": int(actions_due or 0),
    }


def document_choices(
    user_id: int, application: Application | None = None
) -> tuple[list[ResumeVersion], list[CoverLetter]]:
    """Başvuru formundaki CV sürümü ve ön yazı seçenekleri: en yeni kayıtlar ve başvuruya bağlı olanlar.

    Bağlı belge sınırın dışında kalacak kadar eskiyse de listede kalır; yoksa form kaydedilemez.
    """
    versions = list(
        db.session.scalars(
            owned(ResumeVersion, user_id)
            .options(selectinload(ResumeVersion.resume))
            .order_by(ResumeVersion.id.desc())
            .limit(DOCUMENT_CHOICE_LIMIT)
        )
    )
    letters = list(
        db.session.scalars(
            owned(CoverLetter, user_id).order_by(CoverLetter.id.desc()).limit(DOCUMENT_CHOICE_LIMIT)
        )
    )
    if application is not None:
        version, letter = linked_documents(user_id, application)
        if version is not None and all(row.id != version.id for row in versions):
            versions.append(version)
        if letter is not None and all(row.id != letter.id for row in letters):
            letters.append(letter)
    return versions, letters


def company_names(user_id: int, limit: int = COMPANY_SUGGESTION_LIMIT) -> list[str]:
    """Form alanlarındaki öneri listesi için kullanıcının şirket adları (en son eklenenler)."""
    stmt = select(Company.name).where(Company.user_id == user_id).order_by(Company.id.desc()).limit(limit)
    return sorted(set(db.session.scalars(stmt)), key=tr_sort_key)


def tailor_resume_id(user_id: int, version: ResumeVersion | None) -> int | None:
    """İlana göre uyarlanacak CV: başvuruya bağlı sürümün CV'si, yoksa kullanıcının temel CV'si
    (`cv.service.default_resume`). Hiç CV yoksa None."""
    if version is not None:
        return version.resume_id
    from app.modules.cv import service as cv_service

    resume = cv_service.default_resume(user_id)
    return resume.id if resume is not None else None


def linked_documents(
    user_id: int, application: Application
) -> tuple[ResumeVersion | None, CoverLetter | None]:
    letter = None
    if application.cover_letter_id is not None:
        letter = db.session.scalars(
            owned(CoverLetter, user_id).where(CoverLetter.id == application.cover_letter_id)
        ).first()
    return _resume_version(user_id, application.resume_version_id), letter

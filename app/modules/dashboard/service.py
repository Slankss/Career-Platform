"""Pano iş kuralları: başlangıç adımları, "bugün" listesi, bölüm özetleri, etkinlik günlüğü, bildirimler.

Başka modüllerin özetleri `call_module` üzerinden istenir: işlev yoksa, henüz yazılmamışsa ya da hata
verirse pano bozulmaz; ilgili kutu sakin bir "şu an gösterilemiyor" durumuna ya da salt okunur yedek
sorguya düşer.
"""

from __future__ import annotations

import importlib
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from flask import url_for
from sqlalchemy import JSON, Select, func, literal, null, select, type_coerce, union_all, update

from app.core import prefs
from app.core.enums import (
    APPLICATION_CLOSED_STAGES,
    APPLICATION_PIPELINE,
    STATUS_META,
    ApplicationStage,
    EventSource,
    TaskStatus,
)
from app.core.errors import NotFoundError
from app.core.profile import get_career_profile
from app.core.tenancy import owned
from app.core.timeutil import day_bounds, utcnow
from app.extensions import db
from app.models.application import Application, ApplicationEvent, Interview
from app.models.company import Company
from app.models.cv import Resume
from app.models.interview import Question
from app.models.outreach import MailAccount, OutreachMessage
from app.models.reminder import Reminder
from app.models.system import Notification, TaskRun
from app.web import endpoint_exists

log = logging.getLogger(__name__)

ONBOARDING_HIDDEN_PREF = "dashboard.onboarding_hidden"
TODAY_LIMIT = 6
INTERVIEW_WINDOW_DAYS = 7
REPLY_WINDOW_DAYS = 3
ACTIVITY_WIDGET_LIMIT = 12
RECOMMENDED_LIMIT = 5
SKILL_GAP_LIMIT = 6

# --- Savunmalı çağrı --------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Outcome:
    """Başka modüle yapılan çağrının sonucu. `ok` değilse `value` yoktur ve kutu yedek duruma geçer."""

    ok: bool
    value: Any = None
    reason: str = ""


def guarded(label: str, fn: Callable[[], Any]) -> Outcome:
    """`fn`'i çalıştırır; hata panoya sızmaz, günlüğe yazılır."""
    try:
        return Outcome(True, fn())
    except NotImplementedError:
        log.info("pano: %s henüz yazılmamış", label)
        return Outcome(False, reason="not_implemented")
    except Exception:
        # Yarım kalan işlem sonraki sorguları da bozmasın.
        db.session.rollback()
        log.exception("pano: %s çağrısı başarısız", label)
        return Outcome(False, reason="error")


def call_module(path: str, name: str, *args: Any, **kwargs: Any) -> Outcome:
    """`app.modules.<path>.<name>(*args, **kwargs)` çağrısı; modül ya da işlev yoksa `ok=False`."""
    label = f"{path}.{name}"
    try:
        module = importlib.import_module(f"app.modules.{path}")
    except Exception:
        log.exception("pano: %s içe aktarılamadı", label)
        return Outcome(False, reason="missing")
    fn = getattr(module, name, None)
    if not callable(fn):
        log.info("pano: %s bulunamadı", label)
        return Outcome(False, reason="missing")
    return guarded(label, lambda: fn(*args, **kwargs))


def link(endpoint: str, **values: Any) -> str | None:
    """Uç kayıtlıysa adresi, değilse None (bağlantı gösterilmez)."""
    if not endpoint_exists(endpoint):
        return None
    try:
        return url_for(endpoint, **values)
    except Exception:
        return None


def _stage_key(stage: Any) -> str:
    return str(getattr(stage, "value", stage))


# --- Başlangıç adımları -----------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Step:
    key: str
    label: str
    hint: str
    done: bool
    url: str | None
    icon: str


@dataclass(frozen=True, slots=True)
class Onboarding:
    steps: list[Step]
    hidden: bool

    @property
    def done_count(self) -> int:
        return sum(1 for step in self.steps if step.done)

    @property
    def complete(self) -> bool:
        return self.done_count == len(self.steps)

    @property
    def visible(self) -> bool:
        return not self.complete and not self.hidden


def _exists(stmt: Select[Any]) -> bool:
    return db.session.execute(stmt.with_only_columns(literal(1)).limit(1)).first() is not None


def onboarding(user_id: int) -> Onboarding:
    profile_done = get_career_profile(user_id).is_complete
    steps = [
        Step(
            "profile",
            "Kariyer profilini doldur",
            "Hedef unvan, alan ve beceriler; öneriler buna göre çalışır.",
            profile_done,
            link("settings.career_profile"),
            "target",
        ),
        Step(
            "cv",
            "CV ekle",
            "Var olan CV'nizi yükleyin ya da sıfırdan oluşturun.",
            _exists(owned(Resume, user_id)),
            link("cv.new") or link("cv.index"),
            "file-text",
        ),
        Step(
            "mail",
            "E-posta hesabı bağla",
            "Başvuru ve tanışma e-postalarını kendi adresinizden göndermek için. İsteğe bağlı.",
            _exists(owned(MailAccount, user_id)),
            link("outreach.account_new") or link("outreach.accounts"),
            "mail",
        ),
        Step(
            "application",
            "İlk başvuruyu kaydet",
            "Yaptığınız ya da yapacağınız bir başvuruyu ekleyin; gerisini pano izler.",
            _exists(owned(Application, user_id)),
            link("applications.new") or link("applications.index"),
            "kanban",
        ),
    ]
    return Onboarding(steps=steps, hidden=bool(prefs.get_pref(user_id, ONBOARDING_HIDDEN_PREF, False)))


def set_onboarding_hidden(user_id: int, hidden: bool) -> None:
    if hidden:
        prefs.set_pref(user_id, ONBOARDING_HIDDEN_PREF, True)
    else:
        prefs.delete_pref(user_id, ONBOARDING_HIDDEN_PREF)
    db.session.commit()


# --- Bugün ------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class TodayItem:
    title: str
    at: datetime | None
    detail: str = ""
    url: str | None = None
    overdue: bool = False


@dataclass(slots=True)
class Today:
    reminders: list[TodayItem] = field(default_factory=list)
    interviews: list[TodayItem] = field(default_factory=list)
    replies: list[TodayItem] = field(default_factory=list)
    actions: list[TodayItem] = field(default_factory=list)
    reminders_available: bool = True

    @property
    def total(self) -> int:
        return len(self.reminders) + len(self.interviews) + len(self.replies) + len(self.actions)


def _due_reminders(user_id: int, until: datetime, now: datetime) -> tuple[list[TodayItem], bool]:
    outcome = call_module("reminders.service", "upcoming", user_id, TODAY_LIMIT * 2)
    available = outcome.ok
    if outcome.ok:
        rows = list(outcome.value or [])
    else:
        fallback = guarded(
            "reminders (yedek sorgu)",
            lambda: list(
                db.session.scalars(
                    owned(Reminder, user_id)
                    .where(Reminder.done_at.is_(None))
                    .order_by(Reminder.due_at)
                    .limit(TODAY_LIMIT * 2)
                )
            ),
        )
        rows = fallback.value if fallback.ok else []
        available = fallback.ok
    items = [
        TodayItem(
            title=row.title,
            at=row.due_at,
            url=link("reminders.index"),
            overdue=row.due_at < now,
        )
        for row in rows
        if row.due_at < until and row.done_at is None
    ]
    return items[:TODAY_LIMIT], available


def _company_label() -> Any:
    """Başvurunun şirket adı: bağlı şirket kaydı varsa onun adı, yoksa düz metin ad (tek sorguda)."""
    return func.coalesce(Company.name, Application.company_name, "").label("company_label")


def _own_company(user_id: int) -> Any:
    return (Company.id == Application.company_id) & (Company.user_id == user_id)


def _upcoming_interviews(user_id: int, now: datetime) -> list[TodayItem]:
    stmt = (
        select(Interview.scheduled_at, Application.id, Application.title, _company_label())
        .join(Application, Application.id == Interview.application_id)
        .outerjoin(Company, _own_company(user_id))
        .where(
            Interview.user_id == user_id,
            Application.user_id == user_id,
            Interview.scheduled_at >= now - timedelta(hours=1),
            Interview.scheduled_at < now + timedelta(days=INTERVIEW_WINDOW_DAYS),
        )
        .order_by(Interview.scheduled_at)
        .limit(TODAY_LIMIT)
    )
    return [
        TodayItem(
            title=row.title,
            at=row.scheduled_at,
            detail=row.company_label,
            url=link("applications.detail", id=row.id),
        )
        for row in db.session.execute(stmt)
    ]


def _recent_replies(user_id: int, now: datetime) -> list[TodayItem]:
    stmt = (
        select(
            OutreachMessage.id,
            OutreachMessage.replied_at,
            OutreachMessage.reply_from,
            OutreachMessage.reply_subject,
            OutreachMessage.to_email,
            OutreachMessage.subject,
        )
        .where(
            OutreachMessage.user_id == user_id,
            OutreachMessage.replied_at.is_not(None),
            OutreachMessage.replied_at >= now - timedelta(days=REPLY_WINDOW_DAYS),
        )
        .order_by(OutreachMessage.replied_at.desc())
        .limit(TODAY_LIMIT)
    )
    url = link("outreach.replies") or link("outreach.index")
    return [
        TodayItem(
            title=row.reply_subject or row.subject or "Yanıt",
            at=row.replied_at,
            detail=row.reply_from or row.to_email,
            url=url,
        )
        for row in db.session.execute(stmt)
    ]


def _due_actions(user_id: int, until: datetime, now: datetime) -> list[TodayItem]:
    stmt = (
        select(
            Application.id,
            Application.title,
            _company_label(),
            Application.next_action,
            Application.next_action_at,
        )
        .outerjoin(Company, _own_company(user_id))
        .where(
            Application.user_id == user_id,
            Application.archived_at.is_(None),
            Application.stage.not_in(APPLICATION_CLOSED_STAGES),
            Application.next_action_at.is_not(None),
            Application.next_action_at < until,
        )
        .order_by(Application.next_action_at)
        .limit(TODAY_LIMIT)
    )
    return [
        TodayItem(
            title=row.next_action or "Sıradaki adım",
            at=row.next_action_at,
            detail=" · ".join(part for part in (row.title, row.company_label) if part),
            url=link("applications.detail", id=row.id),
            overdue=row.next_action_at < now,
        )
        for row in db.session.execute(stmt)
    ]


def today(user_id: int, tz: str | None = None) -> Today:
    """Bugün ilgilenilecekler: vadesi gelen hatırlatmalar, yaklaşan mülakatlar, yeni yanıtlar, adımlar."""
    now = utcnow()
    _, until = day_bounds(tz=tz)
    view = Today()
    view.reminders, view.reminders_available = _due_reminders(user_id, until, now)
    for name, fn in (
        ("interviews", lambda: _upcoming_interviews(user_id, now)),
        ("replies", lambda: _recent_replies(user_id, now)),
        ("actions", lambda: _due_actions(user_id, until, now)),
    ):
        outcome = guarded(f"bugün.{name}", fn)
        setattr(view, name, outcome.value if outcome.ok else [])
    return view


# --- Bölüm özetleri (HTMX kutuları) -----------------------------------------------------------------

_FUNNEL_STAGES: tuple[ApplicationStage, ...] = (
    ApplicationStage.APPLIED,
    ApplicationStage.SCREENING,
    ApplicationStage.INTERVIEW,
    ApplicationStage.OFFER,
)
_FUNNEL_TONES = {"applied": "blue", "screening": "cyan", "interview": "purple", "offer": "green"}


def _pipeline_fallback(user_id: int) -> dict[str, Any]:
    rows = db.session.execute(
        select(Application.stage, func.count())
        .where(Application.user_id == user_id, Application.archived_at.is_(None))
        .group_by(Application.stage)
    ).all()
    by_stage = {_stage_key(stage): int(count) for stage, count in rows}
    closed = {stage.value for stage in APPLICATION_CLOSED_STAGES}
    return {
        "total": sum(by_stage.values()),
        "active": sum(count for stage, count in by_stage.items() if stage not in closed),
        "by_stage": by_stage,
    }


def funnel_rows(by_stage: dict[str, int]) -> list[dict[str, Any]]:
    """Huni: her aşamada "şu an o aşamada ya da ilerisinde" olan başvuru sayısı (ana hat üzerinde)."""
    order = [stage.value for stage in APPLICATION_PIPELINE]
    rows = []
    for stage in _FUNNEL_STAGES:
        reached = sum(by_stage.get(key, 0) for key in order[order.index(stage.value) :])
        rows.append({"stage": stage.value, "value": reached, "tone": _FUNNEL_TONES[stage.value]})
    return rows


def pipeline_widget(user_id: int, tz: str | None = None) -> dict[str, Any]:
    outcome = call_module("applications.service", "summary", user_id, tz=tz)
    source = "module"
    if not outcome.ok or not isinstance(outcome.value, dict):
        outcome = guarded("applications (yedek sorgu)", lambda: _pipeline_fallback(user_id))
        source = "fallback"
    if not outcome.ok:
        return {"available": False}
    data = dict(outcome.value)
    raw = data.get("by_stage")
    if not isinstance(raw, dict):
        raw = dict(data.get("pipeline") or [])
    by_stage = {_stage_key(stage): int(count or 0) for stage, count in raw.items()}
    return {
        "available": True,
        "source": source,
        "total": int(data.get("total") or 0),
        "active": int(data.get("active") or 0),
        "applied_last_7_days": data.get("applied_last_7_days"),
        "upcoming_interviews": data.get("upcoming_interviews"),
        "actions_due": data.get("actions_due"),
        "stages": [stage.value for stage in APPLICATION_PIPELINE],
        "counts": by_stage,
        "funnel": funnel_rows(by_stage),
        "url": link("applications.index"),
        "new_url": link("applications.new"),
    }


def _recommended(user_id: int) -> list[dict[str, Any]]:
    """Önerilen ilanlar; sıralama kuralı ilanlar modülündedir (`jobs.service.recommended`)."""
    from app.modules.jobs import service as jobs_service

    return [
        {
            "id": job.id,
            "title": job.title,
            "company": job.company_name,
            "location": job.city or job.location_raw or "",
            "summary": match.summary,
            "url": link("jobs.detail", id=job.id),
        }
        for job, match in jobs_service.recommended(user_id, RECOMMENDED_LIMIT)
    ]


def jobs_widget(user_id: int) -> dict[str, Any]:
    summary = call_module("jobs.service", "summary", user_id)
    stats = summary.value if summary.ok and isinstance(summary.value, dict) else {}
    profile_ready = bool(stats.get("profile_ready", get_career_profile(user_id).is_complete))
    recommended = (
        guarded("jobs (öneriler)", lambda: _recommended(user_id)) if profile_ready else Outcome(True, [])
    )
    return {
        "available": summary.ok or recommended.ok,
        "stats": stats,
        "profile_ready": profile_ready,
        "list_available": recommended.ok,
        "items": recommended.value if recommended.ok else [],
        "url": link("jobs.recommended"),
        "saved_url": link("jobs.saved"),
        "profile_url": link("settings.career_profile"),
    }


def _outreach_fallback(user_id: int) -> dict[str, Any]:
    sent, replied = db.session.execute(
        select(func.count(OutreachMessage.sent_at), func.count(OutreachMessage.replied_at)).where(
            OutreachMessage.user_id == user_id
        )
    ).one()
    return {
        "sent_total": int(sent or 0),
        "replied_total": int(replied or 0),
        "has_account": _exists(owned(MailAccount, user_id)),
    }


def outreach_widget(user_id: int) -> dict[str, Any]:
    outcome = call_module("outreach.service", "summary", user_id)
    source = "module"
    if not outcome.ok or not isinstance(outcome.value, dict):
        outcome = guarded("outreach (yedek sorgu)", lambda: _outreach_fallback(user_id))
        source = "fallback"
    if not outcome.ok:
        return {"available": False}
    data = dict(outcome.value)
    return {
        "available": True,
        "source": source,
        "data": data,
        "has_account": bool(data.get("has_account")),
        "url": link("outreach.index"),
        "replies_url": link("outreach.replies"),
        "account_url": link("outreach.account_new") or link("outreach.accounts"),
    }


def _reviews_fallback(user_id: int) -> dict[str, Any]:
    due = db.session.scalar(
        select(func.count())
        .select_from(Question)
        .where(Question.user_id == user_id, Question.next_review_at <= utcnow())
    )
    return {"due_reviews": int(due or 0)}


def interviews_widget(user_id: int, tz: str | None = None) -> dict[str, Any]:
    outcome = call_module("interviews.service", "summary", user_id, tz=tz)
    source = "module"
    if not outcome.ok or not isinstance(outcome.value, dict):
        outcome = guarded("interviews (yedek sorgu)", lambda: _reviews_fallback(user_id))
        source = "fallback"
    if not outcome.ok:
        return {"available": False}
    data = dict(outcome.value)
    return {
        "available": True,
        "source": source,
        "due_reviews": int(data.get("due_reviews") or 0),
        "new_questions": data.get("new_questions"),
        "sets": data.get("sets"),
        "streak": data.get("streak"),
        "next_interview": data.get("next_interview"),
        "review_url": link("interviews.review"),
        "url": link("interviews.index"),
    }


def skill_gap_widget(user_id: int) -> dict[str, Any]:
    outcome = call_module("jobs.trends", "load", user_id)
    if not outcome.ok:
        return {"available": False}
    view = outcome.value
    missing = list(getattr(view, "missing", []) or [])[:SKILL_GAP_LIMIT]
    return {
        "available": True,
        "empty": bool(getattr(view, "is_empty", True)),
        "sample_total": int(getattr(view, "sample_total", 0) or 0),
        "rows": [{"skill": row.skill, "count": int(row.count)} for row in missing],
        "url": link("jobs.trend"),
        "profile_url": link("settings.career_profile"),
    }


# --- Etkinlik günlüğü -------------------------------------------------------------------------------

_EVENT_TEXT = {
    "created": "başvuru eklendi",
    "stage_changed": "aşama değişti",
    "note": "not eklendi",
    "email_sent": "e-posta gönderildi",
    "reply_received": "yanıt alındı",
    "interview_scheduled": "mülakat planlandı",
    "interview_updated": "mülakat güncellendi",
    "interview_removed": "mülakat kaldırıldı",
    "interview_debrief": "mülakat değerlendirmesi eklendi",
    "reminder_created": "hatırlatma eklendi",
    "reminder_done": "hatırlatma tamamlandı",
    "snapshot": "ilan metni saklandı",
    "document_linked": "belge bağlandı",
    "archived": "arşivlendi",
    "unarchived": "arşivden çıkarıldı",
    "no_response_suggested": "yanıt gelmedi önerisi",
}
_TASK_TEXT = {
    TaskStatus.DONE.value: "tamamlandı",
    TaskStatus.FAILED.value: "başarısız oldu",
    TaskStatus.CANCELLED.value: "iptal edildi",
}
_SOURCE_LABEL = {"application": "başvuru", "task": "görev", "sent": "posta", "reply": "yanıt"}
_OUTREACH_EVENT_KINDS = ("email_sent", "reply_received")


@dataclass(frozen=True, slots=True)
class ActivityLine:
    at: datetime
    source: str
    label: str
    level: str
    message: str
    url: str | None


def activity_query(user_id: int) -> Select[Any]:
    """Başvuru olayları, biten görevler, gönderilen e-postalar ve gelen yanıtlar; tek sorguda."""
    events = (
        select(
            literal("application").label("source"),
            ApplicationEvent.occurred_at.label("at"),
            ApplicationEvent.kind.label("kind"),
            Application.title.label("text"),
            Application.id.label("ref_id"),
            type_coerce(ApplicationEvent.data, JSON).label("data"),
        )
        .join(Application, Application.id == ApplicationEvent.application_id)
        .where(
            Application.user_id == user_id,
            # Gönderim modülünün yazdığı e-posta olayları aşağıda iletinin kendisinden okunur;
            # burada da alınırsa aynı e-posta günlükte iki satır olur.
            ~(
                (ApplicationEvent.source == EventSource.OUTREACH)
                & ApplicationEvent.kind.in_(_OUTREACH_EVENT_KINDS)
            ),
        )
    )
    finished = (TaskStatus.DONE, TaskStatus.FAILED, TaskStatus.CANCELLED)
    runs = select(
        literal("task"),
        func.coalesce(TaskRun.finished_at, TaskRun.created_at),
        TaskRun.status,
        TaskRun.title,
        TaskRun.id,
        null(),
    ).where(TaskRun.user_id == user_id, TaskRun.status.in_(finished))
    sent = select(
        literal("sent"),
        OutreachMessage.sent_at,
        literal("sent"),
        OutreachMessage.to_email,
        OutreachMessage.id,
        null(),
    ).where(OutreachMessage.user_id == user_id, OutreachMessage.sent_at.is_not(None))
    replies = select(
        literal("reply"),
        OutreachMessage.replied_at,
        literal("reply"),
        func.coalesce(OutreachMessage.reply_from, OutreachMessage.to_email),
        OutreachMessage.id,
        null(),
    ).where(OutreachMessage.user_id == user_id, OutreachMessage.replied_at.is_not(None))
    feed = union_all(events, runs, sent, replies).subquery("activity")
    return select(feed).order_by(feed.c.at.desc(), feed.c.ref_id.desc())


def _new_stage_suffix(kind: str, data: Any) -> str:
    """Aşama değişiminde yeni aşamanın adı (" → Mülakat"); bilinmiyorsa boş."""
    if kind != "stage_changed" or not isinstance(data, dict):
        return ""
    meta = STATUS_META.get(("application_stage", str(data.get("new") or "")))
    return f" → {meta.label}" if meta else ""


def present_activity(rows: Any) -> list[ActivityLine]:
    lines = []
    for row in rows:
        kind = _stage_key(row.kind)
        level = "info"
        url: str | None = None
        if row.source == "application":
            message = f"{_EVENT_TEXT.get(kind, 'güncellendi')}: {row.text}{_new_stage_suffix(kind, row.data)}"
            url = link("applications.detail", id=row.ref_id)
        elif row.source == "task":
            message = f"{row.text} {_TASK_TEXT.get(kind, kind)}"
            level = "error" if kind == TaskStatus.FAILED.value else "info"
            if kind == TaskStatus.CANCELLED.value:
                level = "warn"
            url = link("system.task_detail", run_id=row.ref_id)
        elif row.source == "sent":
            message = f"e-posta gönderildi: {row.text}"
            url = link("outreach.index")
        else:
            message = f"yanıt alındı: {row.text}"
            url = link("outreach.replies") or link("outreach.index")
        lines.append(
            ActivityLine(
                at=row.at,
                source=row.source,
                label=_SOURCE_LABEL.get(row.source, row.source),
                level=level,
                message=message,
                url=url,
            )
        )
    return lines


def recent_activity(user_id: int, limit: int = ACTIVITY_WIDGET_LIMIT) -> list[ActivityLine]:
    return present_activity(db.session.execute(activity_query(user_id).limit(limit)).all())


def activity_widget(user_id: int) -> dict[str, Any]:
    outcome = guarded("etkinlik günlüğü", lambda: recent_activity(user_id))
    return {
        "available": outcome.ok,
        "lines": outcome.value if outcome.ok else [],
        "url": link("dashboard.activity"),
    }


WIDGETS: dict[str, tuple[str, Callable[..., dict[str, Any]], bool]] = {
    # ad -> (başlık, veri işlevi, saat dilimi ister mi)
    "pipeline": ("Başvuru hattı", pipeline_widget, True),
    "jobs": ("Size uygun ilanlar", jobs_widget, False),
    "outreach": ("E-posta gönderimi", outreach_widget, False),
    "interviews": ("Mülakat hazırlığı", interviews_widget, True),
    "skill_gap": ("Beceri boşluğu", skill_gap_widget, False),
    "activity": ("Son etkinlikler", activity_widget, False),
}


def widget(user_id: int, name: str, tz: str | None = None) -> dict[str, Any]:
    """Tek kutunun verisi. Bilinmeyen ad `NotFoundError`; kutu çökerse `available=False`."""
    spec = WIDGETS.get(name)
    if spec is None:
        raise NotFoundError("Kayıt bulunamadı.")
    title, fn, wants_tz = spec
    outcome = guarded(f"kutu.{name}", (lambda: fn(user_id, tz)) if wants_tz else (lambda: fn(user_id)))
    data = outcome.value if outcome.ok else {"available": False}
    return {"name": name, "title": title, **data}


# --- Bildirimler ------------------------------------------------------------------------------------


def notifications_query(user_id: int, *, unread_only: bool = False) -> Select[Any]:
    stmt = owned(Notification, user_id)
    if unread_only:
        stmt = stmt.where(Notification.read_at.is_(None))
    return stmt.order_by(
        Notification.read_at.is_not(None), Notification.created_at.desc(), Notification.id.desc()
    )


def unread_count(user_id: int) -> int:
    return int(
        db.session.scalar(
            select(func.count())
            .select_from(Notification)
            .where(Notification.user_id == user_id, Notification.read_at.is_(None))
        )
        or 0
    )


def notification_counts(user_id: int) -> dict[str, int]:
    total, unread = db.session.execute(
        select(func.count(), func.count().filter(Notification.read_at.is_(None))).where(
            Notification.user_id == user_id
        )
    ).one()
    return {"all": int(total or 0), "unread": int(unread or 0)}


def mark_notification_read(user_id: int, notification_id: int) -> Notification:
    """Bildirimi okundu yapar. Başkasının bildirimi bulunamadı sayılır."""
    row = db.session.scalars(owned(Notification, user_id).where(Notification.id == notification_id)).first()
    if row is None:
        raise NotFoundError("Kayıt bulunamadı.")
    if row.read_at is None:
        row.read_at = utcnow()
        db.session.commit()
    return row


def mark_all_notifications_read(user_id: int) -> int:
    result = db.session.execute(
        update(Notification)
        .where(Notification.user_id == user_id, Notification.read_at.is_(None))
        .values(read_at=utcnow())
    )
    db.session.commit()
    return int(result.rowcount or 0)

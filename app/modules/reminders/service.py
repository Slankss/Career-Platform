"""Hatırlatmalar iş kuralları: kayıt, gruplama, erteleme, otomatik hatırlatma, bildirim, takvim beslemesi."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from enum import StrEnum
from typing import Any

from icalendar import Calendar, Event
from sqlalchemy import Select, func, select, update
from sqlalchemy.orm import selectinload

from app.core.enums import ApplicationStage, EventSource, InterviewOutcome, ReminderKind, status_meta
from app.core.errors import DomainError
from app.core.notify import notify, site_path
from app.core.tenancy import get_owned_or_404, owned
from app.core.text import fold, normalize_company_name, normalize_ws
from app.core.timeutil import day_bounds, ensure_utc, get_timezone, local_today, to_user_tz, utcnow
from app.extensions import db
from app.models.application import Application, Interview
from app.models.company import Company
from app.models.reminder import Reminder
from app.models.user import User
from app.modules.applications import service as applications

logger = logging.getLogger(__name__)

#: Erteleme seçenekleri: anahtar -> gün sayısı. Ertelenen hatırlatma o günün sabahına kurulur.
SNOOZE_DAYS: dict[str, int] = {"tomorrow": 1, "3d": 3, "1w": 7}
MORNING = time(9, 0)
FEED_PAST_DAYS = 30
FEED_LIMIT = 500
_ICS_PRODID = "-//Kariyer platformu//Hatırlatmalar//TR"


class Bucket(StrEnum):
    OVERDUE = "overdue"
    TODAY = "today"
    WEEK = "week"
    LATER = "later"
    DONE = "done"


@dataclass(frozen=True, slots=True)
class Group:
    bucket: Bucket
    reminders: list[Reminder]


# --- Yardımcılar ----------------------------------------------------------------------------------


def _user_timezone(user_id: int) -> str:
    return db.session.scalar(select(User.timezone).where(User.id == user_id)) or ""


def _morning(day_offset: int, tz: str | None) -> datetime:
    """Kullanıcının saat diliminde bugünden `day_offset` gün sonrasının sabahı (UTC)."""
    zone = get_timezone(tz)
    day = local_today(zone) + timedelta(days=day_offset)
    return ensure_utc(datetime.combine(day, MORNING, tzinfo=zone))


def _clean_title(title: Any) -> str:
    cleaned = normalize_ws(str(title or ""))[:300]
    if not cleaned:
        raise DomainError("Hatırlatmanın başlığı boş olamaz.", code="reminder_title")
    return cleaned


def _check_links(user_id: int, application_id: int | None, company_id: int | None) -> None:
    if application_id is not None:
        get_owned_or_404(Application, application_id, user_id)
    if company_id is not None:
        get_owned_or_404(Company, company_id, user_id)


def _log(reminder: Reminder, kind: str, source: str = EventSource.MANUAL) -> None:
    """Başvuruya bağlı hatırlatmayı başvurunun zaman çizelgesine yazar (başvurular servisi üzerinden)."""
    if reminder.application_id is None:
        return
    data = {"reminder_id": reminder.id, "title": reminder.title, "due_at": reminder.due_at.isoformat()}
    applications.add_event(reminder.user_id, reminder.application_id, kind, data, source)


def find_company(user_id: int, name: str | None) -> Company | None:
    """Ada göre kullanıcının kayıtlı şirketi (hatırlatma yeni şirket oluşturmaz)."""
    name_norm = normalize_company_name(name)
    if not name_norm:
        return None
    return db.session.scalars(
        owned(Company, user_id).where(Company.name_norm == name_norm).order_by(Company.id)
    ).first()


# --- Kayıt işlemleri ------------------------------------------------------------------------------


def get_reminder(user_id: int, reminder_id: int) -> Reminder:
    return get_owned_or_404(Reminder, reminder_id, user_id)


def create_reminder(
    user_id: int,
    *,
    title: str,
    due_at: datetime,
    note: str = "",
    application_id: int | None = None,
    company_id: int | None = None,
    kind: str = ReminderKind.CUSTOM,
    auto: bool = False,
    interview_id: int | None = None,
) -> Reminder:
    _check_links(user_id, application_id, company_id)
    reminder = Reminder(
        user_id=user_id,
        title=_clean_title(title),
        note=str(note or "").strip(),
        due_at=ensure_utc(due_at),
        application_id=application_id,
        company_id=company_id,
        kind=ReminderKind(str(kind)),
        auto=auto,
        interview_id=interview_id,
    )
    db.session.add(reminder)
    db.session.commit()
    _log(
        reminder, applications.EventKind.REMINDER_CREATED, EventSource.SYSTEM if auto else EventSource.MANUAL
    )
    return reminder


def update_reminder(
    user_id: int,
    reminder_id: int,
    *,
    title: str,
    due_at: datetime,
    note: str = "",
    application_id: int | None = None,
    company_id: int | None = None,
) -> Reminder:
    reminder = get_reminder(user_id, reminder_id)
    _check_links(user_id, application_id, company_id)
    new_due = ensure_utc(due_at)
    if new_due != reminder.due_at:
        # Tarihi değişen hatırlatma yeniden bildirilir.
        reminder.notified_at = None
    reminder.title = _clean_title(title)
    reminder.note = str(note or "").strip()
    reminder.due_at = new_due
    reminder.application_id = application_id
    reminder.company_id = company_id
    db.session.commit()
    return reminder


def complete(user_id: int, reminder_id: int) -> Reminder:
    reminder = get_reminder(user_id, reminder_id)
    if reminder.done_at is None:
        reminder.done_at = utcnow()
        db.session.commit()
        _log(reminder, applications.EventKind.REMINDER_DONE)
    return reminder


def reopen(user_id: int, reminder_id: int) -> Reminder:
    reminder = get_reminder(user_id, reminder_id)
    reminder.done_at = None
    db.session.commit()
    return reminder


def snooze(user_id: int, reminder_id: int, preset: str, tz: str | None = None) -> Reminder:
    """Hatırlatmayı erteler: `tomorrow`, `3d`, `1w`. Yeni zaman o günün sabahıdır (kullanıcının saatiyle)."""
    days = SNOOZE_DAYS.get(str(preset))
    if days is None:
        raise DomainError("Bilinmeyen erteleme seçeneği.", code="snooze_preset")
    reminder = get_reminder(user_id, reminder_id)
    if reminder.done_at is not None:
        raise DomainError("Tamamlanmış hatırlatma ertelenemez.", code="snooze_done")
    reminder.due_at = _morning(days, tz)
    reminder.notified_at = None
    db.session.commit()
    return reminder


def delete_reminder(user_id: int, reminder_id: int) -> None:
    db.session.delete(get_reminder(user_id, reminder_id))
    db.session.commit()


# --- Listeleme ------------------------------------------------------------------------------------


def _search(stmt: Select[Any], q: str | None) -> Select[Any]:
    for term in fold(q).split():
        stmt = stmt.where(Reminder.title_norm.contains(term, autoescape=True))
    return stmt


def _with_links(stmt: Select[Any]) -> Select[Any]:
    return stmt.options(selectinload(Reminder.application), selectinload(Reminder.company))


def open_query(user_id: int, q: str | None = None, kind: str | None = None) -> Select[Any]:
    """Tamamlanmamış hatırlatmalar, zamanı en yakın olan başta."""
    stmt = _search(_with_links(owned(Reminder, user_id)).where(Reminder.done_at.is_(None)), q)
    if kind in set(ReminderKind):
        stmt = stmt.where(Reminder.kind == ReminderKind(kind))
    return stmt.order_by(Reminder.due_at, Reminder.id)


def done_query(user_id: int, q: str | None = None) -> Select[Any]:
    stmt = _search(_with_links(owned(Reminder, user_id)).where(Reminder.done_at.is_not(None)), q)
    return stmt.order_by(Reminder.done_at.desc(), Reminder.id.desc())


def recent_done(user_id: int, limit: int = 5) -> list[Reminder]:
    return list(db.session.scalars(done_query(user_id).limit(limit)))


def _week_end(tz: str | None) -> datetime:
    """Kullanıcının haftasının (pazartesi başlangıçlı) bittiği an."""
    today = local_today(tz)
    return day_bounds(today + timedelta(days=6 - today.weekday()), tz)[1]


def bucket_of(reminder: Reminder, now: datetime | None = None, tz: str | None = None) -> Bucket:
    if reminder.done_at is not None:
        return Bucket.DONE
    now = now or utcnow()
    if reminder.due_at < now:
        return Bucket.OVERDUE
    if reminder.due_at < day_bounds(tz=tz)[1]:
        return Bucket.TODAY
    if reminder.due_at < _week_end(tz):
        return Bucket.WEEK
    return Bucket.LATER


def group(reminders: list[Reminder], tz: str | None = None, now: datetime | None = None) -> list[Group]:
    """Hatırlatmaları Gecikmiş / Bugün / Bu hafta / Sonra / Tamamlandı kümelerine ayırır; boş küme atlanır."""
    buckets: dict[Bucket, list[Reminder]] = {bucket: [] for bucket in Bucket}
    for reminder in reminders:
        buckets[bucket_of(reminder, now, tz)].append(reminder)
    return [Group(bucket, items) for bucket, items in buckets.items() if items]


def counts(user_id: int, tz: str | None = None) -> dict[str, int]:
    """Durum çubuğu için: gecikmiş ve bugün zamanı gelecek hatırlatma sayıları."""
    now = utcnow()
    open_rows = (
        select(func.count())
        .select_from(Reminder)
        .where(Reminder.user_id == user_id, Reminder.done_at.is_(None))
    )
    overdue = db.session.scalar(open_rows.where(Reminder.due_at < now))
    today = db.session.scalar(open_rows.where(Reminder.due_at >= now, Reminder.due_at < day_bounds(tz=tz)[1]))
    return {"overdue": int(overdue or 0), "today": int(today or 0)}


def upcoming(user_id: int, limit: int = 5) -> list[Reminder]:
    """Pano için: tamamlanmamış hatırlatmalar, gecikenler dahil, zamanı en yakın olan başta."""
    return list(db.session.scalars(open_query(user_id).limit(limit)))


def for_application(user_id: int, application_id: int, limit: int = 20) -> list[Reminder]:
    """Başvuru sayfası için: açık olanlar başta, sonra tamamlananlar."""
    stmt = (
        owned(Reminder, user_id)
        .where(Reminder.application_id == application_id)
        .order_by(Reminder.done_at.is_not(None), Reminder.due_at)
        .limit(limit)
    )
    return list(db.session.scalars(stmt))


def application_choices(user_id: int, keep_id: int | None = None, limit: int = 200) -> list[Application]:
    """Formdaki başvuru seçenekleri: arşivlenmemiş son başvurular (+ kayıtta seçili olan)."""
    stmt = owned(Application, user_id).options(selectinload(Application.company))
    recent = stmt.where(Application.archived_at.is_(None)).order_by(Application.id.desc()).limit(limit)
    rows = list(db.session.scalars(recent))
    if keep_id is not None and all(application.id != keep_id for application in rows):
        # Seçili kayıt arşivlenmiş ya da sınırın dışında kalacak kadar eski olabilir; yine de listede kalır.
        rows.extend(db.session.scalars(stmt.where(Application.id == keep_id)))
    return rows


# --- Otomatik hatırlatmalar -----------------------------------------------------------------------


def _open_auto(user_id: int, kind: ReminderKind) -> Select[Any]:
    return owned(Reminder, user_id).where(
        Reminder.kind == kind, Reminder.auto.is_(True), Reminder.done_at.is_(None)
    )


def _follow_up_due(applied_at: datetime | None, days: int, tz: str | None) -> datetime:
    """Başvuru gününden `days` gün sonrasının sabahı; o gün geçtiyse (geçmiş tarihli başvuru) yarın sabah."""
    if applied_at is None:
        return _morning(days, tz)
    elapsed = (local_today(tz) - to_user_tz(applied_at, tz).date()).days
    return _morning(max(days - elapsed, 1), tz)


def ensure_follow_up(user_id: int, application_id: int) -> Reminder | None:
    """Başvurudan N gün sonrası için takip hatırlatması (tercih açıksa; başvuru başına tek açık kayıt)."""
    rules = applications.get_rules(user_id)
    if not rules.follow_up_enabled:
        return None
    application = db.session.scalars(
        owned(Application, user_id).where(Application.id == application_id)
    ).first()
    if application is None or application.stage != ApplicationStage.APPLIED:
        return None
    existing = db.session.scalars(
        _open_auto(user_id, ReminderKind.FOLLOW_UP).where(Reminder.application_id == application.id)
    ).first()
    if existing is not None:
        return existing
    label = application.company_label or application.title
    return create_reminder(
        user_id,
        title=f"Başvuruyu takip et: {label}",
        due_at=_follow_up_due(application.applied_at, rules.follow_up_days, _user_timezone(user_id)),
        application_id=application.id,
        company_id=application.company_id,
        kind=ReminderKind.FOLLOW_UP,
        auto=True,
    )


def clear_follow_up(user_id: int, application_id: int) -> int:
    """Başvuru "Başvuruldu" aşamasından çıkınca bekleyen otomatik takip hatırlatmasını kaldırır."""
    rows = list(
        db.session.scalars(
            _open_auto(user_id, ReminderKind.FOLLOW_UP).where(Reminder.application_id == application_id)
        )
    )
    for reminder in rows:
        db.session.delete(reminder)
    db.session.commit()
    return len(rows)


def resolve_follow_up(user_id: int, application_id: int) -> int:
    """Yanıt gelen başvurunun bekleyen otomatik takip hatırlatmasını tamamlandı sayar.

    Başvuru "Başvuruldu" aşamasında kalsa da yanıt gelmiştir; "takip et" hatırlatması gecikmiş olarak
    görünmesin ve bildirim üretmesin. Kayıt silinmez: zaman çizelgesinde otomatik tamamlandığı görünür.
    Kullanıcının kendi eklediği hatırlatmalara dokunulmaz. Kapatılan kayıt sayısını döner.
    """
    rows = list(
        db.session.scalars(
            _open_auto(user_id, ReminderKind.FOLLOW_UP).where(Reminder.application_id == application_id)
        )
    )
    now = utcnow()
    for reminder in rows:
        reminder.done_at = now
    db.session.commit()
    for reminder in rows:
        _log(reminder, applications.EventKind.REMINDER_DONE, EventSource.SYSTEM)
    return len(rows)


def _interview_due(scheduled_at: datetime, now: datetime) -> datetime:
    """Mülakattan bir gün önce; o an geçtiyse bir saat önce; o da geçtiyse mülakat saati."""
    for lead in (timedelta(days=1), timedelta(hours=1)):
        if scheduled_at - lead > now:
            return scheduled_at - lead
    return scheduled_at


def sync_interview_reminder(user_id: int, interview_id: int) -> Reminder | None:
    """Mülakatın otomatik hatırlatmasını oluşturur ya da günceller (mülakat başına tek kayıt).

    Sonucu belli olmuş ya da iptal edilmiş mülakatın bekleyen hatırlatması kaldırılır.
    """
    interview = db.session.scalars(owned(Interview, user_id).where(Interview.id == interview_id)).first()
    if interview is None:
        return None
    reminder = db.session.scalars(
        owned(Reminder, user_id).where(Reminder.interview_id == interview.id, Reminder.auto.is_(True))
    ).first()
    if interview.outcome != InterviewOutcome.PENDING:
        if reminder is not None and reminder.done_at is None:
            db.session.delete(reminder)
            db.session.commit()
        return None
    now = utcnow()
    if reminder is None and interview.scheduled_at <= now:
        # Geçmişte yapılmış görüşme kayda geçiriliyor: hatırlatılacak bir şey yok.
        return None
    due_at = _interview_due(interview.scheduled_at, now)
    application = interview.application
    kind_label = status_meta("interview_kind", interview.kind).label
    title = f"Mülakat ({kind_label}): {application.company_label or application.title}"
    if reminder is None:
        return create_reminder(
            user_id,
            title=title,
            due_at=due_at,
            application_id=application.id,
            company_id=application.company_id,
            kind=ReminderKind.INTERVIEW,
            auto=True,
            interview_id=interview.id,
        )
    if reminder.due_at != due_at:
        reminder.due_at, reminder.done_at, reminder.notified_at = due_at, None, None
    reminder.title = title[:300]
    db.session.commit()
    return reminder


# --- Bildirim -------------------------------------------------------------------------------------


def notify_due(now: datetime | None = None) -> int:
    """Zamanı gelen hatırlatmalar için bildirim satırı yazar; her hatırlatma bir kez bildirilir."""
    now = now or utcnow()
    # Tüm kullanıcıları dolaşan sistem işi: satır atomik sahiplenilir ki iki işçi aynı bildirimi yazmasın.
    due = db.session.execute(
        select(Reminder.id, Reminder.user_id, Reminder.title, Reminder.note)
        .where(Reminder.done_at.is_(None), Reminder.notified_at.is_(None), Reminder.due_at <= now)
        .order_by(Reminder.due_at)
        .limit(500)
    ).all()
    sent = 0
    for reminder_id, user_id, title, note in due:
        claimed = db.session.execute(
            update(Reminder)
            .where(Reminder.id == reminder_id, Reminder.notified_at.is_(None))
            .values(notified_at=now)
        )
        if not claimed.rowcount:
            continue
        # Kullanıcı hatırlatma bildirimlerini kapattıysa satır yazılmaz; kayıt yine "bildirildi" sayılır.
        if notify(user_id, "reminders.due", title, note, site_path("reminders.index")) is not None:
            sent += 1
    db.session.commit()
    return sent


# --- Takvim (ICS) beslemesi -----------------------------------------------------------------------


def user_for_token(token: str | None) -> User | None:
    if not token or len(token) > 64:
        return None
    return db.session.scalars(select(User).where(User.ics_token == token, User.is_active.is_(True))).first()


def regenerate_token(user_id: int) -> str:
    """Takvim bağlantısını yeniler; eski bağlantı o andan sonra çalışmaz."""
    user = db.session.get(User, user_id)
    if user is None:
        raise DomainError("Kullanıcı bulunamadı.", code="user_missing", status_code=404)
    token = user.rotate_ics_token()
    db.session.commit()
    return token


def _feed_reminders(user_id: int, since: datetime) -> list[Reminder]:
    stmt = (
        _with_links(owned(Reminder, user_id))
        .where(Reminder.due_at >= since, Reminder.interview_id.is_(None))
        .order_by(Reminder.due_at)
        .limit(FEED_LIMIT)
    )
    return list(db.session.scalars(stmt))


def _feed_interviews(user_id: int, since: datetime) -> list[Interview]:
    stmt = (
        owned(Interview, user_id)
        .options(selectinload(Interview.application).selectinload(Application.company))
        .where(Interview.scheduled_at >= since, Interview.outcome != InterviewOutcome.CANCELLED)
        .order_by(Interview.scheduled_at)
        .limit(FEED_LIMIT)
    )
    return list(db.session.scalars(stmt))


def _ics_event(uid: str, summary: str, start: datetime, end: datetime, stamp: datetime) -> Event:
    event = Event()
    event.add("uid", uid)
    event.add("summary", summary)
    event.add("dtstart", start)
    event.add("dtend", end)
    event.add("dtstamp", stamp)
    return event


def build_calendar(user: User, host: str = "kariyer.local") -> bytes:
    """Kullanıcının hatırlatma ve mülakatlarını içeren iCalendar belgesi (son 30 gün ve sonrası)."""
    now = utcnow()
    since = now - timedelta(days=FEED_PAST_DAYS)
    calendar = Calendar()
    calendar.add("prodid", _ICS_PRODID)
    calendar.add("version", "2.0")
    calendar.add("x-wr-calname", "Başvuru hatırlatmaları")
    calendar.add("x-wr-timezone", user.timezone)
    for reminder in _feed_reminders(user.id, since):
        prefix = "✓ " if reminder.done_at is not None else ""
        event = _ics_event(
            f"reminder-{reminder.id}@{host}",
            prefix + reminder.title,
            reminder.due_at,
            reminder.due_at + timedelta(minutes=30),
            now,
        )
        if reminder.note:
            event.add("description", reminder.note)
        calendar.add_component(event)
    for interview in _feed_interviews(user.id, since):
        application = interview.application
        kind_label = status_meta("interview_kind", interview.kind).label
        event = _ics_event(
            f"interview-{interview.id}@{host}",
            f"Mülakat ({kind_label}): {application.company_label or application.title}",
            interview.scheduled_at,
            interview.scheduled_at + timedelta(minutes=interview.duration_minutes),
            now,
        )
        event.add("description", "\n".join(part for part in (application.title, interview.notes) if part))
        if interview.location:
            event.add("location", interview.location)
        calendar.add_component(event)
    return calendar.to_ical()


def local_naive(value: datetime, tz: str | None) -> datetime:
    """Form alanına yazmak için: UTC anı kullanıcının saatinde dilimsiz değere çevirir."""
    return to_user_tz(value, tz).replace(tzinfo=None, second=0, microsecond=0)

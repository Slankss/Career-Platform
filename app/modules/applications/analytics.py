"""Huni analitiği: aşamalar arası dönüşüm (olay geçmişinden), yanıt oranı, kırılımlar ve bekleme süreleri.

Sayılar yalnız geçerli aşamadan değil, başvurunun olay geçmişinde uğradığı aşamalardan hesaplanır:
reddedilmiş bir başvuru mülakata kadar geldiyse hunide "Mülakat" basamağında sayılır.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from statistics import median
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import selectinload

from app.core.enums import APPLICATION_PIPELINE, ApplicationChannel, ApplicationStage, status_meta
from app.core.tenancy import owned
from app.core.text import extract_domain
from app.core.timeutil import day_bounds, local_today, to_user_tz, utcnow
from app.extensions import db
from app.integrations import job_sources
from app.models.application import Application, ApplicationEvent
from app.models.cv import ResumeVersion
from app.modules.applications.service import EventKind, visible_job_sources

DEFAULT_RANGE_DAYS = 90
SMALL_SAMPLE = 10
HEATMAP_DAYS = 84
WEEK_LIMIT = 12
_CHUNK = 500

_S = ApplicationStage
_INDEX = {stage: index for index, stage in enumerate(APPLICATION_PIPELINE)}
_APPLIED = _INDEX[_S.APPLIED]
#: Hunide gösterilen basamaklar ("Hazırlanıyor" isteğe bağlı bir ara aşama olduğu için atlanır).
FUNNEL_STAGES: tuple[ApplicationStage, ...] = (
    _S.SAVED,
    _S.APPLIED,
    _S.SCREENING,
    _S.INTERVIEW,
    _S.OFFER,
    _S.ACCEPTED,
)
#: Karşı taraftan haber geldiğini gösteren aşamalar.
_RESPONSE_STAGES = frozenset({_S.SCREENING, _S.INTERVIEW, _S.OFFER, _S.ACCEPTED, _S.REJECTED})
#: Kayıtlı bir kaynağa ait olmayan ilan kaynaklarının adları.
_SOURCE_LABELS = {"manual": "Elle eklenen ilan"}
_AGE_BUCKETS: tuple[tuple[str, int, int | None], ...] = (
    ("0-7 gün", 0, 7),
    ("8-14 gün", 8, 14),
    ("15-21 gün", 15, 21),
    ("22-30 gün", 22, 30),
    ("30 günden uzun", 31, None),
)


@dataclass(slots=True)
class Journey:
    """Bir başvurunun olay geçmişinden çıkarılan yolu."""

    application: Application
    #: (aşama, o aşamaya giriş anı), zaman sırasıyla.
    visits: list[tuple[ApplicationStage, datetime]]
    reply_at: datetime | None = None

    @property
    def reached(self) -> int:
        """Ana hatta ulaşılan en ileri basamağın sırası (hiç başvurulmadıysa "Başvuruldu"dan küçük)."""
        indexes = [_INDEX[stage] for stage, _ in self.visits if stage in _INDEX]
        best = max(indexes, default=0)
        applied_side = any(stage in (_S.REJECTED, _S.NO_RESPONSE) for stage, _ in self.visits)
        if self.application.applied_at is not None or applied_side:
            best = max(best, _APPLIED)
        return best

    @property
    def applied_at(self) -> datetime | None:
        if self.application.applied_at is not None:
            return self.application.applied_at
        for stage, moment in self.visits:
            if _INDEX.get(stage, -1) >= _APPLIED or stage in (_S.REJECTED, _S.NO_RESPONSE):
                return moment
        return None

    @property
    def first_response_at(self) -> datetime | None:
        """Başvurudan sonraki ilk haber: yanıt e-postası ya da bir sonuç/ilerleme aşaması."""
        applied = self.applied_at
        if applied is None:
            return None
        moments = [moment for stage, moment in self.visits if stage in _RESPONSE_STAGES and moment >= applied]
        if self.reply_at is not None and self.reply_at >= applied:
            moments.append(self.reply_at)
        return min(moments, default=None)


@dataclass(frozen=True, slots=True)
class Breakdown:
    label: str
    applied: int
    responded: int
    interviewed: int


@dataclass(frozen=True, slots=True)
class StageTime:
    stage: ApplicationStage
    label: str
    samples: int
    median_days: float | None
    waiting_now: int


@dataclass(slots=True)
class Report:
    date_from: date
    date_to: date
    channel: ApplicationChannel | None
    total: int = 0
    applied: int = 0
    responded: int = 0
    interviewed: int = 0
    offers: int = 0
    median_response_days: float | None = None
    funnel: list[dict[str, Any]] = field(default_factory=list)
    by_channel: list[Breakdown] = field(default_factory=list)
    by_source: list[Breakdown] = field(default_factory=list)
    by_resume: list[Breakdown] = field(default_factory=list)
    by_week: list[dict[str, Any]] = field(default_factory=list)
    stage_times: list[StageTime] = field(default_factory=list)
    ageing: list[dict[str, Any]] = field(default_factory=list)
    waiting: int = 0
    heatmap: list[dict[str, Any]] = field(default_factory=list)

    @property
    def is_small_sample(self) -> bool:
        return 0 < self.applied < SMALL_SAMPLE

    @property
    def is_empty(self) -> bool:
        return self.total == 0


def default_range(tz: str | None = None) -> tuple[date, date]:
    today = local_today(tz)
    return today - timedelta(days=DEFAULT_RANGE_DAYS - 1), today


# --- Yolculukların kurulması ----------------------------------------------------------------------


def _cohort(
    user_id: int, date_from: date, date_to: date, channel: ApplicationChannel | None, tz: str | None
) -> list[Application]:
    """Aralıkta başvurulan (başvuru tarihi yoksa kaydedilen) başvurular; arşivlenenler dahildir."""
    moment = func.coalesce(Application.applied_at, Application.created_at)
    stmt = (
        owned(Application, user_id)
        .options(selectinload(Application.company))
        .where(moment >= day_bounds(date_from, tz)[0], moment < day_bounds(date_to, tz)[1])
    )
    if channel is not None:
        stmt = stmt.where(Application.channel == channel)
    return list(db.session.scalars(stmt.order_by(Application.id)))


def _events_by_application(user_id: int, application_ids: list[int]) -> dict[int, list[ApplicationEvent]]:
    grouped: dict[int, list[ApplicationEvent]] = defaultdict(list)
    kinds = (EventKind.CREATED, EventKind.STAGE_CHANGED, EventKind.REPLY_RECEIVED)
    for start in range(0, len(application_ids), _CHUNK):
        chunk = application_ids[start : start + _CHUNK]
        stmt = (
            owned(ApplicationEvent, user_id)
            .where(ApplicationEvent.application_id.in_(chunk), ApplicationEvent.kind.in_(kinds))
            .order_by(ApplicationEvent.occurred_at, ApplicationEvent.id)
        )
        for event in db.session.scalars(stmt):
            grouped[event.application_id].append(event)
    return grouped


def _stage(value: Any) -> ApplicationStage | None:
    try:
        return ApplicationStage(str(value))
    except ValueError:
        return None


def build_journey(application: Application, events: list[ApplicationEvent]) -> Journey:
    """Olaylardan aşama ziyaretlerini çıkarır. Geçmişi olmayan eski kayıtta geçerli aşama tek ziyarettir."""
    visits: list[tuple[ApplicationStage, datetime]] = []
    reply_at: datetime | None = None
    for event in events:
        data = event.data or {}
        if event.kind == EventKind.REPLY_RECEIVED:
            reply_at = reply_at or event.occurred_at
        elif event.kind == EventKind.CREATED:
            stage = _stage(data.get("stage"))
            if stage is not None:
                visits.append((stage, event.occurred_at))
        elif event.kind == EventKind.STAGE_CHANGED:
            old, new = _stage(data.get("old")), _stage(data.get("new"))
            if not visits and old is not None:
                visits.append((old, application.created_at))
            if new is not None:
                visits.append((new, event.occurred_at))
    if not visits or visits[-1][0] != application.stage:
        visits.append((application.stage, application.stage_changed_at))
    return Journey(application=application, visits=visits, reply_at=reply_at)


def journeys(
    user_id: int, date_from: date, date_to: date, channel: ApplicationChannel | None, tz: str | None
) -> list[Journey]:
    cohort = _cohort(user_id, date_from, date_to, channel, tz)
    events = _events_by_application(user_id, [application.id for application in cohort])
    return [build_journey(application, events.get(application.id, [])) for application in cohort]


# --- Hesaplar -------------------------------------------------------------------------------------


def _days_between(start: datetime, end: datetime) -> float:
    return max(0.0, (end - start).total_seconds() / 86400)


def _funnel(items: list[Journey]) -> list[dict[str, Any]]:
    rows = []
    for stage in FUNNEL_STAGES:
        meta = status_meta("application_stage", stage)
        value = sum(1 for journey in items if journey.reached >= _INDEX[stage])
        rows.append({"label": meta.label, "value": value, "tone": meta.color.removeprefix("syn-")})
    return rows


def _breakdown(items: list[Journey], key: Any, limit: int = 8) -> list[Breakdown]:
    """Başvurusu yapılmış kayıtların `key(journey)` etiketine göre kırılımı (en kalabalık `limit` satır)."""
    groups: dict[str, list[Journey]] = defaultdict(list)
    for journey in items:
        if journey.reached >= _APPLIED:
            groups[key(journey)].append(journey)
    rows = [
        Breakdown(
            label=label,
            applied=len(group),
            responded=sum(1 for journey in group if journey.first_response_at is not None),
            interviewed=sum(1 for journey in group if journey.reached >= _INDEX[_S.INTERVIEW]),
        )
        for label, group in groups.items()
    ]
    rows.sort(key=lambda row: (-row.applied, row.label))
    return rows[:limit]


def _job_source_label(source: str) -> str:
    """İlan kaynağının okunur adı: kayıtlı kaynağın etiketi, yoksa bilinen ad, o da yoksa anahtar."""
    provider = job_sources.get(source)
    label = getattr(provider, "label", "") if provider is not None else ""
    return label or _SOURCE_LABELS.get(source, source)


def _source_label(journey: Journey, job_sources_by_id: dict[int, str]) -> str:
    """`job_sources_by_id` yalnız kullanıcının hâlâ görebildiği ilanları içerir (`visible_job_sources`):
    yayından kalkmış bir ilanın kaynağı okunmaz, başvurunun kendi bağlantısına düşülür."""
    application = journey.application
    source = job_sources_by_id.get(application.job_id) if application.job_id else None
    if source:
        return _job_source_label(source)
    domain = extract_domain(application.source_url) if application.source_url else ""
    return domain or "Kaynak belirtilmemiş"


def _resume_labels(user_id: int, items: list[Journey]) -> dict[int, str]:
    ids = sorted({j.application.resume_version_id for j in items if j.application.resume_version_id})
    if not ids:
        return {}
    versions = db.session.scalars(
        owned(ResumeVersion, user_id)
        .options(selectinload(ResumeVersion.resume))
        .where(ResumeVersion.id.in_(ids[:_CHUNK]))
    )
    return {
        version.id: f"{version.resume.name} · {version.label or f'sürüm {version.id}'}"
        for version in versions
    }


def _by_week(items: list[Journey], tz: str | None) -> list[dict[str, Any]]:
    """Haftalara (pazartesi başlangıçlı, kullanıcının saat diliminde) göre başvuru ve yanıt sayıları."""
    applied: Counter[date] = Counter()
    responded: Counter[date] = Counter()
    for journey in items:
        moment = journey.applied_at
        if journey.reached < _APPLIED or moment is None:
            continue
        local = to_user_tz(moment, tz).date()
        week = local - timedelta(days=local.weekday())
        applied[week] += 1
        if journey.first_response_at is not None:
            responded[week] += 1
    return [
        {"week": week, "applied": applied[week], "responded": responded[week]}
        for week in sorted(applied)[-WEEK_LIMIT:]
    ]


def _stage_times(items: list[Journey]) -> list[StageTime]:
    """Aşamada geçen süre: tamamlanmış kalışların ortancası ve şu an o aşamada bekleyenlerin sayısı."""
    durations: dict[ApplicationStage, list[float]] = defaultdict(list)
    waiting: Counter[ApplicationStage] = Counter()
    for journey in items:
        for (stage, entered), (_next, left) in zip(journey.visits, journey.visits[1:], strict=False):
            durations[stage].append(_days_between(entered, left))
        waiting[journey.visits[-1][0]] += 1
    rows = []
    for stage in APPLICATION_PIPELINE[:-1]:
        samples = durations.get(stage, [])
        rows.append(
            StageTime(
                stage=stage,
                label=status_meta("application_stage", stage).label,
                samples=len(samples),
                median_days=round(median(samples), 1) if samples else None,
                waiting_now=waiting.get(stage, 0),
            )
        )
    return rows


def _ageing(
    user_id: int, channel: ApplicationChannel | None, now: datetime
) -> tuple[list[dict[str, Any]], int]:
    """Şu an "Başvuruldu" aşamasında bekleyen (arşivlenmemiş) başvuruların bekleme süresi dağılımı."""
    stmt = select(Application.stage_changed_at).where(
        Application.user_id == user_id,
        Application.stage == _S.APPLIED,
        Application.archived_at.is_(None),
    )
    if channel is not None:
        stmt = stmt.where(Application.channel == channel)
    ages = [int(_days_between(moment, now)) for moment in db.session.scalars(stmt)]
    rows = []
    for label, low, high in _AGE_BUCKETS:
        count = sum(1 for age in ages if age >= low and (high is None or age <= high))
        tone = "red" if high is None else "orange" if low >= 15 else "blue"
        rows.append({"label": label, "value": count, "tone": tone})
    return rows, len(ages)


def _heatmap(items: list[Journey], date_to: date, tz: str | None) -> list[dict[str, Any]]:
    """Aralığın son 12 haftasında gün gün yapılan başvuru sayısı (boş günler dahil)."""
    counts: Counter[date] = Counter()
    for journey in items:
        if journey.reached >= _APPLIED and journey.applied_at is not None:
            counts[to_user_tz(journey.applied_at, tz).date()] += 1
    start = date_to - timedelta(days=HEATMAP_DAYS - 1)
    start -= timedelta(days=start.weekday())
    days = (date_to - start).days + 1
    return [
        {"date": day, "count": counts.get(day, 0)} for day in (start + timedelta(days=i) for i in range(days))
    ]


def build_report(
    user_id: int,
    date_from: date,
    date_to: date,
    channel: ApplicationChannel | None = None,
    tz: str | None = None,
) -> Report:
    if date_from > date_to:
        date_from, date_to = date_to, date_from
    items = journeys(user_id, date_from, date_to, channel, tz)
    applied = [journey for journey in items if journey.reached >= _APPLIED]
    waits = [
        _days_between(journey.applied_at, journey.first_response_at)
        for journey in applied
        if journey.applied_at is not None and journey.first_response_at is not None
    ]
    resume_labels = _resume_labels(user_id, applied)
    ageing, waiting = _ageing(user_id, channel, utcnow())
    sources = visible_job_sources(user_id, [journey.application for journey in applied])
    return Report(
        date_from=date_from,
        date_to=date_to,
        channel=channel,
        total=len(items),
        applied=len(applied),
        responded=len(waits),
        interviewed=sum(1 for journey in applied if journey.reached >= _INDEX[_S.INTERVIEW]),
        offers=sum(1 for journey in applied if journey.reached >= _INDEX[_S.OFFER]),
        median_response_days=round(median(waits), 1) if waits else None,
        funnel=_funnel(items),
        by_channel=_breakdown(items, lambda j: status_meta("channel", j.application.channel).label),
        by_source=_breakdown(items, lambda j: _source_label(j, sources)),
        by_resume=_breakdown(
            [j for j in applied if j.application.resume_version_id in resume_labels],
            lambda j: resume_labels[j.application.resume_version_id],
        ),
        by_week=_by_week(items, tz),
        stage_times=_stage_times(items),
        ageing=ageing,
        waiting=waiting,
        heatmap=_heatmap(items, date_to, tz),
    )

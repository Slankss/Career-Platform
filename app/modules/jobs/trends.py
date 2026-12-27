"""Beceri boşluğu trendi: hedeflere uyan ilanlarda hangi beceriler isteniyor, CV'de hangileri eksik.

Kapsam ("uygun ilanlar"): son 12 haftada ilk kez görülen ve (a) unvanı hedef unvanlardan birine uyan,
(b) kullanıcının kaydettiği ya da (c) kullanıcının alanlarından en az iki beceri isteyen ilanlar.
Sonuç periyodik işle `SkillTrendSnapshot` tablosuna yazılır; sayfa yalnız bu özeti okur.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import delete, exists, func, select

from app.core import skills as skill_dictionary
from app.core.enums import SavedJobState
from app.core.pagination import Page
from app.core.tenancy import owned, visible
from app.core.text import fold
from app.core.timeutil import utcnow
from app.extensions import db
from app.models.job import JobPosting, SavedJob, SkillTrendSnapshot
from app.modules.jobs import matching, search, service

WEEKS = 12
TOP_SKILLS = 40
SERIES_SKILLS = 8
MAX_ROWS = 20_000
MIN_DOMAIN_SKILLS = 2
#: Bu kadar ilandan azı için oran ve yön söylenmez.
SMALL_SAMPLE = 20
#: Her meslekte geçen alanlar "kullanıcının alanı" sayılmaz (kapsamı şişirir).
GENERIC_DOMAINS: frozenset[str] = frozenset({"general", "languages"})
PERIOD_WEEK, PERIOD_DAY = "week", "day"
TREND_UP, TREND_DOWN, TREND_FLAT, TREND_UNKNOWN = "up", "down", "flat", "unknown"
_TREND_THRESHOLD = 0.05


@dataclass(frozen=True, slots=True)
class PopulationRow:
    id: int
    skills: tuple[str, ...]
    first_seen_at: datetime


@dataclass(slots=True)
class SkillRow:
    skill: str
    count: int
    in_cv: bool
    #: Dönem başlangıcı -> o dönemde beceriyi isteyen ilan sayısı.
    series: dict[date, int] = field(default_factory=dict)
    trend: str = TREND_UNKNOWN


@dataclass(slots=True)
class TrendView:
    """Sayfanın okuduğu özet."""

    computed_at: datetime | None = None
    sample_total: int = 0
    periods: list[date] = field(default_factory=list)
    #: Dönem başlangıcı -> o dönemdeki uygun ilan sayısı.
    samples: dict[date, int] = field(default_factory=dict)
    skills: list[SkillRow] = field(default_factory=list)
    days: list[dict[str, Any]] = field(default_factory=list)

    @property
    def is_empty(self) -> bool:
        return self.computed_at is None

    @property
    def missing(self) -> list[SkillRow]:
        return [row for row in self.skills if not row.in_cv]

    @property
    def is_small(self) -> bool:
        return self.sample_total < SMALL_SAMPLE


# --- Kapsam -----------------------------------------------------------------------------------------


def week_start(moment: datetime | date) -> date:
    day = moment.date() if isinstance(moment, datetime) else moment
    return day - timedelta(days=day.weekday())


def window_start(now: datetime | None = None) -> datetime:
    """Pencerenin başı: içinde bulunulan haftayla birlikte `WEEKS` tam hafta (pazartesi 00:00 UTC)."""
    current = week_start(now or utcnow())
    first = current - timedelta(weeks=WEEKS - 1)
    return datetime(first.year, first.month, first.day, tzinfo=(now or utcnow()).tzinfo)


def _saved_ids(user_id: int) -> set[int]:
    stmt = select(SavedJob.job_id).where(
        SavedJob.user_id == user_id,
        SavedJob.state.in_((SavedJobState.SAVED, SavedJobState.APPLIED)),
        SavedJob.job_id.in_(service.visible_job_ids(user_id)),
    )
    return set(db.session.scalars(stmt))


def _in_scope(
    title: str, skills: Sequence[str], saved: bool, ctx: matching.UserContext, domains: set[str]
) -> bool:
    if saved:
        return True
    if any(all(token in title for token in tokens) for tokens in ctx.titles):
        return True
    if not domains:
        return False
    hits = sum(1 for name in skills if skill_dictionary.domain_of(name) in domains)
    return hits >= MIN_DOMAIN_SKILLS


def population(
    user_id: int, ctx: matching.UserContext, since: datetime, skill: str | None = None
) -> list[PopulationRow]:
    """Kapsamdaki ilanlar (en yeni `MAX_ROWS` kayıt içinden). `skill` verilirse yalnız onu isteyenler."""
    stmt = (
        visible(JobPosting, user_id)
        .with_only_columns(JobPosting.id, JobPosting.title_norm, JobPosting.skills, JobPosting.first_seen_at)
        .where(JobPosting.first_seen_at >= since, ~search.duplicate_exists())
        .order_by(JobPosting.first_seen_at.desc(), JobPosting.id.desc())
        .limit(MAX_ROWS)
    )
    if skill is not None:
        item = func.json_each(JobPosting.skills).table_valued("value").alias("trend_skill")
        stmt = stmt.where(exists(select(1).select_from(item).where(item.c.value == skill)))
    saved = _saved_ids(user_id)
    domains = set(ctx.profile.domains) - GENERIC_DOMAINS
    rows: list[PopulationRow] = []
    for job_id, title, skills, first_seen in db.session.execute(stmt):
        names = tuple(str(name) for name in skills or [] if name)
        if _in_scope(title or "", names, job_id in saved, ctx, domains):
            rows.append(PopulationRow(job_id, names, first_seen))
    return rows


# --- Hesap ------------------------------------------------------------------------------------------


def _weeks(since: datetime) -> list[date]:
    first = since.date()
    return [first + timedelta(weeks=index) for index in range(WEEKS)]


def _snapshot_rows(
    user_id: int, rows: Sequence[PopulationRow], ctx: matching.UserContext, since: datetime, now: datetime
) -> list[SkillTrendSnapshot]:
    weeks = _weeks(since)
    samples: Counter[date] = Counter()
    days: Counter[date] = Counter()
    totals: Counter[str] = Counter()
    weekly: dict[date, Counter[str]] = {week: Counter() for week in weeks}
    for row in rows:
        week = week_start(row.first_seen_at)
        if week not in weekly:
            continue
        samples[week] += 1
        days[row.first_seen_at.date()] += 1
        for name in set(row.skills):
            totals[name] += 1
            weekly[week][name] += 1
    top = [name for name, _ in totals.most_common(TOP_SKILLS)]

    def make(period: str, start: date, skill: str, count: int, sample: int) -> SkillTrendSnapshot:
        return SkillTrendSnapshot(
            user_id=user_id,
            period=period,
            period_start=start,
            skill=skill,
            count=count,
            sample_size=sample,
            in_cv=bool(skill) and fold(skill) in ctx.skills,
            computed_at=now,
        )

    result = [make(PERIOD_WEEK, week, "", samples[week], samples[week]) for week in weeks]
    result += [
        make(PERIOD_WEEK, week, name, weekly[week][name], samples[week])
        for week in weeks
        for name in top
        if weekly[week][name]
    ]
    result += [make(PERIOD_DAY, day, "", total, total) for day, total in sorted(days.items())]
    return result


def compute(user_id: int) -> int:
    """Kullanıcının trend özetini yeniden hesaplar ve kapsamdaki ilan sayısını döner. Commit eder."""
    now = utcnow()
    since = window_start(now)
    ctx = matching.build_context(user_id)
    rows = population(user_id, ctx, since)
    snapshots = _snapshot_rows(user_id, rows, ctx, since, now)
    db.session.execute(delete(SkillTrendSnapshot).where(SkillTrendSnapshot.user_id == user_id))
    db.session.add_all(snapshots)
    db.session.commit()
    return len(rows)


def refresh_all() -> int:
    """Hedefi olan (unvan, alan ya da kayıtlı ilan) etkin kullanıcıların özetini yeniler."""
    refreshed = 0
    for user_id in service.active_user_ids():
        ctx = matching.build_context(user_id)
        if not (ctx.titles or ctx.profile.domains or _saved_ids(user_id)):
            continue
        compute(user_id)
        refreshed += 1
    return refreshed


# --- Okuma ------------------------------------------------------------------------------------------


def _month_start(day: date) -> date:
    return day.replace(day=1)


def _trend(series: dict[date, int], samples: dict[date, int], periods: Sequence[date]) -> str:
    """Son yarı ile önceki yarının oranını karşılaştırır; örneklem azsa yön söylenmez."""
    half = len(periods) // 2
    if half == 0:
        return TREND_UNKNOWN
    older, newer = periods[:half], periods[half:]
    old_sample = sum(samples.get(p, 0) for p in older)
    new_sample = sum(samples.get(p, 0) for p in newer)
    if old_sample < SMALL_SAMPLE // 2 or new_sample < SMALL_SAMPLE // 2:
        return TREND_UNKNOWN
    delta = (
        sum(series.get(p, 0) for p in newer) / new_sample - sum(series.get(p, 0) for p in older) / old_sample
    )
    if delta > _TREND_THRESHOLD:
        return TREND_UP
    if delta < -_TREND_THRESHOLD:
        return TREND_DOWN
    return TREND_FLAT


def _heat_days(counts: dict[date, int], periods: Sequence[date], today: date) -> list[dict[str, Any]]:
    if not periods:
        return []
    first = min(counts) if counts else periods[0]
    first = min(first, periods[0])
    return [
        {"date": first + timedelta(days=offset), "count": counts.get(first + timedelta(days=offset), 0)}
        for offset in range((today - first).days + 1)
    ]


def load(user_id: int, period: str = PERIOD_WEEK) -> TrendView:
    """Hesaplanmış özeti okur. `period`: "week" ya da "month" (haftalar başladıkları aya toplanır)."""
    snapshots = list(db.session.scalars(owned(SkillTrendSnapshot, user_id)))
    if not snapshots:
        return TrendView()
    bucket = _month_start if period == "month" else (lambda day: day)
    view = TrendView(computed_at=max(row.computed_at for row in snapshots))
    rows: dict[str, SkillRow] = {}
    day_counts: dict[date, int] = {}
    weeks: list[date] = []
    for row in snapshots:
        if row.period == PERIOD_DAY:
            day_counts[row.period_start] = row.count
            continue
        key = bucket(row.period_start)
        if not row.skill:
            weeks.append(row.period_start)
            view.samples[key] = view.samples.get(key, 0) + row.count
            view.sample_total += row.count
            continue
        item = rows.setdefault(row.skill, SkillRow(row.skill, 0, row.in_cv))
        item.count += row.count
        item.series[key] = item.series.get(key, 0) + row.count
    view.periods = sorted(view.samples)
    for item in rows.values():
        item.trend = _trend(item.series, view.samples, view.periods)
    view.skills = sorted(rows.values(), key=lambda item: (-item.count, fold(item.skill)))
    view.days = _heat_days(day_counts, sorted(weeks), utcnow().date())
    return view


def skill_jobs(
    user_id: int, skill: str, page: int, per_page: int, args: dict[str, Any] | None = None
) -> Page[JobPosting]:
    """Trend kapsamında bu beceriyi isteyen ilanlar (özetteki sayının dökümü), en yeni önce."""
    name = skill_dictionary.canonical(skill) or skill
    ctx = matching.build_context(user_id)
    rows = population(user_id, ctx, window_start(), skill=name)
    ids = [row.id for row in rows]
    chunk = ids[(page - 1) * per_page : page * per_page]
    jobs = {job.id: job for job in db.session.scalars(select(JobPosting).where(JobPosting.id.in_(chunk)))}
    return Page(
        items=[jobs[job_id] for job_id in chunk if job_id in jobs],
        page=page,
        per_page=per_page,
        total=len(ids),
        args=dict(args or {}),
    )


def series_rows(view: TrendView, limit: int = SERIES_SKILLS) -> Iterable[SkillRow]:
    return view.skills[:limit]

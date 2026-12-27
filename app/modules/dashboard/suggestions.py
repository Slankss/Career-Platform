"""Öneri kuralları: kariyer profili ve kayıtların durumundan panoda gösterilecek "sıradaki adım" önerileri.

Her kural bağımsızdır ve salt okunur tek bir sorgu çalıştırır; biri hata verirse diğerleri etkilenmez.
Kapatılan öneri bir süre gizlenir, sonra koşul hâlâ geçerliyse yeniden görünür.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import exists, func, select

from app.core import prefs
from app.core.enums import ApplicationStage, SavedJobState
from app.core.errors import NotFoundError
from app.core.profile import get_career_profile
from app.core.timeutil import parse_iso, utcnow
from app.extensions import db
from app.models.application import Application
from app.models.cv import Resume
from app.models.job import SavedJob
from app.models.reminder import Reminder
from app.modules.dashboard import service

DISMISSED_PREF = "dashboard.dismissed_suggestions"
#: Kapatılan öneri bu kadar gün sonra, koşul sürüyorsa yeniden gösterilir.
SNOOZE_DAYS = 14
#: Başvurudan sonra bu kadar gün hareket yoksa takip önerilir.
FOLLOW_UP_DAYS = 7
MISSING_SKILL_LIMIT = 3
_WAITING_STAGES = (ApplicationStage.APPLIED, ApplicationStage.SCREENING)


@dataclass(frozen=True, slots=True)
class Suggestion:
    key: str
    title: str
    body: str
    action_label: str
    url: str | None
    icon: str
    tone: str = "blue"


def _profile_incomplete(user_id: int) -> Suggestion | None:
    profile = get_career_profile(user_id)
    if profile.is_complete:
        return None
    missing = []
    if not (profile.target_titles or profile.domains):
        missing.append("hedef unvan ya da alan")
    if not profile.skills:
        missing.append("en az bir beceri")
    return Suggestion(
        key="profile_incomplete",
        title="Kariyer profilinizi tamamlayın",
        body=f"Eksik: {', '.join(missing)}. İlan önerileri ve eşleşme bu bilgilerle çalışır.",
        action_label="Profili düzenle",
        url=service.link("settings.career_profile"),
        icon="target",
        tone="yellow",
    )


def _no_cv(user_id: int) -> Suggestion | None:
    if db.session.scalar(select(func.count()).select_from(Resume).where(Resume.user_id == user_id)):
        return None
    return Suggestion(
        key="no_cv",
        title="Bir CV ekleyin",
        body="CV'niz olunca ilanlarla karşılaştırma, eksik beceri listesi ve ön yazı taslağı çalışır.",
        action_label="CV ekle",
        url=service.link("cv.new") or service.link("cv.index"),
        icon="file-text",
    )


def _saved_without_application(user_id: int) -> Suggestion | None:
    applied = exists().where(Application.user_id == user_id, Application.job_id == SavedJob.job_id)
    count = db.session.scalar(
        select(func.count())
        .select_from(SavedJob)
        .where(SavedJob.user_id == user_id, SavedJob.state == SavedJobState.SAVED, ~applied)
    )
    if not count:
        return None
    return Suggestion(
        key="saved_without_application",
        title=f"Kaydettiğiniz {count} ilana henüz başvurmadınız",
        body="İlanlar kapanmadan gözden geçirin; başvurduklarınızı başvuru hattına taşıyın.",
        action_label="Kaydedilen ilanlar",
        url=service.link("jobs.saved"),
        icon="bookmark",
    )


def _applications_without_follow_up(user_id: int) -> Suggestion | None:
    open_reminder = exists().where(
        Reminder.user_id == user_id,
        Reminder.application_id == Application.id,
        Reminder.done_at.is_(None),
    )
    count = db.session.scalar(
        select(func.count())
        .select_from(Application)
        .where(
            Application.user_id == user_id,
            Application.archived_at.is_(None),
            Application.stage.in_(_WAITING_STAGES),
            Application.stage_changed_at < utcnow() - timedelta(days=FOLLOW_UP_DAYS),
            Application.next_action_at.is_(None),
            ~open_reminder,
        )
    )
    if not count:
        return None
    return Suggestion(
        key="applications_without_follow_up",
        title=f"{count} başvuruda {FOLLOW_UP_DAYS} günden uzun süredir hareket yok",
        body="Takip planı olmayan başvurular için bir hatırlatma kurun ya da kısa bir takip e-postası yazın.",
        action_label="Başvuruları aç",
        url=service.link("applications.index"),
        icon="alarm-clock",
        tone="orange",
    )


def _missing_skills(user_id: int) -> Suggestion | None:
    outcome = service.call_module("jobs.trends", "load", user_id)
    if not outcome.ok:
        return None
    rows = list(getattr(outcome.value, "missing", []) or [])[:MISSING_SKILL_LIMIT]
    if not rows:
        return None
    names = ", ".join(row.skill for row in rows)
    return Suggestion(
        key="missing_skills",
        title="Size uygun ilanlarda sık istenen, CV'nizde olmayan beceriler var",
        body=f"Öne çıkanlar: {names}. Biliyorsanız CV'nize ekleyin; bilmiyorsanız öğrenme planınıza alın.",
        action_label="Beceri boşluğu trendi",
        url=service.link("jobs.trend"),
        icon="trending-up",
        tone="purple",
    )


RULES: tuple[tuple[str, Callable[[int], Suggestion | None]], ...] = (
    ("profile_incomplete", _profile_incomplete),
    ("no_cv", _no_cv),
    ("saved_without_application", _saved_without_application),
    ("applications_without_follow_up", _applications_without_follow_up),
    ("missing_skills", _missing_skills),
)
RULE_KEYS = frozenset(key for key, _ in RULES)


def dismissed(user_id: int, now: datetime | None = None) -> set[str]:
    """Şu an gizli olan öneri anahtarları (süresi dolanlar sayılmaz)."""
    raw = prefs.get_pref(user_id, DISMISSED_PREF, {})
    if not isinstance(raw, dict):
        return set()
    limit = (now or utcnow()) - timedelta(days=SNOOZE_DAYS)
    active = set()
    for key, stamp in raw.items():
        at = parse_iso(stamp) if isinstance(stamp, str) else None
        if key in RULE_KEYS and at is not None and at > limit:
            active.add(key)
    return active


def evaluate(user_id: int) -> list[Suggestion]:
    """Geçerli ve kapatılmamış öneriler, kural sırasıyla."""
    hidden = dismissed(user_id)
    found = []
    for key, rule in RULES:
        if key in hidden:
            continue
        outcome = service.guarded(f"öneri.{key}", lambda rule=rule: rule(user_id))
        if outcome.ok and outcome.value is not None:
            found.append(outcome.value)
    return found


def dismiss(user_id: int, key: str) -> None:
    if key not in RULE_KEYS:
        raise NotFoundError("Öneri bulunamadı.")
    raw = prefs.get_pref(user_id, DISMISSED_PREF, {})
    current = dict(raw) if isinstance(raw, dict) else {}
    current[key] = utcnow().isoformat(timespec="seconds")
    prefs.set_pref(user_id, DISMISSED_PREF, {k: v for k, v in current.items() if k in RULE_KEYS})
    db.session.commit()


def restore_all(user_id: int) -> int:
    """Kapatılan tüm önerileri geri getirir; kaç tanesinin gizli olduğunu döndürür."""
    count = len(dismissed(user_id))
    prefs.delete_pref(user_id, DISMISSED_PREF)
    db.session.commit()
    return count

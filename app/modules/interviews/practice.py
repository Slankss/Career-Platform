"""Aralıklı tekrar: Leitner kutuları, bugünkü kuyruk, çalışma günlüğü ve seri.

Kutu 1 en sık tekrar edilen, kutu 5 iyi bilinen sorudur. Günlük çalışma sayıları ayrı bir tablo yerine
kullanıcı tercihinde (`interviews.practice_days`) tutulur: {"2026-01-15": 7, ...}.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from enum import StrEnum
from typing import Any

from sqlalchemy import Select, func, or_, select
from sqlalchemy.orm import selectinload

from app.core import prefs
from app.core.errors import DomainError
from app.core.tenancy import get_owned_or_404, owned, to_ids
from app.core.timeutil import day_bounds, local_today, utcnow
from app.extensions import db
from app.models.interview import Question

MIN_BOX, MAX_BOX = 1, 5
#: Kutuya göre bir sonraki tekrara kadar geçecek gün sayısı.
INTERVAL_DAYS: dict[int, int] = {1: 1, 2: 2, 3: 4, 4: 8, 5: 16}
DAYS_PREF = "interviews.practice_days"
KEPT_DAYS = 400
HEATMAP_WEEKS = 12
MODES: tuple[str, ...] = ("due", "new", "all")


class Grade(StrEnum):
    UNKNOWN = "unknown"
    HARD = "hard"
    GOOD = "good"


GRADE_LABELS: dict[str, str] = {Grade.UNKNOWN: "Bilmiyorum", Grade.HARD: "Zorlandım", Grade.GOOD: "İyi"}


@dataclass(frozen=True, slots=True)
class PracticeStats:
    due: int
    new: int
    total: int
    today_done: int
    streak: int
    boxes: dict[int, int]


def parse_grade(value: Any) -> Grade:
    try:
        return Grade(str(value))
    except ValueError as exc:
        raise DomainError("Geçersiz değerlendirme.", code="grade_invalid") from exc


def next_box(box: int, grade: Grade) -> int:
    """Bilmiyorum: başa döner. Zorlandım: aynı kutuda kalır. İyi: bir kutu ilerler."""
    current = min(max(box, MIN_BOX), MAX_BOX)
    if grade is Grade.UNKNOWN:
        return MIN_BOX
    if grade is Grade.GOOD:
        return min(current + 1, MAX_BOX)
    return current


def next_review(box: int, now: datetime) -> datetime:
    return now + timedelta(days=INTERVAL_DAYS[box])


# --- Günlük ----------------------------------------------------------------------------------------


def _days(user_id: int) -> dict[str, int]:
    raw = prefs.get_pref(user_id, DAYS_PREF, {})
    return {str(key): int(value) for key, value in raw.items()} if isinstance(raw, dict) else {}


def _record_day(user_id: int, tz: str | None) -> None:
    """Bugünün sayacını artırır; eski günler budanır. Commit etmez (çağıranın işlemine katılır)."""
    today = local_today(tz)
    days = _days(user_id)
    days[today.isoformat()] = days.get(today.isoformat(), 0) + 1
    oldest = (today - timedelta(days=KEPT_DAYS)).isoformat()
    prefs.set_pref(
        user_id, DAYS_PREF, {key: value for key, value in days.items() if key >= oldest}, commit=False
    )


def activity(user_id: int, tz: str | None = None, weeks: int = HEATMAP_WEEKS) -> list[dict[str, Any]]:
    """`ui.heatmap` için son haftaların günleri (boş günler dahil, eskiden yeniye)."""
    today = local_today(tz)
    days = _days(user_id)
    start = today - timedelta(days=weeks * 7 - 1)
    return [
        {"date": day, "count": days.get(day.isoformat(), 0)}
        for day in (start + timedelta(days=offset) for offset in range(weeks * 7))
    ]


def streak(user_id: int, tz: str | None = None) -> int:
    """Art arda çalışılan gün sayısı. Bugün henüz çalışılmadıysa seri dünden sayılır (bozulmuş sayılmaz)."""
    return _streak(_days(user_id), local_today(tz))


def _streak(days: dict[str, int], today: date) -> int:
    cursor = today if days.get(today.isoformat()) else today - timedelta(days=1)
    count = 0
    while days.get(cursor.isoformat()):
        count += 1
        cursor -= timedelta(days=1)
    return count


# --- Değerlendirme ---------------------------------------------------------------------------------


def grade_question(user_id: int, question_id: int, grade: Any, tz: str | None = None) -> Question:
    """Kullanıcının kendi değerlendirmesini işler: kutuyu ve bir sonraki tekrar zamanını günceller."""
    parsed = parse_grade(grade)
    question = get_owned_or_404(Question, question_id, user_id)
    now = utcnow()
    question.box = next_box(question.box, parsed)
    question.next_review_at = next_review(question.box, now)
    question.last_grade = parsed.value
    question.last_reviewed_at = now
    question.review_count = (question.review_count or 0) + 1
    _record_day(user_id, tz)
    db.session.commit()
    return question


# --- Kuyruk ----------------------------------------------------------------------------------------


def queue_query(
    user_id: int,
    tz: str | None = None,
    *,
    set_id: int | None = None,
    mode: str = "due",
    skip: Iterable[int] = (),
) -> Select[tuple[Question]]:
    """Çalışılacak sorular.

    `due`: bugün (kullanıcının gününe göre) tekrar zamanı gelenler. `new`: hiç çalışılmamışlar.
    `all`: setin bugün henüz çalışılmamış bütün soruları (tur bitince kuyruk boşalır).
    """
    day_start, day_end = day_bounds(tz=tz)
    stmt = owned(Question, user_id).options(selectinload(Question.story), selectinload(Question.question_set))
    if set_id is not None:
        stmt = stmt.where(Question.set_id == set_id)
    if mode == "new":
        stmt = stmt.where(Question.next_review_at.is_(None)).order_by(Question.position, Question.id)
    elif mode == "all":
        not_today = or_(Question.last_reviewed_at.is_(None), Question.last_reviewed_at < day_start)
        stmt = stmt.where(not_today).order_by(Question.position, Question.id)
    else:
        stmt = stmt.where(Question.next_review_at < day_end).order_by(
            Question.next_review_at, Question.box, Question.id
        )
    skipped = [int(value) for value in skip]
    return stmt.where(Question.id.not_in(skipped)) if skipped else stmt


def next_question(
    user_id: int,
    tz: str | None = None,
    *,
    set_id: int | None = None,
    mode: str = "due",
    skip: Iterable[int] = (),
) -> tuple[Question | None, int]:
    """Sıradaki soru ve (o dahil) kuyrukta kalan soru sayısı."""
    stmt = queue_query(user_id, tz, set_id=set_id, mode=mode, skip=skip)
    remaining = int(db.session.scalar(select(func.count()).select_from(stmt.order_by(None).subquery())) or 0)
    return db.session.scalars(stmt.limit(1)).first(), remaining


def clean_mode(mode: str | None, *, scoped: bool) -> str:
    """Setler arası kuyrukta yalnız `due` anlamlıdır; set içinde üç kip de geçerlidir."""
    return mode if scoped and mode in MODES else "due"


def parse_skip(raw: str | None, limit: int = 200) -> list[int]:
    """Atlanan soru kimlikleri (`?skip=3,7`); sayı olmayan ve veritabanına sığmayan değerler atılır."""
    return to_ids((raw or "").split(","))[:limit]


# --- Sayılar ---------------------------------------------------------------------------------------


def due_count(user_id: int, tz: str | None = None) -> int:
    """Bugün tekrar edilecek soru sayısı (durum çubuğu her istekte çağırır; tek dizinli sayım)."""
    _, day_end = day_bounds(tz=tz)
    stmt = select(func.count(Question.id)).where(
        Question.user_id == user_id, Question.next_review_at < day_end
    )
    return int(db.session.scalar(stmt) or 0)


def stats(user_id: int, tz: str | None = None) -> PracticeStats:
    rows = db.session.execute(
        select(Question.box, Question.next_review_at.is_(None), func.count(Question.id))
        .where(Question.user_id == user_id)
        .group_by(Question.box, Question.next_review_at.is_(None))
    ).all()
    boxes = dict.fromkeys(range(MIN_BOX, MAX_BOX + 1), 0)
    new = 0
    for box, is_new, count in rows:
        boxes[int(box)] = boxes.get(int(box), 0) + int(count)
        new += int(count) if is_new else 0
    days = _days(user_id)
    today = local_today(tz)
    return PracticeStats(
        due=due_count(user_id, tz),
        new=new,
        total=sum(boxes.values()),
        today_done=days.get(today.isoformat(), 0),
        streak=_streak(days, today),
        boxes=boxes,
    )

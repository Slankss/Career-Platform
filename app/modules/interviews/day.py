"""Görüşme günü: başvurular modülündeki `Interview` kaydı için hazırlık özeti ve sonrasındaki değerlendirme.

`Interview` başka modülün tablosudur: burada yalnız okunur. Değerlendirme, başvurunun zaman çizelgesine
başvurular servisi üzerinden olay olarak yazılır.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any
from urllib.parse import urlsplit

from flask import abort
from sqlalchemy import case, select
from sqlalchemy.orm import selectinload

from app.core.enums import QuestionCategory
from app.core.errors import DomainError
from app.core.tenancy import owned
from app.core.text import fold, normalize_ws
from app.core.timeutil import utcnow
from app.extensions import db
from app.models.application import ApplicationEvent, Interview
from app.models.interview import Question, QuestionSet, StarStory
from app.modules.interviews import bridge, service

DEBRIEF_EVENT = "interview_debrief"
DEBRIEF_SCAN_LIMIT = 50
MAX_FIELD = 3000
MAX_ASKED = 25
FEELINGS: dict[str, str] = {"good": "İyi geçti", "mixed": "Karışık", "bad": "Kötü geçti"}
STORY_LIMIT = 8


@dataclass(frozen=True, slots=True)
class DayView:
    interview: Interview
    question_set: QuestionSet | None
    stories: list[StarStory]
    meeting_url: str | None
    is_past: bool
    ends_at: Any
    debriefs: list[ApplicationEvent] = field(default_factory=list)


def get_interview(user_id: int, interview_id: int) -> Interview:
    stmt = (
        owned(Interview, user_id)
        .where(Interview.id == interview_id)
        .options(selectinload(Interview.application))
    )
    interview = db.session.scalars(stmt).first()
    if interview is None:
        abort(404)
    return interview


def meeting_url(location: str | None) -> str | None:
    """Yer alanı tek başına bir http(s) adresiyse bağlantı olarak gösterilir; değilse düz metindir."""
    value = (location or "").strip()
    if not value or any(character.isspace() for character in value):
        return None
    parts = urlsplit(value)
    return value if parts.scheme in ("http", "https") and parts.netloc else None


def set_for_application(user_id: int, application_id: int) -> QuestionSet | None:
    """Başvuruya bağlı en son güncellenen soru seti."""
    stmt = (
        owned(QuestionSet, user_id)
        .where(QuestionSet.application_id == application_id)
        .order_by(QuestionSet.updated_at.desc(), QuestionSet.id.desc())
        .limit(1)
    )
    return db.session.scalars(stmt).first()


def _stories(user_id: int, question_set: QuestionSet | None) -> list[StarStory]:
    """Görüşmeden önce bakılacak hikâyeler: önce setin sorularına bağlananlar, sonra en son güncellenenler."""
    stmt = owned(StarStory, user_id)
    if question_set is not None:
        linked = select(Question.story_id).where(
            Question.user_id == user_id,
            Question.set_id == question_set.id,
            Question.story_id.is_not(None),
        )
        stmt = stmt.order_by(case((StarStory.id.in_(linked), 0), else_=1))
    stmt = stmt.order_by(StarStory.updated_at.desc(), StarStory.id.desc()).limit(STORY_LIMIT)
    return list(db.session.scalars(stmt))


def debriefs(user_id: int, interview: Interview) -> list[ApplicationEvent]:
    """Bu görüşme için daha önce kaydedilmiş değerlendirmeler (en yenisi başta); yalnız okunur."""
    stmt = (
        owned(ApplicationEvent, user_id)
        .where(
            ApplicationEvent.application_id == interview.application_id,
            ApplicationEvent.kind == DEBRIEF_EVENT,
        )
        .order_by(ApplicationEvent.occurred_at.desc(), ApplicationEvent.id.desc())
        .limit(DEBRIEF_SCAN_LIMIT)
    )
    return [
        event for event in db.session.scalars(stmt) if (event.data or {}).get("interview_id") == interview.id
    ]


def view(user_id: int, interview_id: int) -> DayView:
    interview = get_interview(user_id, interview_id)
    question_set = set_for_application(user_id, interview.application_id)
    ends_at = interview.scheduled_at + timedelta(minutes=interview.duration_minutes or 0)
    return DayView(
        interview=interview,
        question_set=question_set,
        stories=_stories(user_id, question_set),
        meeting_url=meeting_url(interview.location),
        is_past=interview.scheduled_at <= utcnow(),
        ends_at=ends_at,
        debriefs=debriefs(user_id, interview),
    )


def _clip(value: str | None) -> str:
    return (value or "").strip()[:MAX_FIELD]


def parse_asked(raw: str | None) -> list[str]:
    """Görüşmede sorulan sorular: satır başına bir soru, yinelenenler ve boşlar atılır."""
    lines = [normalize_ws(line.lstrip("-•* "))[: service.MAX_TEXT] for line in (raw or "").splitlines()]
    return list(dict.fromkeys(line for line in lines if line))[:MAX_ASKED]


def _debrief_text(feeling: str, went_well: str, to_improve: str, next_steps: str, asked: list[str]) -> str:
    sections = [
        ("Genel izlenim", FEELINGS.get(feeling, "")),
        ("İyi gidenler", went_well),
        ("Geliştirilecekler", to_improve),
        ("Sorulan sorular", "\n".join(f"- {question}" for question in asked)),
        ("Sonraki adım", next_steps),
    ]
    return "\n\n".join(
        f"{label}: {body}" if "\n" not in body else f"{label}:\n{body}" for label, body in sections if body
    )


def save_debrief(
    user_id: int,
    interview_id: int,
    *,
    feeling: str = "",
    went_well: str = "",
    to_improve: str = "",
    asked_questions: str = "",
    next_steps: str = "",
    add_to_set: bool = True,
) -> dict[str, Any]:
    """Görüşme değerlendirmesini başvurunun zaman çizelgesine yazar.

    Sorulan sorular istenirse başvurunun soru setine "gerçekten soruldu" (tahmini değil) olarak eklenir.
    """
    interview = get_interview(user_id, interview_id)
    asked = parse_asked(asked_questions)
    text = _debrief_text(feeling, _clip(went_well), _clip(to_improve), _clip(next_steps), asked)
    if not text:
        raise DomainError("Değerlendirme boş. En az bir alanı doldurun.", code="debrief_empty")
    data = {
        "title": "Mülakat değerlendirmesi",
        "text": text,
        "interview_id": interview.id,
        "feeling": feeling if feeling in FEELINGS else "",
        "asked": asked,
    }
    bridge.add_application_event(user_id, interview.application_id, DEBRIEF_EVENT, data)
    added = _add_asked(user_id, interview.application_id, asked) if add_to_set and asked else 0
    return {"asked": len(asked), "added": added}


def _add_asked(user_id: int, application_id: int, asked: list[str]) -> int:
    question_set = set_for_application(user_id, application_id)
    if question_set is None:
        return 0
    existing = service.existing_texts(question_set.id)
    added = 0
    for text in asked:
        if fold(text) in existing:
            continue
        try:
            service.add_question(
                user_id, question_set.id, text=text, category=QuestionCategory.TECHNICAL, source="debrief"
            )
        except DomainError:
            break
        added += 1
    return added

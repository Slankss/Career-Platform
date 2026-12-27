"""STAR hikâyeleri: Durum, Görev, Eylem, Sonuç; yetkinlik etiketleri ve kapsama görünümü."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from sqlalchemy import Select, func, select

from app.core.errors import DomainError
from app.core.tenancy import get_owned_or_404, owned
from app.core.text import fold, normalize_ws, tr_sort_key
from app.extensions import db
from app.models.interview import Question, StarStory
from app.modules.interviews import bank
from app.modules.interviews.service import text_search

MAX_TAGS = 12
MAX_TAG_LENGTH = 40
MAX_PART = 5000
SCAN_LIMIT = 1000
PARTS: tuple[tuple[str, str, str], ...] = (
    ("situation", "Durum", "Nerede, ne zaman, hangi koşullarda?"),
    ("task", "Görev", "Sizden beklenen ya da üstlendiğiniz şey neydi?"),
    ("action", "Eylem", "Siz ne yaptınız? Adımlarınızı birinci tekil kişiyle anlatın."),
    ("result", "Sonuç", "Ne değişti? Mümkünse sayıyla ya da somut bir etkiyle."),
)


@dataclass(frozen=True, slots=True)
class Coverage:
    competency: str
    stories: tuple[StarStory, ...]

    @property
    def covered(self) -> bool:
        return bool(self.stories)


def clean_tags(value: str | Iterable[Any] | None) -> list[str]:
    """Ayrılmış etiketleri (virgül, noktalı virgül, satır) temizler; harf farkı gözetmeden tekilleştirir."""
    if isinstance(value, str):
        parts: list[Any] = value.replace("\n", ",").replace(";", ",").split(",")
    else:
        parts = [part for part in value or [] if part is not None]
    seen: dict[str, str] = {}
    for part in parts:
        tag = normalize_ws(str(part))[:MAX_TAG_LENGTH]
        if tag:
            seen.setdefault(fold(tag), tag)
    return list(seen.values())[:MAX_TAGS]


def _values(
    title: str | None, parts: dict[str, str | None], tags: str | Iterable[Any] | None
) -> dict[str, Any]:
    clean = normalize_ws(title or "")[:200]
    if not clean:
        raise DomainError("Hikâye başlığı boş olamaz.", code="story_title_empty")
    values: dict[str, Any] = {"title": clean, "tags": clean_tags(tags)}
    for key, _label, _help in PARTS:
        values[key] = (parts.get(key) or "").strip()[:MAX_PART]
    return values


def get_story(user_id: int, story_id: int) -> StarStory:
    return get_owned_or_404(StarStory, story_id, user_id)


def create_story(
    user_id: int, *, title: str, tags: str | Iterable[Any] | None = None, **parts: str | None
) -> StarStory:
    story = StarStory(user_id=user_id, **_values(title, parts, tags))
    db.session.add(story)
    db.session.commit()
    return story


def update_story(
    user_id: int, story_id: int, *, title: str, tags: str | Iterable[Any] | None = None, **parts: str | None
) -> StarStory:
    story = get_story(user_id, story_id)
    for key, value in _values(title, parts, tags).items():
        setattr(story, key, value)
    db.session.commit()
    return story


def linked_question_count(user_id: int, story_id: int) -> int:
    stmt = select(func.count(Question.id)).where(Question.user_id == user_id, Question.story_id == story_id)
    return int(db.session.scalar(stmt) or 0)


def delete_story(user_id: int, story_id: int) -> int:
    """Hikâyeyi siler; bağlı sorular kalır, bağlantıları kalkar. Bağlantısı kalkan soru sayısını döner."""
    story = get_story(user_id, story_id)
    linked = linked_question_count(user_id, story.id)
    db.session.delete(story)
    db.session.commit()
    return linked


def _all(user_id: int) -> list[StarStory]:
    stmt = (
        owned(StarStory, user_id).order_by(StarStory.updated_at.desc(), StarStory.id.desc()).limit(SCAN_LIMIT)
    )
    return list(db.session.scalars(stmt))


def _has_tag(story: StarStory, tag: str) -> bool:
    needle = fold(tag)
    return any(fold(str(item)) == needle for item in story.tags or [])


def stories_query(user_id: int, q: str | None = None, tag: str | None = None) -> Select[tuple[StarStory]]:
    """Arama Türkçe duyarlıdır (`core.search.fold_match`); etiketler JSON listesinde durduğu için etiket
    süzgecinde eşleşen kimlikler Python'da bulunur."""
    stmt = owned(StarStory, user_id)
    if fold(q):
        columns = (StarStory.title, StarStory.situation, StarStory.task, StarStory.action, StarStory.result)
        stmt = stmt.where(text_search(columns, q))
    if tag:
        stmt = stmt.where(StarStory.id.in_([story.id for story in _all(user_id) if _has_tag(story, tag)]))
    return stmt.order_by(StarStory.updated_at.desc(), StarStory.id.desc())


def story_choices(user_id: int, topic: str | None = None) -> list[StarStory]:
    """Soruya bağlanabilecek hikâyeler; sorunun konusuyla etiketi örtüşenler başta."""
    rows = _all(user_id)
    if topic:
        rows.sort(key=lambda story: not _has_tag(story, topic))
    return rows


def tag_counts(user_id: int) -> list[tuple[str, int]]:
    counts: dict[str, tuple[str, int]] = {}
    for story in _all(user_id):
        for tag in story.tags or []:
            label, count = counts.get(fold(str(tag)), (str(tag), 0))
            counts[fold(str(tag))] = (label, count + 1)
    return sorted(counts.values(), key=lambda pair: tr_sort_key(pair[0]))


def suggested_tags() -> list[str]:
    """Etiket önerileri: soru bankasındaki davranışsal yetkinlikler."""
    return bank.competencies()


def coverage(user_id: int) -> list[Coverage]:
    """Sık sorulan her yetkinlik için o etiketi taşıyan hikâyeler (hikâyesi olmayanlar boş döner)."""
    rows = _all(user_id)
    return [
        Coverage(competency, tuple(story for story in rows if _has_tag(story, competency)))
        for competency in bank.competencies()
    ]


def filled_parts(story: StarStory) -> int:
    return sum(1 for key, _label, _help in PARTS if (getattr(story, key) or "").strip())

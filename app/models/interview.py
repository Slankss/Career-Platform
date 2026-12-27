"""Mülakat hazırlığı: soru setleri, sorular (aralıklı tekrar kutuları) ve STAR hikâyeleri."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import Boolean, CheckConstraint, ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.enums import QuestionCategory
from app.db import (
    OwnedMixin,
    PublishableMixin,
    TimestampMixin,
    UTCDateTime,
    enum_column,
    json_dict,
    json_list,
    short_repr,
)
from app.extensions import db


class QuestionSet(OwnedMixin, PublishableMixin, TimestampMixin, db.Model):
    __tablename__ = "question_sets"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    application_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("applications.id", ondelete="SET NULL"), nullable=True, index=True
    )
    job_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("job_postings.id", ondelete="SET NULL"), nullable=True, index=True
    )
    company_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("companies.id", ondelete="SET NULL"), nullable=True, index=True
    )
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str] = mapped_column(Text, default="", nullable=False)
    #: Soruların dili ("tr" | "en"); bankadan seçimde ve üretimde kullanılır.
    language: Mapped[str] = mapped_column(String(5), default="tr", nullable=False)
    #: Hazırlık listesi: `{"id", "group", "text", "done"}` öğeleri. Sahibine özeldir, kopyaya taşınmaz.
    checklist: Mapped[list[Any]] = json_list()
    #: Şirket araştırması: `source` (siteden alınan alıntı) ve `summary` (üretilmiş özet). Sahibine özeldir.
    research: Mapped[dict[str, Any]] = json_dict()

    questions: Mapped[list[Question]] = relationship(
        back_populates="question_set",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="Question.position, Question.id",
    )

    def __repr__(self) -> str:
        return short_repr(self, "title", "user_id")


class Question(OwnedMixin, TimestampMixin, db.Model):
    __tablename__ = "questions"
    __table_args__ = (
        CheckConstraint("box BETWEEN 1 AND 5", name="box_range"),
        Index("ix_questions_user_review", "user_id", "next_review_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    set_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("question_sets.id", ondelete="CASCADE"), nullable=False, index=True
    )
    text: Mapped[str] = mapped_column(Text, nullable=False)
    #: "technical" arayüzde "Alan bilgisi" olarak adlandırılır.
    category: Mapped[QuestionCategory] = enum_column(
        QuestionCategory, default=QuestionCategory.TECHNICAL, nullable=False
    )
    #: Yanıt notları sahibine özeldir; yayınlanan sette başkalarına gösterilmez, kopyaya taşınmaz.
    answer_notes: Mapped[str] = mapped_column(Text, default="", nullable=False)
    #: Leitner kutusu (1: sık tekrar ... 5: iyi biliniyor).
    box: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    next_review_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    #: Gerçek bir görüşmeden değil, tahminle (şablon ya da LLM) üretildiyse True.
    estimated: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    position: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    #: Yanıt iskeleti / ipucu: bankadan ya da üretimden gelir, kopyaya taşınır (kişisel yanıt değildir).
    hint: Mapped[str] = mapped_column(Text, default="", nullable=False)
    #: Sorunun kaynağı: "manual" | "bank" | "llm" | "debrief" (görüşmede gerçekten sorulan).
    source: Mapped[str] = mapped_column(String(20), default="manual", nullable=False)
    #: Konu başlığı (ör. "Olay müdahalesi", "Takım çalışması"); süzme ve hikâye önerisi için.
    topic: Mapped[str] = mapped_column(String(120), default="", nullable=False)
    #: Davranışsal soruya bağlanan STAR hikâyesi; kopyaya taşınmaz.
    story_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("star_stories.id", ondelete="SET NULL"), nullable=True, index=True
    )
    review_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    last_grade: Mapped[str | None] = mapped_column(String(10), nullable=True)
    last_reviewed_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)

    question_set: Mapped[QuestionSet] = relationship(back_populates="questions")
    story: Mapped[StarStory | None] = relationship()

    def __repr__(self) -> str:
        return short_repr(self, "set_id", "category")


class StarStory(OwnedMixin, TimestampMixin, db.Model):
    """Davranışsal sorular için Durum-Görev-Eylem-Sonuç hikâyesi."""

    __tablename__ = "star_stories"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    situation: Mapped[str] = mapped_column(Text, default="", nullable=False)
    task: Mapped[str] = mapped_column(Text, default="", nullable=False)
    action: Mapped[str] = mapped_column(Text, default="", nullable=False)
    result: Mapped[str] = mapped_column(Text, default="", nullable=False)
    tags: Mapped[list[Any]] = json_list()

    def __repr__(self) -> str:
        return short_repr(self, "title", "user_id")

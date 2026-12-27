"""Hatırlatmalar (asla yayınlanmaz)."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import Boolean, ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship, validates

from app.core.enums import ReminderKind
from app.core.text import fold
from app.db import OwnedMixin, TimestampMixin, UTCDateTime, enum_column, short_repr
from app.extensions import db

if TYPE_CHECKING:
    from app.models.application import Application
    from app.models.company import Company


class Reminder(OwnedMixin, TimestampMixin, db.Model):
    __tablename__ = "reminders"
    __table_args__ = (Index("ix_reminders_user_done_due", "user_id", "done_at", "due_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    application_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("applications.id", ondelete="CASCADE"), nullable=True, index=True
    )
    company_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("companies.id", ondelete="SET NULL"), nullable=True, index=True
    )
    #: Mülakat hatırlatmasının bağlı olduğu mülakat (mülakat başına tek otomatik hatırlatma).
    interview_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("interviews.id", ondelete="CASCADE"), nullable=True, index=True
    )
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    #: `core.text.fold(title)`; Türkçe duyarsız arama için.
    title_norm: Mapped[str] = mapped_column(String(300), default="", nullable=False)
    note: Mapped[str] = mapped_column(Text, default="", nullable=False)
    due_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    done_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    kind: Mapped[ReminderKind] = enum_column(ReminderKind, default=ReminderKind.CUSTOM, nullable=False)
    #: Sistem kendiliğinden oluşturduysa True (ör. başvurudan 7 gün sonra takip).
    auto: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    notified_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)

    application: Mapped[Application | None] = relationship()
    company: Mapped[Company | None] = relationship()

    @validates("title")
    def _sync_title_norm(self, _key: str, value: str) -> str:
        self.title_norm = fold(value)[:300]
        return value

    @property
    def is_done(self) -> bool:
        return self.done_at is not None

    def __repr__(self) -> str:
        return short_repr(self, "title", "due_at")

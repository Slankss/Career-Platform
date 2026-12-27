"""Başvuru, başvuru olayı (zaman çizelgesi), başvuru anı arşivi ve mülakat."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship, validates

from app.core.enums import (
    APPLICATION_CLOSED_STAGES,
    ApplicationChannel,
    ApplicationStage,
    EventSource,
    InterviewKind,
    InterviewOutcome,
)
from app.core.text import fold
from app.core.timeutil import utcnow
from app.db import OwnedMixin, TimestampMixin, UTCDateTime, enum_column, json_dict, short_repr
from app.extensions import db

if TYPE_CHECKING:
    from app.models.company import Company
    from app.models.job import JobPosting


class Application(OwnedMixin, TimestampMixin, db.Model):
    __tablename__ = "applications"
    __table_args__ = (
        Index("ix_applications_user_stage", "user_id", "stage"),
        Index("ix_applications_user_archived", "user_id", "archived_at"),
        Index("ix_applications_user_next_action", "user_id", "next_action_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    company_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("companies.id", ondelete="SET NULL"), nullable=True, index=True
    )
    job_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("job_postings.id", ondelete="SET NULL"), nullable=True, index=True
    )
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    #: `core.text.fold(title)`; Türkçe duyarsız arama için (`title` yazılınca kendiliğinden güncellenir).
    title_norm: Mapped[str] = mapped_column(String(300), default="", nullable=False)
    #: Şirket kaydı yokken (hızlı ekleme) düz metin şirket adı; `company` varsa onun adı geçerlidir.
    company_name: Mapped[str] = mapped_column(String(200), default="", nullable=False)
    company_name_norm: Mapped[str] = mapped_column(String(200), default="", nullable=False)
    channel: Mapped[ApplicationChannel] = enum_column(
        ApplicationChannel, default=ApplicationChannel.OTHER, nullable=False
    )
    stage: Mapped[ApplicationStage] = enum_column(
        ApplicationStage, default=ApplicationStage.SAVED, nullable=False
    )
    stage_changed_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow, nullable=False)
    applied_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    resume_version_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("resume_versions.id", ondelete="SET NULL"), nullable=True
    )
    cover_letter_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey(
            "cover_letters.id", ondelete="SET NULL", use_alter=True, name="fk_applications_cover_letter"
        ),
        nullable=True,
    )
    source_url: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    location: Mapped[str] = mapped_column(String(200), default="", nullable=False)
    salary_note: Mapped[str] = mapped_column(String(200), default="", nullable=False)
    notes: Mapped[str] = mapped_column(Text, default="", nullable=False)
    next_action: Mapped[str] = mapped_column(String(300), default="", nullable=False)
    next_action_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    referrer: Mapped[str] = mapped_column(String(200), default="", nullable=False)
    archived_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)

    company: Mapped[Company | None] = relationship()
    job: Mapped[JobPosting | None] = relationship()
    events: Mapped[list[ApplicationEvent]] = relationship(
        back_populates="application",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="ApplicationEvent.occurred_at.desc()",
    )
    interviews: Mapped[list[Interview]] = relationship(
        back_populates="application",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="Interview.scheduled_at",
    )

    @validates("title")
    def _sync_title_norm(self, _key: str, value: str) -> str:
        self.title_norm = fold(value)[:300]
        return value

    @validates("company_name")
    def _sync_company_name_norm(self, _key: str, value: str) -> str:
        self.company_name_norm = fold(value)[:200]
        return value

    @property
    def company_label(self) -> str:
        """Gösterilecek şirket adı: bağlı şirket, yoksa düz metin ad."""
        if self.company is not None:
            return self.company.name
        return self.company_name or ""

    @property
    def is_archived(self) -> bool:
        return self.archived_at is not None

    @property
    def is_closed(self) -> bool:
        return self.stage in APPLICATION_CLOSED_STAGES

    def __repr__(self) -> str:
        return short_repr(self, "title", "stage")


class ApplicationEvent(OwnedMixin, db.Model):
    """Zaman çizelgesi satırı: aşama değişimi, not, gönderilen e-posta, gelen yanıt ..."""

    __tablename__ = "application_events"
    __table_args__ = (Index("ix_application_events_app_occurred", "application_id", "occurred_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    application_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("applications.id", ondelete="CASCADE"), nullable=False
    )
    kind: Mapped[str] = mapped_column(String(40), nullable=False)
    data: Mapped[dict[str, Any]] = json_dict()
    source: Mapped[EventSource] = enum_column(EventSource, default=EventSource.MANUAL, nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow, nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow, nullable=False)

    application: Mapped[Application] = relationship(back_populates="events")

    def __repr__(self) -> str:
        return short_repr(self, "application_id", "kind")


class ApplicationSnapshot(OwnedMixin, db.Model):
    """Başvuru anının değişmez arşivi: ilan metni, gönderilen CV ve ön yazı."""

    __tablename__ = "application_snapshots"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    application_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("applications.id", ondelete="CASCADE"), nullable=False, index=True
    )
    job_title: Mapped[str] = mapped_column(String(300), default="", nullable=False)
    company_name: Mapped[str] = mapped_column(String(200), default="", nullable=False)
    company_name_norm: Mapped[str] = mapped_column(String(200), default="", nullable=False)
    job_url: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    job_description_text: Mapped[str] = mapped_column(Text, default="", nullable=False)
    resume_version_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("resume_versions.id", ondelete="SET NULL"), nullable=True
    )
    resume_data: Mapped[dict[str, Any]] = json_dict()
    #: `core.files` saklama adı ("snapshots" alanı); PDF üretilmediyse boş.
    resume_pdf: Mapped[str | None] = mapped_column(String(64), nullable=True)
    cover_letter_text: Mapped[str] = mapped_column(Text, default="", nullable=False)
    #: `fold(job_title + company_name)`; arşiv araması için.
    search_norm: Mapped[str] = mapped_column(String(520), default="", nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow, nullable=False)

    application: Mapped[Application] = relationship()

    def __repr__(self) -> str:
        return short_repr(self, "application_id", "job_title")


class Interview(OwnedMixin, TimestampMixin, db.Model):
    __tablename__ = "interviews"
    __table_args__ = (Index("ix_interviews_user_scheduled", "user_id", "scheduled_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    application_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("applications.id", ondelete="CASCADE"), nullable=False, index=True
    )
    scheduled_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    duration_minutes: Mapped[int] = mapped_column(Integer, default=60, nullable=False)
    kind: Mapped[InterviewKind] = enum_column(InterviewKind, default=InterviewKind.VIDEO, nullable=False)
    #: Adres ya da görüşme bağlantısı.
    location: Mapped[str] = mapped_column(String(300), default="", nullable=False)
    notes: Mapped[str] = mapped_column(Text, default="", nullable=False)
    outcome: Mapped[InterviewOutcome] = enum_column(
        InterviewOutcome, default=InterviewOutcome.PENDING, nullable=False
    )

    application: Mapped[Application] = relationship(back_populates="interviews")

    def __repr__(self) -> str:
        return short_repr(self, "application_id", "scheduled_at")

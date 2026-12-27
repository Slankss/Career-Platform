"""Arka plan işi kayıtları, bildirimler ve LLM çağrı günlüğü."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import Boolean, Float, ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.enums import LLMCallStatus, TaskStatus
from app.core.timeutil import utcnow
from app.db import TimestampMixin, UTCDateTime, enum_column, json_dict, json_list, short_repr
from app.extensions import db

ACTIVE_TASK_STATUSES = (TaskStatus.QUEUED, TaskStatus.RUNNING)


class TaskRun(TimestampMixin, db.Model):
    """Bir arka plan işinin durumu ve terminal tarzı günlüğü (`core.tasks` yönetir)."""

    __tablename__ = "task_runs"
    # AUTOINCREMENT: kuyrukta bekleyen bir ileti, silinmiş kaydın kimliğini alan başka bir işi çalıştıramasın.
    __table_args__ = (
        Index("ix_task_runs_user_status", "user_id", "status"),
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    #: Boşsa sistem işi (hiçbir kullanıcıya gösterilmez).
    user_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=True, index=True
    )
    kind: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    status: Mapped[TaskStatus] = enum_column(TaskStatus, default=TaskStatus.QUEUED, nullable=False)
    progress_current: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    progress_total: Mapped[int | None] = mapped_column(Integer, nullable=True)
    #: Satırlar: {"t": ISO zaman, "level": info|warn|error, "msg": metin}
    log: Mapped[list[dict[str, Any]]] = json_list()
    result: Mapped[dict[str, Any]] = json_dict()
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    cancel_requested: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)

    @property
    def is_active(self) -> bool:
        return self.status in ACTIVE_TASK_STATUSES

    @property
    def percent(self) -> int | None:
        """0-100 arası ilerleme; toplam bilinmiyorsa None."""
        if not self.progress_total:
            return 100 if self.status == TaskStatus.DONE else None
        return max(0, min(100, round(self.progress_current * 100 / self.progress_total)))

    @property
    def duration_seconds(self) -> float | None:
        if self.started_at is None:
            return None
        return ((self.finished_at or utcnow()) - self.started_at).total_seconds()

    def __repr__(self) -> str:
        return short_repr(self, "kind", "status")


class Notification(TimestampMixin, db.Model):
    __tablename__ = "notifications"
    __table_args__ = (Index("ix_notifications_user_read", "user_id", "read_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    kind: Mapped[str] = mapped_column(String(64), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    body: Mapped[str] = mapped_column(Text, default="", nullable=False)
    url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    read_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)

    @property
    def is_read(self) -> bool:
        return self.read_at is not None

    def __repr__(self) -> str:
        return short_repr(self, "kind", "user_id")


class LLMCall(db.Model):
    """Her LLM çağrısının maliyet kaydı; aylık bütçe ve önbellek bundan hesaplanır."""

    __tablename__ = "llm_calls"
    __table_args__ = (
        Index("ix_llm_calls_user_created", "user_id", "created_at"),
        Index("ix_llm_calls_user_cache", "user_id", "cache_key"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    feature: Mapped[str] = mapped_column(String(64), nullable=False)
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    model: Mapped[str] = mapped_column(String(100), default="", nullable=False)
    input_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    cost_usd: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    status: Mapped[LLMCallStatus] = enum_column(LLMCallStatus, default=LLMCallStatus.OK, nullable=False)
    cache_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    #: Önbellek için saklanan yanıt; yalnız çağrıyı yapan kullanıcıya geri verilir.
    response_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    error: Mapped[str | None] = mapped_column(String(500), nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow, nullable=False)

    def __repr__(self) -> str:
        return short_repr(self, "feature", "provider", "status")

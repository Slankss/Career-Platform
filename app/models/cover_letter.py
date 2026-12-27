"""Ön yazı ve yeniden kullanılabilir ön yazı şablonu (aynı tablo, `is_template` ile ayrılır)."""

from __future__ import annotations

from typing import Any

from sqlalchemy import Boolean, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, validates

from app.core.enums import GeneratedBy, Language
from app.core.text import fold
from app.db import (
    OwnedMixin,
    PublishableMixin,
    TimestampMixin,
    enum_column,
    json_dict,
    json_list,
    short_repr,
)
from app.extensions import db


class CoverLetter(OwnedMixin, PublishableMixin, TimestampMixin, db.Model):
    __tablename__ = "cover_letters"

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
    #: Türkçe duyarsız arama için katlanmış başlık (`title` yazılınca kendiliğinden güncellenir).
    title_norm: Mapped[str] = mapped_column(String(200), default="", nullable=False)
    language: Mapped[Language] = enum_column(Language, default=Language.TR, nullable=False)
    tone: Mapped[str] = mapped_column(String(40), default="", nullable=False)
    length: Mapped[str] = mapped_column(String(20), default="", nullable=False)
    body: Mapped[str] = mapped_column(Text, default="", nullable=False)
    generated_by: Mapped[GeneratedBy] = enum_column(GeneratedBy, default=GeneratedBy.MANUAL, nullable=False)
    #: LLM ile üretildiyse kullanılan model adı.
    model: Mapped[str | None] = mapped_column(String(100), nullable=True)
    #: Şablon: `{{sirket}}` gibi değişkenler taşır, yeni ön yazı bundan türetilir.
    is_template: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False, index=True)
    #: Önceki sürümler, en yenisi sonda: `{"at": ISO zaman, "body": metin, "source": neden}`.
    history: Mapped[list[Any]] = json_list()
    #: Kullanıcının onayını bekleyen LLM önerisi (metin kaydedilmeden önce incelenir); yoksa boş sözlük.
    proposal: Mapped[dict[str, Any]] = json_dict()

    @validates("title")
    def _sync_title_norm(self, _key: str, value: str) -> str:
        self.title_norm = fold(value or "")[:200]
        return value

    def __repr__(self) -> str:
        return short_repr(self, "title", "user_id")

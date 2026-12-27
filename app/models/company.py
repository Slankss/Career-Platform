"""Şirket, kişi (e-posta adresi), etiket ve şirket notu."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import Boolean, Column, ForeignKey, Index, Integer, String, Table, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.enums import VerifyStatus
from app.db import (
    OwnedMixin,
    PublishableMixin,
    TimestampMixin,
    UTCDateTime,
    enum_column,
    json_list,
    short_repr,
)
from app.extensions import db

if TYPE_CHECKING:
    from app.models.outreach import MailTemplate

company_tags = Table(
    "company_tags",
    db.metadata,
    Column("company_id", Integer, ForeignKey("companies.id", ondelete="CASCADE"), primary_key=True),
    Column("tag_id", Integer, ForeignKey("tags.id", ondelete="CASCADE"), primary_key=True, index=True),
)


class Company(OwnedMixin, PublishableMixin, TimestampMixin, db.Model):
    __tablename__ = "companies"
    __table_args__ = (
        Index("ix_companies_user_name_norm", "user_id", "name_norm"),
        Index("ix_companies_user_domain", "user_id", "domain"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    #: `core.text.normalize_company_name(name)`; eşleştirme ve tekilleştirme anahtarı.
    name_norm: Mapped[str] = mapped_column(String(200), default="", nullable=False)
    domain: Mapped[str | None] = mapped_column(String(255), nullable=True)
    website: Mapped[str | None] = mapped_column(String(500), nullable=True)
    careers_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    city: Mapped[str | None] = mapped_column(String(100), nullable=True)
    description: Mapped[str] = mapped_column(Text, default="", nullable=False)
    #: Arayüzde "Araçlar ve teknolojiler" olarak adlandırılır; meslek varsayımı içermez.
    tech_stack: Mapped[list[Any]] = json_list()
    #: Sahibine özel not; yayınlanan şirkette başkalarına gösterilmez.
    notes: Mapped[str] = mapped_column(Text, default="", nullable=False)
    priority: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    is_enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    ats_type: Mapped[str | None] = mapped_column(String(32), nullable=True)
    ats_slug: Mapped[str | None] = mapped_column(String(200), nullable=True)
    ats_checked_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    github_org: Mapped[str | None] = mapped_column(String(100), nullable=True)

    contacts: Mapped[list[Contact]] = relationship(
        back_populates="company", cascade="all, delete-orphan", passive_deletes=True, order_by="Contact.id"
    )
    tags: Mapped[list[Tag]] = relationship(secondary=company_tags, back_populates="companies")
    note_items: Mapped[list[CompanyNote]] = relationship(
        back_populates="company", cascade="all, delete-orphan", passive_deletes=True
    )

    def __repr__(self) -> str:
        return short_repr(self, "name", "user_id")


class Contact(OwnedMixin, TimestampMixin, db.Model):
    """Bir şirkete ait e-posta adresi (arayüzde "Kişi")."""

    __tablename__ = "contacts"
    __table_args__ = (UniqueConstraint("user_id", "email_norm"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    company_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("companies.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(200), default="", nullable=False)
    email: Mapped[str] = mapped_column(String(254), nullable=False)
    #: `core.text.normalize_email(email)`
    email_norm: Mapped[str] = mapped_column(String(254), nullable=False)
    role: Mapped[str] = mapped_column(String(120), default="", nullable=False)
    #: manual | import | gmail | generated | clone
    source: Mapped[str] = mapped_column(String(32), default="manual", nullable=False)
    verify_status: Mapped[VerifyStatus] = enum_column(
        VerifyStatus, default=VerifyStatus.UNKNOWN, nullable=False
    )
    verify_checked_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    is_enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)

    company: Mapped[Company] = relationship(back_populates="contacts")

    def __repr__(self) -> str:
        return short_repr(self, "company_id", "user_id")


class Tag(OwnedMixin, TimestampMixin, db.Model):
    __tablename__ = "tags"
    __table_args__ = (UniqueConstraint("user_id", "name"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(60), nullable=False)
    #: docs/DESIGN.md renk tokenı (ör. "syn-blue"); serbest renk kodu değildir.
    color: Mapped[str] = mapped_column(String(20), default="syn-gray", nullable=False)
    #: Etikete bağlı varsayılan e-posta şablonu (isteğe bağlı).
    template_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("mail_templates.id", ondelete="SET NULL"), nullable=True
    )

    companies: Mapped[list[Company]] = relationship(secondary=company_tags, back_populates="tags")
    template: Mapped[MailTemplate | None] = relationship()

    @property
    def tone(self) -> str:
        """`ui.tag(tone=...)` için ton adı: `"syn-blue"` -> `"blue"`."""
        return (self.color or "syn-gray").removeprefix("syn-")

    def __repr__(self) -> str:
        return short_repr(self, "name", "user_id")


class CompanyNote(OwnedMixin, PublishableMixin, TimestampMixin, db.Model):
    """Şirket hakkında paylaşılabilir not (mülakat süreci, kültür, kaynak bağlantısı)."""

    __tablename__ = "company_notes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    company_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("companies.id", ondelete="CASCADE"), nullable=False, index=True
    )
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    body: Mapped[str] = mapped_column(Text, default="", nullable=False)
    source_url: Mapped[str | None] = mapped_column(String(500), nullable=True)

    company: Mapped[Company] = relationship(back_populates="note_items")

    def __repr__(self) -> str:
        return short_repr(self, "title", "company_id")

"""CV, değişmez CV sürümü, yüklenen CV dosyası ve ATS raporu (hiçbiri yayınlanmaz)."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import Boolean, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.enums import Language
from app.core.timeutil import utcnow
from app.db import OwnedMixin, TimestampMixin, UTCDateTime, enum_column, json_dict, json_list, short_repr
from app.extensions import db


class Resume(OwnedMixin, TimestampMixin, db.Model):
    __tablename__ = "resumes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    language: Mapped[Language] = enum_column(Language, default=Language.TR, nullable=False)
    #: Temel CV; ilana özel türevler `parent_id` ile buna bağlanır.
    is_base: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    parent_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("resumes.id", ondelete="SET NULL"), nullable=True, index=True
    )
    template_key: Mapped[str] = mapped_column(String(40), default="classic", nullable=False)
    #: JSON Resume şeması + uzantılar (sertifikalar, projeler, yayınlar, portföy isteğe bağlı).
    data: Mapped[dict[str, Any]] = json_dict()

    versions: Mapped[list[ResumeVersion]] = relationship(
        back_populates="resume",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="ResumeVersion.id.desc()",
    )
    parent: Mapped[Resume | None] = relationship(remote_side="Resume.id")

    def __repr__(self) -> str:
        return short_repr(self, "name", "user_id")


class ResumeVersion(OwnedMixin, db.Model):
    """Bir CV'nin dondurulmuş kopyası; başvuruya hangi sürümün gittiği buradan izlenir."""

    __tablename__ = "resume_versions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    resume_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("resumes.id", ondelete="CASCADE"), nullable=False, index=True
    )
    label: Mapped[str] = mapped_column(String(120), default="", nullable=False)
    data: Mapped[dict[str, Any]] = json_dict()
    #: `core.files` saklama adı ("resume_pdf" alanı); henüz üretilmediyse boş.
    pdf_file: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow, nullable=False)

    resume: Mapped[Resume] = relationship(back_populates="versions")

    def __repr__(self) -> str:
        return short_repr(self, "resume_id", "label")


class ResumeUpload(OwnedMixin, TimestampMixin, db.Model):
    """Kullanıcının yüklediği CV dosyası ve ondan çıkarılan metin/alanlar."""

    __tablename__ = "resume_uploads"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    filename: Mapped[str] = mapped_column(String(255), nullable=False)
    stored_name: Mapped[str] = mapped_column(String(64), nullable=False)
    text: Mapped[str] = mapped_column(Text, default="", nullable=False)
    parsed: Mapped[dict[str, Any]] = json_dict()
    parse_warnings: Mapped[list[Any]] = json_list()

    def __repr__(self) -> str:
        return short_repr(self, "filename", "user_id")


class AtsReport(OwnedMixin, TimestampMixin, db.Model):
    """Bir CV'nin bir ilana (ya da yapıştırılan ilan metnine) göre denetim sonucu."""

    __tablename__ = "ats_reports"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    resume_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("resumes.id", ondelete="SET NULL"), nullable=True, index=True
    )
    resume_version_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("resume_versions.id", ondelete="SET NULL"), nullable=True
    )
    upload_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("resume_uploads.id", ondelete="SET NULL"), nullable=True
    )
    job_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("job_postings.id", ondelete="SET NULL"), nullable=True, index=True
    )
    job_text: Mapped[str] = mapped_column(Text, default="", nullable=False)
    result: Mapped[dict[str, Any]] = json_dict()
    llm_used: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    def __repr__(self) -> str:
        return short_repr(self, "resume_id", "job_id")

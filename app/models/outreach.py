"""Outreach: posta hesabı, şablon, ek, kampanya, ileti ve gönderim dışı liste."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Column,
    ForeignKey,
    Index,
    Integer,
    String,
    Table,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.enums import CampaignStatus, Language, MessageStatus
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
from app.security import crypto

if TYPE_CHECKING:
    from app.models.company import Company, Contact

MAIL_PASSWORD_PURPOSE = "mail-account-password"  # noqa: S105 - amaç etiketi, parola değil

template_attachments = Table(
    "template_attachments",
    db.metadata,
    Column("template_id", Integer, ForeignKey("mail_templates.id", ondelete="CASCADE"), primary_key=True),
    Column(
        "attachment_id",
        Integer,
        ForeignKey("attachments.id", ondelete="CASCADE"),
        primary_key=True,
        index=True,
    ),
)


class MailAccount(OwnedMixin, TimestampMixin, db.Model):
    __tablename__ = "mail_accounts"
    __table_args__ = (UniqueConstraint("user_id", "email"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    label: Mapped[str] = mapped_column(String(100), default="", nullable=False)
    email: Mapped[str] = mapped_column(String(254), nullable=False)
    smtp_host: Mapped[str] = mapped_column(String(255), nullable=False)
    smtp_port: Mapped[int] = mapped_column(Integer, default=465, nullable=False)
    imap_host: Mapped[str | None] = mapped_column(String(255), nullable=True)
    imap_port: Mapped[int] = mapped_column(Integer, default=993, nullable=False)
    password_enc: Mapped[str | None] = mapped_column(Text, nullable=True)
    daily_limit: Mapped[int] = mapped_column(Integer, default=50, nullable=False)
    #: Bağlantı sınaması en son ne zaman başarılı oldu; sunucu bilgisi değişince sıfırlanmalıdır.
    verified_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    #: Yanıt taraması en son ne zaman bitti; sonraki tarama buradan (pay bırakarak) devam eder.
    reply_checked_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)

    def set_password(self, password: str) -> None:
        self.password_enc = crypto.encrypt_text(password, MAIL_PASSWORD_PURPOSE)

    def get_password(self) -> str:
        """Çözülmüş parola; çözülemezse `CryptoError` (şifreli değer asla parola yerine kullanılmaz)."""
        if not self.password_enc:
            raise crypto.CryptoError("Bu posta hesabı için parola kayıtlı değil.")
        return crypto.decrypt_text(self.password_enc, MAIL_PASSWORD_PURPOSE)

    @property
    def has_password(self) -> bool:
        return bool(self.password_enc)

    def __repr__(self) -> str:
        return short_repr(self, "label", "user_id")


class MailTemplate(OwnedMixin, PublishableMixin, TimestampMixin, db.Model):
    __tablename__ = "mail_templates"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    subject: Mapped[str] = mapped_column(String(300), default="", nullable=False)
    body: Mapped[str] = mapped_column(Text, default="", nullable=False)
    language: Mapped[Language] = enum_column(Language, default=Language.TR, nullable=False)
    is_default: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    attachments: Mapped[list[Attachment]] = relationship(
        secondary=template_attachments, back_populates="templates"
    )

    def __repr__(self) -> str:
        return short_repr(self, "name", "user_id")


class Attachment(OwnedMixin, TimestampMixin, db.Model):
    """E-posta eki. Dosya `core.files` ile "attachments" alanında saklanır."""

    __tablename__ = "attachments"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    filename: Mapped[str] = mapped_column(String(255), nullable=False)
    stored_name: Mapped[str] = mapped_column(String(64), nullable=False)
    size: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    mime: Mapped[str] = mapped_column(String(100), default="application/octet-stream", nullable=False)

    templates: Mapped[list[MailTemplate]] = relationship(
        secondary=template_attachments, back_populates="attachments"
    )

    def __repr__(self) -> str:
        return short_repr(self, "filename", "user_id")


class Campaign(OwnedMixin, TimestampMixin, db.Model):
    __tablename__ = "campaigns"
    __table_args__ = (Index("ix_campaigns_status_next_run", "status", "next_run_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    mail_account_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("mail_accounts.id", ondelete="SET NULL"), nullable=True
    )
    template_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("mail_templates.id", ondelete="SET NULL"), nullable=True
    )
    interval_minutes: Mapped[int] = mapped_column(Integer, default=5, nullable=False)
    batch_size: Mapped[int] = mapped_column(Integer, default=3, nullable=False)
    status: Mapped[CampaignStatus] = enum_column(CampaignStatus, default=CampaignStatus.DRAFT, nullable=False)
    stop_reason: Mapped[str | None] = mapped_column(String(200), nullable=True)
    start_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    next_run_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    last_run_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    #: Daha önce yazılmış şirketlere bilerek yeniden yazılsın mı ("yine de gönder").
    allow_recontact: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    #: Etkinlik günlüğü satırları: {"t": ISO zaman, "level": info|warn|error, "msg": metin}; sonuncular kalır.
    activity: Mapped[list[Any]] = json_list()

    mail_account: Mapped[MailAccount | None] = relationship()
    template: Mapped[MailTemplate | None] = relationship()

    def __repr__(self) -> str:
        return short_repr(self, "name", "status")


class OutreachMessage(OwnedMixin, TimestampMixin, db.Model):
    """Tek bir alıcıya giden (ya da gidecek) ileti ve yanıt bilgisi.

    Gönderim geçmişi kişi ve şirket silinse de kalır (`to_email` kopyası + SET NULL); böylece
    yeniden içe aktarılan adreslere ikinci kez yazılmaz ve günlük sayaç silmeyle düşmez.
    """

    __tablename__ = "outreach_messages"
    __table_args__ = (
        Index("ix_outreach_messages_user_status", "user_id", "status"),
        Index("ix_outreach_messages_user_sent", "user_id", "sent_at"),
        Index("ix_outreach_messages_campaign_status", "campaign_id", "status"),
        Index("ix_outreach_messages_user_to", "user_id", "to_email"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    campaign_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("campaigns.id", ondelete="SET NULL"), nullable=True
    )
    company_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("companies.id", ondelete="SET NULL"), nullable=True, index=True
    )
    contact_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("contacts.id", ondelete="SET NULL"), nullable=True, index=True
    )
    to_email: Mapped[str] = mapped_column(String(254), nullable=False)
    template_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("mail_templates.id", ondelete="SET NULL"), nullable=True
    )
    subject: Mapped[str] = mapped_column(String(300), default="", nullable=False)
    body: Mapped[str] = mapped_column(Text, default="", nullable=False)
    status: Mapped[MessageStatus] = enum_column(MessageStatus, default=MessageStatus.QUEUED, nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    last_error: Mapped[str | None] = mapped_column(String(500), nullable=True)
    #: "sending" durumuna alındığı an; atomik sahiplenme ve takılı kalanların kurtarılması için.
    claimed_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    sent_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    smtp_message_id: Mapped[str | None] = mapped_column(String(255), nullable=True, index=True)
    replied_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    reply_from: Mapped[str | None] = mapped_column(String(254), nullable=True)
    reply_subject: Mapped[str | None] = mapped_column(String(300), nullable=True)
    application_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("applications.id", ondelete="SET NULL"), nullable=True, index=True
    )
    #: İletiyi sahiplenen (gönderen) hesap; günlük limit bu sütun üzerinden sayılır.
    mail_account_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("mail_accounts.id", ondelete="SET NULL"), nullable=True, index=True
    )
    #: Geçici hatadan sonra en erken yeniden deneme zamanı.
    next_attempt_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    #: temporary | permanent | auth | attachment | unknown | bounce (`last_error` ile birlikte).
    error_kind: Mapped[str | None] = mapped_column(String(20), nullable=True)
    #: Otomatik yanıt (izin, dışarıdayım) geldiyse; gerçek yanıt sayılmaz.
    auto_reply_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    #: campaign | mailbox (posta kutusundan bulunan eski yazışma)
    source: Mapped[str] = mapped_column(String(16), default="campaign", nullable=False)

    campaign: Mapped[Campaign | None] = relationship()
    company: Mapped[Company | None] = relationship()
    contact: Mapped[Contact | None] = relationship()

    @property
    def display_status(self) -> str:
        """STATUS_META("message", ...) anahtarı; yanıt geldiyse "replied"."""
        if self.replied_at is not None:
            return "replied"
        return str(self.status)

    def __repr__(self) -> str:
        return short_repr(self, "status", "user_id")


class Suppression(OwnedMixin, TimestampMixin, db.Model):
    """Bir daha yazılmayacak adres ya da alan adı."""

    __tablename__ = "suppressions"
    __table_args__ = (
        # Adlar açık verilir: adlandırma kuralı ikisine de `uq_suppressions_user_id` adını üretirdi.
        UniqueConstraint("user_id", "email_norm", name="uq_suppressions_user_id_email_norm"),
        UniqueConstraint("user_id", "domain", name="uq_suppressions_user_id_domain"),
        CheckConstraint("email_norm IS NOT NULL OR domain IS NOT NULL", name="target_required"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    email_norm: Mapped[str | None] = mapped_column(String(254), nullable=True)
    domain: Mapped[str | None] = mapped_column(String(255), nullable=True)
    reason: Mapped[str] = mapped_column(String(200), default="", nullable=False)

    def __repr__(self) -> str:
        return short_repr(self, "reason", "user_id")

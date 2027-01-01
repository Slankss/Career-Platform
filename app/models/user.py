"""Kullanıcı, davet, giriş denemesi, kimlik bilgisi, tercih, sistem ayarı ve denetim kaydı."""

from __future__ import annotations

import secrets
from datetime import datetime
from typing import Any

from flask_login import UserMixin
from sqlalchemy import JSON, Boolean, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column
from werkzeug.security import check_password_hash, generate_password_hash

from app.core.enums import Density, Theme
from app.core.timeutil import DEFAULT_TIMEZONE, utcnow
from app.db import TimestampMixin, UTCDateTime, enum_column, json_dict, short_repr
from app.extensions import db

PASSWORD_MIN_LENGTH = 10
PASSWORD_MAX_LENGTH = 256


def _token() -> str:
    return secrets.token_urlsafe(32)


def _nonce() -> str:
    return secrets.token_hex(8)


class User(TimestampMixin, UserMixin, db.Model):
    __tablename__ = "users"
    # AUTOINCREMENT: silinen hesabın kimliği yeni kayda verilmez. Kimlikle anahtarlanan her şey
    # (DATA_DIR/users/<id>/, kuyruktaki iş iletileri, denetim kaydındaki target_id) eski sahibinde kalır.
    __table_args__ = ({"sqlite_autoincrement": True},)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    email: Mapped[str] = mapped_column(String(254), unique=True, nullable=False)
    display_name: Mapped[str] = mapped_column(String(120), default="", nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    is_admin: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    timezone: Mapped[str] = mapped_column(String(64), default=DEFAULT_TIMEZONE, nullable=False)
    theme: Mapped[Theme] = enum_column(Theme, default=Theme.DARK, nullable=False)
    density: Mapped[Density] = enum_column(Density, default=Density.COMFORTABLE, nullable=False)
    #: Takvim (ICS) beslemesi için tahmin edilemez belirteç; oturum gerektirmeyen tek uç bunu kullanır.
    ics_token: Mapped[str] = mapped_column(String(64), unique=True, default=_token, nullable=False)
    #: Değişince kullanıcının tüm oturumları geçersiz olur (parola değişimi, "her yerden çıkış").
    session_nonce: Mapped[str] = mapped_column(String(32), default=_nonce, nullable=False)
    last_login_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    #: İki adımlı doğrulama (TOTP). Gizli anahtar ve kurtarma kodlarının özetleri şifreli saklanır.
    mfa_secret_enc: Mapped[str | None] = mapped_column(Text, nullable=True)
    mfa_recovery_enc: Mapped[str | None] = mapped_column(Text, nullable=True)
    mfa_enabled_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    #: Kabul edilen son kodun zaman dilimi; aynı kod ikinci kez kullanılamaz.
    mfa_last_step: Mapped[int | None] = mapped_column(Integer, nullable=True)
    #: Art arda hatalı giriş sayısı; sınırı aşınca `locked_at` dolar ve kilidi yalnız yönetici açar.
    failed_logins: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    locked_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    #: Yönetici izni: sunucudaki Claude oturumunu (abonelik) yapay zekâ sağlayıcısı olarak kullanabilir.
    ai_terminal_allowed: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="0", nullable=False
    )

    @property
    def mfa_enabled(self) -> bool:
        return self.mfa_enabled_at is not None and bool(self.mfa_secret_enc)

    @property
    def is_locked(self) -> bool:
        return self.locked_at is not None

    def set_password(self, password: str) -> None:
        self.password_hash = generate_password_hash(password, method="scrypt")
        self.session_nonce = _nonce()

    def rotate_session_nonce(self) -> None:
        """Kullanıcının tüm açık oturumlarını (kopyalanmış çerezler dahil) geçersiz kılar."""
        self.session_nonce = _nonce()

    def check_password(self, password: str) -> bool:
        if not self.password_hash or not password or len(password) > PASSWORD_MAX_LENGTH:
            return False
        return check_password_hash(self.password_hash, password)

    def rotate_ics_token(self) -> str:
        self.ics_token = _token()
        return self.ics_token

    def get_id(self) -> str:
        return f"{self.id}:{self.session_nonce}"

    @property
    def label(self) -> str:
        """Arayüzde görünen ad; görünen ad yoksa e-postanın yerel kısmı."""
        return self.display_name or self.email.partition("@")[0]

    def __repr__(self) -> str:
        return short_repr(self, "email", "is_admin")


class Invite(db.Model):
    __tablename__ = "invites"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    token: Mapped[str] = mapped_column(String(64), unique=True, default=_token, nullable=False)
    created_by_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    #: Doluysa davet yalnız bu adresle kullanılabilir.
    email: Mapped[str | None] = mapped_column(String(254), nullable=True)
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    used_by_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    used_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow, nullable=False)

    @property
    def is_used(self) -> bool:
        return self.used_at is not None

    def is_usable(self, now: datetime | None = None) -> bool:
        return not self.is_used and self.expires_at > (now or utcnow())

    def __repr__(self) -> str:
        return short_repr(self, "email", "expires_at")


class LoginAttempt(db.Model):
    __tablename__ = "login_attempts"
    __table_args__ = (
        Index("ix_login_attempts_email_at", "email", "at"),
        Index("ix_login_attempts_ip_at", "ip", "at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    ip: Mapped[str] = mapped_column(String(64), nullable=False)
    email: Mapped[str] = mapped_column(String(254), nullable=False)
    success: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow, nullable=False)

    def __repr__(self) -> str:
        return short_repr(self, "success", "at")


class Credential(TimestampMixin, db.Model):
    """Kullanıcıya ait şifreli kimlik bilgisi (yalnız `core.credentials` üzerinden okunur/yazılır)."""

    __tablename__ = "credentials"
    __table_args__ = (UniqueConstraint("user_id", "service"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    service: Mapped[str] = mapped_column(String(64), nullable=False)
    payload_enc: Mapped[str] = mapped_column(Text, nullable=False)

    def __repr__(self) -> str:
        return short_repr(self, "user_id", "service")


class Preference(TimestampMixin, db.Model):
    """Kullanıcı tercihi (yalnız `core.prefs` üzerinden okunur/yazılır). Sır saklanmaz."""

    __tablename__ = "preferences"
    __table_args__ = (UniqueConstraint("user_id", "key"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    key: Mapped[str] = mapped_column(String(64), nullable=False)
    value: Mapped[Any] = mapped_column(JSON, nullable=True)

    def __repr__(self) -> str:
        return short_repr(self, "user_id", "key")


class SystemSetting(db.Model):
    """Yöneticinin girdiği, tüm kullanıcılar için ortak şifreli ayar."""

    __tablename__ = "system_settings"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value_enc: Mapped[str] = mapped_column(Text, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), default=utcnow, onupdate=utcnow, nullable=False
    )

    def __repr__(self) -> str:
        return f"<SystemSetting key={self.key!r}>"


class AuditLog(db.Model):
    """Güvenlikle ilgili olayların izi (giriş, parola değişimi, yayınlama, yönetici işlemleri)."""

    __tablename__ = "audit_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    action: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    target_type: Mapped[str | None] = mapped_column(String(64), nullable=True)
    target_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    ip: Mapped[str | None] = mapped_column(String(64), nullable=True)
    data: Mapped[dict[str, Any]] = json_dict()
    at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow, nullable=False, index=True)

    def __repr__(self) -> str:
        return short_repr(self, "action", "user_id")

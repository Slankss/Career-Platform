"""Şifreli kimlik bilgileri (kullanıcı düzeyi) ve sistem ayarları (yönetici düzeyi).

Kullanıcı servis adları `USER_SERVICES`, sistem anahtarları `SYSTEM_SETTING_KEYS` içindedir
(docs/ARCHITECTURE.md §8). Değerler şablon bağlamına ve loglara girmez.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import delete, select

from app.core.errors import DomainError
from app.extensions import db
from app.models.user import Credential, SystemSetting
from app.security import crypto

#: Sözleşmedeki kullanıcı düzeyi servis adları (`get_credential` / `set_credential`).
USER_SERVICES: tuple[str, ...] = ("llm", "zeruh")
#: Sözleşmedeki sistem düzeyi anahtarlar (`get_system_setting`); yönetici girer, ortak ilan kataloğu kullanır.
SYSTEM_SETTING_KEYS: tuple[str, ...] = (
    "jobs.jooble",
    "jobs.adzuna",
    "jobs.careerjet",
    "jobs.himalayas",
    "jobs.reed",
    "jobs.recruitee",
)

_CREDENTIAL_PURPOSE = "credential"
_SETTING_PURPOSE = "system-setting"


class CredentialError(DomainError):
    """Kayıtlı sır çözülemedi (anahtar değişmiş ya da veri bozulmuş)."""


def _credential_purpose(service: str) -> str:
    return f"{_CREDENTIAL_PURPOSE}:{service}"


def get_credential(user_id: int, service: str) -> dict[str, Any] | None:
    """Kullanıcının `service` kimlik bilgisi; kayıt yoksa None, çözülemezse `CredentialError`."""
    row = db.session.scalars(
        select(Credential).where(Credential.user_id == user_id, Credential.service == service)
    ).first()
    if row is None:
        return None
    try:
        value = crypto.decrypt_json(row.payload_enc, _credential_purpose(service))
    except crypto.CryptoError as exc:
        raise CredentialError(
            "Kayıtlı kimlik bilgisi çözülemedi. Ayarlar sayfasından yeniden girin.",
            code="credential_unreadable",
        ) from exc
    if not isinstance(value, dict):
        raise CredentialError("Kayıtlı kimlik bilgisi beklenen biçimde değil.", code="credential_invalid")
    return value


def has_credential(user_id: int, service: str) -> bool:
    """Kayıt var mı? (Çözmeden denetler; ayar sayfalarında "kayıtlı" göstergesi için.)"""
    stmt = select(Credential.id).where(Credential.user_id == user_id, Credential.service == service)
    return db.session.scalars(stmt).first() is not None


def set_credential(user_id: int, service: str, payload: dict[str, Any], *, commit: bool = True) -> None:
    """Kimlik bilgisini şifreleyip yazar (var olanın üzerine)."""
    if not isinstance(payload, dict):
        raise TypeError("payload sözlük olmalı")
    token = crypto.encrypt_json(payload, _credential_purpose(service))
    row = db.session.scalars(
        select(Credential).where(Credential.user_id == user_id, Credential.service == service)
    ).first()
    if row is None:
        db.session.add(Credential(user_id=user_id, service=service, payload_enc=token))
    else:
        row.payload_enc = token
    if commit:
        db.session.commit()


def delete_credential(user_id: int, service: str, *, commit: bool = True) -> bool:
    """Kimlik bilgisini siler; silinen kayıt varsa True."""
    result = db.session.execute(
        delete(Credential).where(Credential.user_id == user_id, Credential.service == service)
    )
    if commit:
        db.session.commit()
    return bool(result.rowcount)


def get_system_setting(key: str) -> dict[str, Any] | None:
    """Sistem ayarı; kayıt yoksa None, çözülemezse `CredentialError`."""
    row = db.session.get(SystemSetting, key)
    if row is None:
        return None
    try:
        value = crypto.decrypt_json(row.value_enc, f"{_SETTING_PURPOSE}:{key}")
    except crypto.CryptoError as exc:
        raise CredentialError(
            "Sistem ayarı çözülemedi. Yönetim sayfasından yeniden girilmesi gerekir.",
            code="setting_unreadable",
        ) from exc
    if not isinstance(value, dict):
        raise CredentialError("Sistem ayarı beklenen biçimde değil.", code="setting_invalid")
    return value


def set_system_setting(key: str, value: dict[str, Any], *, commit: bool = True) -> None:
    """Sistem ayarını şifreleyip yazar."""
    if not isinstance(value, dict):
        raise TypeError("value sözlük olmalı")
    token = crypto.encrypt_json(value, f"{_SETTING_PURPOSE}:{key}")
    row = db.session.get(SystemSetting, key)
    if row is None:
        db.session.add(SystemSetting(key=key, value_enc=token))
    else:
        row.value_enc = token
    if commit:
        db.session.commit()


def delete_system_setting(key: str, *, commit: bool = True) -> bool:
    result = db.session.execute(delete(SystemSetting).where(SystemSetting.key == key))
    if commit:
        db.session.commit()
    return bool(result.rowcount)

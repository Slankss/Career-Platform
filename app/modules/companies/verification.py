"""Adres doğrulama (Zeruh): hedef seçimi ve sonuçların `Contact` kaydına yazılması.

İş kaldığı yerden sürdürülebilir: her sonuç hemen commit edilir ve yeniden başlatılan iş yalnız henüz
denetlenmemiş adresleri alır. Adresler üçüncü tarafa gittiği için işi yalnız kullanıcı başlatır.
"""

from __future__ import annotations

import time
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Protocol

from sqlalchemy import select

from app.core import credentials, http
from app.core.enums import VerifyStatus
from app.core.errors import DomainError
from app.core.tenancy import owned
from app.core.timeutil import utcnow
from app.extensions import db
from app.integrations.verification import zeruh
from app.models import Contact

CREDENTIAL_SERVICE = "zeruh"
MAX_BATCH = 5000
#: Art arda bu kadar adres hata verirse servis erişilemez sayılır ve iş durur.
MAX_CONSECUTIVE_ERRORS = 5
RATE_LIMIT_RETRIES = 3
RATE_LIMIT_WAIT_SECONDS = 5.0


class Reporter(Protocol):
    """Görev bağlamının doğrulama döngüsünün kullandığı kısmı (`core.tasks.TaskContext`)."""

    def log(self, message: str, level: str = "info") -> None: ...
    def progress(self, current: int, total: int | None = None) -> None: ...
    def check_cancelled(self) -> None: ...


@dataclass(slots=True)
class VerifySummary:
    checked: int = 0
    valid: int = 0
    risky: int = 0
    invalid: int = 0
    unknown: int = 0
    errors: int = 0

    def as_dict(self) -> dict[str, int]:
        return {
            "checked": self.checked,
            "valid": self.valid,
            "risky": self.risky,
            "invalid": self.invalid,
            "unknown": self.unknown,
            "errors": self.errors,
        }


def pause(seconds: float) -> None:
    """Hız sınırı beklemesi (testler bu işlevi değiştirir)."""
    time.sleep(seconds)


def has_api_key(user_id: int) -> bool:
    return bool(_api_key(user_id))


def _api_key(user_id: int) -> str:
    payload = credentials.get_credential(user_id, CREDENTIAL_SERVICE) or {}
    return str(payload.get("api_key") or "").strip()


def set_api_key(user_id: int, api_key: str) -> None:
    key = (api_key or "").strip()
    if not 8 <= len(key) <= 200 or any(ch.isspace() for ch in key):
        raise DomainError("API anahtarı geçerli görünmüyor.", code="verify_key_invalid")
    credentials.set_credential(user_id, CREDENTIAL_SERVICE, {"api_key": key})


def delete_api_key(user_id: int) -> None:
    credentials.delete_credential(user_id, CREDENTIAL_SERVICE)


def target_ids(
    user_id: int,
    *,
    company_ids: Iterable[int] | None = None,
    contact_ids: Iterable[int] | None = None,
    recheck: bool = False,
) -> list[int]:
    """Doğrulanacak adreslerin kimlikleri. `recheck` kapalıyken daha önce denetlenenler atlanır."""
    stmt = owned(Contact, user_id).with_only_columns(Contact.id).order_by(Contact.id)
    if company_ids is not None:
        stmt = stmt.where(Contact.company_id.in_({int(i) for i in company_ids}))
    if contact_ids is not None:
        stmt = stmt.where(Contact.id.in_({int(i) for i in contact_ids}))
    if not recheck:
        stmt = stmt.where(Contact.verify_checked_at.is_(None))
    return list(db.session.scalars(stmt.limit(MAX_BATCH)))


def _verify_with_retry(api_key: str, email: str, reporter: Reporter) -> zeruh.VerifyResult:
    for attempt in range(RATE_LIMIT_RETRIES + 1):
        try:
            return zeruh.verify_email(api_key, email)
        except zeruh.ZeruhRateLimitError:
            if attempt == RATE_LIMIT_RETRIES:
                raise
            reporter.log("Servis istek sınırına ulaşıldı; kısa süre bekleniyor.", level="warn")
            pause(RATE_LIMIT_WAIT_SECONDS * (attempt + 1))
    raise AssertionError("erişilemez")  # pragma: no cover


def _record(summary: VerifySummary, status: VerifyStatus) -> None:
    summary.checked += 1
    if status is VerifyStatus.VALID:
        summary.valid += 1
    elif status is VerifyStatus.RISKY:
        summary.risky += 1
    elif status is VerifyStatus.INVALID:
        summary.invalid += 1
    else:
        summary.unknown += 1


def verify_contacts(user_id: int, contact_ids: list[int], reporter: Reporter) -> VerifySummary:
    """Adresleri sırayla doğrular ve sonucu kişiye yazar.

    Anahtar reddedilirse ya da kredi biterse `DomainError` ile durur; o ana kadarki sonuçlar kalır.
    Tek bir adresteki ağ hatası işi durdurmaz, adres denetlenmemiş olarak bırakılır.
    """
    api_key = _api_key(user_id)
    if not api_key:
        raise DomainError("Doğrulama servisi için API anahtarı tanımlı değil.", code="verify_no_key")
    summary = VerifySummary()
    total = len(contact_ids)
    failures = 0
    interval = 1.0 / zeruh.MAX_REQUESTS_PER_SECOND
    for index, contact_id in enumerate(contact_ids, start=1):
        reporter.check_cancelled()
        row = db.session.execute(
            select(Contact.id, Contact.email).where(Contact.user_id == user_id, Contact.id == contact_id)
        ).first()
        if row is None:
            continue
        try:
            result = _verify_with_retry(api_key, row.email, reporter)
        except zeruh.ZeruhAuthError as exc:
            raise DomainError("Doğrulama servisi API anahtarını kabul etmedi.", code="verify_auth") from exc
        except zeruh.ZeruhQuotaError as exc:
            raise DomainError(
                f"Doğrulama kredisi tükendi. {summary.checked} adres denetlendi; "
                "kalanlar için işi yeniden başlatın.",
                code="verify_quota",
            ) from exc
        except http.HttpError as exc:
            summary.errors += 1
            failures += 1
            reporter.log(f"{row.email}: denetlenemedi ({type(exc).__name__}).", level="warn")
            if failures >= MAX_CONSECUTIVE_ERRORS:
                raise DomainError(
                    "Doğrulama servisine ulaşılamıyor. Daha sonra yeniden deneyin; "
                    "denetlenen adresler korunur.",
                    code="verify_unreachable",
                ) from exc
        else:
            failures = 0
            _store(user_id, row.id, result.status)
            _record(summary, result.status)
            if result.status is VerifyStatus.INVALID:
                reporter.log(f"{row.email}: geçersiz.", level="warn")
        reporter.progress(index, total)
        if index < total:
            pause(interval)
    return summary


def _store(user_id: int, contact_id: int, status: VerifyStatus) -> None:
    contact = db.session.scalars(owned(Contact, user_id).where(Contact.id == contact_id)).first()
    if contact is None:
        return
    contact.verify_status = status
    contact.verify_checked_at = utcnow()
    db.session.commit()

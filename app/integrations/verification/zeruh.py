"""Zeruh e-posta doğrulama istemcisi.

Adresler üçüncü tarafa gider: çağıran taraf bunu kullanıcının açık onayıyla başlatır. Servis API
anahtarını yalnız sorgu dizesinde kabul eder; sızmaması için yönlendirme izlenmez ve `core.http`
hataları adresi taşımaz. Veritabanına dokunmaz; sonucu `VerifyResult` olarak döner.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from app.core import http
from app.core.enums import VerifyStatus

API_URL = "https://api.zeruh.com/v1/verify"
#: Servisin izin verdiği üst sınırın (saniyede 30) epey altında kalınır.
MAX_REQUESTS_PER_SECOND = 5

# Servis "risky"/"unknown" dediğinde adres silinmez: catch-all sunucuların arkasındaki geçerli
# adresler de bu sonucu verir.
_STATUS_MAP: dict[str, VerifyStatus] = {
    "deliverable": VerifyStatus.VALID,
    "undeliverable": VerifyStatus.INVALID,
    "risky": VerifyStatus.RISKY,
    "unknown": VerifyStatus.UNKNOWN,
}


class ZeruhError(http.HttpError):
    """Servis isteği anlamlı bir sonuç döndürmedi."""


class ZeruhAuthError(ZeruhError):
    """API anahtarı reddedildi."""


class ZeruhQuotaError(ZeruhError):
    """Hesabın doğrulama kredisi bitti."""


class ZeruhRateLimitError(ZeruhError):
    """İstek sınırı aşıldı; bir süre beklemek gerekir."""


@dataclass(frozen=True, slots=True)
class VerifyResult:
    email: str
    status: VerifyStatus
    reason: str | None = None
    raw: dict[str, Any] = field(default_factory=dict)


def _raise_for_status(status_code: int) -> None:
    if status_code in (401, 403):
        raise ZeruhAuthError("Doğrulama servisi API anahtarını kabul etmedi.")
    if status_code == 402:
        raise ZeruhQuotaError("Doğrulama kredisi tükendi.")
    if status_code == 429:
        raise ZeruhRateLimitError("Doğrulama servisi istek sınırına ulaşıldı.")
    if status_code >= 400:
        raise ZeruhError(f"Doğrulama servisi hata döndürdü (HTTP {status_code}).")


def _parse(email: str, payload: Any) -> VerifyResult:
    if not isinstance(payload, dict):
        raise ZeruhError("Doğrulama servisi beklenmeyen bir yanıt döndürdü.")
    if not payload.get("success", True):
        # Servisin iletisi serbest metindir; kullanıcıya genel bir ileti gösterilir.
        raise ZeruhError("Doğrulama servisi isteği işleyemedi.")
    result = payload.get("result")
    if not isinstance(result, dict):
        raise ZeruhError("Doğrulama servisi beklenmeyen bir yanıt döndürdü.")
    raw_status = str(result.get("status") or "unknown").strip().lower()
    reason = result.get("reason") or result.get("sub_status")
    return VerifyResult(
        email=email,
        status=_STATUS_MAP.get(raw_status, VerifyStatus.UNKNOWN),
        reason=str(reason)[:200] if reason else None,
        raw=result,
    )


def verify_email(api_key: str, email: str, *, timeout: float = 10.0) -> VerifyResult:
    """Tek adresi doğrular. Ağ ya da servis hatasında `core.http.HttpError` (alt türü) yükseltir."""
    if not api_key:
        raise ZeruhAuthError("Doğrulama servisi için API anahtarı tanımlı değil.")
    response = http.get(
        API_URL,
        params={"api_key": api_key, "email_address": email},
        headers={"Accept": "application/json"},
        timeout=timeout,
        max_bytes=200_000,
        max_redirects=0,
        retries=1,
    )
    _raise_for_status(response.status_code)
    try:
        payload = response.json()
    except ValueError as exc:
        raise ZeruhError("Doğrulama servisi beklenmeyen bir yanıt döndürdü.") from exc
    return _parse(email, payload)

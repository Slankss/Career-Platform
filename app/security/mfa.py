"""İki adımlı doğrulama: zamana dayalı tek kullanımlık kod (TOTP, RFC 6238) ve kurtarma kodları.

Bu modül veritabanına dokunmaz; gizli anahtarın saklanması ve deneme sayımı `auth.service` içindedir.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
from urllib.parse import quote

import segno
from cryptography.hazmat.primitives.hashes import SHA1
from cryptography.hazmat.primitives.twofactor.totp import TOTP

from app.core.timeutil import utcnow

DIGITS = 6
PERIOD_SECONDS = 30
#: Saat kayması payı: bir önceki ve bir sonraki zaman dilimi de kabul edilir.
DRIFT_STEPS = 1
RECOVERY_CODE_COUNT = 10
_RECOVERY_ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"  # karıştırılan karakterler (0/o, 1/l/i) yok
_QR_DARK = "#000000"
_QR_LIGHT = "#ffffff"


def new_secret() -> str:
    """Doğrulama uygulamasına girilecek 160 bitlik gizli anahtar (Base32)."""
    return base64.b32encode(secrets.token_bytes(20)).decode("ascii")


def _key(secret: str) -> bytes:
    cleaned = "".join(str(secret or "").split()).upper()
    return base64.b32decode(cleaned + "=" * (-len(cleaned) % 8))


def provisioning_uri(secret: str, account: str, issuer: str) -> str:
    """Doğrulama uygulamalarının karekoddan okuduğu `otpauth://` adresi."""
    label = quote(f"{issuer}:{account}", safe="")
    return (
        f"otpauth://totp/{label}?secret={secret}&issuer={quote(issuer, safe='')}"
        f"&algorithm=SHA1&digits={DIGITS}&period={PERIOD_SECONDS}"
    )


def qr_data_uri(text: str) -> str:
    """Metnin karekodu, `<img src>` içine konabilen SVG veri adresi olarak (koyu temada da okunur)."""
    return segno.make(text, error="m").svg_data_uri(scale=5, border=3, dark=_QR_DARK, light=_QR_LIGHT)


def current_step(at: float | None = None) -> int:
    moment = utcnow().timestamp() if at is None else at
    return int(moment // PERIOD_SECONDS)


def code_at(secret: str, step: int) -> str:
    totp = TOTP(_key(secret), DIGITS, SHA1(), PERIOD_SECONDS, enforce_key_length=False)  # noqa: S303
    return totp.generate(step * PERIOD_SECONDS).decode("ascii")


def normalize_code(code: str | None) -> str:
    return "".join(ch for ch in str(code or "") if ch.isalnum()).lower()


def is_totp_shaped(code: str | None) -> bool:
    cleaned = normalize_code(code)
    return len(cleaned) == DIGITS and cleaned.isdigit() and cleaned.isascii()


def verify(
    secret: str, code: str | None, *, last_step: int | None = None, at: float | None = None
) -> int | None:
    """Kod geçerliyse ait olduğu zaman dilimini, değilse None döner.

    `last_step` ve öncesine ait kod kabul edilmez: omuz üstünden görülen bir kod ikinci kez işe yaramaz.
    """
    if not is_totp_shaped(code):
        return None
    cleaned = normalize_code(code)
    try:
        key_ok = bool(_key(secret))
    except (ValueError, TypeError):
        key_ok = False
    if not key_ok:
        return None
    now_step = current_step(at)
    matched: int | None = None
    for step in range(now_step - DRIFT_STEPS, now_step + DRIFT_STEPS + 1):
        if hmac.compare_digest(code_at(secret, step), cleaned) and matched is None:
            matched = step
    if matched is None or (last_step is not None and matched <= last_step):
        return None
    return matched


def new_recovery_codes(count: int = RECOVERY_CODE_COUNT) -> list[str]:
    """Telefonu kaybedince kullanılan tek kullanımlık kodlar (`abcde-fghjk` biçiminde)."""
    codes = []
    for _ in range(count):
        raw = "".join(secrets.choice(_RECOVERY_ALPHABET) for _ in range(10))
        codes.append(f"{raw[:5]}-{raw[5:]}")
    return codes


def hash_recovery_code(code: str | None) -> str:
    return hashlib.sha256(normalize_code(code).encode("utf-8")).hexdigest()

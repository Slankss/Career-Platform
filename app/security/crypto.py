"""Sırların veritabanında şifrelenmesi (Fernet; anahtar HKDF-SHA256 ile amaç etiketli türetilir).

Çözülemeyen değer her zaman `CryptoError` verir; hiçbir koşulda düz metne düşülmez.
"""

from __future__ import annotations

import base64
import json
from functools import lru_cache
from typing import Any

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from flask import current_app

_VERSION = "v1"
_PREFIX = f"{_VERSION}:"
_INFO_PREFIX = b"kariyer-workbench/" + _VERSION.encode() + b"/"
_SALT = b"kariyer-workbench.fernet"


class CryptoError(Exception):
    """Şifreleme ya da çözme başarısız (yanlış anahtar, bozuk veri, yanlış amaç etiketi)."""


def _secret(secret: str | None) -> str:
    value = secret if secret is not None else current_app.config.get("SECRET_KEY")
    if not value:
        raise CryptoError("Şifreleme anahtarı tanımlı değil.")
    return str(value)


@lru_cache(maxsize=64)
def _fernet(secret: str, purpose: str) -> Fernet:
    hkdf = HKDF(algorithm=hashes.SHA256(), length=32, salt=_SALT, info=_INFO_PREFIX + purpose.encode("utf-8"))
    return Fernet(base64.urlsafe_b64encode(hkdf.derive(secret.encode("utf-8"))))


def derive_key(purpose: str, secret: str | None = None) -> bytes:
    """Amaca özgü 32 baytlık anahtar (ör. imzalı bağlantılar için). Fernet anahtarlarından bağımsızdır."""
    hkdf = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=_SALT,
        info=b"raw/" + _INFO_PREFIX + purpose.encode("utf-8"),
    )
    return hkdf.derive(_secret(secret).encode("utf-8"))


def encrypt_text(plaintext: str, purpose: str, *, secret: str | None = None) -> str:
    """Metni şifreler. `purpose` aynı sırrın farklı alanlarda birbirinin yerine kullanılmasını önler."""
    if not isinstance(plaintext, str):
        raise CryptoError("Şifrelenecek değer metin olmalı.")
    token = _fernet(_secret(secret), purpose).encrypt(plaintext.encode("utf-8"))
    return _PREFIX + token.decode("ascii")


def decrypt_text(token: str, purpose: str, *, secret: str | None = None) -> str:
    """Şifreli metni çözer; başarısızlıkta `CryptoError`."""
    if not isinstance(token, str) or not token.startswith(_PREFIX):
        raise CryptoError("Değer bu uygulamanın şifreleme biçiminde değil.")
    try:
        data = _fernet(_secret(secret), purpose).decrypt(token[len(_PREFIX) :].encode("ascii"))
    except (InvalidToken, ValueError, UnicodeEncodeError) as exc:
        raise CryptoError("Değer çözülemedi: anahtar değişmiş ya da veri bozulmuş olabilir.") from exc
    return data.decode("utf-8")


def encrypt_json(value: Any, purpose: str, *, secret: str | None = None) -> str:
    """JSON'a çevrilebilir değeri şifreler."""
    try:
        text = json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    except (TypeError, ValueError) as exc:
        raise CryptoError("Değer JSON'a çevrilemedi.") from exc
    return encrypt_text(text, purpose, secret=secret)


def decrypt_json(token: str, purpose: str, *, secret: str | None = None) -> Any:
    """`encrypt_json` çıktısını çözer; başarısızlıkta `CryptoError`."""
    text = decrypt_text(token, purpose, secret=secret)
    try:
        return json.loads(text)
    except ValueError as exc:
        raise CryptoError("Çözülen değer geçerli JSON değil.") from exc


def mask_secret(value: str | None, visible: int = 4) -> str:
    """Arayüzde gösterim için maskeler: `"sk-abcdef123456"` -> `"••••••••3456"`."""
    if not value:
        return ""
    tail = value[-visible:] if len(value) > visible * 2 else ""
    return "•" * 8 + tail

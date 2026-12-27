"""Günlük (logging) yapılandırması: konsol + isteğe bağlı DATA_DIR/logs/app.log dosyası.

Sırlar loglanmaz: kod sır değerlerini log çağrısına vermez; `RedactingFormatter` yanlışlıkla geçen
anahtar=değer çiftlerini ve şifreli belirteçleri (hata izleri dahil) son savunma olarak maskeler.
"""

from __future__ import annotations

import logging
import logging.config
import re
from typing import Any

from flask import Flask

LOG_FILE_NAME = "app.log"
LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s [%(process)d] %(message)s"
LOG_DATE_FORMAT = "%Y-%m-%dT%H:%M:%S%z"

_SECRET_PAIR_RE = re.compile(
    # Anahtar bileşik olabilir (`access_token`, `smtp_password`) ve JSON'da tırnak içinde gelebilir.
    # `(?<![A-Za-z])` sözcük ortasındaki rastlantıları ("bypass=", "compass="), `token(?!s\b)` ise
    # sayaçları (`input_tokens=1532`) maskelemeden bırakır.
    r"(?i)((?<![A-Za-z])(?:pass(?:word|wd)?|parola|sifre|şifre|secret|token(?!s\b)|(?:api|app|access|private)[_-]?key"
    r"|apikey|authorization|cookie|session)"
    r"[\w\-]*)([\"']?\s*[=:]\s*)((?:bearer|basic)\s+[^\s,;&\"']+|\"[^\"]*\"|'[^']*'|[^\s,;&]+)"
)
_FERNET_RE = re.compile(r"\b(?:v1:)?gAAAA[A-Za-z0-9_\-]{20,}={0,2}")
_BEARER_RE = re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._\-]{8,}")


def redact(text: str) -> str:
    """Metindeki olası sır değerlerini maskeler."""
    text = _SECRET_PAIR_RE.sub(r"\1\2***", text)
    text = _BEARER_RE.sub("Bearer ***", text)
    return _FERNET_RE.sub("***", text)


class RedactFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:
            return True
        cleaned = redact(message)
        if cleaned != message:
            record.msg = cleaned
            record.args = None
        return True


class RedactingFormatter(logging.Formatter):
    """Biçimlenmiş satırın tamamını maskeler; süzgeç yalnız iletiyi görür, hata izini görmez."""

    def format(self, record: logging.LogRecord) -> str:
        return redact(super().format(record))


def build_config(app: Flask) -> dict[str, Any]:
    level = app.config.get("LOG_LEVEL", "INFO")
    handlers: dict[str, Any] = {
        "console": {
            "class": "logging.StreamHandler",
            "formatter": "default",
            "filters": ["redact"],
            "stream": "ext://sys.stderr",
        }
    }
    if app.config.get("LOG_TO_FILE"):
        # Web işçileri ve görev işçisi aynı dosyaya yazar; süreç içi döndürme satır kaybettirir.
        # Bu yüzden dosya burada döndürülmez (gerekirse dışarıdan logrotate ile).
        handlers["file"] = {
            "class": "logging.handlers.WatchedFileHandler",
            "formatter": "default",
            "filters": ["redact"],
            "filename": str(app.config["LOG_DIR"] / LOG_FILE_NAME),
            "encoding": "utf-8",
            "delay": True,
        }
    return {
        "version": 1,
        "disable_existing_loggers": False,
        "filters": {"redact": {"()": RedactFilter}},
        "formatters": {
            "default": {"()": RedactingFormatter, "format": LOG_FORMAT, "datefmt": LOG_DATE_FORMAT}
        },
        "handlers": handlers,
        "root": {"level": level, "handlers": list(handlers)},
        "loggers": {
            # İstek satırları sorgu dizesi içerebilir; yalnız uyarı ve üstü yazılır.
            "werkzeug": {"level": "WARNING"},
            "huey": {"level": "INFO"},
            # Her süreç açılışında eklenti satırları basar; yalnız uyarılar yeterli.
            "alembic": {"level": "WARNING"},
        },
    }


def configure_logging(app: Flask) -> None:
    """Günlüğü kurar. Testte kök işleyicilere dokunulmaz (pytest'in yakalaması bozulmasın)."""
    if app.config.get("TESTING"):
        logging.getLogger("app").setLevel(app.config.get("LOG_LEVEL", "INFO"))
        return
    logging.config.dictConfig(build_config(app))

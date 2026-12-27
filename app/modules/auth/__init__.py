"""Kimlik: giriş, çıkış, davetle ya da açık kayıt. Bu blueprint'in tüm uçları girişsiz erişilebilir."""

from __future__ import annotations

from flask import Blueprint, Flask

from app.core.nav import Command

bp = Blueprint("auth", __name__, url_prefix="/auth", template_folder="templates")

NAV = None

COMMANDS = (
    Command(
        id="auth.logout",
        label="Çıkış yap",
        endpoint="auth.logout",
        method="POST",
        group="Hesap",
        icon="log-out",
        keywords=("oturumu kapat", "logout"),
    ),
)


def init_app(app: Flask) -> None:
    """Abone ya da kayıt yok; periyodik temizlik `tasks.py` içinde tanımlıdır."""


from app.modules.auth import routes  # noqa: E402, F401

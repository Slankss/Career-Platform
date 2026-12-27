"""Sistem uçları: sağlık denetimi, arka plan işleri, komut paleti araması, durum çubuğu, görünüm tercihi.

Blueprint önek almaz: `/healthz` kökte, diğer uçlar `/system/...` altındadır.
"""

from __future__ import annotations

from flask import Blueprint, Flask
from flask_login import current_user

from app.core.nav import Command

bp = Blueprint("system", __name__, template_folder="templates")

NAV = None

COMMANDS = (
    Command(
        id="system.tasks",
        label="Arka plan işleri",
        endpoint="system.tasks",
        group="Git",
        icon="terminal",
        keywords=("görevler", "işler", "günlük", "log"),
    ),
    Command(
        id="system.shortcuts",
        label="Klavye kısayolları",
        action="dialog:shortcuts-dialog",
        group="Görünüm",
        icon="keyboard",
        keywords=("kısayol", "yardım", "tuşlar"),
    ),
    Command(
        id="view.theme.dark", label="Görünüm: Koyu tema", action="theme:dark", group="Görünüm", icon="moon"
    ),
    Command(
        id="view.theme.light", label="Görünüm: Açık tema", action="theme:light", group="Görünüm", icon="sun"
    ),
    Command(
        id="view.density.compact",
        label="Görünüm: Sıkı yoğunluk",
        action="density:compact",
        group="Görünüm",
        icon="rows-3",
    ),
    Command(
        id="view.density.comfortable",
        label="Görünüm: Rahat yoğunluk",
        action="density:comfortable",
        group="Görünüm",
        icon="rows-2",
    ),
)


def _ui_shortcuts() -> str:
    """Kabuk şablonu için: geçerli kullanıcının tek tuşlu kısayol tercihi ("on" | "off")."""
    from app.modules.system import service

    if not current_user.is_authenticated:
        return "on"
    return service.shortcuts_state(current_user.id)


def init_app(app: Flask) -> None:
    """Kabuk şablonunun kullandığı `ui_shortcuts()` genel işlevini ekler.

    Durum ve arama sağlayıcılarını diğer modüller `core.nav` ile kaydeder.
    """
    app.jinja_env.globals["ui_shortcuts"] = _ui_shortcuts


from app.modules.system import routes  # noqa: E402, F401

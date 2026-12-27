"""Modül listesi ve yükleyici.

Her modül paketi şunları verir: `bp` (Blueprint; adı = klasör adı), `NAV` (`NavEntry` ya da None),
`COMMANDS` (`Command` dizisi) ve `init_app(app)` (olay aboneleri, yayınlanabilir türler, arama ve
durum sağlayıcıları burada kaydedilir).
"""

from __future__ import annotations

import importlib
from types import ModuleType

from flask import Flask

from app.core import nav

#: Yükleme sırası. `community` kaydı diğer modüllerin `init_app` çağrısından önce içe aktarılmış olur.
MODULES: tuple[str, ...] = (
    "auth",
    "system",
    "community",
    "dashboard",
    "jobs",
    "companies",
    "applications",
    "cv",
    "ats",
    "cover_letters",
    "outreach",
    "interviews",
    "reminders",
    "settings",
    "admin",
)


def import_module(name: str) -> ModuleType:
    return importlib.import_module(f"app.modules.{name}")


def load_modules(app: Flask) -> list[str]:
    """Tüm modülleri içe aktarır, blueprint/NAV/COMMANDS kaydeder, sonra `init_app` çağırır."""
    loaded: list[tuple[str, ModuleType]] = []
    for name in MODULES:
        module = import_module(name)
        bp = module.bp
        if bp.name != name:
            raise RuntimeError(f"Blueprint adı klasör adıyla aynı olmalı: {name!r} != {bp.name!r}")
        app.register_blueprint(bp)
        entry = getattr(module, "NAV", None)
        if entry is not None:
            nav.register_nav(entry)
        nav.register_commands(getattr(module, "COMMANDS", ()) or ())
        loaded.append((name, module))
    # Tüm blueprint'ler kayıtlıyken çağrılır; modüller birbirinin kayıtlarına güvenebilir.
    for _name, module in loaded:
        init = getattr(module, "init_app", None)
        if init is not None:
            init(app)
    return [name for name, _ in loaded]

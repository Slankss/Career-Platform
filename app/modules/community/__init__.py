"""Topluluk: yayınlanan kayıtların ortak alanı ve genel yayınla/kaldır/kopyala uçları.

Modüller yayınlanabilir türlerini `init_app` içinde `registry.register_publishable(...)` ile kaydeder.
"""

from __future__ import annotations

from flask import Blueprint, Flask

from app.core import nav
from app.core.nav import Command, NavEntry, NavLink

bp = Blueprint("community", __name__, url_prefix="/community", template_folder="templates")

NAV = NavEntry(
    key="community",
    label="Topluluk",
    icon="users",
    endpoint="community.index",
    group="discover",
    order=30,
    links=(
        NavLink("Yayınlananlar", "community.index", icon="globe", match=("community.preview",)),
        NavLink("Yayınladıklarım", "community.mine", icon="upload"),
    ),
)

COMMANDS = (
    Command(
        id="community.index",
        label="Git: Topluluk",
        endpoint="community.index",
        group="Git",
        icon="users",
        keywords=("yayınlananlar", "paylaşılanlar", "kopyala"),
    ),
    Command(
        id="community.mine",
        label="Yayınladıklarım",
        endpoint="community.mine",
        group="Git",
        icon="upload",
        keywords=("yayından kaldır", "paylaştıklarım"),
    ),
)


def init_app(app: Flask) -> None:
    """Yayınlanabilir türleri diğer modüller ekler; burada yalnız palet araması kaydedilir."""
    from app.modules.community import service

    nav.register_search_provider("community", service.search_published, label="Topluluk", icon="globe")


from app.modules.community import routes  # noqa: E402, F401

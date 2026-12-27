"""Pano: başlangıç adımları, bugünün işleri, bölüm özetleri, öneriler, bildirimler ve etkinlik günlüğü."""

from __future__ import annotations

from flask import Blueprint, Flask, url_for

from app.core.nav import Command, NavEntry, NavLink, StatusItem, register_status_provider

bp = Blueprint("dashboard", __name__, url_prefix="/", template_folder="templates")

NAV = NavEntry(
    key="dashboard",
    label="Pano",
    icon="layout-dashboard",
    endpoint="dashboard.index",
    group="general",
    order=10,
    mobile_tab=1,
    shortcut="g p",
    links=(
        NavLink("Genel bakış", "dashboard.index", icon="layout-dashboard"),
        NavLink("Bildirimler", "dashboard.notifications", icon="bell"),
        NavLink("Son etkinlikler", "dashboard.activity", icon="activity"),
    ),
)

COMMANDS = (
    Command(
        id="dashboard.index",
        label="Git: Pano",
        endpoint="dashboard.index",
        group="Git",
        icon="layout-dashboard",
        shortcut="g p",
        keywords=("ana sayfa", "özet", "bugün"),
    ),
    Command(
        id="dashboard.notifications",
        label="Git: Bildirimler",
        endpoint="dashboard.notifications",
        group="Git",
        icon="bell",
        keywords=("bildirim merkezi", "okunmamış"),
    ),
    Command(
        id="dashboard.activity",
        label="Git: Son etkinlikler",
        endpoint="dashboard.activity",
        group="Git",
        icon="activity",
        keywords=("günlük", "geçmiş", "olaylar"),
    ),
)


def _unread_status(user_id: int) -> StatusItem | None:
    """Durum çubuğu: okunmamış bildirim sayısı (yoksa öğe gösterilmez)."""
    from app.modules.dashboard import service

    count = service.unread_count(user_id)
    if not count:
        return None
    return StatusItem(
        key="notifications",
        label="Bildirim",
        value=str(count),
        icon="bell",
        tone="syn-yellow",
        url=url_for("dashboard.notifications", filter="unread"),
        title=f"{count} okunmamış bildirim",
    )


def init_app(app: Flask) -> None:
    register_status_provider("notifications", _unread_status)


from app.modules.dashboard import routes  # noqa: E402, F401

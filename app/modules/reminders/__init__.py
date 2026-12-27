"""Hatırlatmalar: takip, mülakat ve serbest hatırlatmalar; takvim (ICS) beslemesi."""

from __future__ import annotations

from typing import Any

from flask import Blueprint, Flask

from app.core import events, nav
from app.core.enums import ApplicationStage
from app.core.nav import Command, NavEntry, NavLink, StatusItem

bp = Blueprint("reminders", __name__, url_prefix="/reminders", template_folder="templates")

NAV = NavEntry(
    key="reminders",
    label="Hatırlatmalar",
    icon="bell",
    endpoint="reminders.index",
    group="outreach",
    order=30,
    shortcut="g h",
    links=(
        NavLink("Yaklaşanlar", "reminders.index", icon="bell", match=("reminders.edit",)),
        NavLink("Tamamlananlar", "reminders.done", icon="check"),
        NavLink("Yeni hatırlatma", "reminders.new", icon="plus"),
        NavLink("Takvim bağlantısı", "reminders.calendar", icon="calendar"),
    ),
)

COMMANDS = (
    Command(
        id="reminders.index",
        label="Git: Hatırlatmalar",
        endpoint="reminders.index",
        group="Git",
        icon="bell",
        shortcut="g h",
        keywords=("takip", "yapılacaklar"),
    ),
    Command(
        id="reminders.new",
        label="Hatırlatma ekle",
        endpoint="reminders.new",
        group="Oluştur",
        icon="plus",
        keywords=("takip ekle", "alarm"),
    ),
    Command(
        id="reminders.calendar",
        label="Takvim bağlantısını göster",
        endpoint="reminders.calendar",
        group="Git",
        icon="calendar",
        keywords=("ics", "takvim", "ajanda"),
    ),
)


def on_application_created(sender: Any, *, user_id: int, application_id: int, **_: Any) -> None:
    from app.modules.reminders import service

    service.ensure_follow_up(user_id, application_id)


def on_stage_changed(sender: Any, *, user_id: int, application_id: int, new: str, **_: Any) -> None:
    """ "Başvuruldu" aşamasına gelince takip hatırlatması kurulur; o aşamadan çıkınca bekleyeni kalkar."""
    from app.modules.reminders import service

    if new == ApplicationStage.APPLIED:
        service.ensure_follow_up(user_id, application_id)
    else:
        service.clear_follow_up(user_id, application_id)


def on_interview_scheduled(sender: Any, *, user_id: int, interview_id: int, **_: Any) -> None:
    from app.modules.reminders import service

    service.sync_interview_reminder(user_id, interview_id)


def status_item(user_id: int) -> StatusItem | None:
    """Durum çubuğu: gecikmiş ve bugün zamanı gelecek hatırlatmalar (yoksa hiçbir şey gösterilmez)."""
    from flask import url_for
    from flask_login import current_user

    from app.modules.reminders import service

    counts = service.counts(user_id, getattr(current_user, "timezone", None))
    overdue, today = counts["overdue"], counts["today"]
    if not overdue and not today:
        return None
    parts = [f"{overdue} gecikmiş" if overdue else "", f"{today} bugün" if today else ""]
    return StatusItem(
        key="reminders",
        label="Hatırlatma",
        value=" · ".join(part for part in parts if part),
        icon="bell",
        tone="syn-orange" if overdue else "syn-cyan",
        url=url_for("reminders.index"),
        title="Zamanı gelen hatırlatmalar",
    )


def init_app(app: Flask) -> None:
    """Olay aboneleri ve durum çubuğu sağlayıcısı. ICS beslemesi `routes.feed` içinde `@public` ile açılır."""
    events.subscribe(events.application_created, on_application_created)
    events.subscribe(events.application_stage_changed, on_stage_changed)
    events.subscribe(events.interview_scheduled, on_interview_scheduled)
    nav.register_status_provider("reminders.due", status_item, order=40)


from app.modules.reminders import routes  # noqa: E402, F401

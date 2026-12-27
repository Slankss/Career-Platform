"""Başvurular: başvuru hattı (aşamalar), olay geçmişi, başvuru anı arşivi, mülakatlar ve huni analitiği."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from flask import Blueprint, Flask, url_for

from app.core import events, nav
from app.core.enums import status_meta
from app.core.nav import Command, NavEntry, NavLink, SearchResult

bp = Blueprint("applications", __name__, url_prefix="/applications", template_folder="templates")

NAV = NavEntry(
    key="applications",
    label="Başvurular",
    icon="kanban",
    endpoint="applications.index",
    group="apply",
    order=10,
    mobile_tab=3,
    shortcut="g b",
    links=(
        NavLink(
            "Başvuru hattı",
            "applications.index",
            icon="kanban",
            match=(
                "applications.detail",
                "applications.edit",
                "applications.interview_new",
                "applications.interview_edit",
            ),
        ),
        NavLink("Liste", "applications.list_view", icon="list"),
        NavLink("Yeni başvuru", "applications.new", icon="plus"),
        NavLink("Analiz", "applications.analytics", icon="chart-column"),
        NavLink("Arşiv", "applications.archive", icon="archive", match=("applications.snapshot_detail",)),
        NavLink("Otomatik kurallar", "applications.settings", icon="sliders-horizontal"),
    ),
)

COMMANDS = (
    Command(
        id="applications.index",
        label="Git: Başvurular",
        endpoint="applications.index",
        group="Git",
        icon="kanban",
        shortcut="g b",
        keywords=("başvuru hattı", "süreçler", "pano"),
    ),
    Command(
        id="applications.list_view",
        label="Git: Başvuru listesi",
        endpoint="applications.list_view",
        group="Git",
        icon="list",
        keywords=("tablo", "süzgeç", "dışa aktar"),
    ),
    Command(
        id="applications.analytics",
        label="Git: Başvuru analizi",
        endpoint="applications.analytics",
        group="Git",
        icon="chart-column",
        keywords=("huni", "yanıt oranı", "istatistik"),
    ),
    Command(
        id="applications.archive",
        label="Git: Başvuru arşivi",
        endpoint="applications.archive",
        group="Git",
        icon="archive",
        keywords=("gönderilen cv", "ilan metni"),
    ),
    Command(
        id="applications.new",
        label="Yeni başvuru ekle",
        endpoint="applications.new",
        group="Oluştur",
        icon="plus",
        shortcut="n",
        keywords=("başvuru oluştur",),
    ),
)


def on_outreach_sent(
    sender: Any, *, user_id: int, message_id: int | None = None, company_id: int | None = None, **_: Any
) -> None:
    """Gönderilen e-posta şirketin (şirket başına tek) doğrudan başvuru kaydına işlenir."""
    from app.modules.applications import service

    if company_id is not None:
        service.record_outreach_sent(user_id, company_id, message_id)


def on_outreach_reply(
    sender: Any,
    *,
    user_id: int,
    message_id: int | None = None,
    company_id: int | None = None,
    reply_at: datetime | None = None,
    from_email: str | None = None,
    subject: str | None = None,
    **_: Any,
) -> None:
    from app.modules.applications import service

    if company_id is not None:
        service.record_outreach_reply(
            user_id, company_id, message_id, reply_at=reply_at, from_email=from_email, subject=subject
        )


def search_applications(user_id: int, query: str, limit: int) -> list[SearchResult]:
    """Komut paleti: unvan ve şirket adında arar (arşivlenenler dahil)."""
    from app.core.text import fold
    from app.extensions import db
    from app.modules.applications import listing

    terms = tuple(fold(query).split())
    if not terms:
        return []
    filters = listing.Filters(terms=terms, archived="all")
    rows = db.session.scalars(listing.list_query(user_id, filters).limit(limit))
    return [
        SearchResult(
            label=application.title,
            url=url_for("applications.detail", id=application.id),
            kind="Başvuru",
            icon="kanban",
            detail=" · ".join(
                part
                for part in (
                    application.company_label,
                    status_meta("application_stage", application.stage).label,
                )
                if part
            ),
        )
        for application in rows
    ]


def init_app(app: Flask) -> None:
    """Outreach olaylarının aboneleri ve palet araması. `resume_version_created` bilerek dinlenmez."""
    events.subscribe(events.outreach_message_sent, on_outreach_sent)
    events.subscribe(events.outreach_reply_received, on_outreach_reply)
    nav.register_search_provider(
        "applications", search_applications, label="Başvurular", prefix="#", icon="kanban"
    )


from app.modules.applications import routes  # noqa: E402, F401

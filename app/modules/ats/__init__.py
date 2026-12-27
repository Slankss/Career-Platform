"""ATS denetimi: CV'nin bir ilana uyumu (beceri eşleşmesi, biçim denetimi, eksikler).

Etkinlik çubuğunda ayrı girdisi yoktur; CV modülünün kenar çubuğundan açılır.
"""

from __future__ import annotations

from flask import Blueprint, Flask

from app.core import nav
from app.core.nav import Command, NavEntry, SearchResult

bp = Blueprint("ats", __name__, url_prefix="/ats", template_folder="templates")

NAV = NavEntry(
    key="ats",
    label="ATS denetimi",
    icon="scan-search",
    endpoint="ats.index",
    group="apply",
    order=25,
    in_activity_bar=False,
    parent="cv",
)

COMMANDS = (
    Command(
        id="ats.new",
        label="CV'yi ilana göre denetle (ATS)",
        endpoint="ats.new",
        group="Oluştur",
        icon="scan-search",
        keywords=("ats", "uyum", "eşleşme", "cv denetimi"),
    ),
    Command(
        id="ats.index",
        label="Git: ATS denetimleri",
        endpoint="ats.index",
        group="Git",
        icon="scan-search",
    ),
)


def search_reports(user_id: int, query: str, limit: int) -> list[SearchResult]:
    """Komut paleti araması: yalnız kullanıcının kendi raporları."""
    from flask import url_for

    from app.extensions import db
    from app.modules.ats import service

    results = []
    for report in db.session.scalars(service.list_query(user_id, query).limit(limit)):
        shown = service.view(report)
        results.append(
            SearchResult(
                label=shown["title"],
                url=url_for("ats.detail", id=report.id),
                kind="ATS raporu",
                icon="scan-search",
                detail=shown["source_label"],
            )
        )
    return results


def init_app(app: Flask) -> None:
    nav.register_search_provider("ats", search_reports, label="ATS raporları", icon="scan-search")


from app.modules.ats import routes  # noqa: E402, F401

"""Mülakat: soru setleri, aralıklı tekrar, STAR hikâyeleri, şirket araştırması ve görüşme günü."""

from __future__ import annotations

from flask import Blueprint, Flask, url_for

from app.core import nav
from app.core.nav import Command, NavEntry, NavLink, SearchResult, StatusItem

bp = Blueprint("interviews", __name__, url_prefix="/interviews", template_folder="templates")

_SET_PAGES = (
    "interviews.set_detail",
    "interviews.edit_set",
    "interviews.brief",
    "interviews.bank",
    "interviews.new_question",
    "interviews.edit_question",
    "interviews.practice",
    "interviews.day",
)

NAV = NavEntry(
    key="interviews",
    label="Mülakat",
    icon="messages-square",
    endpoint="interviews.index",
    group="outreach",
    order=20,
    shortcut="g m",
    links=(
        NavLink("Soru setleri", "interviews.index", icon="messages-square", match=_SET_PAGES),
        NavLink("Bugünkü tekrar", "interviews.review", icon="repeat"),
        NavLink(
            "STAR hikâyeleri",
            "interviews.stories",
            icon="star",
            match=("interviews.new_story", "interviews.edit_story"),
        ),
        NavLink("Yeni soru seti", "interviews.new_set", icon="plus"),
    ),
)

COMMANDS = (
    Command(
        id="interviews.index",
        label="Git: Mülakat",
        endpoint="interviews.index",
        group="Git",
        icon="messages-square",
        shortcut="g m",
        keywords=("görüşme hazırlığı", "soru setleri"),
    ),
    Command(
        id="interviews.review",
        label="Git: Bugünkü tekrar",
        endpoint="interviews.review",
        group="Git",
        icon="repeat",
        keywords=("soru çalış", "tekrar kuyruğu", "pratik"),
    ),
    Command(
        id="interviews.stories",
        label="Git: STAR hikâyeleri",
        endpoint="interviews.stories",
        group="Git",
        icon="star",
        keywords=("davranışsal", "yetkinlik", "hikâye"),
    ),
    Command(
        id="interviews.new_set",
        label="Soru seti oluştur",
        endpoint="interviews.new_set",
        group="Oluştur",
        icon="plus",
        keywords=("mülakat soruları", "görüşme hazırlığı"),
    ),
    Command(
        id="interviews.new_story",
        label="STAR hikâyesi ekle",
        endpoint="interviews.new_story",
        group="Oluştur",
        icon="plus",
        keywords=("hikâye ekle", "deneyim"),
    ),
)


def search_provider(user_id: int, query: str, limit: int) -> list[SearchResult]:
    """Palet araması: kullanıcının kendi soru setleri ve STAR hikâyeleri."""
    from app.modules.interviews import service

    results: list[SearchResult] = []
    for kind, record_id, title in service.search(user_id, query, limit):
        if kind == "set":
            url, label, icon = url_for("interviews.set_detail", id=record_id), "Soru seti", "messages-square"
        else:
            url, label, icon = url_for("interviews.edit_story", id=record_id), "STAR hikâyesi", "star"
        results.append(SearchResult(label=title, url=url, kind=label, icon=icon))
    return results


def status_item(user_id: int) -> StatusItem | None:
    """Durum çubuğu: bugün tekrar edilecek soru sayısı (yoksa hiçbir şey gösterilmez)."""
    from flask_login import current_user

    from app.modules.interviews import practice

    due = practice.due_count(user_id, getattr(current_user, "timezone", None))
    if not due:
        return None
    return StatusItem(
        key="interviews",
        label="Tekrar",
        value=f"{due} soru",
        icon="repeat",
        tone="syn-purple",
        url=url_for("interviews.review"),
        title="Bugün tekrar edilecek mülakat soruları",
    )


def init_app(app: Flask) -> None:
    """Yayınlanabilir tür (`question_set`), palet araması ve durum çubuğu sağlayıcısı."""
    from app.models.interview import QuestionSet
    from app.modules.community.registry import register_publishable
    from app.modules.interviews import service

    register_publishable(
        kind="question_set",
        model=QuestionSet,
        label="Soru seti",
        label_plural="Soru setleri",
        icon="messages-square",
        title_attr="title",
        summary_fn=service.set_summary,
        detail_endpoint="interviews.set_detail",
        detail_arg="id",
        clone_fn=service.clone_set,
        preview_fn=service.set_preview,
    )
    nav.register_search_provider("interviews", search_provider, label="Mülakat", icon="messages-square")
    nav.register_status_provider("interviews.due", status_item, order=50)


from app.modules.interviews import routes, routes_prep  # noqa: E402, F401

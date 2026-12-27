"""Yönetim: kullanıcılar, davetler, ortak ilan kaynakları, sistem ayarları ve denetim kaydı.

Bu blueprint'in tüm uçları yalnız yöneticilere açıktır (değilse 403).
"""

from __future__ import annotations

from flask import Blueprint, Flask, abort, url_for
from flask_login import current_user

from app.core import nav
from app.core.nav import Command, NavEntry, NavLink, SearchResult

bp = Blueprint("admin", __name__, url_prefix="/admin", template_folder="templates")

NAV = NavEntry(
    key="admin",
    label="Yönetim",
    icon="shield",
    endpoint="admin.index",
    group="bottom",
    order=20,
    admin_only=True,
    links=(
        NavLink("Kullanıcılar", "admin.index", icon="users", admin_only=True),
        NavLink("Davetler", "admin.invites", icon="mail-plus", admin_only=True),
        NavLink("İlan kaynakları", "admin.job_sources", icon="rss", admin_only=True),
        NavLink("Arka plan işleri", "admin.tasks", icon="terminal", admin_only=True),
        NavLink("Denetim kaydı", "admin.audit", icon="scroll-text", admin_only=True),
        NavLink("Sistem ayarları", "admin.settings", icon="sliders-horizontal", admin_only=True),
    ),
)

COMMANDS = (
    Command(
        id="admin.index",
        label="Git: Yönetim",
        endpoint="admin.index",
        group="Hesap",
        icon="shield",
        admin_only=True,
        keywords=("kullanıcılar", "davetler", "sistem"),
    ),
    Command(
        id="admin.invites",
        label="Davet oluştur",
        endpoint="admin.invites",
        group="Hesap",
        icon="mail-plus",
        admin_only=True,
        keywords=("kullanıcı ekle", "kayıt bağlantısı"),
    ),
    Command(
        id="admin.job_sources",
        label="İlan kaynağı anahtarları",
        endpoint="admin.job_sources",
        group="Hesap",
        icon="key",
        admin_only=True,
        keywords=("jooble", "adzuna", "careerjet", "reed", "himalayas"),
    ),
    Command(
        id="admin.audit",
        label="Denetim kaydı",
        endpoint="admin.audit",
        group="Hesap",
        icon="scroll-text",
        admin_only=True,
        keywords=("log", "güvenlik", "iz"),
    ),
)


@bp.before_request
def _require_admin() -> None:
    # Giriş kapısı oturumu zaten denetledi; burada yalnız yetki aranır.
    if not (current_user.is_authenticated and current_user.is_admin):
        abort(403)


def _search_users(user_id: int, query: str, limit: int) -> list[SearchResult]:
    """Palet: kullanıcıyı e-postasına göre bulur. Yönetici olmayan için hiçbir şey döndürmez."""
    from app.extensions import db
    from app.models.user import User
    from app.modules.admin import service

    actor = db.session.get(User, user_id)
    cleaned = service.clean_query(query)
    if actor is None or not actor.is_admin or len(cleaned) < 3:
        return []
    rows = db.session.scalars(service.users_query(cleaned).limit(limit))
    return [
        SearchResult(
            label=row.email,
            url=url_for("admin.index", q=row.email),
            kind="Kullanıcı",
            icon="user",
            detail="Yönetim",
        )
        for row in rows
    ]


def init_app(app: Flask) -> None:
    nav.register_search_provider("admin.users", _search_users, label="Kullanıcılar", icon="users")


from app.modules.admin import routes  # noqa: E402, F401

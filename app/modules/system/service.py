"""Komut paleti araması, durum çubuğu toplama ve görünüm tercihi."""

from __future__ import annotations

import logging
from dataclasses import asdict
from typing import Any

from rapidfuzz import fuzz
from sqlalchemy import select, text

from app.core import nav, prefs
from app.core.enums import Density, Theme
from app.core.errors import DomainError
from app.core.text import fold
from app.extensions import db
from app.models.system import TaskRun
from app.models.user import User

logger = logging.getLogger(__name__)

MAX_QUERY_LENGTH = 100
COMMAND_LIMIT = 12
RESULTS_PER_PROVIDER = 6
_FUZZY_THRESHOLD = 72

PREFERENCES: dict[str, type[Theme] | type[Density]] = {"theme": Theme, "density": Density}

#: Tek tuşlu klavye kısayolları tercihi (WCAG 2.1.4); `Preference` tablosunda saklanır.
SHORTCUTS_PREFERENCE = "ui.shortcuts"
SHORTCUTS_VALUES = ("on", "off")


def database_ok() -> bool:
    try:
        db.session.execute(text("SELECT 1"))
    except Exception:
        logger.exception("Sağlık denetimi: veritabanına ulaşılamadı.")
        db.session.rollback()
        return False
    return True


def set_view_preference(user: User, key: str, value: str) -> None:
    """Tema, yoğunluk ya da tek tuşlu kısayol tercihini kullanıcıya kaydeder."""
    if key == "shortcuts":
        if value not in SHORTCUTS_VALUES:
            raise DomainError("Geçersiz tercih değeri.", code="pref_invalid")
        prefs.set_pref(user.id, SHORTCUTS_PREFERENCE, value)
        return
    enum_cls = PREFERENCES.get(key)
    if enum_cls is None:
        raise DomainError("Bilinmeyen tercih.", code="pref_unknown")
    try:
        setattr(user, key, enum_cls(value))
    except ValueError as exc:
        raise DomainError("Geçersiz tercih değeri.", code="pref_invalid") from exc
    db.session.commit()


def shortcuts_state(user_id: int) -> str:
    """ "on" | "off": tek tuşlu kısayollar açık mı? Okunamazsa açık sayılır (hata sayfası da çizilebilsin)."""
    try:
        value = prefs.get_pref(user_id, SHORTCUTS_PREFERENCE, "on")
    except Exception:
        logger.debug("Kısayol tercihi okunamadı.", exc_info=True)
        db.session.rollback()
        return "on"
    return value if value in SHORTCUTS_VALUES else "on"


def user_task_runs_query(user_id: int) -> Any:
    return select(TaskRun).where(TaskRun.user_id == user_id).order_by(TaskRun.id.desc())


def match_score(query_folded: str, *candidates: str) -> int:
    """Türkçe katlanmış bulanık eşleşme puanı (0-100); eşleşme yoksa 0."""
    best = 0
    for candidate in candidates:
        folded = fold(candidate)
        if not folded:
            continue
        if folded.startswith(query_folded):
            score = 100
        elif f" {query_folded}" in f" {folded}":
            score = 95
        elif query_folded in folded:
            score = 88
        else:
            score = int(fuzz.partial_ratio(query_folded, folded)) if len(query_folded) >= 3 else 0
            if score < _FUZZY_THRESHOLD:
                score = 0
        best = max(best, score)
    return best


def parse_query(raw: str | None) -> tuple[str, str]:
    """`(kip, sorgu)`: kip "all" | "commands" | "help" ya da önek karakteri ("@", "#")."""
    value = (raw or "").strip()[:MAX_QUERY_LENGTH]
    if value.startswith(">"):
        return "commands", value[1:].strip()
    if value.startswith("?"):
        return "help", value[1:].strip()
    if value[:1] in nav.search_prefixes():
        return value[:1], value[1:].strip()
    return "all", value


def search_commands(query: str, *, is_admin: bool, url_for_command: Any) -> list[dict[str, Any]]:
    """Kayıtlı komutları süzer. `url_for_command(command) -> str | None` uç yoksa None döndürür."""
    folded = fold(query)
    scored: list[tuple[int, int, dict[str, Any]]] = []
    for index, command in enumerate(nav.commands(is_admin)):
        url = url_for_command(command) if command.endpoint else None
        if command.endpoint and url is None:
            continue  # modül henüz yazılmamış
        if not command.endpoint and not command.action:
            continue
        score = match_score(folded, command.label, *command.keywords) if folded else 100
        if not score:
            continue
        scored.append(
            (
                -score,
                index,
                {
                    "id": command.id,
                    "label": command.label,
                    "group": command.group,
                    "icon": command.icon,
                    "shortcut": command.shortcut,
                    "url": url,
                    "method": command.method,
                    "confirm": command.confirm,
                    "action": command.action,
                },
            )
        )
    scored.sort(key=lambda item: (item[0], item[1]))
    limit = COMMAND_LIMIT if folded else len(scored)
    return [item[2] for item in scored[:limit]]


def search_entities(user_id: int, query: str, prefix: str | None = None) -> list[dict[str, Any]]:
    """Arama sağlayıcılarını çağırır; biri hata verirse diğerleri etkilenmez."""
    if not query:
        return []
    results: list[dict[str, Any]] = []
    for provider in nav.search_providers(prefix):
        try:
            items = list(provider.fn(user_id, query, RESULTS_PER_PROVIDER))[:RESULTS_PER_PROVIDER]
        except Exception:
            logger.exception("Arama sağlayıcısı hata verdi: %s", provider.key)
            db.session.rollback()
            continue
        for item in items:
            row = asdict(item)
            row["icon"] = row.get("icon") or provider.icon
            row["group"] = provider.label
            results.append(row)
    return results


def status_items(user_id: int) -> list[nav.StatusItem]:
    """Durum sağlayıcılarının öğeleri; hata veren sağlayıcı atlanır."""
    items: list[nav.StatusItem] = []
    for provider in nav.status_providers():
        try:
            produced = provider.fn(user_id)
        except Exception:
            logger.exception("Durum sağlayıcısı hata verdi: %s", provider.key)
            db.session.rollback()
            continue
        if produced is None:
            continue
        if isinstance(produced, nav.StatusItem):
            items.append(produced)
        else:
            items.extend(item for item in produced if item is not None)
    return items

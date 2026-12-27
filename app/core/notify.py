"""Kullanıcı bildirimi yazmanın tek yolu. Modüller `Notification` satırını doğrudan eklemez.

    from app.core.notify import notify

    notify(user_id, "applications.reply", "Yanıt geldi", body="Acme Lojistik", url=url)
    db.session.commit()

Bildirim türü `<küme>.<ad>` biçimindedir (`applications.reply`, `jobs.saved_search`, `outreach.paused`,
`reminders.due`). Kullanıcı Ayarlar > Bildirimler'de bir kümeyi kapattıysa o kümenin bildirimi hiç
yazılmaz; tercih `Preference "notifications.muted"` içinde susturulan küme adlarının listesidir.
Çekirdek bir modüle bağımlı olmasın diye tercih buradan doğrudan okunur.
"""

from __future__ import annotations

from typing import Any

from flask import current_app
from sqlalchemy import select

from app.extensions import db
from app.models.system import Notification
from app.models.user import Preference

#: Susturulan bildirim kümelerinin (`["jobs", "reminders"]`) tutulduğu tercih anahtarı.
MUTED_PREF_KEY = "notifications.muted"
TITLE_MAX_LENGTH = 200
URL_MAX_LENGTH = 500


def site_path(endpoint: str, **values: Any) -> str:
    """Uç için site içi yol (`/applications/7`). Görev ve periyodik işte de çalışır.

    İstek dışında `url_for` kullanılamaz; bildirim bağlantıları bu yüzden URL haritasından üretilir.
    """
    adapter = current_app.url_map.bind("localhost", script_name=current_app.config["APPLICATION_ROOT"])
    return adapter.build(endpoint, values)


def notification_group(kind: str | None) -> str:
    """Türün kümesi: ilk noktadan önceki parça (`"jobs.saved_search"` -> `"jobs"`)."""
    return str(kind or "").partition(".")[0]


def muted_groups(user_id: int) -> set[str]:
    """Kullanıcının susturduğu bildirim kümeleri."""
    with db.session.no_autoflush:
        raw = db.session.scalar(
            select(Preference.value).where(Preference.user_id == user_id, Preference.key == MUTED_PREF_KEY)
        )
    return {str(item) for item in raw if isinstance(item, str)} if isinstance(raw, list) else set()


def wants_notification(user_id: int, kind: str) -> bool:
    """Kullanıcı bu türde bildirim istiyor mu? Kümesi susturulmamış her tür iletilir."""
    return notification_group(kind) not in muted_groups(user_id)


def notify(
    user_id: int, kind: str, title: str, body: str = "", url: str | None = None, *, commit: bool = False
) -> Notification | None:
    """Bildirim satırı ekler; kullanıcı o kümeyi susturduysa hiçbir şey yazmaz ve None döner.

    Varsayılan olarak commit etmez (çağıranın işlemine katılır); `commit=True` ile hemen yazılır.
    `url` yalnız site içi yol olabilir (`/` ile başlar); başka değer bağlantısız bildirime dönüşür.
    """
    if not wants_notification(user_id, kind):
        return None
    link = (url or "").strip()
    if not link.startswith("/") or link.startswith(("//", "/\\")) or len(link) > URL_MAX_LENGTH:
        link = ""
    row = Notification(
        user_id=user_id,
        kind=str(kind)[:64],
        title=str(title or "")[:TITLE_MAX_LENGTH],
        body=str(body or ""),
        url=link or None,
    )
    db.session.add(row)
    if commit:
        db.session.commit()
    return row

"""Tek yetki kapısı: sahipli modeller yalnız bu yardımcılarla sorgulanır."""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any

from flask import abort, g, has_app_context
from flask_login import current_user
from sqlalchemy import Select, or_, select

from app.core.enums import Visibility
from app.extensions import db

#: SQLite INTEGER (64 bit işaretli) üst sınırı; daha büyük kimlik sürücüde `OverflowError` verir.
MAX_ID = 2**63 - 1
_ID_RE = re.compile(r"[0-9]{1,19}")


def to_id(value: Any) -> int | None:
    """Kullanıcıdan gelen değeri kayıt kimliğine çevirir; 1..`MAX_ID` dışındaki her şey None.

    Yalnız ASCII rakam kabul edilir ("²" ya da "١" gibi Unicode rakamlar `int()` ile ya hata verir ya
    da beklenmedik bir sayıya dönüşür). Mantıksal değer kimlik sayılmaz.
    """
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        number = value
    elif isinstance(value, str):
        text = value.strip()
        if not _ID_RE.fullmatch(text):
            return None
        number = int(text)
    else:
        return None
    return number if 1 <= number <= MAX_ID else None


def to_ids(values: Iterable[Any] | None) -> list[int]:
    """Kimlik listesi: geçersizler atılır, yinelenenler teke iner, ilk görülme sırası korunur."""
    seen: dict[int, None] = {}
    for value in values or ():
        number = to_id(value)
        if number is not None:
            seen.setdefault(number, None)
    return list(seen)


def current_user_id() -> int:
    """Oturumdaki kullanıcının kimliği; oturum yoksa hata (servisler `user_id`'yi açıkça verir).

    Görev içinde de hata verir: `immediate` kipte isteğin oturumu görünür kalır, işçi sürecinde ise
    yoktur; ikisi aynı davransın diye görev kodu kimliği her zaman açıkça verir.
    """
    if has_app_context() and g.get("_in_task"):
        raise RuntimeError("Görev içinde user_id açıkça verilmelidir.")
    try:
        authenticated = bool(current_user and current_user.is_authenticated)
    except RuntimeError as exc:  # istek bağlamı yok
        raise RuntimeError("İstek dışında user_id açıkça verilmelidir.") from exc
    if not authenticated:
        raise RuntimeError("Oturum açmış kullanıcı yok; user_id açıkça verilmelidir.")
    return int(current_user.id)


def _resolve_user_id(user_id: int | None) -> int:
    return int(user_id) if user_id is not None else current_user_id()


def _owner_column(model: type[Any]) -> Any:
    """Sahiplik sütunu: `user_id`, yoksa `owner_user_id` (boş değer = ortak katalog)."""
    for name in ("user_id", "owner_user_id"):
        column = getattr(model, name, None)
        if column is not None:
            return column
    raise TypeError(f"{model.__name__} sahipli bir model değil (user_id/owner_user_id yok).")


def owned[M](model: type[M], user_id: int | None = None) -> Select[tuple[M]]:
    """`WHERE sahip = kullanıcı`. `user_id` verilmezse oturumdaki kullanıcı kullanılır."""
    return select(model).where(_owner_column(model) == _resolve_user_id(user_id))


def get_owned_or_404[M](model: type[M], id: int, user_id: int | None = None) -> M:
    """Kullanıcının kendi kaydı; yoksa ya da başkasınınsa 404 (varlığı sızdırmamak için 403 değil).

    Geçersiz ya da 64 bite sığmayan kimlik de 404'tür (sürücü hatası 500'e dönüşmez).
    """
    record_id = to_id(id)
    if record_id is None:
        abort(404)
    stmt = owned(model, user_id).where(model.id == record_id)  # type: ignore[attr-defined]
    obj = db.session.scalars(stmt).first()
    if obj is None:
        abort(404)
    return obj


def visible[M](model: type[M], user_id: int | None = None) -> Select[tuple[M]]:
    """Kullanıcının görebildikleri: kendi kayıtları VEYA yayınlananlar.

    `owner_user_id` kullanan modellerde (ilanlar) sahibi boş olan ortak kayıtlar da görünür.
    """
    uid = _resolve_user_id(user_id)
    owner = _owner_column(model)
    conditions = [owner == uid]
    if hasattr(model, "visibility"):
        conditions.append(model.visibility == Visibility.PUBLISHED)  # type: ignore[attr-defined]
    if owner.key == "owner_user_id":
        conditions.append(owner.is_(None))
    return select(model).where(or_(*conditions))


def get_visible_or_404[M](model: type[M], id: int, user_id: int | None = None) -> M:
    """Görülebilir kayıt (kendi ya da yayınlanmış); değilse ya da kimlik geçersizse 404."""
    record_id = to_id(id)
    if record_id is None:
        abort(404)
    stmt = visible(model, user_id).where(model.id == record_id)  # type: ignore[attr-defined]
    obj = db.session.scalars(stmt).first()
    if obj is None:
        abort(404)
    return obj


def is_owner(obj: Any, user_id: int | None = None) -> bool:
    """Kayıt bu kullanıcıya mı ait? (Şablonlarda düzenleme düğmelerini göstermek için.)"""
    owner = getattr(obj, "user_id", None)
    if owner is None:
        owner = getattr(obj, "owner_user_id", None)
    if owner is None:
        return False
    try:
        return int(owner) == _resolve_user_id(user_id)
    except RuntimeError:
        return False


def owned_ids(model: type[Any], ids: Iterable[Any], user_id: int | None = None) -> list[int]:
    """Verilen kimliklerden kullanıcıya ait olanlar (toplu işlemlerde yabancı kimlikleri ayıklar).

    Form değerleri doğrudan verilebilir: sayı olmayan ve 1..`MAX_ID` dışındaki değerler atılır.
    """
    clean = to_ids(ids)
    if not clean:
        return []
    stmt = select(model.id).where(_owner_column(model) == _resolve_user_id(user_id), model.id.in_(clean))
    return list(db.session.scalars(stmt))

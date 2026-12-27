"""Kullanıcı tercihleri (`Preference` tablosu). Sır saklamak için `core.credentials` kullanılır."""

from __future__ import annotations

from typing import Any

from sqlalchemy import delete, select

from app.extensions import db
from app.models.user import Preference


def get_pref(user_id: int, key: str, default: Any = None) -> Any:
    """Tercihin JSON değeri; kayıt yoksa `default`."""
    row = db.session.scalars(
        select(Preference).where(Preference.user_id == user_id, Preference.key == key)
    ).first()
    if row is None or row.value is None:
        return default
    return row.value


def set_pref(user_id: int, key: str, value: Any, *, commit: bool = True) -> None:
    """Tercihi yazar (JSON'a çevrilebilir herhangi bir değer)."""
    row = db.session.scalars(
        select(Preference).where(Preference.user_id == user_id, Preference.key == key)
    ).first()
    if row is None:
        db.session.add(Preference(user_id=user_id, key=key, value=value))
    else:
        row.value = value
    if commit:
        db.session.commit()


def delete_pref(user_id: int, key: str, *, commit: bool = True) -> bool:
    result = db.session.execute(
        delete(Preference).where(Preference.user_id == user_id, Preference.key == key)
    )
    if commit:
        db.session.commit()
    return bool(result.rowcount)

"""Veritabanı temeli: bildirim tabanı, UTC zaman türü ve ortak mixin'ler."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import JSON, DateTime, Enum, ForeignKey, Integer, MetaData, String, event
from sqlalchemy.engine import Engine
from sqlalchemy.ext.mutable import MutableDict, MutableList
from sqlalchemy.orm import DeclarativeBase, Mapped, declared_attr, mapped_column
from sqlalchemy.types import TypeDecorator

from app.core.enums import Visibility
from app.core.text import fold
from app.core.timeutil import utcnow

NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    """Tüm modellerin tabanı (`db.Model`)."""

    metadata = MetaData(naming_convention=NAMING_CONVENTION)


class UTCDateTime(TypeDecorator[datetime]):
    """Her zaman UTC ve timezone-aware datetime.

    SQLite saat dilimi saklamaz; değer UTC'ye çevrilip dilimsiz yazılır, okurken UTC eklenir.
    Dilimsiz değer yazmak hatadır: sessizce yerel saat sayılması eski uygulamadaki kaymanın nedeniydi.
    """

    impl = DateTime
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect: Any) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            raise ValueError("Dilimsiz datetime yazılamaz; core.timeutil.utcnow() kullanın.")
        return value.astimezone(UTC).replace(tzinfo=None)

    def process_result_value(self, value: datetime | None, dialect: Any) -> datetime | None:
        if value is None:
            return None
        return value.replace(tzinfo=UTC)


def enum_column(enum_cls: type[StrEnum], **kwargs: Any) -> Mapped[Any]:
    """StrEnum sütunu: veritabanında düz metin (CHECK kısıtı yok), Python'da enum üyesi."""
    column_type = Enum(
        enum_cls,
        native_enum=False,
        create_constraint=False,
        validate_strings=True,
        length=32,
        values_callable=lambda members: [m.value for m in members],
    )
    return mapped_column(column_type, **kwargs)


def json_dict(**kwargs: Any) -> Mapped[dict[str, Any]]:
    """Yerinde değişikliği izleyen, varsayılanı boş sözlük olan JSON sütunu."""
    kwargs.setdefault("nullable", False)
    return mapped_column(MutableDict.as_mutable(JSON), default=dict, **kwargs)


def json_list(**kwargs: Any) -> Mapped[list[Any]]:
    """Yerinde değişikliği izleyen, varsayılanı boş liste olan JSON sütunu."""
    kwargs.setdefault("nullable", False)
    return mapped_column(MutableList.as_mutable(JSON), default=list, **kwargs)


class TimestampMixin:
    """`created_at` / `updated_at` (UTC)."""

    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), default=utcnow, onupdate=utcnow, nullable=False
    )


class OwnedMixin:
    """Kaydın sahibi. Sahipli modeller yalnız `core.tenancy` yardımcılarıyla sorgulanır."""

    @declared_attr
    def user_id(cls) -> Mapped[int]:
        return mapped_column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)


class PublishableMixin:
    """Yayınlanabilir kayıt: yayınlanınca herkes salt-okunur görür ve kopyalayabilir."""

    visibility: Mapped[Visibility] = enum_column(
        Visibility, default=Visibility.PRIVATE, nullable=False, index=True
    )
    published_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    #: Kopyaysa kaynağın kimliği. Kaynak silinebildiği için yabancı anahtar değildir.
    origin_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)

    @declared_attr
    def origin_user_id(cls) -> Mapped[int | None]:
        return mapped_column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)

    @property
    def is_published(self) -> bool:
        return self.visibility == Visibility.PUBLISHED


def short_repr(obj: Any, *fields: str) -> str:
    """`<Model id=1 alan='değer'>` biçiminde, sır içermeyen kısa gösterim."""
    parts = [f"id={getattr(obj, 'id', None)!r}"]
    for field in fields:
        value = getattr(obj, field, None)
        if isinstance(value, str) and len(value) > 40:
            value = value[:37] + "..."
        parts.append(f"{field}={value!r}")
    return f"<{type(obj).__name__} {' '.join(parts)}>"


@event.listens_for(Engine, "connect")
def _sqlite_pragmas(dbapi_connection: Any, _record: Any) -> None:
    """Her yeni SQLite bağlantısında WAL, yabancı anahtar denetimi, bekleme süresi ve `tr_fold` işlevi."""
    if not isinstance(dbapi_connection, sqlite3.Connection):
        return
    # `core.search.fold_match` için: SQL içinde Türkçe duyarlı katlama (NULL -> boş metin).
    dbapi_connection.create_function("tr_fold", 1, fold, deterministic=True)
    cursor = dbapi_connection.cursor()
    try:
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute("PRAGMA busy_timeout=15000")
        cursor.execute("PRAGMA synchronous=NORMAL")
    finally:
        cursor.close()


__all__ = [
    "Base",
    "OwnedMixin",
    "PublishableMixin",
    "String",
    "TimestampMixin",
    "UTCDateTime",
    "enum_column",
    "json_dict",
    "json_list",
    "short_repr",
]

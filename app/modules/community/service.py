"""Yayınlama, yayından kaldırma, kopyalama ve Topluluk listesi iş kuralları (tür bağımsız)."""

from __future__ import annotations

import logging
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any

from sqlalchemy import Select, func, select
from sqlalchemy.orm import aliased

from app.core import audit
from app.core.enums import Visibility
from app.core.errors import DomainError, NotFoundError
from app.core.nav import SearchResult
from app.core.search import text_match
from app.core.tenancy import get_owned_or_404, get_visible_or_404, is_owner
from app.core.text import normalize_ws, truncate
from app.core.timeutil import utcnow
from app.extensions import db
from app.models.user import User
from app.modules.community.registry import PublishableKind, get_kind, kinds

logger = logging.getLogger(__name__)

SORT_NEWEST = "newest"
SORT_COPIED = "copied"
SORTS: dict[str, str] = {SORT_NEWEST: "En yeni", SORT_COPIED: "En çok kopyalanan"}
MAX_QUERY_LENGTH = 100
SUMMARY_LENGTH = 220
PREVIEW_VALUE_LENGTH = 2000
PREVIEW_FIELD_LIMIT = 12
ANONYMOUS_PUBLISHER = "Adsız kullanıcı"
_SEARCH_MIN_LENGTH = 3


@dataclass(frozen=True, slots=True)
class Card:
    """Topluluk listesindeki bir kayıt. Yalnız türün başlığı ve özeti taşınır; özel alan taşınmaz."""

    kind: PublishableKind
    id: int
    title: str
    summary: str
    publisher: str
    published_at: datetime | None
    copies: int
    is_own: bool
    #: Kullanıcının bu kayıttan aldığı kopyanın kimliği (yoksa None).
    my_copy_id: int | None
    #: Önizleme sayfasındaki (etiket, düz metin) alanları; listede boş bırakılır.
    preview: tuple[tuple[str, str], ...] = ()


def require_kind(kind: str) -> PublishableKind:
    entry = get_kind(kind)
    if entry is None:
        raise NotFoundError("Bu tür yayınlanamıyor.", code="kind_unknown")
    return entry


def _owner_id(obj: Any) -> int | None:
    return getattr(obj, "user_id", None) if hasattr(obj, "user_id") else getattr(obj, "owner_user_id", None)


def _owner_column(model: type[Any]) -> Any:
    return model.user_id if hasattr(model, "user_id") else model.owner_user_id


def publish(user_id: int, kind: str, record_id: int) -> Any:
    """Kaydı yayınlar. Yalnız sahibi yayınlayabilir (başkasının kaydı 404)."""
    entry = require_kind(kind)
    obj = get_owned_or_404(entry.model, record_id, user_id)
    if obj.visibility != Visibility.PUBLISHED:
        obj.visibility = Visibility.PUBLISHED
        obj.published_at = utcnow()
        audit.record("community.publish", user_id=user_id, target_type=kind, target_id=obj.id)
    db.session.commit()
    return obj


def unpublish(user_id: int, kind: str, record_id: int) -> Any:
    """Kaydı yayından kaldırır. Daha önce alınmış kopyalar sahiplerinde kalır."""
    entry = require_kind(kind)
    obj = get_owned_or_404(entry.model, record_id, user_id)
    if obj.visibility != Visibility.PRIVATE:
        obj.visibility = Visibility.PRIVATE
        obj.published_at = None
        audit.record("community.unpublish", user_id=user_id, target_type=kind, target_id=obj.id)
    db.session.commit()
    return obj


def existing_copy(user_id: int, entry: PublishableKind, source: Any) -> Any | None:
    """Kullanıcının bu kaynaktan daha önce aldığı kopya (en eskisi); yoksa None."""
    model = entry.model
    stmt = (
        select(model)
        .where(
            _owner_column(model) == user_id,
            model.origin_id == source.id,
            model.origin_user_id == _owner_id(source),
        )
        .order_by(model.id)
        .limit(1)
    )
    return db.session.scalars(stmt).first()


def clone(user_id: int, kind: str, record_id: int, *, force: bool = False) -> Any:
    """Yayınlanmış kaydı kullanıcının kendi alanına kopyalar ve kopyayı döner.

    Aynı kayıt daha önce kopyalanmışsa yeni kopya açılmaz, var olan döner (çift tıklama ve yanlışlıkla
    yineleme kopya yığını üretmesin). `force=True` bilerek ikinci bir kopya açar.
    """
    entry = require_kind(kind)
    source = get_visible_or_404(entry.model, record_id, user_id)
    if is_owner(source, user_id):
        raise DomainError("Bu kayıt zaten size ait.", code="clone_own")
    if source.visibility != Visibility.PUBLISHED:
        raise NotFoundError("Kayıt bulunamadı.")
    if entry.clone_fn is None:
        raise DomainError("Bu tür kopyalanamıyor.", code="clone_unsupported")
    if not force:
        previous = existing_copy(user_id, entry, source)
        if previous is not None:
            return previous

    copy = entry.clone_fn(source, user_id)
    if copy is None or not is_owner(copy, user_id):
        db.session.rollback()
        raise RuntimeError(f"clone_fn ({kind}) kullanıcıya ait bir kayıt döndürmedi.")
    copy.visibility = Visibility.PRIVATE
    copy.published_at = None
    copy.origin_id = source.id
    copy.origin_user_id = _owner_id(source)
    db.session.add(copy)
    db.session.flush()
    audit.record(
        "community.clone", user_id=user_id, target_type=kind, target_id=copy.id, data={"origin_id": source.id}
    )
    db.session.commit()
    return copy


def published_counts(owner_id: int | None = None) -> dict[str, int]:
    """Tür başına yayınlanmış kayıt sayısı; `owner_id` verilirse yalnız o kullanıcının yayınladıkları."""
    counts: dict[str, int] = {}
    for entry in kinds():
        stmt = (
            select(func.count())
            .select_from(entry.model)
            .where(entry.model.visibility == Visibility.PUBLISHED)
        )
        if owner_id is not None:
            stmt = stmt.where(_owner_column(entry.model) == owner_id)
        counts[entry.kind] = int(db.session.scalar(stmt) or 0)
    return counts


# --- Liste ------------------------------------------------------------------------------------------


def clean_query(raw: str | None) -> str:
    return normalize_ws(raw or "")[:MAX_QUERY_LENGTH]


def clean_sort(raw: str | None) -> str:
    return raw if raw in SORTS else SORT_NEWEST


def default_kind(counts: dict[str, int], requested: str | None = None) -> PublishableKind | None:
    """İstenen tür; yoksa içinde kayıt olan ilk tür; o da yoksa kayıtlı ilk tür."""
    entry = get_kind(requested or "")
    if entry is not None:
        return entry
    registered = kinds()
    for candidate in registered:
        if counts.get(candidate.kind):
            return candidate
    return registered[0] if registered else None


def _title_matches(entry: PublishableKind, query: str) -> Any:
    """Başlıkta Türkçe duyarlı, büyük/küçük harfe bakmayan arama (`core.search`; `%`, `_` joker değildir)."""
    return text_match(getattr(entry.model, entry.title_attr), query)


def _copy_count(model: type[Any]) -> Any:
    copy = aliased(model)
    return (
        select(func.count(copy.id))
        .where(copy.origin_id == model.id, copy.origin_user_id == _owner_column(model))
        .correlate(model)
        .scalar_subquery()
    )


def browse_query(
    entry: PublishableKind, query: str = "", sort: str = SORT_NEWEST, owner_id: int | None = None
) -> Select[Any]:
    """Türün yayınlanmış kayıtları (tüm kullanıcılar ya da yalnız `owner_id`)."""
    model = entry.model
    stmt = select(model).where(model.visibility == Visibility.PUBLISHED)
    if owner_id is not None:
        stmt = stmt.where(_owner_column(model) == owner_id)
    if query:
        stmt = stmt.where(_title_matches(entry, query))
    if sort == SORT_COPIED:
        return stmt.order_by(_copy_count(model).desc(), model.published_at.desc(), model.id.desc())
    return stmt.order_by(model.published_at.desc(), model.id.desc())


def _publisher_names(owner_ids: set[int]) -> dict[int, str]:
    if not owner_ids:
        return {}
    rows = db.session.execute(select(User.id, User.display_name).where(User.id.in_(owner_ids)))
    # E-posta adresi (yerel kısmı dahil) başka kullanıcılara gösterilmez; yalnız seçilen görünen ad.
    return {row.id: normalize_ws(row.display_name) or ANONYMOUS_PUBLISHER for row in rows}


def _copy_counts(entry: PublishableKind, rows: list[Any]) -> dict[int, int]:
    model = entry.model
    owners = {row.id: _owner_id(row) for row in rows}
    stmt = (
        select(model.origin_id, model.origin_user_id, func.count(model.id))
        .where(model.origin_id.in_(owners))
        .group_by(model.origin_id, model.origin_user_id)
    )
    counts: dict[int, int] = {}
    for origin_id, origin_user_id, total in db.session.execute(stmt):
        if owners.get(origin_id) == origin_user_id:
            counts[origin_id] = int(total)
    return counts


def _my_copies(entry: PublishableKind, rows: list[Any], user_id: int) -> dict[int, int]:
    model = entry.model
    owners = {row.id: _owner_id(row) for row in rows}
    stmt = (
        select(model.origin_id, model.origin_user_id, func.min(model.id))
        .where(_owner_column(model) == user_id, model.origin_id.in_(owners))
        .group_by(model.origin_id, model.origin_user_id)
    )
    # Kimlik tek başına yetmez: silinen kaynağın kimliği yeni bir kayda verilmiş olabilir.
    return {
        origin_id: int(copy_id)
        for origin_id, origin_user_id, copy_id in db.session.execute(stmt)
        if owners.get(origin_id) == origin_user_id
    }


def _safe_preview(entry: PublishableKind, obj: Any) -> tuple[tuple[str, str], ...]:
    try:
        fields = entry.preview_of(obj)
    except Exception:
        # Önizleme işlevi başka modülündür; hatası sayfayı düşürmesin.
        logger.exception("Yayın önizlemesi üretilemedi (kind=%s, id=%s)", entry.kind, obj.id)
        return ()
    return tuple(
        (truncate(normalize_ws(label), 60), truncate(value.strip(), PREVIEW_VALUE_LENGTH))
        for label, value in fields[:PREVIEW_FIELD_LIMIT]
        if value.strip()
    )


def _safe_summary(entry: PublishableKind, obj: Any) -> str:
    try:
        return truncate(entry.summary_of(obj), SUMMARY_LENGTH)
    except Exception:
        # Özet işlevi başka modülündür; hatası listeyi düşürmesin.
        logger.exception("Yayın özeti üretilemedi (kind=%s, id=%s)", entry.kind, obj.id)
        return ""


def build_cards(entry: PublishableKind, rows: list[Any], user_id: int) -> list[Card]:
    """Satırları kartlara çevirir; yayıncı adı, kopya sayısı ve "kopyalandı" bilgisi toplu sorgulanır."""
    if not rows:
        return []
    names = _publisher_names({owner for owner in map(_owner_id, rows) if owner is not None})
    counts = _copy_counts(entry, rows)
    mine = _my_copies(entry, rows, user_id)
    return [
        Card(
            kind=entry,
            id=row.id,
            title=entry.title_of(row),
            summary=_safe_summary(entry, row),
            publisher=names.get(_owner_id(row) or 0, ANONYMOUS_PUBLISHER),
            published_at=row.published_at,
            copies=counts.get(row.id, 0),
            is_own=_owner_id(row) == user_id,
            my_copy_id=mine.get(row.id),
        )
        for row in rows
    ]


def get_card(user_id: int, kind: str, record_id: int) -> Card:
    """Önizleme için tek kayıt: yayınlanmış olmalı (yayında olmayan kayıt, sahibine de burada 404)."""
    entry = require_kind(kind)
    row = db.session.scalars(
        select(entry.model).where(entry.model.id == record_id, entry.model.visibility == Visibility.PUBLISHED)
    ).first()
    if row is None:
        raise NotFoundError("Kayıt bulunamadı.")
    return replace(build_cards(entry, [row], user_id)[0], preview=_safe_preview(entry, row))


def search_published(user_id: int, query: str, limit: int) -> list[SearchResult]:
    """Komut paleti: yayınlanmış kayıtlarda başlığa göre arama (adres, rotadaki önizleme sayfasıdır)."""
    from flask import url_for

    query = clean_query(query)
    if len(query) < _SEARCH_MIN_LENGTH:
        return []
    results: list[SearchResult] = []
    for entry in kinds():
        if len(results) >= limit:
            break
        rows = db.session.scalars(browse_query(entry, query).limit(limit - len(results))).all()
        results.extend(
            SearchResult(
                label=entry.title_of(row),
                url=url_for("community.preview", kind=entry.kind, id=row.id),
                kind=entry.label,
                icon=entry.icon,
                detail="Toplulukta yayınlanmış",
            )
            for row in rows
        )
    return results

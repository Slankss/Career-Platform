"""Sunucu taraflı sayfalama."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from typing import Any

from flask import has_request_context, request
from sqlalchemy import Select, func, select

from app.extensions import db

DEFAULT_PER_PAGE = 25
MAX_PER_PAGE = 100


def _positive_int(value: Any, default: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return number if number > 0 else default


@dataclass(slots=True)
class Page[T]:
    """Bir sayfalık sonuç. Şablonda `{{ ui.pagination(page) }}` ile gezinme çizilir."""

    items: list[T]
    page: int
    per_page: int
    total: int
    #: Sayfa bağlantıları kurulurken korunacak sorgu parametreleri (page/per_page hariç).
    args: dict[str, Any] = field(default_factory=dict)

    @property
    def pages(self) -> int:
        return max(1, -(-self.total // self.per_page))

    @property
    def has_prev(self) -> bool:
        return self.page > 1

    @property
    def has_next(self) -> bool:
        return self.page < self.pages

    @property
    def prev_num(self) -> int | None:
        return self.page - 1 if self.has_prev else None

    @property
    def next_num(self) -> int | None:
        return self.page + 1 if self.has_next else None

    @property
    def first(self) -> int:
        """Sayfadaki ilk kaydın sırası (1 tabanlı); kayıt yoksa 0."""
        return 0 if self.total == 0 else (self.page - 1) * self.per_page + 1

    @property
    def last(self) -> int:
        return min(self.page * self.per_page, self.total)

    def iter_pages(self, edge: int = 1, around: int = 2) -> Iterator[int | None]:
        """Sayfa numaraları; atlanan aralıklar için None (şablonda "…")."""
        previous = 0
        for number in range(1, self.pages + 1):
            if number <= edge or number > self.pages - edge or abs(number - self.page) <= around:
                if previous and number - previous > 1:
                    yield None
                yield number
                previous = number

    def __iter__(self) -> Iterator[T]:
        return iter(self.items)

    def __len__(self) -> int:
        return len(self.items)

    def __bool__(self) -> bool:
        return bool(self.items)


def page_args(args: Mapping[str, Any] | None = None, *, default_per_page: int = DEFAULT_PER_PAGE,
              max_per_page: int = MAX_PER_PAGE) -> tuple[int, int]:  # fmt: skip
    """İstek parametrelerinden güvenli (page, per_page); per_page üst sınıra kırpılır."""
    if args is None:
        args = request.args if has_request_context() else {}
    page = _positive_int(args.get("page"), 1)
    per_page = min(_positive_int(args.get("per_page"), default_per_page), max_per_page)
    return page, per_page


def paginate(
    stmt: Select[Any],
    *,
    page: int | None = None,
    per_page: int | None = None,
    default_per_page: int = DEFAULT_PER_PAGE,
    max_per_page: int = MAX_PER_PAGE,
    scalars: bool = True,
) -> Page[Any]:
    """Bir `Select`'i sayfalar. `page`/`per_page` verilmezse istekten (`?page=&per_page=`) okunur.

    `scalars=False` çok sütunlu seçimlerde satırları (Row) döndürür.
    Sayfa numarası sonun ötesindeyse son sayfa döner (silme sonrası boş sayfa görünmesin).
    """
    req_page, req_per_page = page_args(default_per_page=default_per_page, max_per_page=max_per_page)
    page = _positive_int(page, req_page) if page is not None else req_page
    per_page = (
        min(_positive_int(per_page, default_per_page), max_per_page) if per_page is not None else req_per_page
    )

    count_stmt = select(func.count()).select_from(stmt.order_by(None).subquery())
    total = int(db.session.execute(count_stmt).scalar_one())
    last_page = max(1, -(-total // per_page))
    page = min(page, last_page)

    result = db.session.execute(stmt.limit(per_page).offset((page - 1) * per_page))
    items = list(result.scalars().unique()) if scalars else list(result)

    kept: dict[str, Any] = {}
    if has_request_context():
        for key in request.args:
            if key in ("page", "per_page"):
                continue
            values = request.args.getlist(key)
            kept[key] = values if len(values) > 1 else values[0]
        if "per_page" in request.args:
            kept["per_page"] = per_page
    return Page(items=items, page=page, per_page=per_page, total=total, args=kept)

"""Liste aramaları için SQL koşulları: Türkçe duyarlı, büyük/küçük harfe bakmayan "içinde geçer".

SQLite'ın `LIKE` işleci yalnız ASCII harflerde büyük/küçük ayırmaz: `ilike("%şirket%")` "Şirket"i,
`ilike("%istanbul%")` "İstanbul"u bulmaz. Ayrıca kullanıcının yazdığı `%` ve `_` joker sayılır.
Modüller düz `ilike` yerine buradaki yardımcıları kullanır:

    stmt = owned(Company, user_id).where(text_match(Company.name, q))
    stmt = stmt.where(any_text_match([Company.name, Company.city, Company.notes], q))
    stmt = stmt.where(fold_match(Company.city, "istanbul"))     # "İSTANBUL", "Istanbul" da eşleşir
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from sqlalchemy import ColumnElement, false, func, or_

from app.core.text import fold, tr_lower, tr_title, tr_upper

#: `LIKE ... ESCAPE` kaçış karakteri.
LIKE_ESCAPE = "\\"


def like_pattern(needle: str, *, prefix: bool = False) -> str:
    """`LIKE` için "içinde geçer" kalıbı; kullanıcının yazdığı `%` ve `_` joker sayılmaz.

    Kalıp her zaman `escape=LIKE_ESCAPE` ile kullanılır:
    `column.like(like_pattern(q), escape=LIKE_ESCAPE)`. `prefix=True` "ile başlar" kalıbı üretir.
    """
    escaped = (
        (needle or "")
        .replace(LIKE_ESCAPE, LIKE_ESCAPE * 2)
        .replace("%", LIKE_ESCAPE + "%")
        .replace("_", LIKE_ESCAPE + "_")
    )
    return f"{escaped}%" if prefix else f"%{escaped}%"


def case_variants(needle: str) -> list[str]:
    """Aranan metnin Türkçe kurallı yazım biçimleri (yazıldığı gibi, küçük, BÜYÜK, Baş Harfli)."""
    return sorted({needle, tr_lower(needle), tr_upper(needle), tr_title(needle)})


def text_match(column: Any, needle: str) -> ColumnElement[bool]:
    """Büyük/küçük harfe bakmadan "içinde geçer" koşulu (Türkçe harflerde de).

    "istanbul" yazan "İstanbul"u, "ışık" yazan "IŞIK"ı bulsun diye sözcüğün Türkçe kurallı yazım
    biçimleri ayrı ayrı denenir. Aksan katlaması yapmaz ("sirket", "Şirket"i bulmaz); onun için
    `fold_match` kullanılır. Boş `needle` hiçbir satırı elemez.
    """
    return or_(*(column.ilike(like_pattern(item), escape=LIKE_ESCAPE) for item in case_variants(needle)))


def any_text_match(columns: Iterable[Any], needle: str) -> ColumnElement[bool]:
    """`text_match` koşulunu birden çok sütuna uygular (herhangi biri eşleşsin)."""
    conditions = [text_match(column, needle) for column in columns]
    return or_(*conditions) if conditions else false()


def fold_match(column: Any, needle: str) -> ColumnElement[bool]:
    """Katlanmış "içinde geçer": büyük/küçük harf ve Türkçe aksan farkı gözetmez.

    Sütun veritabanında `tr_fold` işleviyle (`core.text.fold`; `app.db` her SQLite bağlantısına kaydeder)
    katlanır: "sirket" -> "Şirket", "ISTANBUL" -> "İstanbul" eşleşir. Satır başına Python çağrısı
    yapıldığı için kullanıcının kendi (süzülmüş) kayıtlarında kullanılır; ortak katalog gibi büyük
    tablolarda önce başka koşullarla daraltın ya da hazır `*_norm` sütununu arayın.
    """
    return func.tr_fold(column).like(like_pattern(fold(needle)), escape=LIKE_ESCAPE)

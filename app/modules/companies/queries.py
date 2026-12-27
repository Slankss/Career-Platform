"""Şirket listesi: süzgeç sözdizimi (`etiket:banka şehir:istanbul yanıt:var`) ve sorgu kurulumu.

Arama kutusundaki belirteçler ile görsel süzgeçler (açılır listeler) aynı `Condition` listesine iner;
böylece ikisi tek yerden SQL'e çevrilir ve etkin süzgeçler çip olarak gösterilebilir.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import ColumnElement, Select, exists, false, func, not_, or_, select
from sqlalchemy.orm import selectinload

from app.core.enums import VerifyStatus
from app.core.search import LIKE_ESCAPE, fold_match, like_pattern
from app.core.tenancy import owned
from app.core.text import fold, normalize_ws
from app.extensions import db
from app.models import Company, Contact, OutreachMessage, Tag
from app.models.company import company_tags

#: Katlanmış anahtar sözcük -> süzgeç türü.
FILTER_KEYS: dict[str, str] = {
    "etiket": "tag",
    "tag": "tag",
    "sehir": "city",
    "il": "city",
    "city": "city",
    "yanit": "replied",
    "durum": "enabled",
    "oncelik": "priority",
    "kisi": "contacts",
    "dogrulama": "verify",
    "ats": "ats",
}

#: Süzgeç türü -> çipte ve ipucunda gösterilen Türkçe anahtar.
KEY_LABELS: dict[str, str] = {
    "tag": "etiket",
    "city": "şehir",
    "replied": "yanıt",
    "enabled": "durum",
    "priority": "öncelik",
    "contacts": "kişi",
    "verify": "doğrulama",
    "ats": "ats",
}

SYNTAX_HINT = (
    "etiket:banka şehir:istanbul yanıt:var durum:aktif öncelik:>=3 kişi:yok doğrulama:geçersiz -holding"
)

SORTS: dict[str, str] = {
    "name": "Ad",
    "priority": "Öncelik",
    "city": "Şehir",
    "contacts": "Kişi sayısı",
    "created": "Eklenme",
}
_DEFAULT_DIRECTION: dict[str, str] = {
    "name": "asc",
    "priority": "desc",
    "city": "asc",
    "contacts": "desc",
    "created": "desc",
}

_TRUE_WORDS = frozenset({"var", "evet", "1", "true", "aktif", "acik", "etkin"})
_FALSE_WORDS = frozenset({"yok", "hayir", "0", "false", "pasif", "kapali"})
_VERIFY_WORDS: dict[str, VerifyStatus] = {
    "gecerli": VerifyStatus.VALID,
    "valid": VerifyStatus.VALID,
    "riskli": VerifyStatus.RISKY,
    "risky": VerifyStatus.RISKY,
    "gecersiz": VerifyStatus.INVALID,
    "invalid": VerifyStatus.INVALID,
    "dogrulanmadi": VerifyStatus.UNKNOWN,
    "bilinmiyor": VerifyStatus.UNKNOWN,
    "unknown": VerifyStatus.UNKNOWN,
}

_TOKEN_RE = re.compile(r'(?P<neg>-)?(?:(?P<key>[^\s:"]+):)?(?:"(?P<quoted>[^"]*)"|(?P<bare>\S+))')
_PRIORITY_RE = re.compile(r"^(>=|<=|>|<|=)?\s*([0-9])$")
#: Yalnız ASCII rakam ve veritabanı tamsayısına sığan uzunluk ("²" ya da 30 haneli sayı süzgeç sayılmaz).
_ID_RE = re.compile(r"^[0-9]{1,18}$")


@dataclass(frozen=True, slots=True)
class Condition:
    """Tek bir süzgeç. `key`: FILTER_KEYS türlerinden biri, `"text"` ya da `"tag_id"`."""

    key: str
    value: str
    negate: bool = False

    @property
    def token(self) -> str:
        """Arama kutusuna yazılabilecek biçim (çip etiketi)."""
        value = f'"{self.value}"' if " " in self.value else self.value
        body = value if self.key == "text" else f"{KEY_LABELS.get(self.key, self.key)}:{value}"
        return f"-{body}" if self.negate else body


@dataclass(slots=True)
class ListParams:
    q: str = ""
    conditions: list[Condition] = field(default_factory=list)
    #: Anlaşılamayan belirteçler (değeri geçersiz süzgeçler); arayüz uyarı olarak gösterir.
    invalid: list[str] = field(default_factory=list)
    sort: str = "name"
    direction: str = "asc"
    #: Açılır listelerin seçili değerleri (şablon için).
    selected: dict[str, str] = field(default_factory=dict)

    @property
    def is_filtered(self) -> bool:
        return bool(self.conditions)


def _bool_word(value: str) -> bool | None:
    word = fold(value)
    if word in _TRUE_WORDS:
        return True
    if word in _FALSE_WORDS:
        return False
    return None


def _is_valid(key: str, value: str) -> bool:
    if key in ("replied", "enabled", "contacts"):
        return _bool_word(value) is not None
    if key == "verify":
        return fold(value) in _VERIFY_WORDS
    if key == "priority":
        return _PRIORITY_RE.match(value.strip()) is not None
    return bool(value.strip())


def parse_query(text: str | None) -> tuple[list[Condition], list[str]]:
    """Arama metnini süzgeçlere ayırır. Tanınmayan `anahtar:değer` düz metin sayılır (ör. bir URL)."""
    conditions: list[Condition] = []
    invalid: list[str] = []
    for match in _TOKEN_RE.finditer(normalize_ws(text)[:300]):
        raw_key = match.group("key")
        value = match.group("quoted") if match.group("quoted") is not None else match.group("bare")
        negate = bool(match.group("neg"))
        key = FILTER_KEYS.get(fold(raw_key)) if raw_key else None
        if key is None:
            term = f"{raw_key}:{value}" if raw_key else value
            if term.strip("-"):
                conditions.append(Condition("text", term, negate))
            continue
        if _is_valid(key, value):
            conditions.append(Condition(key, value.strip(), negate))
        else:
            invalid.append(match.group(0))
    return conditions, invalid


def parse_params(args: Mapping[str, Any]) -> ListParams:
    """İstek parametrelerinden liste ayarları: `q` (sözdizimi), açılır listeler ve sıralama."""
    q = normalize_ws(args.get("q"))[:300]
    conditions, invalid = parse_query(q)
    selected: dict[str, str] = {}
    for name, key in (
        ("tag", "tag_id"),
        ("city", "city"),
        ("enabled", "enabled"),
        ("priority", "priority"),
        ("contacts", "contacts"),
        ("verify", "verify"),
        ("replied", "replied"),
        ("ats", "ats"),
    ):
        value = normalize_ws(args.get(name))[:100]
        if not value:
            continue
        if key == "tag_id":
            if _ID_RE.match(value):
                conditions.append(Condition("tag_id", value))
                selected[name] = value
        elif _is_valid(key, value):
            conditions.append(
                Condition(key, f">={value}" if key == "priority" and _ID_RE.match(value) else value)
            )
            selected[name] = value
    sort = args.get("sort") if args.get("sort") in SORTS else "name"
    direction = args.get("dir") if args.get("dir") in ("asc", "desc") else _DEFAULT_DIRECTION[sort]
    return ListParams(
        q=q, conditions=conditions, invalid=invalid, sort=sort, direction=direction, selected=selected
    )


def next_direction(params: ListParams, column: str) -> str:
    """Sütun başlığına tıklanınca geçilecek yön."""
    if params.sort != column:
        return _DEFAULT_DIRECTION[column]
    return "desc" if params.direction == "asc" else "asc"


# --- SQL -------------------------------------------------------------------------------------------


def _has_contact(*criteria: ColumnElement[bool]) -> ColumnElement[bool]:
    return exists().where(Contact.company_id == Company.id, *criteria)


def _text_clause(value: str) -> ColumnElement[bool]:
    lowered = like_pattern(value.lower())
    return or_(
        Company.name_norm.like(like_pattern(fold(value)), escape=LIKE_ESCAPE),
        # Özgün ad da katlanarak aranır: `name_norm` unvan eklerini ve noktalamayı atar ("A.Ş." bulunmaz).
        fold_match(Company.name, value),
        func.coalesce(Company.domain, "").like(lowered, escape=LIKE_ESCAPE),
        _has_contact(Contact.email_norm.like(lowered, escape=LIKE_ESCAPE)),
    )


def _tag_clause(user_id: int, value: str) -> ColumnElement[bool]:
    wanted = [fold(part) for part in value.split(",") if fold(part)]
    names = {tag.id: fold(tag.name) for tag in db.session.scalars(owned(Tag, user_id))}
    ids = [tag_id for tag_id, name in names.items() if name in wanted]
    if not ids:
        ids = [tag_id for tag_id, name in names.items() if any(part in name for part in wanted)]
    return _tagged(ids)


def _tagged(tag_ids: list[int]) -> ColumnElement[bool]:
    if not tag_ids:
        return false()
    return Company.id.in_(select(company_tags.c.company_id).where(company_tags.c.tag_id.in_(tag_ids)))


def _city_clause(user_id: int, value: str) -> ColumnElement[bool]:
    # Şehir adı özgün yazımıyla saklanır; "istanbul" yazan "İstanbul"u bulsun diye katlanarak eşleştirilir.
    return fold_match(func.coalesce(Company.city, ""), value)


def _priority_clause(value: str) -> ColumnElement[bool]:
    match = _PRIORITY_RE.match(value.strip())
    operator, number = (match.group(1) or "=", int(match.group(2))) if match else ("=", 0)
    column = Company.priority
    return {
        ">=": column >= number,
        "<=": column <= number,
        ">": column > number,
        "<": column < number,
        "=": column == number,
    }[operator]


def _ats_clause(value: str) -> ColumnElement[bool]:
    flag = _bool_word(value)
    if flag is None:
        return func.coalesce(Company.ats_type, "") == value.lower()
    return Company.ats_type.is_not(None) if flag else Company.ats_type.is_(None)


def _replied_clause() -> ColumnElement[bool]:
    return exists().where(
        OutreachMessage.company_id == Company.id,
        OutreachMessage.user_id == Company.user_id,
        OutreachMessage.replied_at.is_not(None),
    )


def _clause(user_id: int, condition: Condition) -> ColumnElement[bool]:
    key, value = condition.key, condition.value
    if key == "text":
        return _text_clause(value)
    if key == "tag":
        return _tag_clause(user_id, value)
    if key == "tag_id":
        return _tagged([int(value)])
    if key == "city":
        return _city_clause(user_id, value)
    if key == "priority":
        return _priority_clause(value)
    if key == "ats":
        return _ats_clause(value)
    if key == "verify":
        return _has_contact(Contact.verify_status == _VERIFY_WORDS[fold(value)])
    flag = bool(_bool_word(value))
    if key == "enabled":
        return Company.is_enabled.is_(flag)
    positive = _replied_clause() if key == "replied" else _has_contact()
    return positive if flag else not_(positive)


def _order(params: ListParams) -> list[Any]:
    descending = params.direction == "desc"
    if params.sort == "contacts":
        column: Any = (
            select(func.count())
            .select_from(Contact)
            .where(Contact.company_id == Company.id)
            .correlate(Company)
            .scalar_subquery()
        )
    else:
        column = {
            "name": Company.name_norm,
            "priority": Company.priority,
            "city": Company.city,
            "created": Company.created_at,
        }[params.sort]
    primary = column.desc() if descending else column.asc()
    return [primary, Company.name_norm.asc(), Company.id.asc()]


def filtered_query(user_id: int, params: ListParams) -> Select[tuple[Company]]:
    """Süzülmüş ve sıralanmış şirket sorgusu (ilişki yüklemesi ve sayfalama çağıranda)."""
    stmt = owned(Company, user_id)
    for condition in params.conditions:
        clause = _clause(user_id, condition)
        stmt = stmt.where(not_(clause) if condition.negate else clause)
    return stmt.order_by(*_order(params))


def list_query(user_id: int, params: ListParams) -> Select[tuple[Company]]:
    """Liste sayfasının sorgusu: etiketler tek ek sorguyla yüklenir."""
    return filtered_query(user_id, params).options(selectinload(Company.tags))

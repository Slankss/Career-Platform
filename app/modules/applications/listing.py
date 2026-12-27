"""Başvuru listesi: süzgeç sözdizimi, liste sorgusu, pano sütunları, CSV dökümü ve kayıtlı süzgeçler.

Süzgeç sözdizimi (arama kutusu): `aşama:mülakat kanal:ilan şirket:acme sonra:2026-01-01 önce:2026-03-31
arşiv:evet adım:var -staj uzman`. Anahtarlar Türkçe karakterli ya da karaktersiz yazılabilir.
"""

from __future__ import annotations

import csv
import io
import shlex
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date
from typing import Any
from urllib.parse import parse_qsl, urlencode

from sqlalchemy import Select, and_, func, or_, select
from sqlalchemy.orm import selectinload

from app.core import prefs
from app.core.enums import (
    APPLICATION_PIPELINE,
    APPLICATION_SIDE_STAGES,
    STATUS_META,
    ApplicationChannel,
    ApplicationStage,
    status_meta,
)
from app.core.errors import DomainError
from app.core.tenancy import owned, to_id
from app.core.text import fold, formula_safe, normalize_ws
from app.core.timeutil import day_bounds, format_dt, parse_day
from app.extensions import db
from app.models.application import Application
from app.models.company import Company

BOARD_COLUMN_LIMIT = 40
CSV_ROW_LIMIT = 5000
SAVED_FILTERS_KEY = "applications.saved_filters"
SAVED_FILTERS_MAX = 20
#: Adres çubuğunda taşınan (ve kayıtlı süzgeçte saklanan) süzgeç parametreleri.
FILTER_PARAMS: tuple[str, ...] = (
    "q",
    "stage",
    "channel",
    "company",
    "company_id",
    "date_from",
    "date_to",
    "archived",
    "next_action",
    "sort",
)
BOARD_STAGES: tuple[ApplicationStage, ...] = (*APPLICATION_PIPELINE, *APPLICATION_SIDE_STAGES)

_KEYS: dict[str, str] = {
    "asama": "stage",
    "stage": "stage",
    "durum": "stage",
    "kanal": "channel",
    "channel": "channel",
    "sirket": "company",
    "company": "company",
    "sonra": "date_from",
    "after": "date_from",
    "once": "date_to",
    "before": "date_to",
    "arsiv": "archived",
    "archived": "archived",
    "adim": "next_action",
    "next": "next_action",
}
_YES = frozenset({"evet", "var", "yes", "1", "only", "yalniz"})
_NO = frozenset({"hayir", "yok", "no", "0"})
_ALL = frozenset({"hepsi", "tumu", "all"})
SORTS: tuple[str, ...] = ("recent", "oldest", "applied", "title", "action")


@dataclass(frozen=True, slots=True)
class Filters:
    """Ayrıştırılmış süzgeç. `archived`: no | only | all; `next_action`: "" | yes | no."""

    terms: tuple[str, ...] = ()
    exclude: tuple[str, ...] = ()
    stages: tuple[ApplicationStage, ...] = ()
    channels: tuple[ApplicationChannel, ...] = ()
    companies: tuple[str, ...] = ()
    company_id: int | None = None
    date_from: date | None = None
    date_to: date | None = None
    archived: str = "no"
    next_action: str = ""
    sort: str = "recent"
    #: Anlaşılamayan parçalar (kullanıcıya uyarı olarak gösterilir).
    problems: tuple[str, ...] = field(default=())

    @property
    def is_active(self) -> bool:
        return bool(
            self.terms
            or self.exclude
            or self.stages
            or self.channels
            or self.companies
            or self.company_id
            or self.date_from
            or self.date_to
            or self.next_action
            or self.archived != "no"
        )


def _compact(value: str) -> str:
    return fold(value).replace(" ", "").replace("-", "").replace("_", "")


def _match_status(kind: str, enum_cls: type[Any], raw: str) -> Any | None:
    """Etiket ya da değerle eşleşen enum üyesi: `mülakat`, `yanit-yok`, `interview`, `ön` (önek)."""
    wanted = _compact(raw)
    if not wanted:
        return None
    candidates = [(member, _compact(STATUS_META[(kind, member.value)].label)) for member in enum_cls]
    for member, label in candidates:
        if wanted in (label, _compact(member.value)):
            return member
    prefixed = [member for member, label in candidates if label.startswith(wanted)]
    return prefixed[0] if len(prefixed) == 1 else None


def _tokens(query: str) -> list[str]:
    try:
        return shlex.split(query)
    except ValueError:
        # Kapanmamış tırnak: sözdizimi hatası yerine düz sözcüklere düş.
        return query.replace('"', " ").replace("'", " ").split()


class _Builder:
    """Ayrıştırma sırasında biriken değerler (sorgu metni ile form parametreleri aynı yoldan geçer)."""

    def __init__(self) -> None:
        self.values: dict[str, Any] = {
            "terms": [],
            "exclude": [],
            "stages": [],
            "channels": [],
            "companies": [],
            "problems": [],
        }

    def add(self, key: str, raw: str, *, shown: str | None = None) -> None:
        shown = shown or f"{key}:{raw}"
        handler = getattr(self, f"_{key}")
        if not raw.strip() or not handler(raw.strip()):
            self.values["problems"].append(shown)

    def _append_unique(self, name: str, item: Any) -> None:
        if item not in self.values[name]:
            self.values[name].append(item)

    def _stage(self, raw: str) -> bool:
        return self._statuses("stages", "application_stage", ApplicationStage, raw)

    def _channel(self, raw: str) -> bool:
        return self._statuses("channels", "channel", ApplicationChannel, raw)

    def _statuses(self, name: str, kind: str, enum_cls: type[Any], raw: str) -> bool:
        ok = True
        for part in raw.split(","):
            member = _match_status(kind, enum_cls, part)
            if member is None:
                ok = False
            else:
                self._append_unique(name, member)
        return ok

    def _company(self, raw: str) -> bool:
        self._append_unique("companies", fold(raw))
        return True

    def _date_from(self, raw: str) -> bool:
        self.values["date_from"] = parse_day(raw)
        return self.values["date_from"] is not None

    def _date_to(self, raw: str) -> bool:
        self.values["date_to"] = parse_day(raw)
        return self.values["date_to"] is not None

    def _archived(self, raw: str) -> bool:
        value = fold(raw)
        mapped = "only" if value in _YES else "no" if value in _NO else "all" if value in _ALL else None
        if mapped is None:
            return False
        self.values["archived"] = mapped
        return True

    def _next_action(self, raw: str) -> bool:
        value = fold(raw)
        mapped = "yes" if value in _YES else "no" if value in _NO else None
        if mapped is None:
            return False
        self.values["next_action"] = mapped
        return True


def parse_filters(query: str | None, args: Mapping[str, Any] | None = None) -> Filters:
    """Arama kutusundaki sözdizimini ve form parametrelerini tek süzgeçte birleştirir."""
    builder = _Builder()
    for token in _tokens(normalize_ws(query)):
        key, sep, value = token.partition(":")
        mapped = _KEYS.get(fold(key)) if sep else None
        if mapped is not None:
            builder.add(mapped, value, shown=token)
        elif token.startswith("-") and len(token) > 1:
            builder.values["exclude"].append(fold(token[1:]))
        elif fold(token):
            builder.values["terms"].append(fold(token))
    args = args or {}
    for name in ("stage", "channel", "company", "date_from", "date_to", "archived", "next_action"):
        raw = str(args.get(name) or "").strip()
        if raw:
            builder.add(name, raw)
    values = builder.values
    sort = str(args.get("sort") or "recent")
    return Filters(
        terms=tuple(values["terms"]),
        exclude=tuple(values["exclude"]),
        stages=tuple(values["stages"]),
        channels=tuple(values["channels"]),
        companies=tuple(values["companies"]),
        # Aralık dışı kimlik (SQLite tamsayısına sığmayan) süzgeç yokmuş gibi ele alınır.
        company_id=to_id(args.get("company_id")),
        date_from=values.get("date_from"),
        date_to=values.get("date_to"),
        archived=values.get("archived", "no"),
        next_action=values.get("next_action", ""),
        sort=sort if sort in SORTS else "recent",
        problems=tuple(values["problems"]),
    )


def _linked_company_match(user_id: int, term: str) -> Any:
    """Bağlı şirketin adı `term` içeriyor mu?

    Şirketsiz satırda `NULL IN (...)` sonucu NULL olur ve `-sözcük` (NOT) süzgeci satırı yanlışlıkla
    düşürür; bu yüzden NULL açıkça "eşleşmedi" sayılır.
    """
    company_ids = select(Company.id).where(
        Company.user_id == user_id, Company.name_norm.contains(term, autoescape=True)
    )
    return and_(Application.company_id.is_not(None), Application.company_id.in_(company_ids))


def _text_match(user_id: int, term: str) -> Any:
    """Unvanda ya da şirket adında (bağlı şirket ya da düz metin) geçen sözcük."""
    return or_(
        Application.title_norm.contains(term, autoescape=True),
        Application.company_name_norm.contains(term, autoescape=True),
        _linked_company_match(user_id, term),
    )


def _company_match(user_id: int, name: str) -> Any:
    return or_(
        Application.company_name_norm.contains(name, autoescape=True),
        _linked_company_match(user_id, name),
    )


def apply_filters(
    stmt: Select[Any], user_id: int, filters: Filters, tz: str | None = None, *, ignore_archived: bool = False
) -> Select[Any]:
    """Süzgeci sorguya uygular. Tarih aralığı başvuru tarihine, yoksa kayıt tarihine bakar."""
    for term in filters.terms:
        stmt = stmt.where(_text_match(user_id, term))
    for term in filters.exclude:
        stmt = stmt.where(~_text_match(user_id, term))
    for name in filters.companies:
        stmt = stmt.where(_company_match(user_id, name))
    if filters.stages:
        stmt = stmt.where(Application.stage.in_(filters.stages))
    if filters.channels:
        stmt = stmt.where(Application.channel.in_(filters.channels))
    if filters.company_id is not None:
        stmt = stmt.where(Application.company_id == filters.company_id)
    moment = func.coalesce(Application.applied_at, Application.created_at)
    if filters.date_from is not None:
        stmt = stmt.where(moment >= day_bounds(filters.date_from, tz)[0])
    if filters.date_to is not None:
        stmt = stmt.where(moment < day_bounds(filters.date_to, tz)[1])
    if filters.next_action == "yes":
        stmt = stmt.where(or_(Application.next_action != "", Application.next_action_at.is_not(None)))
    elif filters.next_action == "no":
        stmt = stmt.where(Application.next_action == "", Application.next_action_at.is_(None))
    if not ignore_archived:
        if filters.archived == "no":
            stmt = stmt.where(Application.archived_at.is_(None))
        elif filters.archived == "only":
            stmt = stmt.where(Application.archived_at.is_not(None))
    return stmt


_ORDER: dict[str, tuple[Any, ...]] = {
    "recent": (Application.stage_changed_at.desc(), Application.id.desc()),
    "oldest": (Application.stage_changed_at.asc(), Application.id.asc()),
    "applied": (Application.applied_at.desc().nulls_last(), Application.id.desc()),
    "title": (Application.title_norm.asc(), Application.id.asc()),
    "action": (Application.next_action_at.asc().nulls_last(), Application.id.desc()),
}


def list_query(user_id: int, filters: Filters, tz: str | None = None) -> Select[Any]:
    stmt = owned(Application, user_id).options(selectinload(Application.company))
    return apply_filters(stmt, user_id, filters, tz).order_by(*_ORDER[filters.sort])


# --- Pano -----------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class BoardColumn:
    stage: ApplicationStage
    label: str
    total: int
    applications: list[Application]

    @property
    def hidden_count(self) -> int:
        return max(0, self.total - len(self.applications))


def board(
    user_id: int, filters: Filters, tz: str | None = None, limit: int = BOARD_COLUMN_LIMIT
) -> list[BoardColumn]:
    """Aşama sütunları: arşivlenmemiş başvurular, sütunda en son hareket edenler başta (en çok `limit`)."""
    base = apply_filters(owned(Application, user_id), user_id, filters, tz, ignore_archived=True).where(
        Application.archived_at.is_(None)
    )
    counted = base.with_only_columns(Application.stage, func.count()).group_by(Application.stage)
    totals = {ApplicationStage(stage): int(count) for stage, count in db.session.execute(counted)}
    columns = []
    for stage in BOARD_STAGES:
        rows: list[Application] = []
        if totals.get(stage):
            rows = list(
                db.session.scalars(
                    base.where(Application.stage == stage)
                    .options(selectinload(Application.company))
                    .order_by(Application.stage_changed_at.desc(), Application.id.desc())
                    .limit(limit)
                )
            )
        label = status_meta("application_stage", stage).label
        columns.append(BoardColumn(stage=stage, label=label, total=totals.get(stage, 0), applications=rows))
    return columns


# --- CSV ------------------------------------------------------------------------------------------

CSV_HEADERS: tuple[str, ...] = (
    "Unvan",
    "Şirket",
    "Aşama",
    "Kanal",
    "Başvuru tarihi",
    "Son aşama değişimi",
    "Sonraki adım",
    "Sonraki adım tarihi",
    "Konum",
    "Ücret notu",
    "Tavsiye eden",
    "Kaynak bağlantısı",
    "Notlar",
    "Arşivlendi",
)


def _csv_cell(value: Any) -> str:
    """Formül enjeksiyonuna karşı korunmuş hücre metni (ortak kural: `core.text.formula_safe`)."""
    return formula_safe("" if value is None else str(value))


def csv_rows(applications: Iterable[Application], tz: str | None = None) -> Iterable[list[str]]:
    for application in applications:
        yield [
            _csv_cell(value)
            for value in (
                application.title,
                application.company_label,
                status_meta("application_stage", application.stage).label,
                status_meta("channel", application.channel).label,
                format_dt(application.applied_at, tz, "date"),
                format_dt(application.stage_changed_at, tz, "datetime"),
                application.next_action,
                format_dt(application.next_action_at, tz, "date"),
                application.location,
                application.salary_note,
                application.referrer,
                application.source_url or "",
                application.notes,
                "Evet" if application.is_archived else "Hayır",
            )
        ]


def export_csv(user_id: int, filters: Filters, tz: str | None = None) -> bytes:
    """Süzgece uyan başvuruların CSV dökümü (UTF-8, BOM'lu; en çok `CSV_ROW_LIMIT` satır)."""
    rows = db.session.scalars(list_query(user_id, filters, tz).limit(CSV_ROW_LIMIT))
    buffer = io.StringIO()
    writer = csv.writer(buffer, delimiter=";", quoting=csv.QUOTE_MINIMAL, lineterminator="\r\n")
    writer.writerow(CSV_HEADERS)
    writer.writerows(csv_rows(rows, tz))
    return ("\ufeff" + buffer.getvalue()).encode("utf-8")


# --- Kayıtlı süzgeçler ----------------------------------------------------------------------------


def clean_filter_query(raw: str | None) -> str:
    """Kayıtlı süzgecin sorgu dizgesi: yalnız bilinen parametreler, boş olmayan değerlerle."""
    pairs = [
        (key, value.strip()[:300])
        for key, value in parse_qsl(str(raw or "").lstrip("?"), keep_blank_values=False)
        if key in FILTER_PARAMS and value.strip()
    ]
    return urlencode(pairs)


def saved_filters(user_id: int) -> list[dict[str, str]]:
    raw = prefs.get_pref(user_id, SAVED_FILTERS_KEY, [])
    if not isinstance(raw, list):
        return []
    return [
        {"name": str(item["name"]), "query": str(item["query"])}
        for item in raw
        if isinstance(item, dict) and item.get("name") and item.get("query")
    ]


def save_filter(user_id: int, name: str, query: str) -> list[dict[str, str]]:
    name = normalize_ws(name)[:60]
    cleaned = clean_filter_query(query)
    if not name:
        raise DomainError("Süzgece bir ad verin.", code="filter_name")
    if not cleaned:
        raise DomainError("Kaydedilecek bir süzgeç yok; önce listeyi süzün.", code="filter_empty")
    current = [item for item in saved_filters(user_id) if fold(item["name"]) != fold(name)]
    if len(current) >= SAVED_FILTERS_MAX:
        raise DomainError(f"En çok {SAVED_FILTERS_MAX} süzgeç kaydedilebilir.", code="filter_limit")
    current.append({"name": name, "query": cleaned})
    prefs.set_pref(user_id, SAVED_FILTERS_KEY, current)
    return current


def delete_filter(user_id: int, index: int) -> list[dict[str, str]]:
    current = saved_filters(user_id)
    if not 0 <= index < len(current):
        raise DomainError("Süzgeç bulunamadı.", code="filter_missing", status_code=404)
    del current[index]
    prefs.set_pref(user_id, SAVED_FILTERS_KEY, current)
    return current

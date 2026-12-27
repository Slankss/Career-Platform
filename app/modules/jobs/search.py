"""İlan araması: süzgeç sözdizimi (`konum:istanbul uzaktan:evet beceri:excel -stajyer`) ve sorgu kurulumu.

Arama kutusundaki belirteçler ile görsel süzgeçler (açılır listeler) aynı `Condition` listesine iner;
tek yerden SQL'e çevrilir ve etkin süzgeçler çip olarak gösterilir. Açıklama metni araması için
SQLite FTS5 dizini ilk aramada kurulur; FTS5 yoksa `LIKE` ile sürer.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import timedelta
from enum import StrEnum
from typing import Any

from flask import current_app
from sqlalchemy import (
    ColumnElement,
    Select,
    and_,
    bindparam,
    exists,
    false,
    func,
    not_,
    or_,
    select,
    text,
)
from sqlalchemy.exc import DatabaseError
from sqlalchemy.orm import aliased

from app.core import skills as skill_dictionary
from app.core.enums import (
    STATUS_META,
    EmploymentType,
    JobStatus,
    SavedJobState,
    Seniority,
    TrEligible,
    WorkplaceType,
)
from app.core.tenancy import visible
from app.core.text import fold, normalize_ws
from app.core.timeutil import utcnow
from app.extensions import db
from app.integrations.job_sources import normalize
from app.models import Company
from app.models.job import JobPosting, SavedJob

#: Katlanmış anahtar sözcük -> süzgeç türü.
FILTER_KEYS: dict[str, str] = {
    "unvan": "title", "baslik": "title", "title": "title",
    "sirket": "company", "firma": "company", "kurum": "company", "company": "company",
    "konum": "location", "sehir": "location", "il": "location", "location": "location", "city": "location",
    "ulke": "country", "country": "country",
    "uzaktan": "remote", "remote": "remote",
    "calisma": "workplace", "workplace": "workplace",
    "tr": "tr", "turkiye": "tr",
    "kidem": "seniority", "seviye": "seniority", "seniority": "seniority",
    "tur": "employment", "employment": "employment",
    "kaynak": "source", "source": "source",
    "son": "days", "gun": "days", "days": "days",
    "maas": "salary", "salary": "salary",
    "beceri": "skill", "skill": "skill",
    "durum": "status", "status": "status",
}  # fmt: skip

#: Süzgeç türü -> çipte ve ipucunda gösterilen Türkçe anahtar.
KEY_LABELS: dict[str, str] = {
    "title": "unvan", "company": "şirket", "location": "konum", "country": "ülke", "remote": "uzaktan",
    "workplace": "çalışma", "tr": "tr", "seniority": "kıdem", "employment": "tür", "source": "kaynak",
    "days": "son", "salary": "maaş", "skill": "beceri", "status": "durum",
}  # fmt: skip

SYNTAX_HINT = (
    "unvan:uzman konum:istanbul uzaktan:evet tr:evet kıdem:kıdemli beceri:excel son:7 maaş:var -stajyer"
)

SORTS: dict[str, str] = {"date": "En yeni", "match": "Profilime uygunluk"}
#: Görsel süzgeçlerin sorgu parametreleri (sayfa bağlantılarında ve kayıtlı aramada korunur).
FILTER_ARGS: tuple[str, ...] = (
    "workplace", "tr", "seniority", "employment", "source", "days", "salary", "country", "status",
)  # fmt: skip
DAY_CHOICES: tuple[int, ...] = (1, 3, 7, 14, 30)
MAX_DAYS = 365
MAX_QUERY_CHARS = 300

_TRUE_WORDS = frozenset({"var", "evet", "1", "true", "yes", "acik"})
_FALSE_WORDS = frozenset({"yok", "hayir", "0", "false", "no"})
_STATUS_WORDS: dict[str, str] = {
    "acik": "open", "open": "open", "kapali": "closed", "kapandi": "closed", "closed": "closed",
    "hepsi": "all", "tumu": "all", "all": "all",
}  # fmt: skip
_EXTRA_WORDS: dict[str, dict[str, str]] = {
    "workplace": {"ofis": "onsite", "ofisten": "onsite", "yerinde": "onsite", "evden": "remote"},
    "seniority": {"yeni": "junior", "orta": "mid", "lider": "lead", "ustduzey": "executive"},
    "employment": {"tam": "full_time", "yari": "part_time", "staj": "internship", "sozlesme": "contract"},
}
_ENUMS: dict[str, tuple[str, type[StrEnum]]] = {
    "workplace": ("workplace", WorkplaceType),
    "seniority": ("seniority", Seniority),
    "employment": ("employment_type", EmploymentType),
}

_TOKEN_RE = re.compile(r'(?P<neg>-)?(?:(?P<key>[^\s:"]+):)?(?:"(?P<quoted>[^"]*)"|(?P<bare>\S+))')
_WORD_RE = re.compile(r"[a-z0-9]+")

FTS_TABLE = "job_postings_fts"
#: FTS belirteçleyicisi aksanları atar ama "ı/İ" harflerini "i" yapmaz; dizine yazarken biz çeviririz.
_FTS_FOLD = "replace(replace({column}, 'ı', 'i'), 'İ', 'i')"
# S608: aşağıdaki SQL yalnız modül sabitlerinden kurulur; kullanıcı girdisi bağlı parametreyle geçer.
_FTS_DDL: tuple[str, ...] = (
    f"CREATE VIRTUAL TABLE IF NOT EXISTS {FTS_TABLE} USING fts5("
    "description_text, content='job_postings', content_rowid='id', "
    "tokenize='unicode61 remove_diacritics 2')",
    f"CREATE TRIGGER IF NOT EXISTS {FTS_TABLE}_ai AFTER INSERT ON job_postings BEGIN "  # noqa: S608
    f"INSERT INTO {FTS_TABLE}(rowid, description_text) "
    f"VALUES (new.id, {_FTS_FOLD.format(column='new.description_text')}); END",
    f"CREATE TRIGGER IF NOT EXISTS {FTS_TABLE}_ad AFTER DELETE ON job_postings BEGIN "  # noqa: S608
    f"INSERT INTO {FTS_TABLE}({FTS_TABLE}, rowid, description_text) "
    f"VALUES ('delete', old.id, {_FTS_FOLD.format(column='old.description_text')}); END",
    f"CREATE TRIGGER IF NOT EXISTS {FTS_TABLE}_au AFTER UPDATE OF description_text ON job_postings BEGIN "  # noqa: S608
    f"INSERT INTO {FTS_TABLE}({FTS_TABLE}, rowid, description_text) "
    f"VALUES ('delete', old.id, {_FTS_FOLD.format(column='old.description_text')}); "
    f"INSERT INTO {FTS_TABLE}(rowid, description_text) "
    f"VALUES (new.id, {_FTS_FOLD.format(column='new.description_text')}); END",
)
_FTS_BACKFILL = (
    f"INSERT INTO {FTS_TABLE}(rowid, description_text) "  # noqa: S608
    f"SELECT id, {_FTS_FOLD.format(column='description_text')} FROM job_postings"
)


# --- Sözcük eşlemeleri ------------------------------------------------------------------------------


def _squash(value: str) -> str:
    return fold(value).replace(" ", "").replace("_", "").replace("-", "")


def _word_map(key: str) -> dict[str, str]:
    """Bir enum süzgeci için kabul edilen sözcükler: enum değeri, Türkçe etiketi ve kısa adlar."""
    kind, enum_cls = _ENUMS[key]
    words: dict[str, str] = dict(_EXTRA_WORDS.get(key, {}))
    for member in enum_cls:
        words[_squash(member.value)] = member.value
        meta = STATUS_META.get((kind, member.value))
        if meta is not None:
            words[_squash(meta.label)] = member.value
    return words


_WORDS: dict[str, dict[str, str]] = {key: _word_map(key) for key in _ENUMS}


def _bool_word(value: str) -> bool | None:
    word = fold(value)
    if word in _TRUE_WORDS:
        return True
    if word in _FALSE_WORDS:
        return False
    return None


def _days(value: str) -> int | None:
    digits = value.strip().lower().removesuffix("g").removesuffix("gun")
    if not digits.isascii() or not digits.isdigit() or len(digits) > 3:
        return None
    number = int(digits)
    return number if 1 <= number <= MAX_DAYS else None


def _country(value: str) -> str | None:
    code = value.strip().upper()
    if len(code) == 2 and code.isascii() and code.isalpha():
        return code
    return normalize.country_code(value)


def canonical_value(key: str, value: str) -> str | None:
    """Süzgeç değerini saklanan biçime çevirir; anlaşılmıyorsa None."""
    value = normalize_ws(value)
    if not value:
        return None
    if key in _WORDS:
        return _WORDS[key].get(_squash(value))
    if key in ("remote", "tr", "salary"):
        flag = _bool_word(value)
        return None if flag is None else ("evet" if flag else "hayır")
    if key == "days":
        days = _days(value)
        return None if days is None else str(days)
    if key == "country":
        return _country(value)
    if key == "status":
        return _STATUS_WORDS.get(fold(value))
    return value


# --- Parametreler -----------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Condition:
    """Tek bir süzgeç. `key`: KEY_LABELS türlerinden biri ya da `"text"`."""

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
    #: Anlaşılamayan belirteçler; arayüz uyarı olarak gösterir.
    invalid: list[str] = field(default_factory=list)
    sort: str = "date"
    #: Açılır listelerin seçili değerleri (şablon için).
    selected: dict[str, str] = field(default_factory=dict)

    @property
    def is_filtered(self) -> bool:
        return bool(self.conditions)

    def has(self, key: str) -> bool:
        return any(condition.key == key for condition in self.conditions)

    def args(self) -> dict[str, str]:
        """Bağlantılarda ve kayıtlı aramada korunacak parametreler."""
        kept = dict(self.selected)
        if self.q:
            kept["q"] = self.q
        if self.sort != "date":
            kept["sort"] = self.sort
        return kept


def parse_query(query: str | None) -> tuple[list[Condition], list[str]]:
    """Arama metnini süzgeçlere ayırır. Tanınmayan `anahtar:değer` düz metin sayılır (ör. bir URL)."""
    conditions: list[Condition] = []
    invalid: list[str] = []
    for match in _TOKEN_RE.finditer(normalize_ws(query)[:MAX_QUERY_CHARS]):
        raw_key = match.group("key")
        value = match.group("quoted") if match.group("quoted") is not None else match.group("bare")
        negate = bool(match.group("neg"))
        key = FILTER_KEYS.get(fold(raw_key)) if raw_key else None
        if key is None:
            term = normalize_ws(f"{raw_key}:{value}" if raw_key else value)
            if term and term != "-":
                conditions.append(Condition("text", term, negate))
            continue
        clean = canonical_value(key, value or "")
        if clean is None:
            invalid.append(match.group(0))
            continue
        conditions.append(Condition(key, clean, negate))
    return conditions, invalid


def _selected_condition(key: str, raw: str) -> Condition | None:
    """Açılır listeden gelen değer -> süzgeç. Onay kutuları (`tr`, `salary`) yalnız "evet" üretir."""
    if key in ("tr", "salary"):
        return Condition(key, "evet") if _bool_word(raw) else None
    clean = canonical_value(key, raw)
    return Condition(key, clean) if clean is not None else None


def parse_params(args: Mapping[str, Any]) -> ListParams:
    """İstek parametrelerinden (ya da kayıtlı aramanın süzgeçlerinden) liste parametreleri."""
    q = normalize_ws(str(args.get("q") or ""))[:MAX_QUERY_CHARS]
    conditions, invalid = parse_query(q)
    params = ListParams(q=q, conditions=conditions, invalid=invalid)
    for key in FILTER_ARGS:
        raw = normalize_ws(str(args.get(key) or ""))
        if not raw:
            continue
        condition = _selected_condition(key, raw)
        if condition is None:
            continue
        params.selected[key] = raw
        if condition not in params.conditions:
            params.conditions.append(condition)
    sort = str(args.get("sort") or "")
    params.sort = sort if sort in SORTS else "date"
    return params


# --- FTS dizini -------------------------------------------------------------------------------------


def _create_fts() -> bool:
    """Dizini ve tetikleyicileri kurar; tablo yeni oluştuysa var olan ilanları dizine alır."""
    try:
        existed = db.session.scalar(
            text("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = :name"), {"name": FTS_TABLE}
        )
        for statement in _FTS_DDL:
            db.session.execute(text(statement))
        if not existed:
            db.session.execute(text(_FTS_BACKFILL))
        db.session.commit()
    except DatabaseError:
        # FTS5 derlenmemiş bir SQLite: açıklama araması LIKE ile sürer.
        db.session.rollback()
        current_app.logger.warning("FTS5 kullanılamıyor; ilan açıklaması araması LIKE ile yapılacak.")
        return False
    return True


def fts_ready() -> bool:
    """Açıklama dizini kullanılabilir mi? İlk çağrıda kurulur (süreç başına bir kez denenir)."""
    state = current_app.extensions.setdefault("jobs_fts", {})
    if "ready" not in state:
        state["ready"] = _create_fts()
    return bool(state["ready"])


def fts_expression(term: str) -> str | None:
    """Kullanıcı metninden güvenli FTS5 ifadesi: tek sözcük önek, birden çok sözcük öbek araması."""
    words = _WORD_RE.findall(fold(term))
    if not words or max(len(word) for word in words) < 2:
        return None
    if len(words) == 1:
        return f'"{words[0]}"*'
    return '"' + " ".join(words) + '"'


def _description_match(term: str, index: int) -> ColumnElement[bool]:
    expression = fts_expression(term) if fts_ready() else None
    if expression is None:
        folded = fold(term)
        return or_(
            JobPosting.description_text.contains(term, autoescape=True),
            JobPosting.description_text.contains(folded, autoescape=True),
        )
    name = f"fts_{index}"
    clause = text(
        f"(job_postings.id IN (SELECT rowid FROM {FTS_TABLE} WHERE {FTS_TABLE} MATCH :{name}))"  # noqa: S608
    ).bindparams(bindparam(name, expression))
    return clause  # type: ignore[return-value]


# --- SQL --------------------------------------------------------------------------------------------


def _title_like(value: str) -> ColumnElement[bool]:
    """Unvan araması: `title_norm` kaynağa göre iki biçimde dolabildiği için ikisi de denenir."""
    variants = {v for v in (fold(value), normalize.normalize_title(value)) if v}
    return or_(*(JobPosting.title_norm.contains(v, autoescape=True) for v in variants))


def _skill_condition(value: str, index: int) -> ColumnElement[bool]:
    name = skill_dictionary.canonical(value)
    if name is None:
        # Sözlükte olmayan beceri: ilanın metninde aranır (her meslek için çalışsın diye).
        return _text_condition(value, index)
    item = func.json_each(JobPosting.skills).table_valued("value").alias(f"skill_{index}")
    return exists(select(1).select_from(item).where(item.c.value == name))


def _text_condition(value: str, index: int) -> ColumnElement[bool]:
    folded = fold(value)
    return or_(
        _title_like(value),
        JobPosting.company_name_norm.contains(folded, autoescape=True),
        _description_match(value, index),
    )


def _flag(column_true: ColumnElement[bool], value: str) -> ColumnElement[bool]:
    return column_true if value == "evet" else not_(column_true)


def _condition_sql(condition: Condition, index: int) -> ColumnElement[bool] | None:
    key, value = condition.key, condition.value
    if key == "text":
        return _text_condition(value, index)
    if key == "title":
        return _title_like(value)
    if key == "company":
        return JobPosting.company_name_norm.contains(fold(value), autoescape=True)
    if key == "location":
        return JobPosting.location_norm.contains(fold(value), autoescape=True)
    if key == "country":
        return JobPosting.country == value
    if key == "remote":
        return _flag(JobPosting.workplace_type == WorkplaceType.REMOTE, value)
    if key == "workplace":
        return JobPosting.workplace_type == WorkplaceType(value)
    if key == "tr":
        return _flag(JobPosting.tr_eligible == TrEligible.YES, value)
    if key == "seniority":
        return JobPosting.seniority == Seniority(value)
    if key == "employment":
        return JobPosting.employment_type == EmploymentType(value)
    if key == "source":
        return JobPosting.source == fold(value).replace(" ", "_")
    if key == "days":
        cutoff = utcnow() - timedelta(days=int(value))
        return func.coalesce(JobPosting.posted_at, JobPosting.first_seen_at) >= cutoff
    if key == "salary":
        return _flag(or_(JobPosting.salary_min.is_not(None), JobPosting.salary_max.is_not(None)), value)
    if key == "skill":
        return _skill_condition(value, index)
    return None


def _status_filter(params: ListParams) -> ColumnElement[bool] | None:
    """Durum süzgeci verilmediyse yalnız açık ilanlar; `durum:hepsi` kapananları da gösterir."""
    wanted = next((c.value for c in params.conditions if c.key == "status" and not c.negate), "open")
    if wanted == "all":
        return None
    return JobPosting.status == JobStatus(wanted)


def hidden_exists(user_id: int) -> ColumnElement[bool]:
    return exists(
        select(1).where(
            SavedJob.user_id == user_id,
            SavedJob.job_id == JobPosting.id,
            SavedJob.state == SavedJobState.HIDDEN,
        )
    )


def duplicate_exists() -> ColumnElement[bool]:
    """Ortak katalogda aynı ilanın daha önce eklenmiş açık bir eşi var mı? (Listede grubun ilki kalır.)"""
    twin = aliased(JobPosting)
    return and_(
        JobPosting.owner_user_id.is_(None),
        JobPosting.dedupe_hash.is_not(None),
        exists(
            select(1).where(
                twin.dedupe_hash == JobPosting.dedupe_hash,
                twin.owner_user_id.is_(None),
                twin.status == JobStatus.OPEN,
                twin.id < JobPosting.id,
            )
        ),
    )


def company_condition(company: Company, user_id: int) -> ColumnElement[bool]:
    """Kullanıcının şirket kaydına ait ilanlar: bağlı özel ilanlar ve aynı adlı ortak ilanlar."""
    linked = and_(JobPosting.company_id == company.id, JobPosting.owner_user_id == user_id)
    if not company.name_norm:
        return linked
    return or_(linked, JobPosting.company_name_norm == company.name_norm)


def _negated(clause: ColumnElement[bool]) -> ColumnElement[bool]:
    """`-süzgeç`: değeri bilinmeyen (NULL) ilanlar da kalır; SQL'de `NOT (NULL = x)` satırı düşürürdü."""
    return not_(func.coalesce(clause, false()))


def apply_conditions(stmt: Select[Any], params: ListParams, index_base: int = 0) -> Select[Any]:
    """Süzgeçleri sorguya ekler.

    `index_base`: birden çok arama tek SQL ifadesinde birleştirilirken (kayıtlı aramaların toplu sayımı)
    adlandırılmış parametreler ve takma adlar çakışmasın diye her aramaya ayrı bir başlangıç verilir.
    """
    for index, condition in enumerate(params.conditions, start=index_base):
        clause = _condition_sql(condition, index)
        if clause is not None:
            stmt = stmt.where(_negated(clause) if condition.negate else clause)
    return stmt


def _wants_source(params: ListParams) -> bool:
    return any(condition.key == "source" and not condition.negate for condition in params.conditions)


def browse_query(
    user_id: int, params: ListParams, company: Company | None = None, *, index_base: int = 0
) -> Select[Any]:
    """Ortak katalog + kullanıcının özel ilanları + yayınlananlar; gizlenenler ve kopyalar hariç."""
    stmt = visible(JobPosting, user_id).where(not_(hidden_exists(user_id)))
    if not _wants_source(params):
        # Kaynağa göre süzerken kopya gizlenmez: grubun ilk kaydı başka kaynaktaysa liste boş kalırdı.
        stmt = stmt.where(not_(duplicate_exists()))
    status = _status_filter(params)
    if status is not None:
        stmt = stmt.where(status)
    if company is not None:
        stmt = stmt.where(company_condition(company, user_id))
    return apply_conditions(stmt, params, index_base)


def saved_query(user_id: int, params: ListParams, state: SavedJobState | None = None) -> Select[Any]:
    """Kullanıcının kaydettiği (ya da gizlediği) ilanlar; kapananlar da listelenir."""
    states = (state,) if state is not None else (SavedJobState.SAVED, SavedJobState.APPLIED)
    stmt = (
        visible(JobPosting, user_id)
        .join(SavedJob, and_(SavedJob.job_id == JobPosting.id, SavedJob.user_id == user_id))
        .where(SavedJob.state.in_(states))
    )
    return apply_conditions(stmt, params)


def mine_query(user_id: int, params: ListParams) -> Select[Any]:
    """Kullanıcının kendi eklediği özel ilanlar."""
    return apply_conditions(select(JobPosting).where(JobPosting.owner_user_id == user_id), params)


def newest_first(stmt: Select[Any]) -> Select[Any]:
    return stmt.order_by(
        func.coalesce(JobPosting.posted_at, JobPosting.first_seen_at).desc(), JobPosting.id.desc()
    )


def count(stmt: Select[Any]) -> int:
    return int(db.session.scalar(select(func.count()).select_from(stmt.order_by(None).subquery())) or 0)

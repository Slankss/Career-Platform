"""Yinelenen şirketleri bulma ve birleştirme.

Yineleme kimliğe göre aranır (aynı alan adı ya da aynı normalleştirilmiş ad), görünen ada göre değil.
Birleştirmede hiçbir kişi, not ya da geçmiş kaydı silinmez: hepsi hedef şirkete taşınır.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from sqlalchemy import Column, delete, func, or_, select, update
from sqlalchemy.orm import selectinload

from app.core.errors import DomainError
from app.core.tenancy import get_owned_or_404, owned, owned_ids
from app.core.text import fold
from app.extensions import db
from app.models import Company, CompanyNote, Contact

MAX_GROUPS = 50
MAX_MERGE = 20

_OWN_TABLES = frozenset({"companies", "contacts", "company_notes", "company_tags"})
_OWNER_COLUMNS = ("user_id", "owner_user_id")
_FILL_FIELDS = (
    "domain",
    "website",
    "careers_url",
    "city",
    "description",
    "ats_type",
    "ats_slug",
    "github_org",
)


@dataclass(frozen=True, slots=True)
class DuplicateGroup:
    #: "domain": aynı alan adı (kesin) · "name": aynı ad (farklı kurumlar olabilir)
    reason: str
    key: str
    companies: list[Company]

    @property
    def ids(self) -> list[int]:
        return [company.id for company in self.companies]


@dataclass(frozen=True, slots=True)
class MergeResult:
    company: Company
    merged: int
    contacts_moved: int


def _groups_for(user_id: int, column: Column, reason: str) -> list[DuplicateGroup]:
    keys = db.session.scalars(
        select(column)
        .where(Company.user_id == user_id, column.is_not(None), column != "")
        .group_by(column)
        .having(func.count() > 1)
        .order_by(column)
        .limit(MAX_GROUPS)
    ).all()
    if not keys:
        return []
    rows = db.session.scalars(
        owned(Company, user_id).where(column.in_(keys)).order_by(column, Company.id)
    ).all()
    grouped: dict[str, list[Company]] = {}
    for company in rows:
        grouped.setdefault(getattr(company, column.key), []).append(company)
    return [DuplicateGroup(reason, key, companies) for key, companies in grouped.items()]


def duplicate_groups(user_id: int) -> list[DuplicateGroup]:
    """Olası yinelenen şirket kümeleri: önce aynı alan adı, sonra aynı ad."""
    by_domain = _groups_for(user_id, Company.__table__.c.domain, "domain")
    covered = [set(group.ids) for group in by_domain]
    by_name = [
        group
        for group in _groups_for(user_id, Company.__table__.c.name_norm, "name")
        if not any(set(group.ids) <= ids for ids in covered)
    ]
    return (by_domain + by_name)[:MAX_GROUPS]


def duplicate_count(user_id: int) -> int:
    return len(duplicate_groups(user_id))


def merge_candidates(user_id: int, ids: Iterable[int]) -> list[Company]:
    """Birleştirme ekranı için seçilen şirketler (yalnız kullanıcının kayıtları)."""
    clean = owned_ids(Company, list(ids), user_id)
    if not clean:
        return []
    stmt = (
        owned(Company, user_id)
        .where(Company.id.in_(clean))
        .options(selectinload(Company.tags), selectinload(Company.contacts))
        .order_by(Company.id)
    )
    return list(db.session.scalars(stmt))


def _absorb(target: Company, source: Company) -> None:
    """Hedefin boş alanlarını kaynakla doldurur; hedefte dolu olan değer korunur."""
    for name in _FILL_FIELDS:
        if not getattr(target, name) and getattr(source, name):
            setattr(target, name, getattr(source, name))
    seen = {fold(str(item)) for item in target.tech_stack or []}
    extra = [item for item in source.tech_stack or [] if fold(str(item)) not in seen]
    if extra:
        target.tech_stack = [*(target.tech_stack or []), *extra]
    if source.notes.strip() and source.notes.strip() not in target.notes:
        target.notes = f"{target.notes.rstrip()}\n\n{source.notes.strip()}".strip()
    target.priority = max(target.priority, source.priority)
    for tag in source.tags:
        if tag not in target.tags:
            target.tags.append(tag)


def _repoint_references(user_id: int, source_ids: list[int], target_id: int) -> None:
    """Diğer modüllerin şirkete bakan yabancı anahtarlarını hedefe çevirir.

    Geçmiş (gönderimler, başvurular, ilanlar, hatırlatmalar) silinen kayıtla birlikte kopmasın diye
    yalnız `companies.id` sütununa bakan anahtar değiştirilir. Sahiplik sütunu olan tablolarda yalnız
    kullanıcının kendi satırları (ve sahipsiz ortak kayıtlar) taşınır: başka birinin satırı yanlışlıkla
    bu şirkete bakıyorsa hedefe bağlanmaz, şirket silinince bağlantısı boşalır.
    """
    for table in db.metadata.tables.values():
        if table.name in _OWN_TABLES:
            continue
        owner = next((table.columns[name] for name in _OWNER_COLUMNS if name in table.columns), None)
        for column in table.columns:
            if not any(key.column.table.name == "companies" for key in column.foreign_keys):
                continue
            stmt = update(table).where(column.in_(source_ids)).values({column.name: target_id})
            if owner is not None:
                # Sahibi boş satır ortak kayıttır (katalog ilanı); o da şirketle birlikte taşınır.
                stmt = stmt.where(or_(owner == user_id, owner.is_(None)))
            db.session.execute(stmt)


def merge_companies(user_id: int, target_id: int, source_ids: Iterable[int]) -> MergeResult:
    """Kaynak şirketleri hedefe katar: kişiler, notlar, etiketler ve geçmiş hedefe taşınır.

    Bilinen hoşgörü ("şirket başına tek doğrudan başvuru"): kaynak ve hedefin ikisinde de `cold_email`
    kanallı başvuru varsa birleştirmeden sonra hedefte iki kayıt kalır; başvurular modülünün tablosuna
    buradan yazılmaz, kayıtlar da kullanıcının geçmişi olduğu için silinmez. Bu zararsızdır:
    `applications.service.get_or_create_for_outreach` en eski kaydı döner ve üçüncüsünü açmaz, sonraki
    gönderim ve yanıt olayları o kayda yazılır (tests/modules/companies/test_integration.py bunu sabitler).
    """
    target = get_owned_or_404(Company, target_id, user_id)
    ids = [
        company_id for company_id in owned_ids(Company, list(source_ids), user_id) if company_id != target.id
    ]
    if not ids:
        raise DomainError("Birleştirmek için en az iki şirket seçin.", code="merge_too_few")
    if len(ids) >= MAX_MERGE:
        raise DomainError(
            f"Bir seferde en fazla {MAX_MERGE} şirket birleştirilebilir.", code="merge_too_many"
        )
    sources = db.session.scalars(
        owned(Company, user_id).where(Company.id.in_(ids)).options(selectinload(Company.tags))
    ).all()
    for source in sources:
        _absorb(target, source)
    db.session.flush()
    moved = db.session.execute(
        update(Contact)
        .where(Contact.user_id == user_id, Contact.company_id.in_(ids))
        .values(company_id=target.id)
    ).rowcount
    db.session.execute(
        update(CompanyNote)
        .where(CompanyNote.user_id == user_id, CompanyNote.company_id.in_(ids))
        .values(company_id=target.id)
    )
    _repoint_references(user_id, ids, target.id)
    db.session.execute(delete(Company).where(Company.user_id == user_id, Company.id.in_(ids)))
    db.session.commit()
    db.session.expire_all()
    return MergeResult(company=target, merged=len(ids), contacts_moved=int(moved or 0))

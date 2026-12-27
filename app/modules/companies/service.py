"""Şirketler iş kuralları: şirket, kişi (adres), etiket ve not işlemleri.

İşlevler `user_id` alır, `current_user`'a bakmaz. Şirketin kimliği görünen ad değil, `name_norm` ve
`domain` ikilisidir; adı olmayan kayıtlar tek bir kovada birleşmez.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import Select, delete, exists, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import selectinload

from app.core import prefs
from app.core.enums import JobStatus, TaskStatus, VerifyStatus, Visibility
from app.core.errors import DomainError
from app.core.search import LIKE_ESCAPE, fold_match, like_pattern
from app.core.tenancy import get_owned_or_404, owned, owned_ids, visible
from app.core.text import (
    derive_company_name,
    extract_domain,
    fold,
    is_free_mail,
    is_valid_email,
    normalize_company_name,
    normalize_email,
    normalize_website,
    normalize_ws,
    registrable_domain,
    tr_sort_key,
)
from app.core.timeutil import utcnow
from app.extensions import db
from app.models import (
    Application,
    Company,
    CompanyNote,
    Contact,
    JobPosting,
    MailTemplate,
    OutreachMessage,
    Tag,
    TaskRun,
)
from app.models.company import company_tags

PREFIX_PREF_KEY = "companies.address_prefixes"
DEFAULT_PREFIXES: tuple[str, ...] = ("info", "ik", "kariyer", "hr")
MAX_PREFIXES = 12
MAX_PRIORITY = 5
MAX_LIST_ITEMS = 40

#: Etiket renkleri: tasarım tokenı -> arayüzdeki adı.
TAG_COLORS: dict[str, str] = {
    "syn-gray": "Gri",
    "syn-blue": "Mavi",
    "syn-cyan": "Camgöbeği",
    "syn-green": "Yeşil",
    "syn-yellow": "Sarı",
    "syn-orange": "Turuncu",
    "syn-red": "Kırmızı",
    "syn-purple": "Mor",
}

#: Kişi kaynağı -> arayüzdeki adı.
CONTACT_SOURCES: dict[str, str] = {
    "manual": "Elle eklendi",
    "import": "İçe aktarıldı",
    "generated": "Üretildi",
    "gmail": "Gelen kutusundan",
    "clone": "Kopyalandı",
}

PRIORITY_LABELS: dict[int, str] = {
    0: "Yok",
    1: "Düşük",
    2: "Orta",
    3: "Yüksek",
    4: "Çok yüksek",
    5: "En yüksek",
}

# Alt alan adının kendisi ayrı bir kuruma ait olan barındırma hizmetleri; bunlarda tam ad korunur.
_SHARED_HOSTS: frozenset[str] = frozenset(
    {
        "github.io", "gitlab.io", "blogspot.com", "wordpress.com", "wixsite.com", "weebly.com",
        "web.app", "firebaseapp.com", "herokuapp.com", "netlify.app", "vercel.app", "pages.dev",
        "azurewebsites.net", "google.com", "notion.site", "webflow.io", "myshopify.com",
    }
)  # fmt: skip

_PREFIX_RE = re.compile(r"^[a-z0-9][a-z0-9._+-]{0,39}$")
_INDEX_RE = re.compile(r"^[0-9]{1,6}$")
_LIST_SPLIT_RE = re.compile(r"[,;\n]+")


# --- Girdi ve sonuç nesneleri ----------------------------------------------------------------------


@dataclass(slots=True)
class CompanyInput:
    """Şirket formundan ya da içe aktarmadan gelen alanlar."""

    name: str = ""
    website: str | None = None
    domain: str | None = None
    careers_url: str | None = None
    city: str | None = None
    description: str = ""
    tech_stack: list[str] = field(default_factory=list)
    notes: str = ""
    priority: int = 0
    is_enabled: bool = True
    tag_ids: list[int] = field(default_factory=list)


@dataclass(slots=True)
class CreateResult:
    company: Company
    added: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class RowInfo:
    """Liste satırı için sayılar (sayfadaki şirketler için tek seferde hesaplanır)."""

    contacts: int = 0
    invalid: int = 0
    sent: int = 0
    replied: bool = False


@dataclass(frozen=True, slots=True)
class CompanyCounts:
    contacts: int
    notes: int
    messages: int
    replies: int
    applications: int
    jobs: int


# --- Yardımcılar -----------------------------------------------------------------------------------


def clean_domain(value: str | None) -> str | None:
    """Adres, URL ya da alan adından kayıt edilebilir alan adı (`"https://ik.acme.com.tr/x"` -> `"acme.com.tr"`)."""  # noqa: E501
    host = extract_domain(value)
    if not host:
        return None
    base = registrable_domain(host)
    return host if base in _SHARED_HOSTS else (base or None)


def company_domain(value: str | None) -> str | None:
    """Şirket kimliği olarak kullanılabilecek alan adı; genel posta sağlayıcıları kimlik sayılmaz."""
    domain = clean_domain(value)
    if not domain or is_free_mail(domain):
        return None
    return domain


def parse_list(text: str | Iterable[str] | None, *, max_items: int = MAX_LIST_ITEMS) -> list[str]:
    """Virgül ya da satırla ayrılmış metni tekrarsız listeye çevirir (sıra korunur)."""
    parts = _LIST_SPLIT_RE.split(text) if isinstance(text, str) else list(text or [])
    seen: set[str] = set()
    items: list[str] = []
    for part in parts:
        item = normalize_ws(str(part))[:60]
        key = fold(item)
        if item and key not in seen:
            seen.add(key)
            items.append(item)
    return items[:max_items]


def to_index(value: object) -> int | None:
    """İstekten gelen sıra numarası (0'dan başlar, ör. içe aktarma sütunu); sayı değilse None.

    Kayıt kimliği için `core.tenancy.to_id` kullanılır (bu modülden `to_id` / `to_ids` adıyla da erişilir);
    o, 0'ı kimlik saymaz. `str.isdigit()` yetmez: "²" için doğru der ama `int()` çeviremez.
    """
    text = str(value).strip() if value is not None else ""
    return int(text) if _INDEX_RE.match(text) else None


def clamp_priority(value: Any) -> int:
    try:
        number = int(str(value).strip())
    except (TypeError, ValueError):
        return 0
    return max(0, min(MAX_PRIORITY, number))


def _clean_url(value: str | None, label: str) -> str | None:
    text = (value or "").strip()
    if not text:
        return None
    url = normalize_website(text)
    if not url or not extract_domain(url):
        raise DomainError(f"{label} geçerli bir web adresi olmalı.", code="url_invalid")
    return url[:500]


def _first[M](stmt: Select[tuple[M]]) -> M | None:
    return db.session.scalars(stmt.limit(1)).first()


_ADDRESS_TAKEN = ("Bu adres zaten kayıtlı.", "contact_duplicate")
_TAG_TAKEN = ("Bu adla bir etiket zaten var.", "tag_duplicate")


def _commit_unique(message: str, code: str) -> None:
    """Commit eder; benzersizlik kısıtı ihlalini kural hatasına çevirir.

    Ön denetim ile yazma arasında aynı kayıt başka bir istekle (çift tıklama, ikinci sekme) eklenmiş
    olabilir; bu durumda kullanıcı 500 değil anlaşılır bir ileti görmelidir.
    """
    try:
        db.session.commit()
    except IntegrityError as exc:
        db.session.rollback()
        raise DomainError(message, code=code, status_code=409) from exc


def active_task(user_id: int, kind: str) -> TaskRun | None:
    """Kullanıcının bu türde sırada ya da çalışan işi.

    Aynı içe aktarmanın ya da doğrulamanın iki kopyası birlikte çalışırsa yinelenen şirket oluşur ve
    doğrulama kredisi iki kez harcanır; çağıran taraf ikincisini başlatmaz.
    """
    stmt = owned(TaskRun, user_id).where(
        TaskRun.kind == kind, TaskRun.status.in_((TaskStatus.QUEUED, TaskStatus.RUNNING))
    )
    return _first(stmt.order_by(TaskRun.id.desc()))


# --- Adres önekleri --------------------------------------------------------------------------------


def clean_prefixes(values: Iterable[str]) -> list[str]:
    """Önek listesini doğrular; geçersiz önekte `DomainError`."""
    cleaned: list[str] = []
    for raw in values:
        prefix = str(raw).strip().lower().rstrip("@")
        if not prefix:
            continue
        if not _PREFIX_RE.match(prefix):
            raise DomainError(
                f"“{prefix[:40]}” geçerli bir önek değil. "
                "Yalnız harf, rakam, nokta, tire ve alt çizgi kullanın.",
                code="prefix_invalid",
            )
        if prefix not in cleaned:
            cleaned.append(prefix)
    if len(cleaned) > MAX_PREFIXES:
        raise DomainError(f"En fazla {MAX_PREFIXES} önek tanımlanabilir.", code="prefix_too_many")
    return cleaned


def get_prefixes(user_id: int) -> list[str]:
    """Kullanıcının adres önekleri; hiç kaydetmediyse varsayılanlar."""
    stored = prefs.get_pref(user_id, PREFIX_PREF_KEY)
    if not isinstance(stored, list):
        return list(DEFAULT_PREFIXES)
    return [str(item) for item in stored if isinstance(item, str) and _PREFIX_RE.match(item)]


def set_prefixes(user_id: int, values: Iterable[str]) -> list[str]:
    cleaned = clean_prefixes(values)
    prefs.set_pref(user_id, PREFIX_PREF_KEY, cleaned)
    return cleaned


def generate_addresses(domain: str | None, prefixes: Iterable[str]) -> list[str]:
    """Alan adı için `önek@alan` adresleri. Genel posta sağlayıcılarında üretim reddedilir."""
    host = clean_domain(domain)
    if not host:
        raise DomainError("Adres üretmek için şirketin alan adı gerekli.", code="domain_missing")
    if is_free_mail(host):
        raise DomainError(
            f"{host} genel bir e-posta sağlayıcısı; bu alan adı için adres üretilmez.",
            code="domain_free_mail",
        )
    return [f"{prefix}@{host}" for prefix in clean_prefixes(prefixes)]


# --- Şirket: bulma, oluşturma, güncelleme ----------------------------------------------------------


def find_company(user_id: int, name: str | None, domain: str | None = None) -> Company | None:
    """Kimliğe göre eşleşen şirket: önce alan adı, sonra normalleştirilmiş ad.

    Alan adı verildiyse ada göre yalnız alan adı boş olan kayıtla eşleşilir: aynı adı taşıyan ama
    farklı alan adı kullanan iki kurum ayrı şirketlerdir.
    """
    domain = company_domain(domain)
    if domain:
        hit = _first(owned(Company, user_id).where(Company.domain == domain).order_by(Company.id))
        if hit is not None:
            return hit
    name_norm = normalize_company_name(name)
    if not name_norm:
        return None
    stmt = owned(Company, user_id).where(Company.name_norm == name_norm).order_by(Company.id)
    if domain:
        stmt = stmt.where(Company.domain.is_(None))
    return _first(stmt)


def display_name(name: str | None, domain: str | None) -> str:
    return (normalize_ws(name) or derive_company_name(domain) or (domain or ""))[:200]


def find_or_create_company(
    user_id: int,
    name: str | None,
    domain: str | None = None,
    website: str | None = None,
    *,
    commit: bool = True,
) -> Company:
    """Şirketi kimliğine göre bulur, yoksa oluşturur. Var olan kaydın dolu alanlarını değiştirmez."""
    domain_value = company_domain(domain) or company_domain(website)
    website_value = normalize_website(website)[:500] or None
    company = find_company(user_id, name, domain_value)
    if company is None:
        display = display_name(name, domain_value)
        if not display:
            raise DomainError("Şirket adı ya da alan adı gerekli.", code="company_name_empty")
        company = Company(
            user_id=user_id,
            name=display,
            name_norm=normalize_company_name(display),
            domain=domain_value,
            website=website_value,
        )
        db.session.add(company)
        db.session.flush()
    else:
        company.domain = company.domain or domain_value
        company.website = company.website or website_value
    if commit:
        db.session.commit()
    return company


def _apply_input(company: Company, data: CompanyInput, user_id: int) -> None:
    website = _clean_url(data.website, "Web sitesi")
    domain = company_domain(data.domain) or company_domain(website)
    name = display_name(data.name, domain)
    if not name:
        host = clean_domain(website)
        if host and is_free_mail(host):
            raise DomainError(
                f"{host} genel bir e-posta sağlayıcısı; şirketin adını ya da kendi web sitesini yazın.",
                code="domain_free_mail",
            )
        raise DomainError("Şirket adı ya da web sitesi gerekli.", code="company_name_empty")
    company.name = name
    company.name_norm = normalize_company_name(name)
    company.website = website
    company.domain = domain
    company.careers_url = _clean_url(data.careers_url, "Kariyer sayfası")
    company.city = normalize_ws(data.city)[:100] or None
    company.description = (data.description or "").strip()
    company.tech_stack = parse_list(data.tech_stack)
    company.notes = (data.notes or "").strip()
    company.priority = clamp_priority(data.priority)
    company.is_enabled = bool(data.is_enabled)
    company.tags = _owned_tags(user_id, data.tag_ids)


def _ensure_unique(user_id: int, company: Company) -> None:
    clash = find_company(user_id, company.name, company.domain)
    if clash is not None and clash.id != company.id:
        raise DomainError(
            f"Bu şirket zaten kayıtlı: {clash.name}.", code="company_duplicate", status_code=409
        )


def create_company(user_id: int, data: CompanyInput, prefixes: Sequence[str] = ()) -> CreateResult:
    """Şirketi elle ekler; istenirse seçilen öneklerle adres üretir."""
    company = Company(user_id=user_id)
    with db.session.no_autoflush:
        _apply_input(company, data, user_id)
        _ensure_unique(user_id, company)
        addresses = (
            generate_addresses(company.domain or data.website or data.domain, prefixes) if prefixes else []
        )
    db.session.add(company)
    db.session.flush()
    result = CreateResult(company=company)
    taken = existing_emails(user_id, addresses)
    for address in addresses:
        if address in taken:
            result.skipped.append(address)
            continue
        db.session.add(_new_contact(company, address, source="generated"))
        result.added.append(address)
    _commit_unique(*_ADDRESS_TAKEN)
    return result


def update_company(user_id: int, company_id: int, data: CompanyInput) -> Company:
    company = get_owned_or_404(Company, company_id, user_id)
    try:
        with db.session.no_autoflush:
            _apply_input(company, data, user_id)
            _ensure_unique(user_id, company)
    except DomainError:
        # Alanlar denetimden önce kayda yazıldı; geri alınmazsa isteğin devamındaki bir commit
        # reddedilen değerleri kalıcı yapar.
        db.session.rollback()
        raise
    db.session.commit()
    return company


def set_ats(user_id: int, company_id: int, ats_type: str | None, slug: str | None) -> Company:
    """Bulunan başvuru sistemini (ATS) şirkete yazar; ilan modülünün pano taraması çağırır. Commit eder.

    Başkasının şirketi 404'tür. `ats_type` boşsa (tarama bir şey bulamadı) yalnız denetim zamanı yazılır:
    ağ hatası da "bulunamadı" göründüğü için önceden bulunmuş pano bilgisi silinmez.
    """
    company = get_owned_or_404(Company, company_id, user_id)
    kind = normalize_ws(ats_type).lower()[:32]
    if kind:
        company.ats_type = kind
        company.ats_slug = normalize_ws(slug)[:200] or None
    company.ats_checked_at = utcnow()
    db.session.commit()
    return company


def input_from_company(company: Company) -> CompanyInput:
    return CompanyInput(
        name=company.name,
        website=company.website,
        domain=company.domain,
        careers_url=company.careers_url,
        city=company.city,
        description=company.description,
        tech_stack=list(company.tech_stack or []),
        notes=company.notes,
        priority=company.priority,
        is_enabled=company.is_enabled,
        tag_ids=[tag.id for tag in company.tags],
    )


# --- Şirket: toplu işlemler ------------------------------------------------------------------------


def _bulk_update(user_id: int, ids: Iterable[int], **values: Any) -> int:
    clean = owned_ids(Company, list(ids), user_id)
    if not clean:
        return 0
    db.session.execute(
        update(Company).where(Company.user_id == user_id, Company.id.in_(clean)).values(**values)
    )
    db.session.commit()
    return len(clean)


def set_companies_enabled(user_id: int, ids: Iterable[int], enabled: bool) -> int:
    """Şirketleri gönderime açar ya da kapatır.

    Durum şirkette tutulur, kişilere kopyalanmaz: pasif şirkete sonradan eklenen adres de gönderim
    dışında kalır (bkz. `sendable_contacts`).
    """
    return _bulk_update(user_id, ids, is_enabled=bool(enabled))


def set_companies_priority(user_id: int, ids: Iterable[int], priority: Any) -> int:
    return _bulk_update(user_id, ids, priority=clamp_priority(priority))


def delete_companies(user_id: int, ids: Iterable[int]) -> int:
    """Şirketleri kişileri ve notlarıyla siler. Gönderim geçmişi (OutreachMessage) silinmez."""
    clean = owned_ids(Company, list(ids), user_id)
    if not clean:
        return 0
    db.session.execute(delete(Company).where(Company.user_id == user_id, Company.id.in_(clean)))
    db.session.commit()
    db.session.expire_all()
    return len(clean)


def _companies_with_tags(user_id: int, ids: Iterable[int]) -> list[Company]:
    clean = owned_ids(Company, list(ids), user_id)
    if not clean:
        return []
    stmt = owned(Company, user_id).where(Company.id.in_(clean)).options(selectinload(Company.tags))
    return list(db.session.scalars(stmt))


def add_tag_to_companies(user_id: int, ids: Iterable[int], tag_id: int) -> int:
    tag = get_owned_or_404(Tag, tag_id, user_id)
    changed = 0
    for company in _companies_with_tags(user_id, ids):
        if tag not in company.tags:
            company.tags.append(tag)
            changed += 1
    db.session.commit()
    return changed


def remove_tag_from_companies(user_id: int, ids: Iterable[int], tag_id: int) -> int:
    tag = get_owned_or_404(Tag, tag_id, user_id)
    changed = 0
    for company in _companies_with_tags(user_id, ids):
        if tag in company.tags:
            company.tags.remove(tag)
            changed += 1
    db.session.commit()
    return changed


# --- Kişiler (adresler) ----------------------------------------------------------------------------


def existing_emails(user_id: int, emails: Iterable[str]) -> set[str]:
    """Verilen adreslerden kullanıcıda zaten kayıtlı olanlar (normalleştirilmiş)."""
    wanted = {normalize_email(email) for email in emails}
    wanted.discard("")
    if not wanted:
        return set()
    stmt = select(Contact.email_norm).where(Contact.user_id == user_id, Contact.email_norm.in_(wanted))
    return set(db.session.scalars(stmt))


def _new_contact(
    company: Company, email: str, *, name: str = "", role: str = "", source: str = "manual"
) -> Contact:
    clean = email.strip().strip("<>")
    return Contact(
        user_id=company.user_id,
        company_id=company.id,
        email=clean,
        email_norm=normalize_email(clean),
        name=normalize_ws(name)[:200],
        role=normalize_ws(role)[:120],
        source=source if source in CONTACT_SOURCES else "manual",
    )


def _check_email(user_id: int, email: str, *, ignore_id: int | None = None) -> str:
    clean = (email or "").strip().strip("<>")
    if not is_valid_email(clean):
        raise DomainError("Geçerli bir e-posta adresi girin.", code="email_invalid")
    stmt = owned(Contact, user_id).where(Contact.email_norm == normalize_email(clean))
    if ignore_id is not None:
        stmt = stmt.where(Contact.id != ignore_id)
    clash = _first(stmt.options(selectinload(Contact.company)))
    if clash is not None:
        raise DomainError(
            f"Bu adres zaten kayıtlı ({clash.company.name}).", code="contact_duplicate", status_code=409
        )
    return clean


def add_contact(
    user_id: int, company_id: int, email: str, *, name: str = "", role: str = "", source: str = "manual"
) -> Contact:
    company = get_owned_or_404(Company, company_id, user_id)
    clean = _check_email(user_id, email)
    contact = _new_contact(company, clean, name=name, role=role, source=source)
    db.session.add(contact)
    _commit_unique(*_ADDRESS_TAKEN)
    return contact


def update_contact(
    user_id: int, contact_id: int, *, email: str, name: str = "", role: str = "", is_enabled: bool = True
) -> Contact:
    contact = get_owned_or_404(Contact, contact_id, user_id)
    clean = _check_email(user_id, email, ignore_id=contact.id)
    if normalize_email(clean) != contact.email_norm:
        # Adres değiştiyse eski doğrulama sonucu artık bu adrese ait değildir.
        contact.verify_status = VerifyStatus.UNKNOWN
        contact.verify_checked_at = None
    contact.email = clean
    contact.email_norm = normalize_email(clean)
    contact.name = normalize_ws(name)[:200]
    contact.role = normalize_ws(role)[:120]
    contact.is_enabled = bool(is_enabled)
    _commit_unique(*_ADDRESS_TAKEN)
    return contact


def set_contacts_enabled(user_id: int, ids: Iterable[int], enabled: bool) -> int:
    clean = owned_ids(Contact, list(ids), user_id)
    if not clean:
        return 0
    db.session.execute(
        update(Contact)
        .where(Contact.user_id == user_id, Contact.id.in_(clean))
        .values(is_enabled=bool(enabled))
    )
    db.session.commit()
    return len(clean)


def delete_contacts(user_id: int, ids: Iterable[int]) -> int:
    clean = owned_ids(Contact, list(ids), user_id)
    if not clean:
        return 0
    db.session.execute(delete(Contact).where(Contact.user_id == user_id, Contact.id.in_(clean)))
    db.session.commit()
    db.session.expire_all()
    return len(clean)


def preview_new_addresses(user_id: int, website: str | None, prefixes: Sequence[str]) -> list[dict[str, Any]]:
    """Şirket ekleme formunun önizlemesi: `{"address", "taken"}`. Üretilemiyorsa `DomainError`."""
    allowed = get_prefixes(user_id)
    chosen = [prefix for prefix in prefixes if prefix in allowed]
    if not chosen or not (website or "").strip():
        return []
    addresses = generate_addresses(website, chosen)
    taken = existing_emails(user_id, addresses)
    return [{"address": address, "taken": address in taken} for address in addresses]


def address_preview(user_id: int, company: Company) -> list[tuple[str, str, bool]]:
    """Önek listesinden üretilebilecek adresler: `(önek, adres, zaten_kayıtlı)`. Alan adı yoksa boş."""
    host = company_domain(company.domain)
    if not host:
        return []
    prefixes = get_prefixes(user_id)
    taken = existing_emails(user_id, [f"{prefix}@{host}" for prefix in prefixes])
    return [(prefix, f"{prefix}@{host}", f"{prefix}@{host}" in taken) for prefix in prefixes]


def add_generated_contacts(user_id: int, company_id: int, prefixes: Sequence[str]) -> CreateResult:
    """Var olan şirkete seçilen öneklerle adres ekler; kayıtlı adresler atlanır."""
    company = get_owned_or_404(Company, company_id, user_id)
    if not prefixes:
        raise DomainError("En az bir önek seçin.", code="prefix_missing")
    addresses = generate_addresses(company.domain, prefixes)
    result = CreateResult(company=company)
    taken = existing_emails(user_id, addresses)
    for address in addresses:
        if address in taken:
            result.skipped.append(address)
            continue
        db.session.add(_new_contact(company, address, source="generated"))
        result.added.append(address)
    _commit_unique(*_ADDRESS_TAKEN)
    return result


def verify_counts(user_id: int) -> dict[str, int]:
    """Doğrulama durumuna göre adres sayıları (her durum anahtarı bulunur)."""
    rows = db.session.execute(
        select(Contact.verify_status, func.count())
        .where(Contact.user_id == user_id)
        .group_by(Contact.verify_status)
    ).all()
    counts = {status.value: 0 for status in VerifyStatus}
    for status, count in rows:
        counts[VerifyStatus(status).value] = int(count)
    return counts


def invalid_contact_count(user_id: int) -> int:
    stmt = (
        select(func.count())
        .select_from(Contact)
        .where(Contact.user_id == user_id, Contact.verify_status == VerifyStatus.INVALID)
    )
    return int(db.session.scalar(stmt) or 0)


def delete_invalid_contacts(user_id: int) -> int:
    """Doğrulamada kesin geçersiz çıkan adresleri siler; riskli ve doğrulanmamış adreslere dokunmaz."""
    result = db.session.execute(
        delete(Contact).where(Contact.user_id == user_id, Contact.verify_status == VerifyStatus.INVALID)
    )
    db.session.commit()
    db.session.expire_all()
    return int(result.rowcount or 0)


def sendable_contacts(user_id: int, company_ids: Iterable[int] | None = None) -> Select[tuple[Contact]]:
    """Gönderime uygun adresler: şirketi ve kendisi etkin, doğrulamada geçersiz çıkmamış."""
    stmt = (
        owned(Contact, user_id)
        .join(Company, Company.id == Contact.company_id)
        .where(
            Company.is_enabled.is_(True),
            Contact.is_enabled.is_(True),
            Contact.verify_status != VerifyStatus.INVALID,
        )
        .order_by(Company.priority.desc(), Contact.company_id, Contact.id)
    )
    if company_ids is not None:
        stmt = stmt.where(Contact.company_id.in_({int(i) for i in company_ids}))
    return stmt


def contacts_query(
    user_id: int,
    *,
    company_id: int | None = None,
    q: str | None = None,
    verify: str | None = None,
    enabled: bool | None = None,
) -> Select[tuple[Contact]]:
    stmt = owned(Contact, user_id).options(selectinload(Contact.company))
    if company_id is not None:
        stmt = stmt.where(Contact.company_id == company_id)
    term = normalize_ws(q)
    if term:
        # Ad ve görev özgün yazımıyla saklanır: "ışık" yazan "IŞIK"ı, "sukru" yazan "Şükrü"yü bulsun diye
        # katlanarak aranır (düz LIKE, SQLite'ta yalnız ASCII harflerde büyük/küçük ayırmaz).
        stmt = stmt.join(Company, Company.id == Contact.company_id).where(
            or_(
                Contact.email_norm.like(like_pattern(term.lower()), escape=LIKE_ESCAPE),
                fold_match(Contact.name, term),
                fold_match(Contact.role, term),
                _company_name_match(term),
            )
        )
    if verify in {status.value for status in VerifyStatus}:
        stmt = stmt.where(Contact.verify_status == VerifyStatus(verify))
    if enabled is not None:
        stmt = stmt.where(Contact.is_enabled.is_(enabled))
    return stmt.order_by(Contact.email_norm, Contact.id)


# --- Etiketler -------------------------------------------------------------------------------------


def _owned_tags(user_id: int, tag_ids: Iterable[int]) -> list[Tag]:
    clean = owned_ids(Tag, list(tag_ids), user_id)
    if not clean:
        return []
    tags = list(db.session.scalars(owned(Tag, user_id).where(Tag.id.in_(clean))))
    return sorted(tags, key=lambda tag: tr_sort_key(tag.name))


def list_tags(user_id: int) -> list[Tag]:
    return sorted(db.session.scalars(owned(Tag, user_id)), key=lambda tag: tr_sort_key(tag.name))


def tags_with_counts(user_id: int) -> list[tuple[Tag, int]]:
    counts = dict(
        db.session.execute(
            select(company_tags.c.tag_id, func.count())
            .join(Tag, Tag.id == company_tags.c.tag_id)
            .where(Tag.user_id == user_id)
            .group_by(company_tags.c.tag_id)
        ).all()
    )
    return [(tag, int(counts.get(tag.id, 0))) for tag in list_tags(user_id)]


def template_choices(user_id: int) -> list[MailTemplate]:
    """Etikete bağlanabilecek e-posta şablonları (kullanıcının kendi şablonları)."""
    return list(db.session.scalars(owned(MailTemplate, user_id).order_by(MailTemplate.name)))


def _tag_values(
    user_id: int, name: str, color: str, template_id: int | None, ignore_id: int | None
) -> dict[str, Any]:
    clean = normalize_ws(name)[:60]
    if not clean:
        raise DomainError("Etiket adı boş olamaz.", code="tag_name_empty")
    for other in list_tags(user_id):
        if other.id != ignore_id and fold(other.name) == fold(clean):
            raise DomainError("Bu adla bir etiket zaten var.", code="tag_duplicate", status_code=409)
    if color not in TAG_COLORS:
        raise DomainError("Geçersiz etiket rengi.", code="tag_color_invalid")
    if template_id is not None and not owned_ids(MailTemplate, [template_id], user_id):
        raise DomainError("Seçilen e-posta şablonu bulunamadı.", code="tag_template_missing")
    return {"name": clean, "color": color, "template_id": template_id}


def create_tag(user_id: int, name: str, color: str = "syn-gray", template_id: int | None = None) -> Tag:
    tag = Tag(user_id=user_id, **_tag_values(user_id, name, color, template_id, None))
    db.session.add(tag)
    _commit_unique(*_TAG_TAKEN)
    return tag


def update_tag(user_id: int, tag_id: int, name: str, color: str, template_id: int | None = None) -> Tag:
    tag = get_owned_or_404(Tag, tag_id, user_id)
    for key, value in _tag_values(user_id, name, color, template_id, tag.id).items():
        setattr(tag, key, value)
    _commit_unique(*_TAG_TAKEN)
    return tag


def delete_tag(user_id: int, tag_id: int) -> None:
    tag = get_owned_or_404(Tag, tag_id, user_id)
    db.session.delete(tag)
    db.session.commit()


def template_id_for_company(user_id: int, company_id: int) -> int | None:
    """Şirketin etiketlerinden gelen e-posta şablonu (alfabetik ilk şablonlu etiket); yoksa None."""
    company = get_owned_or_404(Company, company_id, user_id)
    return _first_tag_template(company.tags)


def _first_tag_template(tags: Iterable[Tag]) -> int | None:
    for tag in sorted(tags, key=lambda item: tr_sort_key(item.name)):
        if tag.template_id is not None:
            return tag.template_id
    return None


def template_ids_for_companies(user_id: int, company_ids: Iterable[int]) -> dict[int, int]:
    """`template_id_for_company` kuralının toplu biçimi: şirket kimliği -> etiket şablonu.

    Etiket şablonu olmayan, silinmiş ya da başkasına ait şirketler sözlükte yer almaz. Kampanya kuyruğu
    gibi çok şirketli işlerde şirket başına sorgu atmamak için kullanılır (tek sorgu).
    """
    wanted = owned_ids(Company, list(company_ids), user_id)
    if not wanted:
        return {}
    rows = db.session.execute(
        select(company_tags.c.company_id, Tag)
        .join(Tag, Tag.id == company_tags.c.tag_id)
        .where(company_tags.c.company_id.in_(wanted), Tag.user_id == user_id, Tag.template_id.is_not(None))
    ).all()
    by_company: dict[int, list[Tag]] = {}
    for company_id, tag in rows:
        by_company.setdefault(int(company_id), []).append(tag)
    return {
        company_id: template_id
        for company_id, tags in by_company.items()
        if (template_id := _first_tag_template(tags)) is not None
    }


# --- Notlar ----------------------------------------------------------------------------------------


def safe_source_url(value: str | None) -> str | None:
    """Kaynak bağlantısı yalnız http(s) olabilir; başka şema (`javascript:`, `data:`) bağlantıya dönüşmez.

    Geçersiz değer için None döner (hata vermez): başka modülden ya da kopyadan gelen notta kullanılır.
    """
    text = (value or "").strip()
    if not text.lower().startswith(("http://", "https://")) or not extract_domain(text):
        return None
    return text[:500]


def _note_values(title: str, body: str, source_url: str | None) -> dict[str, Any]:
    clean = normalize_ws(title)[:200]
    if not clean:
        raise DomainError("Not başlığı boş olamaz.", code="note_title_empty")
    url = _clean_url(source_url, "Kaynak bağlantısı")
    if url is not None and safe_source_url(url) is None:
        raise DomainError("Kaynak bağlantısı http ya da https ile başlamalı.", code="url_invalid")
    return {"title": clean, "body": (body or "").strip(), "source_url": url}


def create_note(
    user_id: int, company_id: int, title: str, body: str = "", source_url: str | None = None
) -> CompanyNote:
    company = get_owned_or_404(Company, company_id, user_id)
    note = CompanyNote(user_id=user_id, company_id=company.id, **_note_values(title, body, source_url))
    db.session.add(note)
    db.session.commit()
    return note


def update_note(
    user_id: int, note_id: int, title: str, body: str = "", source_url: str | None = None
) -> CompanyNote:
    note = get_owned_or_404(CompanyNote, note_id, user_id)
    for key, value in _note_values(title, body, source_url).items():
        setattr(note, key, value)
    db.session.commit()
    return note


def delete_note(user_id: int, note_id: int) -> int:
    """Notu siler ve bağlı olduğu şirketin kimliğini döner."""
    note = get_owned_or_404(CompanyNote, note_id, user_id)
    company_id = note.company_id
    db.session.delete(note)
    db.session.commit()
    return company_id


def notes_for(user_id: int, company_id: int) -> list[CompanyNote]:
    stmt = owned(CompanyNote, user_id).where(CompanyNote.company_id == company_id)
    return list(db.session.scalars(stmt.order_by(CompanyNote.created_at.desc(), CompanyNote.id.desc())))


def note_ids_by_visibility(user_id: int, company_id: int, *, published: bool) -> list[int]:
    """Şirketin yayında olan (`published=True`) ya da olmayan notlarının kimlikleri (toplu yayınlama için)."""
    state = CompanyNote.visibility == Visibility.PUBLISHED
    stmt = (
        select(CompanyNote.id)
        .where(CompanyNote.user_id == user_id, CompanyNote.company_id == company_id)
        .where(state if published else ~state)
        .order_by(CompanyNote.id)
    )
    return [int(value) for value in db.session.scalars(stmt)]


# --- Okuma: ayrıntı, liste, özet -------------------------------------------------------------------


def company_brief(user_id: int, company_id: int) -> dict[str, Any]:
    """Diğer modüller (ön yazı, mülakat hazırlığı) için şirket özeti."""
    company = get_owned_or_404(Company, company_id, user_id)
    return {
        "name": company.name,
        "domain": company.domain,
        "website": company.website,
        "city": company.city,
        "description": company.description,
        "tech_stack": list(company.tech_stack or []),
        "notes": [note.title for note in notes_for(user_id, company.id)],
    }


def _job_match(company: Company) -> Any:
    conditions = [JobPosting.company_id == company.id]
    if company.name_norm:
        conditions.append(JobPosting.company_name_norm == company.name_norm)
    return or_(*conditions)


def open_jobs_for(user_id: int, company: Company, limit: int = 25) -> list[JobPosting]:
    """Şirketin görülebilir açık ilanları: doğrudan bağlı olanlar ve adı eşleşen katalog ilanları."""
    stmt = (
        visible(JobPosting, user_id)
        .where(_job_match(company), JobPosting.status == JobStatus.OPEN)
        .order_by(JobPosting.last_seen_at.desc(), JobPosting.id.desc())
        .limit(limit)
    )
    return list(db.session.scalars(stmt))


def applications_for(user_id: int, company_id: int, limit: int = 50) -> list[Application]:
    stmt = (
        owned(Application, user_id)
        .where(Application.company_id == company_id)
        .order_by(Application.stage_changed_at.desc(), Application.id.desc())
        .limit(limit)
    )
    return list(db.session.scalars(stmt))


def messages_query(user_id: int, company_id: int) -> Select[tuple[OutreachMessage]]:
    return (
        owned(OutreachMessage, user_id)
        .where(OutreachMessage.company_id == company_id)
        .order_by(OutreachMessage.created_at.desc(), OutreachMessage.id.desc())
    )


def _count(stmt: Select[Any]) -> int:
    return int(db.session.scalar(select(func.count()).select_from(stmt.order_by(None).subquery())) or 0)


def company_counts(user_id: int, company: Company) -> CompanyCounts:
    """Ayrıntı sayfasının sekme sayıları."""
    messages = owned(OutreachMessage, user_id).where(OutreachMessage.company_id == company.id)
    jobs = visible(JobPosting, user_id).where(_job_match(company), JobPosting.status == JobStatus.OPEN)
    return CompanyCounts(
        contacts=_count(owned(Contact, user_id).where(Contact.company_id == company.id)),
        notes=_count(owned(CompanyNote, user_id).where(CompanyNote.company_id == company.id)),
        messages=_count(messages),
        replies=_count(messages.where(OutreachMessage.replied_at.is_not(None))),
        applications=_count(owned(Application, user_id).where(Application.company_id == company.id)),
        jobs=_count(jobs),
    )


def row_info(user_id: int, company_ids: Sequence[int]) -> dict[int, RowInfo]:
    """Sayfadaki şirketlerin kişi, gönderim ve yanıt sayıları (şirket başına sorgu atılmaz)."""
    if not company_ids:
        return {}
    invalid = func.sum(func.iif(Contact.verify_status == VerifyStatus.INVALID, 1, 0))
    contacts = {
        row[0]: (int(row[1]), int(row[2] or 0))
        for row in db.session.execute(
            select(Contact.company_id, func.count(), invalid)
            .where(Contact.user_id == user_id, Contact.company_id.in_(company_ids))
            .group_by(Contact.company_id)
        )
    }
    messages = {
        row[0]: (int(row[1] or 0), int(row[2] or 0))
        for row in db.session.execute(
            select(
                OutreachMessage.company_id,
                func.count(OutreachMessage.sent_at),
                func.count(OutreachMessage.replied_at),
            )
            .where(OutreachMessage.user_id == user_id, OutreachMessage.company_id.in_(company_ids))
            .group_by(OutreachMessage.company_id)
        )
    }
    info: dict[int, RowInfo] = {}
    for company_id in company_ids:
        total, bad = contacts.get(company_id, (0, 0))
        sent, replied = messages.get(company_id, (0, 0))
        info[company_id] = RowInfo(contacts=total, invalid=bad, sent=sent, replied=replied > 0)
    return info


def published_contacts(company: Company) -> list[Contact]:
    """Yayınlanmış şirketin başkalarına gösterilen adresleri (etkin ve geçersiz çıkmamış olanlar)."""
    stmt = select(Contact).where(
        Contact.company_id == company.id,
        Contact.user_id == company.user_id,
        Contact.is_enabled.is_(True),
        Contact.verify_status != VerifyStatus.INVALID,
    )
    return list(db.session.scalars(stmt.order_by(Contact.email_norm)))


def published_notes(company: Company) -> list[CompanyNote]:
    """Yayınlanmış şirketin, sahibinin ayrıca yayınladığı notları."""
    stmt = select(CompanyNote).where(
        CompanyNote.company_id == company.id,
        CompanyNote.user_id == company.user_id,
        CompanyNote.visibility == Visibility.PUBLISHED,
    )
    return list(db.session.scalars(stmt.order_by(CompanyNote.created_at.desc(), CompanyNote.id.desc())))


# --- Yayınlama: kopyalama --------------------------------------------------------------------------


def clone_company(source: Company, user_id: int) -> Company:
    """Yayınlanmış şirketi kullanıcının alanına kopyalar. Commit etmez.

    Yalnız kurum bilgisi ve adresler taşınır; sahibinin notları, önceliği, etiketleri, gönderim
    geçmişi ve yanıtları kopyaya geçmez. Kullanıcıda zaten kayıtlı adresler atlanır.
    """
    copy = Company(
        user_id=user_id,
        name=source.name,
        name_norm=source.name_norm,
        domain=source.domain,
        website=source.website,
        careers_url=source.careers_url,
        city=source.city,
        description=source.description,
        tech_stack=list(source.tech_stack or []),
        ats_type=source.ats_type,
        ats_slug=source.ats_slug,
    )
    db.session.add(copy)
    db.session.flush()
    addresses = published_contacts(source)
    taken = existing_emails(user_id, [contact.email for contact in addresses])
    for contact in addresses:
        if contact.email_norm not in taken:
            db.session.add(_new_contact(copy, contact.email, role=contact.role, source="clone"))
    db.session.flush()
    return copy


def clone_note(source: CompanyNote, user_id: int) -> CompanyNote:
    """Yayınlanmış notu kopyalar; not, kullanıcının aynı kimlikli şirketine (yoksa yenisine) bağlanır."""
    origin = source.company
    company = find_or_create_company(user_id, origin.name, origin.domain, origin.website, commit=False)
    copy = CompanyNote(
        user_id=user_id,
        company_id=company.id,
        title=source.title,
        body=source.body,
        source_url=safe_source_url(source.source_url),
    )
    db.session.add(copy)
    db.session.flush()
    return copy


def list_cities(user_id: int) -> list[str]:
    stmt = select(Company.city).where(Company.user_id == user_id, Company.city.is_not(None)).distinct()
    return sorted((city for city in db.session.scalars(stmt) if city), key=tr_sort_key)


def list_ats_types(user_id: int) -> list[str]:
    stmt = (
        select(Company.ats_type).where(Company.user_id == user_id, Company.ats_type.is_not(None)).distinct()
    )
    return sorted(value for value in db.session.scalars(stmt) if value)


def total_companies(user_id: int) -> int:
    return _count(owned(Company, user_id))


def has_replied(user_id: int, company_id: int) -> bool:
    stmt = select(
        exists().where(
            OutreachMessage.user_id == user_id,
            OutreachMessage.company_id == company_id,
            OutreachMessage.replied_at.is_not(None),
        )
    )
    return bool(db.session.scalar(stmt))


# --- Arama -----------------------------------------------------------------------------------------


def _company_name_match(needle: str) -> Any:
    """Şirket adında "içinde geçer": katlanmış ad anahtarında ya da özgün yazımda (Türkçe duyarsız).

    `name_norm` unvan eklerini ve noktalamayı atar ("Acme A.Ş." -> "acme"); kullanıcı adı yazdığı gibi
    ("a.ş.") ararsa da bulunsun diye özgün ad ayrıca katlanarak denenir.
    """
    term = normalize_ws(needle)
    return or_(
        Company.name_norm.like(like_pattern(fold(term)), escape=LIKE_ESCAPE),
        fold_match(Company.name, term),
    )


def search_companies(user_id: int, query: str, limit: int) -> list[Company]:
    term = fold(query)
    if not term:
        return []
    stmt = (
        owned(Company, user_id)
        .where(
            or_(
                _company_name_match(query),
                Company.domain.like(like_pattern(normalize_ws(query).lower()), escape=LIKE_ESCAPE),
            )
        )
        .order_by(Company.priority.desc(), Company.name_norm)
        .limit(limit)
    )
    return list(db.session.scalars(stmt))


def search_contacts(user_id: int, query: str, limit: int) -> list[Contact]:
    term = normalize_ws(query).lower()
    if len(term) < 2:
        return []
    stmt = (
        owned(Contact, user_id)
        .where(
            or_(
                Contact.email_norm.like(like_pattern(term), escape=LIKE_ESCAPE),
                fold_match(Contact.name, term),
            )
        )
        .options(selectinload(Contact.company))
        .order_by(Contact.email_norm)
        .limit(limit)
    )
    return list(db.session.scalars(stmt))

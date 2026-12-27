"""Şirketler: şirket ve kişi kayıtları, etiketler, notlar, içe aktarma ve adres doğrulama."""

from __future__ import annotations

from typing import Any

from flask import Blueprint, Flask, url_for

from app.core import nav
from app.core.nav import Command, NavEntry, NavLink, SearchResult

bp = Blueprint("companies", __name__, url_prefix="/companies", template_folder="templates")

NAV = NavEntry(
    key="companies",
    label="Şirketler",
    icon="building-2",
    endpoint="companies.index",
    group="discover",
    order=20,
    shortcut="g s",
    links=(
        NavLink(
            "Tüm şirketler",
            "companies.index",
            icon="building-2",
            match=("companies.detail", "companies.new", "companies.edit", "companies.merge"),
        ),
        NavLink("Kişiler", "companies.contacts", icon="contact", match=("companies.contact_edit",)),
        NavLink("Etiketler", "companies.tags", icon="tags", match=("companies.tag_edit",)),
        NavLink("İçe aktar", "companies.import_index", icon="upload", match=("companies.import_map",)),
        NavLink("Adres doğrulama", "companies.verify", icon="mail-check"),
        NavLink("Yinelenenler", "companies.duplicates", icon="git-merge"),
        NavLink("Adres önekleri", "companies.prefixes", icon="at-sign"),
    ),
)

COMMANDS = (
    Command(
        id="companies.index",
        label="Git: Şirketler",
        endpoint="companies.index",
        group="Git",
        icon="building-2",
        shortcut="g s",
        keywords=("firmalar", "işverenler", "kurumlar"),
    ),
    Command(
        id="companies.contacts",
        label="Git: Kişiler",
        endpoint="companies.contacts",
        group="Git",
        icon="contact",
        keywords=("adresler", "e-posta listesi"),
    ),
    Command(
        id="companies.new",
        label="Şirket ekle",
        endpoint="companies.new",
        group="Oluştur",
        icon="plus",
        keywords=("yeni şirket", "firma ekle", "kurum ekle"),
    ),
    Command(
        id="companies.import",
        label="Şirketleri içe aktar",
        endpoint="companies.import_index",
        group="Oluştur",
        icon="upload",
        keywords=("excel", "csv", "liste yükle"),
    ),
    Command(
        id="companies.verify",
        label="Adresleri doğrula",
        endpoint="companies.verify",
        group="Outreach",
        icon="mail-check",
        keywords=("geçersiz adres", "doğrulama"),
    ),
    Command(
        id="companies.duplicates",
        label="Yinelenen şirketleri bul",
        endpoint="companies.duplicates",
        group="Git",
        icon="git-merge",
        keywords=("birleştir", "çift kayıt"),
    ),
)

SEARCH_LIMIT_SHARE = 2


def search_entities(user_id: int, query: str, limit: int) -> list[SearchResult]:
    """Komut paleti: şirketler ve kişiler (yalnız kullanıcının kendi kayıtları)."""
    from app.modules.companies import service

    results = [
        SearchResult(
            label=company.name,
            url=url_for("companies.detail", id=company.id),
            kind="Şirket",
            icon="building-2",
            detail=company.city or company.domain,
        )
        for company in service.search_companies(user_id, query, limit)
    ]
    remaining = max(limit - len(results), limit // SEARCH_LIMIT_SHARE)
    results.extend(
        SearchResult(
            label=contact.email,
            url=url_for("companies.detail", id=contact.company_id, tab="contacts"),
            kind="Kişi",
            icon="contact",
            detail=contact.company.name,
        )
        for contact in service.search_contacts(user_id, query, remaining)
    )
    return results[:limit]


def company_preview(company: Any) -> list[tuple[str, Any]]:
    """Topluluk önizlemesi: yalnız kurum bilgisi ve paylaşılan adres sayısı.

    Sahibinin notları, etiketleri, önceliği, kişi adları ve gönderim geçmişi burada yer almaz.
    """
    from app.modules.companies import service

    addresses = len(service.published_contacts(company))
    return [
        ("Şehir", company.city),
        ("Web sitesi", company.website),
        ("Kariyer sayfası", company.careers_url),
        ("Tanım", company.description),
        ("Araçlar ve teknolojiler", ", ".join(str(item) for item in company.tech_stack or [])),
        ("Başvuru sistemi", company.ats_type),
        ("Paylaşılan adres", f"{addresses} adres" if addresses else ""),
    ]


def note_preview(note: Any) -> list[tuple[str, Any]]:
    """Topluluk önizlemesi: notun kendisi ve bağlı olduğu kurumun adı (sahibinin başka kaydı yok)."""
    from app.modules.companies import service

    return [
        ("Şirket", note.company.name if note.company else ""),
        ("Not", note.body),
        ("Kaynak", service.safe_source_url(note.source_url)),
    ]


def init_app(app: Flask) -> None:
    """Yayınlanabilir türleri (`company`, `company_note`) ve palet aramasını kaydeder."""
    from app.models import Company, CompanyNote
    from app.modules.community.registry import register_publishable
    from app.modules.companies import service

    register_publishable(
        kind="company",
        model=Company,
        label="Şirket",
        label_plural="Şirketler",
        icon="building-2",
        title_attr="name",
        summary_fn=lambda company: " · ".join(part for part in (company.city, company.domain) if part),
        detail_endpoint="companies.detail",
        detail_arg="id",
        clone_fn=service.clone_company,
        preview_fn=company_preview,
    )
    register_publishable(
        kind="company_note",
        model=CompanyNote,
        label="Şirket notu",
        label_plural="Şirket notları",
        icon="sticky-note",
        title_attr="title",
        summary_fn=lambda note: note.company.name if note.company else "",
        detail_endpoint="companies.note_detail",
        detail_arg="id",
        clone_fn=service.clone_note,
        preview_fn=note_preview,
    )
    nav.register_search_provider("companies", search_entities, label="Şirketler ve kişiler", prefix="@")


from app.modules.companies import routes, routes_data  # noqa: E402, F401

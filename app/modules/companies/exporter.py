"""Şirket ve kişi listesini CSV ya da XLSX olarak dışa aktarma (adres başına bir satır)."""

from __future__ import annotations

import csv
import io
from collections.abc import Iterator

from openpyxl import Workbook
from sqlalchemy.orm import selectinload

from app.core.enums import status_meta
from app.core.text import formula_safe, tr_sort_key
from app.extensions import db
from app.models import Company
from app.modules.companies import queries

HEADERS: tuple[str, ...] = (
    "Şirket",
    "Web sitesi",
    "Alan adı",
    "Şehir",
    "Etiketler",
    "Öncelik",
    "Durum",
    "Kişi",
    "E-posta",
    "Görev",
    "Doğrulama",
)
MAX_COMPANIES = 20_000


def safe_cell(value: object) -> object:
    """Formül olarak çalışabilecek metni korur (`core.text.formula_safe`); sayı aynen kalır."""
    return formula_safe(value) if isinstance(value, str) else value


def _company_cells(company: Company) -> list[object]:
    tags = ", ".join(sorted((tag.name for tag in company.tags), key=tr_sort_key))
    return [
        company.name,
        company.website or "",
        company.domain or "",
        company.city or "",
        tags,
        company.priority,
        "Aktif" if company.is_enabled else "Pasif",
    ]


def export_rows(user_id: int, params: queries.ListParams) -> Iterator[list[object]]:
    """Süzgece uyan şirketlerin satırları; kişisi olmayan şirket tek satırla yer alır."""
    stmt = (
        queries.filtered_query(user_id, params)
        .options(selectinload(Company.tags), selectinload(Company.contacts))
        .limit(MAX_COMPANIES)
    )
    for company in db.session.scalars(stmt):
        base = _company_cells(company)
        if not company.contacts:
            yield [*base, "", "", "", ""]
        for contact in company.contacts:
            verify = status_meta("verify", contact.verify_status.value).label
            yield [*base, contact.name, contact.email, contact.role, verify]


def to_csv(rows: Iterator[list[object]]) -> bytes:
    """Excel'in Türkçe ayarlarda doğrudan açabildiği biçim: BOM'lu UTF-8, noktalı virgül ayraç."""
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, delimiter=";", lineterminator="\r\n")
    writer.writerow(HEADERS)
    for row in rows:
        writer.writerow([safe_cell(cell) for cell in row])
    return buffer.getvalue().encode("utf-8-sig")


def to_xlsx(rows: Iterator[list[object]]) -> bytes:
    workbook = Workbook(write_only=True)
    sheet = workbook.create_sheet("Şirketler")
    sheet.append(list(HEADERS))
    for row in rows:
        sheet.append([safe_cell(cell) for cell in row])
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()

"""Excel/CSV içe aktarma: dosyayı okuma, sütunları tanıma, önizleme planı ve planın uygulanması.

Akış: `read_table` -> `detect_mapping` (kullanıcı değiştirebilir) -> `build_plan` (hiçbir şey yazmaz;
önizleme ve görev aynı planı kullanır) -> `apply_plan`. Yeniden içe aktarma güvenlidir: var olan şirket
ve adresler eşleştirilir, dolu alanlar ve geçmiş değiştirilmez.
"""

from __future__ import annotations

import csv
import io
import re
import zipfile
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from openpyxl import load_workbook
from openpyxl.utils import get_column_letter
from openpyxl.utils.exceptions import InvalidFileException
from sqlalchemy import select

from app.core import files
from app.core.errors import DomainError
from app.core.tenancy import owned
from app.core.text import (
    email_domain,
    fold,
    is_valid_email,
    normalize_company_name,
    normalize_email,
    normalize_website,
    normalize_ws,
    registrable_domain,
)
from app.core.timeutil import utcnow
from app.extensions import db
from app.models import Company, Contact, Suppression, Tag
from app.modules.companies import service

MAX_ROWS = 10_000
MAX_COLUMNS = 40
#: Boş olanlar dahil okunan satır sayısının üst sınırı (çalışma kitabının bütün sayfaları için tek bütçe).
#: Boş satırlar MAX_ROWS'a sayılmaz; bu sınır olmadan boş satırlarla dolu dosya sonuna kadar taranır.
MAX_SCANNED_ROWS = MAX_ROWS * 5
#: Bir hücreden alınan en uzun metin; hiçbir hedef alan bundan uzun değer saklamaz.
MAX_CELL_CHARS = 2_000
#: .xlsx bir zip arşividir; birkaç yüz KB'lık dosya açıldığında belleği doldurabilir (sıkıştırma bombası).
MAX_XLSX_UNPACKED_BYTES = 60 * 1024 * 1024
PREVIEW_ROWS = 15
SAMPLE_ROWS = 200
CHUNK = 100

#: Hedef alan -> arayüzdeki adı (eşleştirme formunun sırası).
FIELDS: dict[str, str] = {
    "name": "Şirket adı",
    "email": "E-posta",
    "website": "Web sitesi",
    "city": "Şehir",
    "contact_name": "Kişi adı",
    "role": "Görev",
    "tags": "Etiketler",
    "notes": "Not",
}

# Başlık ipuçları tam sözcük olarak aranır: "ad" ipucu "Adres" başlığıyla eşleşmez (eski BUG-20).
_HEADER_HINTS: dict[str, tuple[str, ...]] = {
    "email": ("e posta", "eposta", "email", "e mail", "mail"),
    "website": ("web", "website", "site", "url", "domain", "alan adi", "internet"),
    "contact_name": ("yetkili", "kisi", "ilgili", "muhatap", "contact", "ad soyad", "soyad"),
    "name": (
        "sirket", "firma", "kurum", "kurulus", "isveren", "company", "organization", "unvan",
        "isim", "name", "adi", "ad",
    ),
    "city": ("sehir", "il", "city", "konum", "lokasyon", "location"),
    "role": ("gorev", "pozisyon", "rol", "role", "departman", "birim", "title"),
    "tags": ("etiket", "etiketler", "kategori", "sektor", "tag", "tags", "grup"),
    "notes": ("not", "notlar", "aciklama", "note", "notes", "yorum"),
}  # fmt: skip
_DETECT_ORDER = ("email", "website", "contact_name", "name", "city", "role", "tags", "notes")

_EMAIL_SPLIT_RE = re.compile(r"[,;\s]+")
_URL_RE = re.compile(r"^(https?://)?[\w-]+(\.[\w-]+)+(/\S*)?$", re.IGNORECASE)
_WORD_RE = re.compile(r"[a-z0-9]+")

ColumnMap = dict[str, int | None]
UPLOAD_AREA = "imports"
#: Yüklenip aktarılmayan dosyalar (adres listeleri) bu süreden sonra silinir.
UPLOAD_MAX_AGE = timedelta(hours=24)


def purge_stale_uploads(user_id: int) -> int:
    """Kullanıcının yarım bırakılmış eski yüklemelerini siler; silinen dosya sayısını döner."""
    folder = files.user_dir(user_id, UPLOAD_AREA)
    if not folder.is_dir():
        return 0
    limit = (utcnow() - UPLOAD_MAX_AGE).timestamp()
    stale = [path.name for path in folder.iterdir() if path.is_file() and path.stat().st_mtime < limit]
    return sum(1 for name in stale if files.delete(user_id, UPLOAD_AREA, name))


# --- Dosya okuma -----------------------------------------------------------------------------------


@dataclass(slots=True)
class Table:
    headers: list[str]
    rows: list[list[str]]
    has_header: bool
    sheets: list[str] = field(default_factory=list)
    sheet: str | None = None
    #: Dosyada MAX_ROWS'tan fazla satır vardı ya da tarama sınırına ulaşıldı; fazlası okunmadı.
    truncated: bool = False


def _cell_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    if isinstance(value, datetime | date):
        return value.isoformat()
    return str(value).strip()[:MAX_CELL_CHARS]


def _trim(raw: list[list[str]]) -> list[list[str]]:
    """Boş satırları ve sondaki boş sütunları atar; satırları eşit genişliğe getirir."""
    rows = [row[:MAX_COLUMNS] for row in raw if any(cell for cell in row)]
    width = max((max((i for i, cell in enumerate(row) if cell), default=-1) + 1 for row in rows), default=0)
    return [(row + [""] * width)[:width] for row in rows]


_WORKBOOK_ERRORS = (
    InvalidFileException,
    zipfile.BadZipFile,
    SyntaxError,  # XML ayrıştırma hataları (ElementTree ve lxml) bu türün altındadır
    KeyError,
    ValueError,
    TypeError,
    AttributeError,
    IndexError,
    OSError,
    EOFError,
)


def _unreadable_workbook() -> DomainError:
    return DomainError(
        "Excel dosyası okunamadı. Dosyayı .xlsx olarak yeniden kaydedin.", code="import_unreadable"
    )


def _xlsx_unpacked_size(path: Path) -> int:
    """Arşivdeki parçaların açılmış toplam boyutu; yalnız dizin okunur, hiçbir parça açılmaz.

    Dizindeki boyut olduğundan küçük yazılmışsa `zipfile` okumayı yine o boyutta keser.
    """
    with zipfile.ZipFile(path) as archive:
        return sum(entry.file_size for entry in archive.infolist())


def _read_xlsx(path: Path, sheet: str | None) -> tuple[list[list[str]], list[str], str | None, bool]:
    # Bozuk ya da kasıtlı hazırlanmış dosyada openpyxl çok farklı hatalar verir (XML ayrıştırma, eksik
    # parça, tür hatası) ve bunlar açılışta değil satırlar okunurken de çıkabilir; hepsi tek iletiye iner.
    try:
        unpacked = _xlsx_unpacked_size(path)
    except _WORKBOOK_ERRORS as exc:
        raise _unreadable_workbook() from exc
    # openpyxl açılışta ortak metin tablosunun tamamını belleğe alır; denetim ondan önce yapılmalıdır.
    if unpacked > MAX_XLSX_UNPACKED_BYTES:
        raise DomainError(
            "Excel dosyası açıldığında çok büyük; okunmadı. Listeyi daha küçük dosyalara bölün "
            "ya da CSV olarak kaydedin.",
            code="import_too_large",
        )
    try:
        workbook = load_workbook(path, read_only=True, data_only=True)
    except _WORKBOOK_ERRORS as exc:
        raise _unreadable_workbook() from exc
    try:
        names = list(workbook.sheetnames)
        chosen = sheet if sheet in names else None
        raw: list[list[str]] = []
        truncated = False
        budget = MAX_SCANNED_ROWS
        for name in [chosen] if chosen else names:
            raw, truncated, scanned = _sheet_rows(workbook[name], budget)
            budget -= scanned
            if raw or chosen:
                chosen = name
                break
            if budget <= 0:
                break
        return raw, names, chosen, truncated
    except _WORKBOOK_ERRORS as exc:
        raise _unreadable_workbook() from exc
    finally:
        workbook.close()


def _sheet_rows(worksheet: Any, budget: int) -> tuple[list[list[str]], bool, int]:
    """Sayfanın dolu satırları, kesilip kesilmediği ve taranan satır sayısı (boşlar dahil).

    `max_col`, openpyxl'in her satırı sayfanın bildirdiği genişliğe kadar boş hücreyle doldurmasını önler.
    Satır numarası atlayan ya da boyutunu büyük bildiren sayfada openpyxl aradaki her satır için boş satır
    üretir; bu yüzden boş satırlar da `budget`'tan düşülür.
    """
    raw: list[list[str]] = []
    scanned = 0
    for values in worksheet.iter_rows(max_col=MAX_COLUMNS, values_only=True):
        if scanned >= budget:
            return raw[: MAX_ROWS + 1], True, scanned
        scanned += 1
        row = [_cell_text(value) for value in values[:MAX_COLUMNS]]
        if not any(row):
            continue
        if len(raw) > MAX_ROWS:
            return raw[: MAX_ROWS + 1], True, scanned
        raw.append(row)
    return raw, False, scanned


def _decode(data: bytes) -> str:
    for encoding in ("utf-8-sig", "cp1254"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("latin-1")


def _delimiter(text: str) -> str:
    sample = text[:4096]
    try:
        return csv.Sniffer().sniff(sample, delimiters=",;\t|").delimiter
    except csv.Error:
        first = sample.splitlines()[0] if sample.strip() else ""
        return ";" if first.count(";") > first.count(",") else ","


def _read_csv(path: Path) -> tuple[list[list[str]], bool]:
    text = _decode(path.read_bytes())
    raw: list[list[str]] = []
    try:
        reader = csv.reader(io.StringIO(text, newline=""), delimiter=_delimiter(text))
        for scanned, values in enumerate(reader):
            if scanned >= MAX_SCANNED_ROWS:
                return raw[: MAX_ROWS + 1], True
            row = [value.strip()[:MAX_CELL_CHARS] for value in values[:MAX_COLUMNS]]
            if not any(row):
                continue
            if len(raw) > MAX_ROWS:
                return raw[: MAX_ROWS + 1], True
            raw.append(row)
    except csv.Error as exc:
        raise DomainError("CSV dosyası okunamadı.", code="import_unreadable") from exc
    return raw, False


def _default_headers(width: int) -> list[str]:
    return [f"Sütun {get_column_letter(index + 1)}" for index in range(width)]


def read_table(path: Path, *, sheet: str | None = None, has_header: bool | None = None) -> Table:
    """Dosyayı metin hücrelerinden oluşan tabloya çevirir.

    `has_header` verilmezse ilk satır, hiçbir hücresinde `@` yoksa başlık sayılır.
    """
    sheets: list[str] = []
    chosen: str | None = None
    if path.suffix.lower() == ".xlsx":
        raw, sheets, chosen, truncated = _read_xlsx(path, sheet)
    else:
        raw, truncated = _read_csv(path)
    rows = _trim(raw)
    if not rows:
        raise DomainError("Dosyada veri bulunamadı.", code="import_empty")
    width = len(rows[0])
    if has_header is None:
        has_header = not any("@" in cell for cell in rows[0])
    headers = _default_headers(width)
    if has_header:
        headers = [cell or headers[index] for index, cell in enumerate(rows[0])]
        rows = rows[1:]
    return Table(
        headers=headers,
        rows=rows[:MAX_ROWS],
        has_header=has_header,
        sheets=sheets,
        sheet=chosen,
        truncated=truncated or len(rows) > MAX_ROWS,
    )


# --- Sütun tanıma ----------------------------------------------------------------------------------


def _header_matches(header: str, hint: str) -> bool:
    words = _WORD_RE.findall(fold(header))
    if " " in hint:
        return f" {hint} " in f" {' '.join(words)} "
    return hint in words


def _column_by_hint(table: Table, target: str, used: set[int]) -> int | None:
    for hint in _HEADER_HINTS[target]:
        for index, header in enumerate(table.headers):
            if index not in used and _header_matches(header, hint):
                return index
    return None


def _column_by_data(table: Table, used: set[int], predicate: Callable[[str], bool]) -> int | None:
    """Örnek satırlarda koşulu en çok sağlayan sütun; eşitlikte soldaki."""
    sample = table.rows[:SAMPLE_ROWS]
    best: tuple[int, int] | None = None
    for index in range(len(table.headers)):
        if index in used:
            continue
        hits = sum(1 for row in sample if predicate(row[index]))
        if hits and (best is None or hits > best[0]):
            best = (hits, index)
    return best[1] if best else None


def _looks_like_site(cell: str) -> bool:
    return "@" not in cell and " " not in cell and _URL_RE.match(cell) is not None


def _looks_like_name(cell: str) -> bool:
    return (
        bool(cell) and "@" not in cell and not cell.replace(".", "").isdigit() and not _looks_like_site(cell)
    )


def detect_mapping(table: Table) -> ColumnMap:
    """Sütunları tahmin eder. E-posta ve web sitesi veriye, diğerleri başlığa bakılarak bulunur.

    Başlık yalnız bir ipucudur: "Mail sunucusu" başlıklı sütunda adres olmayabilir, gerçek adres sütunu
    ise "İletişim" diye adlandırılmış olabilir.
    """
    mapping: ColumnMap = dict.fromkeys(FIELDS)
    used: set[int] = set()
    for target in _DETECT_ORDER:
        index: int | None = None
        if target == "email":
            index = _column_by_data(table, used, lambda cell: "@" in cell)
        if index is None and table.has_header:
            index = _column_by_hint(table, target, used)
        if index is None and target == "website":
            index = _column_by_data(table, used, _looks_like_site)
        if index is None and target == "name" and not table.has_header:
            index = _column_by_data(table, used, _looks_like_name)
        if index is not None:
            mapping[target] = index
            used.add(index)
    return mapping


def mapping_from_args(args: Mapping[str, Any], table: Table) -> ColumnMap:
    """Eşleştirme formundan gelen seçimler (`col_<alan>`); hiç seçim gelmediyse tahmin kullanılır."""
    if not any(f"col_{target}" in args for target in FIELDS):
        return detect_mapping(table)
    mapping: ColumnMap = dict.fromkeys(FIELDS)
    for target in FIELDS:
        index = service.to_index(args.get(f"col_{target}"))
        if index is not None and index < len(table.headers):
            mapping[target] = index
    return mapping


def clean_mapping(mapping: Mapping[str, Any] | None, table: Table) -> ColumnMap:
    """Görev parametresinden gelen eşleştirmeyi doğrular."""
    clean: ColumnMap = dict.fromkeys(FIELDS)
    for target in FIELDS:
        value = (mapping or {}).get(target)
        if isinstance(value, int) and 0 <= value < len(table.headers):
            clean[target] = value
    return clean


# --- Plan ------------------------------------------------------------------------------------------


@dataclass(slots=True)
class PlannedContact:
    email: str
    name: str = ""
    role: str = ""


@dataclass(slots=True)
class PlannedCompany:
    name: str
    name_norm: str
    domain: str | None = None
    #: Var olan şirketle eşleştiyse kimliği.
    company_id: int | None = None
    website: str | None = None
    city: str | None = None
    notes: str = ""
    tags: list[str] = field(default_factory=list)
    contacts: list[PlannedContact] = field(default_factory=list)
    #: Dosyada bu şirkete ait en az bir satır var mı (var olan şirketler yalnız eşleşince sayılır).
    touched: bool = False

    @property
    def is_new(self) -> bool:
        return self.company_id is None


@dataclass(slots=True)
class RowOutcome:
    """Önizleme satırı. Adres durumu: new | existing | repeat | invalid | suppressed."""

    line: int
    company: str
    company_is_new: bool
    emails: list[tuple[str, str]] = field(default_factory=list)
    skipped: bool = False


@dataclass(slots=True)
class ImportPlan:
    companies: list[PlannedCompany] = field(default_factory=list)
    preview: list[RowOutcome] = field(default_factory=list)
    total_rows: int = 0
    skipped_rows: int = 0
    unnamed: int = 0
    existing: int = 0
    repeated: int = 0
    invalid: int = 0
    suppressed: int = 0

    @property
    def new_companies(self) -> int:
        return sum(1 for company in self.companies if company.is_new)

    @property
    def matched_companies(self) -> int:
        return sum(1 for company in self.companies if not company.is_new)

    @property
    def new_contacts(self) -> int:
        return sum(len(company.contacts) for company in self.companies)

    @property
    def is_empty(self) -> bool:
        return self.new_companies == 0 and self.new_contacts == 0


class _Resolver:
    """Satırları şirketlere bağlar; `service.find_company` ile aynı kimlik kuralını bellekte uygular."""

    def __init__(self, user_id: int) -> None:
        self.by_domain: dict[str, PlannedCompany] = {}
        self.by_name: dict[str, list[PlannedCompany]] = {}
        rows = db.session.execute(
            select(Company.id, Company.name, Company.name_norm, Company.domain)
            .where(Company.user_id == user_id)
            .order_by(Company.id)
        )
        for company_id, name, name_norm, domain in rows:
            self._register(
                PlannedCompany(name=name, name_norm=name_norm, domain=domain, company_id=company_id)
            )

    def _register(self, company: PlannedCompany) -> None:
        if company.domain:
            self.by_domain.setdefault(company.domain, company)
        if company.name_norm:
            self.by_name.setdefault(company.name_norm, []).append(company)

    def resolve(self, name: str, domain: str | None) -> PlannedCompany:
        if domain and domain in self.by_domain:
            return self.by_domain[domain]
        name_norm = normalize_company_name(name)
        for candidate in self.by_name.get(name_norm, []) if name_norm else []:
            if not domain:
                return candidate
            if candidate.domain is None:
                candidate.domain = domain
                self.by_domain[domain] = candidate
                return candidate
        display = service.display_name(name, domain)
        company = PlannedCompany(name=display, name_norm=normalize_company_name(display), domain=domain)
        self._register(company)
        return company


def _suppressed_checker(user_id: int) -> Callable[[str], bool]:
    emails: set[str] = set()
    domains: set[str] = set()
    for email_norm, domain in db.session.execute(
        select(Suppression.email_norm, Suppression.domain).where(Suppression.user_id == user_id)
    ):
        if email_norm:
            emails.add(email_norm)
        if domain:
            domains.add(domain.lower())

    def is_suppressed(email_norm: str) -> bool:
        host = email_domain(email_norm)
        return email_norm in emails or host in domains or registrable_domain(host) in domains

    return is_suppressed


def split_emails(cell: str) -> list[str]:
    """Hücredeki adresleri ayırır (virgül, noktalı virgül ya da boşlukla ayrılmış olabilir)."""
    parts = [part.strip("<>()[]\"'.,;:") for part in _EMAIL_SPLIT_RE.split(cell.replace("mailto:", " "))]
    addresses = [part for part in parts if "@" in part]
    if addresses or not cell.strip():
        return addresses
    # Adres içermeyen dolu hücre ("yok", telefon numarası) tek bir geçersiz girdi olarak raporlanır.
    return [cell.strip()[:80]]


def _value(row: list[str], mapping: ColumnMap, target: str) -> str:
    index = mapping.get(target)
    return normalize_ws(row[index]) if index is not None and index < len(row) else ""


def build_plan(user_id: int, table: Table, mapping: ColumnMap) -> ImportPlan:
    """Dosyadan ne oluşturulacağını hesaplar; veritabanına yazmaz."""
    if mapping.get("email") is None and mapping.get("name") is None and mapping.get("website") is None:
        raise DomainError(
            "Şirket adı, web sitesi ya da e-posta sütunlarından en az birini seçin.", code="import_no_columns"
        )
    resolver = _Resolver(user_id)
    is_suppressed = _suppressed_checker(user_id)
    cells = [_value(row, mapping, "email") for row in table.rows]
    wanted = {normalize_email(part) for cell in cells for part in split_emails(cell)}
    known = service.existing_emails(user_id, wanted)
    seen: set[str] = set()
    plan = ImportPlan(total_rows=len(table.rows))
    order: dict[int, PlannedCompany] = {}

    for number, (row, email_cell) in enumerate(zip(table.rows, cells, strict=True), start=1):
        addresses = split_emails(email_cell)
        # Adres doğrulaması planın en pahalı adımıdır; her adres yalnız bir kez denetlenir.
        valid = [address for address in addresses if is_valid_email(address)]
        valid_set = set(valid)
        name = _value(row, mapping, "name")[:200]
        website = normalize_website(_value(row, mapping, "website"))[:500] or None
        domain = service.company_domain(website) or next(
            (found for found in (service.company_domain(address) for address in valid) if found), None
        )
        if not name and not domain:
            if not valid:
                plan.skipped_rows += 1
                plan.invalid += len(addresses)
                _preview(
                    plan, RowOutcome(number, "", False, [(a, "invalid") for a in addresses], skipped=True)
                )
                continue
            # Adı ve kurumsal alan adı olmayan satır kendi adresiyle adlandırılır: adsız kayıtlar
            # tek bir şirkette toplanmaz.
            name = valid[0]
            plan.unnamed += 1
        company = resolver.resolve(name, domain)
        company.touched = True
        order.setdefault(id(company), company)
        _fill(company, row, mapping, website)
        outcome = RowOutcome(number, company.name, company.is_new)
        for address in addresses:
            status = _address_status(address, address in valid_set, known, seen, is_suppressed)
            outcome.emails.append((address, status))
            if status == "new":
                seen.add(normalize_email(address))
                company.contacts.append(
                    PlannedContact(
                        address, _value(row, mapping, "contact_name"), _value(row, mapping, "role")
                    )
                )
            else:
                _count(plan, status)
        _preview(plan, outcome)

    plan.companies = [c for c in order.values() if c.is_new or c.contacts or c.tags or c.city or c.website]
    return plan


def _preview(plan: ImportPlan, outcome: RowOutcome) -> None:
    if len(plan.preview) < PREVIEW_ROWS:
        plan.preview.append(outcome)


def _count(plan: ImportPlan, status: str) -> None:
    if status == "existing":
        plan.existing += 1
    elif status == "repeat":
        plan.repeated += 1
    elif status == "invalid":
        plan.invalid += 1
    elif status == "suppressed":
        plan.suppressed += 1


def _address_status(
    address: str, is_valid: bool, known: set[str], seen: set[str], is_suppressed: Callable[[str], bool]
) -> str:
    if not is_valid:
        return "invalid"
    norm = normalize_email(address)
    if norm in known:
        return "existing"
    if norm in seen:
        return "repeat"
    if is_suppressed(norm):
        return "suppressed"
    return "new"


def _fill(company: PlannedCompany, row: list[str], mapping: ColumnMap, website: str | None) -> None:
    """Satırdaki ek bilgileri plana ekler; ilk dolu değer kazanır."""
    company.website = company.website or website
    company.city = company.city or (_value(row, mapping, "city")[:100] or None)
    note = _value(row, mapping, "notes")
    if note and note not in company.notes:
        company.notes = f"{company.notes}\n{note}".strip()
    for tag in service.parse_list(_value(row, mapping, "tags"), max_items=10):
        if fold(tag) not in {fold(existing) for existing in company.tags}:
            company.tags.append(tag)


# --- Uygulama --------------------------------------------------------------------------------------


@dataclass(slots=True)
class ImportResult:
    companies_created: int = 0
    companies_matched: int = 0
    contacts_added: int = 0
    contacts_skipped: int = 0
    tags_created: int = 0

    def as_dict(self) -> dict[str, int]:
        return {
            "companies_created": self.companies_created,
            "companies_matched": self.companies_matched,
            "contacts_added": self.contacts_added,
            "contacts_skipped": self.contacts_skipped,
            "tags_created": self.tags_created,
        }


class _TagBook:
    """Etiketleri ada göre bulur, yoksa oluşturur."""

    def __init__(self, user_id: int, result: ImportResult) -> None:
        self.user_id = user_id
        self.result = result
        self.tags = {fold(tag.name): tag for tag in db.session.scalars(owned(Tag, user_id))}

    def get(self, name: str) -> Tag:
        key = fold(name)
        if key not in self.tags:
            tag = Tag(user_id=self.user_id, name=name[:60], color="syn-gray")
            db.session.add(tag)
            self.tags[key] = tag
            self.result.tags_created += 1
        return self.tags[key]


def _upsert_company(user_id: int, planned: PlannedCompany, result: ImportResult) -> Company:
    company = None
    if planned.company_id is not None:
        company = db.session.scalars(owned(Company, user_id).where(Company.id == planned.company_id)).first()
    if company is None:
        company = Company(
            user_id=user_id, name=planned.name, name_norm=planned.name_norm, notes=planned.notes[:5000]
        )
        db.session.add(company)
        result.companies_created += 1
    else:
        result.companies_matched += 1
    # Var olan kayıtta yalnız boş alanlar doldurulur; kullanıcının düzenlediği değerler ezilmez.
    company.domain = company.domain or planned.domain
    company.website = company.website or planned.website
    company.city = company.city or planned.city
    return company


def apply_plan(
    user_id: int,
    plan: ImportPlan,
    *,
    progress: Callable[[int, int], None] | None = None,
    check_cancelled: Callable[[], None] | None = None,
) -> ImportResult:
    """Planı yazar. Her `CHUNK` şirkette commit eder; iptal edilirse yazılanlar kalır."""
    result = ImportResult()
    tags = _TagBook(user_id, result)
    total = len(plan.companies)
    for start in range(0, total, CHUNK):
        if check_cancelled is not None:
            check_cancelled()
        chunk = plan.companies[start : start + CHUNK]
        taken = service.existing_emails(
            user_id, [contact.email for planned in chunk for contact in planned.contacts]
        )
        for planned in chunk:
            company = _upsert_company(user_id, planned, result)
            for name in planned.tags:
                tag = tags.get(name)
                if tag not in company.tags:
                    company.tags.append(tag)
            db.session.flush()
            for contact in planned.contacts:
                norm = normalize_email(contact.email)
                if norm in taken:
                    result.contacts_skipped += 1
                    continue
                taken.add(norm)
                db.session.add(
                    Contact(
                        user_id=user_id,
                        company_id=company.id,
                        email=contact.email,
                        email_norm=norm,
                        name=contact.name[:200],
                        role=contact.role[:120],
                        source="import",
                    )
                )
                result.contacts_added += 1
        db.session.commit()
        if progress is not None:
            progress(min(start + CHUNK, total), total)
    return result

"""CV veri şeması: JSON Resume (v1.0.0) alanları + belgelenmiş uzantılar, Pydantic ile doğrulanır.

Uzantılar (JSON Resume'de yoktur):

- `certificates[].expires`, `certificates[].credentialId`: geçerlilik sonu ve belge numarası.
- `custom[]`: kullanıcının kendi bölümleri (`id`, `title`, `items[]`).
- `meta.sectionOrder`, `meta.hidden`: CV'ye özel bölüm sırası ve gizlenen bölümler
  (anahtarlar `SECTION_KEYS` ya da `custom:<id>`).
- `meta.accent`, `meta.font`: şablonun vurgu rengi ve yazı tipi (güvenli listeden anahtar).
- `meta.language`, `meta.template`: `Resume.language` / `Resume.template_key` sütunlarının kopyası;
  veri tek başına (sürüm kopyası, dışa aktarım) okunabilsin diye servis her yazışta eşitler.
- `meta.target`: uyarlanmış kopyanın hedef ilanı (`jobId`, `title`, `company`).
"""

from __future__ import annotations

import copy
import re
from typing import Annotated, Any

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StringConstraints,
    ValidationError,
)

from app.core.errors import DomainError

SECTION_KEYS: tuple[str, ...] = (
    "summary",
    "work",
    "education",
    "skills",
    "certificates",
    "projects",
    "publications",
    "languages",
    "volunteer",
    "awards",
    "references",
)
#: `basics.summary` dışında, her biri veride aynı adlı listeye karşılık gelen bölümler.
LIST_SECTIONS: tuple[str, ...] = tuple(key for key in SECTION_KEYS if key != "summary")
CUSTOM_PREFIX = "custom:"
MAX_ENTRIES = 60
MAX_CUSTOM_SECTIONS = 8

DATE_RE = re.compile(r"^\d{4}(?:-(?:0[1-9]|1[0-2])(?:-(?:0[1-9]|[12]\d|3[01]))?)?$")
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\u2028\u2029]")
_CUSTOM_ID_RE = re.compile(r"^[a-z0-9]{1,16}$")


def clean_text(value: Any) -> str:
    """Metni düzleştirir: None boş olur, denetim karakterleri atılır, satır sonları korunur."""
    if value is None:
        return ""
    text = value if isinstance(value, str) else str(value)
    return _CONTROL_RE.sub("", text.replace("\r\n", "\n").replace("\r", "\n")).strip()


def _to_list(value: Any) -> Any:
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    return value


def _drop_blank(values: list[str]) -> list[str]:
    return [value for value in values if value]


def _check_date(value: str) -> str:
    if value and not DATE_RE.match(value):
        raise ValueError("Tarih YYYY, YYYY-AA ya da YYYY-AA-GG biçiminde olmalı (ör. 2022-03).")
    return value


def _text(limit: int) -> Any:
    return Annotated[
        str, BeforeValidator(clean_text), StringConstraints(strip_whitespace=True, max_length=limit)
    ]


Line = _text(300)
Paragraph = _text(4000)
Url = _text(500)
DateStr = Annotated[str, BeforeValidator(clean_text), AfterValidator(_check_date)]
Lines = Annotated[
    list[Line], BeforeValidator(_to_list), AfterValidator(_drop_blank), Field(max_length=MAX_ENTRIES)
]


class _Model(BaseModel):
    model_config = ConfigDict(extra="ignore", validate_assignment=True)


class Location(_Model):
    address: Line = ""
    postalCode: Line = ""
    city: Line = ""
    countryCode: Line = ""
    region: Line = ""


class Profile(_Model):
    network: Line = ""
    username: Line = ""
    url: Url = ""


class Basics(_Model):
    name: Line = ""
    label: Line = ""
    email: Line = ""
    phone: Line = ""
    url: Url = ""
    summary: Paragraph = ""
    location: Location = Field(default_factory=Location)
    profiles: list[Profile] = Field(default_factory=list, max_length=12)


class Work(_Model):
    name: Line = ""
    position: Line = ""
    location: Line = ""
    url: Url = ""
    startDate: DateStr = ""
    endDate: DateStr = ""
    summary: Paragraph = ""
    highlights: Lines = Field(default_factory=list)


class Volunteer(_Model):
    organization: Line = ""
    position: Line = ""
    url: Url = ""
    startDate: DateStr = ""
    endDate: DateStr = ""
    summary: Paragraph = ""
    highlights: Lines = Field(default_factory=list)


class Education(_Model):
    institution: Line = ""
    url: Url = ""
    area: Line = ""
    studyType: Line = ""
    startDate: DateStr = ""
    endDate: DateStr = ""
    score: Line = ""
    courses: Lines = Field(default_factory=list)


class Award(_Model):
    title: Line = ""
    date: DateStr = ""
    awarder: Line = ""
    summary: Paragraph = ""


class Certificate(_Model):
    name: Line = ""
    date: DateStr = ""
    issuer: Line = ""
    url: Url = ""
    expires: DateStr = ""
    credentialId: Line = ""


class Publication(_Model):
    name: Line = ""
    publisher: Line = ""
    releaseDate: DateStr = ""
    url: Url = ""
    summary: Paragraph = ""


class SkillGroup(_Model):
    name: Line = ""
    level: Line = ""
    keywords: Lines = Field(default_factory=list)


class LanguageItem(_Model):
    language: Line = ""
    fluency: Line = ""


class Reference(_Model):
    name: Line = ""
    reference: Paragraph = ""


class Project(_Model):
    name: Line = ""
    description: Paragraph = ""
    highlights: Lines = Field(default_factory=list)
    keywords: Lines = Field(default_factory=list)
    startDate: DateStr = ""
    endDate: DateStr = ""
    url: Url = ""
    roles: Lines = Field(default_factory=list)
    entity: Line = ""
    type: Line = ""


class CustomItem(_Model):
    title: Line = ""
    subtitle: Line = ""
    #: Serbest metin (ör. "2021 bahar dönemi"); özel bölümde tarih biçimi dayatılmaz.
    date: Line = ""
    summary: Paragraph = ""
    highlights: Lines = Field(default_factory=list)


def _check_custom_id(value: str) -> str:
    if not _CUSTOM_ID_RE.match(value):
        raise ValueError("Özel bölüm kimliği geçersiz.")
    return value


class CustomSection(_Model):
    id: Annotated[str, AfterValidator(_check_custom_id)]
    title: Line = ""
    items: list[CustomItem] = Field(default_factory=list, max_length=MAX_ENTRIES)


class Target(_Model):
    jobId: int | None = None
    title: Line = ""
    company: Line = ""


class Meta(_Model):
    sectionOrder: list[Line] = Field(default_factory=list, max_length=40)
    hidden: list[Line] = Field(default_factory=list, max_length=40)
    accent: Line = ""
    font: Line = ""
    language: Line = ""
    template: Line = ""
    target: Target | None = None


class ResumeData(_Model):
    basics: Basics = Field(default_factory=Basics)
    work: list[Work] = Field(default_factory=list, max_length=MAX_ENTRIES)
    volunteer: list[Volunteer] = Field(default_factory=list, max_length=MAX_ENTRIES)
    education: list[Education] = Field(default_factory=list, max_length=MAX_ENTRIES)
    awards: list[Award] = Field(default_factory=list, max_length=MAX_ENTRIES)
    certificates: list[Certificate] = Field(default_factory=list, max_length=MAX_ENTRIES)
    publications: list[Publication] = Field(default_factory=list, max_length=MAX_ENTRIES)
    skills: list[SkillGroup] = Field(default_factory=list, max_length=MAX_ENTRIES)
    languages: list[LanguageItem] = Field(default_factory=list, max_length=MAX_ENTRIES)
    references: list[Reference] = Field(default_factory=list, max_length=MAX_ENTRIES)
    projects: list[Project] = Field(default_factory=list, max_length=MAX_ENTRIES)
    custom: list[CustomSection] = Field(default_factory=list, max_length=MAX_CUSTOM_SECTIONS)
    meta: Meta = Field(default_factory=Meta)

    def custom_section(self, section_id: str) -> CustomSection | None:
        return next((section for section in self.custom if section.id == section_id), None)

    def section_keys(self) -> list[str]:
        """Bu CV'de bulunabilecek tüm bölüm anahtarları (özel bölümler dahil)."""
        return [*SECTION_KEYS, *(f"{CUSTOM_PREFIX}{section.id}" for section in self.custom)]

    def ordered_sections(self, default_order: tuple[str, ...] = SECTION_KEYS) -> list[str]:
        """Bölüm sırası: önce kullanıcının sırası, sonra kalanlar şablonun varsayılan sırasıyla."""
        known = self.section_keys()
        ordered = [key for key in dict.fromkeys(self.meta.sectionOrder) if key in known]
        fallback = [*default_order, *known]
        ordered.extend(key for key in dict.fromkeys(fallback) if key in known and key not in ordered)
        return ordered

    def is_hidden(self, key: str) -> bool:
        return key in self.meta.hidden


ITEM_MODELS: dict[str, type[_Model]] = {
    "work": Work,
    "volunteer": Volunteer,
    "education": Education,
    "awards": Award,
    "certificates": Certificate,
    "publications": Publication,
    "skills": SkillGroup,
    "languages": LanguageItem,
    "references": Reference,
    "projects": Project,
}


def first_error(exc: ValidationError) -> str:
    """Doğrulama hatasından kullanıcıya gösterilecek tek Türkçe cümle."""
    error = exc.errors()[0]
    kind = error.get("type", "")
    # Ön doğrulayıcılı metin alanlarında pydantic uzunluk hatasını "too_long" türüyle bildirir.
    if kind == "string_too_long" or (kind == "too_long" and isinstance(error.get("input"), str)):
        return f"Metin çok uzun (en fazla {error.get('ctx', {}).get('max_length', '')} karakter)."
    if kind == "too_long":
        return f"En fazla {error.get('ctx', {}).get('max_length', '')} kayıt eklenebilir."
    if kind == "value_error":
        return str(error.get("ctx", {}).get("error") or error.get("msg", "Geçersiz değer."))
    return "Girilen değer geçersiz."


def _discard(raw: Any, loc: tuple[Any, ...]) -> bool:
    """Hatalı konumdaki değeri veriden çıkarır; çıkarılamazsa False."""
    parent = raw
    for step in loc[:-1]:
        try:
            parent = parent[step]
        except (KeyError, IndexError, TypeError):
            return False
    last = loc[-1]
    if isinstance(parent, dict) and last in parent:
        del parent[last]
        return True
    if isinstance(parent, list) and isinstance(last, int) and last < len(parent):
        del parent[last]
        return True
    return False


def load(data: Any, *, strict: bool = False) -> ResumeData:
    """Sözlükten doğrulanmış model. `strict=False` iken geçersiz alanlar atılır (dış veri, eski kayıt)."""
    raw = copy.deepcopy(data) if isinstance(data, dict) else {}
    if strict:
        try:
            return ResumeData.model_validate(raw)
        except ValidationError as exc:
            raise DomainError(first_error(exc), code="cv_invalid") from None
    for _ in range(200):
        try:
            return ResumeData.model_validate(raw)
        except ValidationError as exc:
            loc = tuple(exc.errors()[0]["loc"])
            if not loc or not _discard(raw, loc):
                break
    return ResumeData()


def _truncate(raw: Any, loc: tuple[Any, ...], limit: int) -> bool:
    """Çok uzun metni atmak yerine sınıra kısaltır; konum bulunamazsa False."""
    parent = raw
    for step in loc[:-1]:
        try:
            parent = parent[step]
        except (KeyError, IndexError, TypeError):
            return False
    try:
        value = parent[loc[-1]]
    except (KeyError, IndexError, TypeError):
        return False
    if limit <= 0:
        return False
    if isinstance(value, str):
        parent[loc[-1]] = clean_text(value)[:limit]
        return True
    if isinstance(value, list):
        # Fazla kayıt atılır, ilk `limit` kayıt korunur.
        parent[loc[-1]] = value[:limit]
        return True
    return False


def repair(data: Any) -> tuple[ResumeData, str | None]:
    """Kullanıcı girdisini kaydedilebilir hale getirir ve ilk sorunu Türkçe cümleyle bildirir.

    Çok uzun metin kısaltılır, diğer geçersiz değerler (ör. bozuk tarih) atılır; geri kalan alanlar korunur.
    """
    raw = copy.deepcopy(data) if isinstance(data, dict) else {}
    problem: str | None = None
    for _ in range(200):
        try:
            return ResumeData.model_validate(raw), problem
        except ValidationError as exc:
            error = exc.errors()[0]
            problem = problem or first_error(exc)
            loc = tuple(error["loc"])
            limit = int(error.get("ctx", {}).get("max_length") or 0)
            fixed = error.get("type") in ("string_too_long", "too_long") and _truncate(raw, loc, limit)
            if not fixed and (not loc or not _discard(raw, loc)):
                break
    return ResumeData(), problem or "Girilen değer geçersiz."


def dump(model: ResumeData) -> dict[str, Any]:
    """Veritabanına yazılacak düz sözlük (JSON Resume biçiminde)."""
    return model.model_dump(mode="json", exclude_none=True)

"""Kariyer profili: kullanıcının alanı, hedefleri ve tercihleri.

İlan önerisi, eşleşme, beceri boşluğu, ön yazı ve mülakat içeriği bu profile göre çalışır;
hiçbir yerde sabit bir meslek varsayılmaz. Profil `Preference "career_profile"` içinde saklanır.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError, computed_field, field_validator

from app.core import prefs
from app.core.enums import EmploymentType, Seniority, WorkplaceType
from app.core.text import tr_lower

PREFERENCE_KEY = "career_profile"
_MAX_ITEMS = 100
_MAX_ITEM_LENGTH = 120


def _clean_list(value: Any) -> list[str]:
    """Metin listesini temizler: boşlukları kırpar; boşları ve yinelenenleri atar."""
    if value is None:
        return []
    if isinstance(value, str):
        value = value.replace("\n", ",").split(",")
    seen: set[str] = set()
    result: list[str] = []
    if not isinstance(value, (list, tuple, set, frozenset)):
        return []
    for item in value:
        if not isinstance(item, (str, int, float)) or isinstance(item, bool):
            continue
        text = " ".join(str(item).split())[:_MAX_ITEM_LENGTH]
        key = tr_lower(text)
        if text and key not in seen:
            seen.add(key)
            result.append(text)
        if len(result) >= _MAX_ITEMS:
            break
    return result


class CareerProfile(BaseModel):
    """Kullanıcının kariyer profili. Tüm alanlar isteğe bağlıdır; boş profil geçerlidir."""

    model_config = ConfigDict(extra="ignore", validate_assignment=True)

    #: `core.skills.DOMAINS` anahtarları (ör. "cybersecurity", "finance"); bilinmeyenler atılır.
    domains: list[str] = Field(default_factory=list)
    target_titles: list[str] = Field(default_factory=list)
    seniority: str | None = None
    #: Kanonik beceri adları ya da kullanıcının kendi terimleri.
    skills: list[str] = Field(default_factory=list)
    #: Şehir ya da bölge adları (serbest metin).
    locations: list[str] = Field(default_factory=list)
    #: ISO 3166-1 alpha-2 ülke kodları (ör. "TR", "DE").
    countries: list[str] = Field(default_factory=list)
    workplace_types: list[str] = Field(default_factory=list)
    employment_types: list[str] = Field(default_factory=list)
    #: Konuşulan diller (ör. "Türkçe", "İngilizce").
    languages: list[str] = Field(default_factory=list)
    salary_min: int | None = Field(default=None, ge=0)
    salary_currency: str | None = None
    #: İlan başlığında/metninde geçerse ilanı öneriden düşüren sözcükler.
    exclude_keywords: list[str] = Field(default_factory=list)

    @field_validator("target_titles", "skills", "locations", "languages", "exclude_keywords", mode="before")
    @classmethod
    def _lists(cls, value: Any) -> list[str]:
        return _clean_list(value)

    @field_validator("domains", mode="before")
    @classmethod
    def _domains(cls, value: Any) -> list[str]:
        from app.core.skills import DOMAINS

        return [item for item in (v.lower() for v in _clean_list(value)) if item in DOMAINS]

    @field_validator("countries", mode="before")
    @classmethod
    def _countries(cls, value: Any) -> list[str]:
        return [c.upper() for c in _clean_list(value) if len(c) == 2 and c.isalpha()]

    @field_validator("workplace_types", mode="before")
    @classmethod
    def _workplace(cls, value: Any) -> list[str]:
        allowed = {m.value for m in WorkplaceType} - {WorkplaceType.UNKNOWN.value}
        return [item for item in (v.lower() for v in _clean_list(value)) if item in allowed]

    @field_validator("employment_types", mode="before")
    @classmethod
    def _employment(cls, value: Any) -> list[str]:
        allowed = {m.value for m in EmploymentType}
        return [item for item in (v.lower() for v in _clean_list(value)) if item in allowed]

    @field_validator("seniority", mode="before")
    @classmethod
    def _seniority(cls, value: Any) -> str | None:
        text = str(value).strip().lower() if value else ""
        return text if text in {m.value for m in Seniority} else None

    @field_validator("salary_currency", mode="before")
    @classmethod
    def _currency(cls, value: Any) -> str | None:
        text = str(value).strip().upper() if value else ""
        return text if len(text) == 3 and text.isalpha() else None

    @computed_field  # type: ignore[prop-decorator]
    @property
    def is_complete(self) -> bool:
        """Öneri ve eşleşme için yeterli mi: en az bir hedef unvan ya da alan ve en az bir beceri."""
        return bool((self.target_titles or self.domains) and self.skills)


def get_career_profile(user_id: int) -> CareerProfile:
    """Kullanıcının profili; kayıt yoksa ya da bozuksa boş profil."""
    raw = prefs.get_pref(user_id, PREFERENCE_KEY)
    if not isinstance(raw, dict):
        return CareerProfile()
    try:
        return CareerProfile.model_validate(raw)
    except ValidationError:
        return CareerProfile()


def set_career_profile(user_id: int, profile: CareerProfile) -> None:
    """Profili kaydeder (commit eder)."""
    data = profile.model_dump(mode="json", exclude={"is_complete"})
    prefs.set_pref(user_id, PREFERENCE_KEY, data)

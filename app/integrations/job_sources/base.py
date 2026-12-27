"""İlan kaynağı sözleşmesi ve kaynaktan bağımsız ilan biçimi.

Kaynak veritabanına dokunmaz: `fetch` `NormalizedJob` listesi döndürür, kaydı
`app.modules.jobs.ingest.upsert_jobs` yapar. Dış istekler yalnız `core.http` ile yapılır.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal, Protocol, runtime_checkable

from app.core.enums import TrEligible, WorkplaceType

Audience = Literal["general", "tech"]
Mode = Literal["poll", "live_search"]


@dataclass(slots=True)
class NormalizedJob:
    """Bir kaynağın döndürdüğü ilan; alanlar `JobPosting` sütunlarıyla aynı adı taşır."""

    source: str
    source_job_id: str
    url: str
    title: str
    company_name: str = ""
    apply_url: str | None = None
    location_raw: str = ""
    country: str | None = None  # ISO 3166-1 alpha-2
    city: str | None = None
    workplace_type: str = WorkplaceType.UNKNOWN.value
    tr_eligible: str = TrEligible.UNKNOWN.value
    employment_type: str | None = None
    seniority: str | None = None
    salary_min: float | None = None
    salary_max: float | None = None
    salary_currency: str | None = None
    salary_period: str | None = None
    #: Ham HTML; `ingest` nh3 ile temizler. Kaynak yalnız özet veriyorsa `is_snippet=True`.
    description_html: str = ""
    description_text: str = ""
    is_snippet: bool = False
    #: Kaynağın kendi etiketleri; kanonik beceriler `ingest` içinde `core.skills` ile çıkarılır.
    skills: list[str] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    posted_at: datetime | None = None  # UTC, timezone-aware
    expires_at: datetime | None = None
    #: Kaynağın kullanım koşulu gereği gösterilecek atıf metni.
    attribution: str | None = None
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class JobQuery:
    """`live_search` kaynakları için arama ölçütleri; `poll` kaynakları yok sayabilir."""

    keywords: Sequence[str] = ()
    location: str | None = None
    country: str | None = None
    remote_only: bool = False
    since: datetime | None = None
    page: int = 1
    limit: int = 50


@runtime_checkable
class JobProvider(Protocol):
    #: Benzersiz kaynak anahtarı; `JobPosting.source` ve `JobSourceState.source` bununla tutulur.
    name: str
    #: Arayüzde görünen ad.
    label: str
    #: "tech": yalnız teknoloji ilanı verir; kullanıcının profiline göre açılıp kapanır.
    audience: Audience
    #: "poll": tüm liste periyodik çekilir; "live_search": kullanıcının aramasıyla sorgulanır.
    mode: Mode
    #: İki çekim arasındaki en kısa süre (kaynağın kullanım koşulu).
    min_interval_minutes: int
    #: True ise sistem düzeyi kimlik bilgisi (`jobs.<ad>`) gerekir.
    needs_key: bool
    attribution: str | None

    def fetch(
        self,
        *,
        query: JobQuery | None = None,
        credentials: Mapping[str, Any] | None = None,
        target: Mapping[str, Any] | None = None,
    ) -> list[NormalizedJob]:
        """İlanları getirir.

        `credentials`: `needs_key` kaynaklar için sistem ayarı. `target`: tek bir panoyu çeken kaynaklar
        için hedef (ör. `{"slug": "...", "company_name": "..."}`). Hata durumunda `core.http.HttpError`.
        """
        ...

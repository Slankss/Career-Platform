"""Himalayas uzaktan çalışma ilanları (anahtarsız; ücretsiz anahtarla sınır yükselir).

Hedef (isteğe bağlı): `{"country": "TR", "max_pages": 10}`. Ülke ya da anahtar sözcük verilirse arama
ucu, verilmezse en yeni ilanları sıralayan liste ucu kullanılır. Sayfa başına 20 ilan gelir.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from app.integrations.job_sources import _common as common
from app.integrations.job_sources import normalize
from app.integrations.job_sources.base import JobQuery, NormalizedJob

LIST_URL = "https://himalayas.app/jobs/api"
SEARCH_URL = "https://himalayas.app/jobs/api/search"
PAGE_SIZE = 20
DEFAULT_PAGES = 10
MAX_PAGES = 50
_SHOWN_COUNTRIES = 3


class Himalayas(common.BaseSource):
    name = "himalayas"
    label = "Himalayas"
    kind = "feed"
    # Anahtarsız sınır düşüktür; bir tarama en çok 10 istek yapar, günde iki tarama yeter.
    min_interval_minutes = 720
    attribution = "Himalayas"
    attribution_url = "https://himalayas.app"
    homepage = "https://himalayas.app"
    credential_service = "jobs.himalayas"
    credential_fields = (
        common.CredentialField(
            "api_key",
            "Himalayas anahtarı",
            required=False,
            help="İsteğe bağlı; sınırı 60 istek/dakikaya çıkarır.",
        ),
    )
    description = (
        "Her meslekten uzaktan çalışma ilanları. Ülke süzgeci desteklenir (ör. TR). Başvuru bağlantısı "
        "değiştirilmeden kullanılır; süresi dolan ilanlar kaldırılmalıdır."
    )

    def fetch(
        self,
        *,
        query: JobQuery | None = None,
        credentials: Mapping[str, Any] | None = None,
        target: Mapping[str, Any] | None = None,
    ) -> list[NormalizedJob]:
        country = normalize.country_code(
            common.as_text((target or {}).get("country")) or (query.country if query else None)
        )
        keywords = common.keywords_text(query)
        token = common.as_text((credentials or {}).get("api_key")).strip()
        items: list[dict[str, Any]] = []
        cursor = ""
        for page in range(_pages(target)):
            url, params = _request(page, cursor, country, keywords)
            data, token = self._page(url, params, token)
            batch = common.as_dicts(data.get("jobs"))
            items.extend(batch)
            total = data.get("totalCount")
            cursor = common.as_text(data.get("nextCursor"))
            if len(batch) < PAGE_SIZE or (isinstance(total, int) and len(items) >= total):
                break
        return common.since_only(common.collect(self._job(item) for item in items), query)

    def _page(self, url: str, params: dict[str, Any], token: str) -> tuple[dict[str, Any], str]:
        if token:
            try:
                data = common.get_json(url, params=params, headers={"Authorization": f"Bearer {token}"})
                return common.expect_dict(data), token
            except common.SourceError as exc:
                if exc.code != "unauthorized":
                    raise
                # Anahtar reddedildiyse anahtarsız sınırla sürdür; tarama boşa gitmesin.
                token = ""
        return common.expect_dict(common.get_json(url, params=params)), token

    def _job(self, item: dict[str, Any]) -> NormalizedJob | None:
        countries = common.as_strings(item.get("locationRestrictions"))
        guid = common.as_text(item.get("guid")) or common.as_text(item.get("applicationLink"))
        categories = [
            *common.as_strings(item.get("parentCategories")),
            *common.as_strings(item.get("categories")),
        ]
        job = self.job(
            job_id=guid,
            url=guid,
            apply_url=item.get("applicationLink"),
            title=item.get("title"),
            company=item.get("companyName"),
            location=_location_label(countries),
            remote=True,
            regions=countries or ["Worldwide"],
            employment_hints=[item.get("employmentType")],
            seniority_hints=common.as_strings(item.get("seniority")),
            salary=normalize.salary_from_numbers(
                item.get("minSalary"),
                item.get("maxSalary"),
                currency=common.as_text(item.get("currency")),
                period=common.as_text(item.get("salaryPeriod")),
            ),
            html=item.get("description"),
            tags=[value.replace("-", " ") for value in categories],
            posted_at=normalize.parse_date(item.get("pubDate")),
            expires_at=normalize.parse_date(item.get("expiryDate")),
            raw={"timezoneRestrictions": item.get("timezoneRestrictions"), "countries": len(countries)},
        )
        if job is not None and len(countries) != 1:
            # Birden çok ülkeye açık ilanın tek bir ülkesi yoktur.
            job.country = job.city = None
        return job


def _request(page: int, cursor: str, country: str | None, keywords: str) -> tuple[str, dict[str, Any]]:
    """Sayfanın adresi ve parametreleri. Arama ucu sayfa numarasıyla, liste ucu imleçle ilerler."""
    if country or keywords:
        params: dict[str, Any] = {"page": page + 1}
        if country:
            params["country"] = country
        if keywords:
            params["q"] = keywords
        return SEARCH_URL, params
    if cursor:
        return LIST_URL, {"limit": PAGE_SIZE, "cursor": cursor}
    # Kaynak `offset` parametresini kaldıracağını duyurdu; yalnız imleç gelmediyse yedek olarak kullanılır.
    return LIST_URL, {"limit": PAGE_SIZE, **({"offset": page * PAGE_SIZE} if page else {})}


def _pages(target: Mapping[str, Any] | None) -> int:
    value = (target or {}).get("max_pages", DEFAULT_PAGES)
    if isinstance(value, bool) or not isinstance(value, int):
        return DEFAULT_PAGES
    return max(1, min(value, MAX_PAGES))


def _location_label(countries: list[str]) -> str:
    if not countries:
        return "Worldwide"
    if len(countries) <= _SHOWN_COUNTRIES:
        return ", ".join(countries)
    return f"{', '.join(countries[:_SHOWN_COUNTRIES])} +{len(countries) - _SHOWN_COUNTRIES}"


PROVIDERS = (Himalayas(),)

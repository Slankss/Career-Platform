"""Careerjet arama API'si v4 (yayıncı anahtarı). Sistem ayarı `jobs.careerjet`: `{"api_key", "locale"}`.

Kullanım koşulu: yalnız iş arayanın kendi aramasında canlı sorgulanır; toplu çekme, biriktirme ve
bağımsız veri ürünü yasaktır. Bu yüzden `storable = False`: sonuçlar ortak kataloğa yazılmaz.
Her istekte aramayı yapan kullanıcının IP adresi ve tarayıcı bilgisi zorunludur; çağıran bunları
`target={"user_ip": ..., "user_agent": ...}` ile verir.
"""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Mapping
from typing import Any

from app.integrations.job_sources import _common as common
from app.integrations.job_sources import normalize
from app.integrations.job_sources.base import JobQuery, NormalizedJob

API_URL = "https://search.api.careerjet.net/v4/query"
MAX_PAGE_SIZE = 100
MAX_PAGE = 10
DEFAULT_LOCALE = "tr_TR"
_LOCALE_RE = re.compile(r"[a-z]{2}_[A-Z]{2}")
_PERIODS = {"Y": "year", "M": "month", "D": "day", "H": "hour"}


class Careerjet(common.BaseSource):
    name = "careerjet"
    label = "Careerjet"
    kind = "api"
    mode = "live_search"
    min_interval_minutes = 1
    needs_key = True
    storable = False
    attribution = "Careerjet"
    attribution_url = "https://www.careerjet.com.tr"
    homepage = "https://www.careerjet.com.tr/partners/api"
    credential_service = "jobs.careerjet"
    credential_fields = (
        common.CredentialField("api_key", "Careerjet API anahtarı"),
        common.CredentialField(
            "locale", "Dil ve ülke", secret=False, required=False, help="Örnek: tr_TR. Boşsa tr_TR."
        ),
    )
    description = (
        "Çok ülkeli ilan araması (Türkiye dahil), her meslekten. Yalnız kullanıcının aramasında canlı "
        "sorgulanır; sonuçlar saklanmaz ve ilan bağlantısı Careerjet'e gider."
    )

    def fetch(
        self,
        *,
        query: JobQuery | None = None,
        credentials: Mapping[str, Any] | None = None,
        target: Mapping[str, Any] | None = None,
    ) -> list[NormalizedJob]:
        key = self.credential(credentials)
        locale = common.as_text((credentials or {}).get("locale")).strip() or DEFAULT_LOCALE
        params: dict[str, Any] = {
            "locale_code": locale if _LOCALE_RE.fullmatch(locale) else DEFAULT_LOCALE,
            "keywords": common.keywords_text(query),
            "location": (query.location if query and query.location else ""),
            "page": min(common.page_number(query), MAX_PAGE),
            "page_size": common.page_size(query, MAX_PAGE_SIZE),
            "user_ip": _user_ip(target),
            "user_agent": _user_agent(target),
        }
        data = common.expect_dict(common.get_json(API_URL, params=params, auth=(key, "")))
        # Konum belirsizse kaynak ilan yerine konum önerileri ("LOCATIONS") döndürür.
        if common.as_text(data.get("type")).upper() not in ("", "JOBS"):
            return []
        jobs = common.collect(self._job(item) for item in common.as_dicts(data.get("jobs")))
        return common.since_only(jobs, query)

    def _job(self, item: dict[str, Any]) -> NormalizedJob | None:
        url = common.as_text(item.get("url"))
        salary = normalize.salary_from_numbers(
            item.get("salary_min"),
            item.get("salary_max"),
            currency=common.as_text(item.get("salary_currency_code")),
            period=_PERIODS.get(common.as_text(item.get("salary_type")).upper()),
        )
        if salary.is_empty:
            salary = normalize.parse_salary(common.as_text(item.get("salary")))
        return self.job(
            job_id=normalize.stable_id(url) if url else "",
            url=url,
            title=normalize.html_to_text(common.as_text(item.get("title"))),
            company=item.get("company"),
            location=item.get("locations"),
            salary=salary,
            html=item.get("description"),
            is_snippet=True,
            posted_at=normalize.parse_date(item.get("date")),
            raw={"site": item.get("site")},
        )


def _user_ip(target: Mapping[str, Any] | None) -> str:
    value = common.as_text((target or {}).get("user_ip")).strip()
    try:
        return str(ipaddress.ip_address(value))
    except ValueError:
        raise common.SourceError(
            "Careerjet araması, aramayı yapan kullanıcının IP adresi olmadan yapılamaz.", code="needs_context"
        ) from None


def _user_agent(target: Mapping[str, Any] | None) -> str:
    value = common.as_text((target or {}).get("user_agent")).strip()[:300]
    if not value:
        raise common.SourceError(
            "Careerjet araması, aramayı yapan kullanıcının tarayıcı bilgisi olmadan yapılamaz.",
            code="needs_context",
        )
    return value


PROVIDERS = (Careerjet(),)

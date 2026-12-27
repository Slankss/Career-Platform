"""Adzuna arama API'si (ücretsiz anahtar). Sistem ayarı `jobs.adzuna`: `{"app_id", "app_key", "country"}`.

Kullanım koşulu: "Adzuna" atfı bağlantılı gösterilir, kapanan ilanlar kaldırılır, yalnız özet metin
kullanılır. Türkiye desteklenen ülkeler arasında değildir; Türkiye aramasında boş sonuç döner.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from app.integrations.job_sources import _common as common
from app.integrations.job_sources import normalize
from app.integrations.job_sources.base import JobQuery, NormalizedJob

API_URL = "https://api.adzuna.com/v1/api/jobs/{country}/search/{page}"
MAX_PAGE_SIZE = 50
DEFAULT_COUNTRY = "gb"
#: Adzuna'nın ülke uçları ve o ülkede maaşın para birimi.
COUNTRY_CURRENCY: dict[str, str] = {
    "gb": "GBP", "us": "USD", "de": "EUR", "fr": "EUR", "nl": "EUR", "at": "EUR", "be": "EUR", "es": "EUR",
    "it": "EUR", "pl": "PLN", "ch": "CHF", "ca": "CAD", "au": "AUD", "nz": "NZD", "in": "INR", "br": "BRL",
    "mx": "MXN", "sg": "SGD", "za": "ZAR",
}  # fmt: skip
_ID_RE = re.compile(r"[A-Za-z0-9]{4,64}")


class Adzuna(common.BaseSource):
    name = "adzuna"
    label = "Adzuna"
    kind = "api"
    mode = "live_search"
    min_interval_minutes = 10
    needs_key = True
    attribution = "Adzuna"
    attribution_url = "https://www.adzuna.com"
    homepage = "https://developer.adzuna.com"
    credential_service = "jobs.adzuna"
    credential_fields = (
        common.CredentialField("app_id", "Adzuna uygulama kimliği", secret=False),
        common.CredentialField("app_key", "Adzuna uygulama anahtarı"),
        common.CredentialField(
            "country",
            "Varsayılan ülke",
            secret=False,
            required=False,
            help="İki harfli ülke kodu (gb, de, nl ...). Boşsa gb. Türkiye desteklenmez.",
        ),
    )
    description = (
        "Avrupa ve bazı başka ülkelerde ilan araması; her meslekten ilan içerir. Türkiye kapsam dışıdır. "
        'Sonuçlar özet metindir ve "Adzuna" atfıyla gösterilir.'
    )

    def fetch(
        self,
        *,
        query: JobQuery | None = None,
        credentials: Mapping[str, Any] | None = None,
        target: Mapping[str, Any] | None = None,
    ) -> list[NormalizedJob]:
        app_id, app_key = self.credential(credentials, "app_id"), self.credential(credentials, "app_key")
        if not _ID_RE.fullmatch(app_id):
            raise common.KeyRequired("Adzuna uygulama kimliği geçersiz; anahtar gerekli.")
        country = _country(query, credentials)
        if country is None:
            return []
        params: dict[str, Any] = {
            "app_id": app_id,
            "app_key": app_key,
            "results_per_page": common.page_size(query, MAX_PAGE_SIZE),
            "content-type": "application/json",
        }
        keywords = common.keywords_text(query)
        if keywords:
            params["what"] = keywords
        if query and query.location:
            params["where"] = query.location
        url = API_URL.format(country=country, page=common.page_number(query))
        data = common.expect_dict(common.get_json(url, params=params, headers={"Accept": "application/json"}))
        jobs = common.collect(self._job(item, country) for item in common.as_dicts(data.get("results")))
        return common.since_only(jobs, query)

    def _job(self, item: dict[str, Any], country: str) -> NormalizedJob | None:
        predicted = common.as_text(item.get("salary_is_predicted")) == "1"
        salary = normalize.Salary()
        if not predicted:
            salary = normalize.salary_from_numbers(
                item.get("salary_min"),
                item.get("salary_max"),
                currency=COUNTRY_CURRENCY[country],
                period="year",
            )
        return self.job(
            job_id=item.get("id"),
            url=item.get("redirect_url"),
            title=normalize.html_to_text(common.as_text(item.get("title"))),
            company=common.as_dict(item.get("company")).get("display_name"),
            location=common.as_dict(item.get("location")).get("display_name"),
            country=country.upper(),
            employment_hints=[item.get("contract_time"), item.get("contract_type")],
            salary=salary,
            html=item.get("description"),
            is_snippet=True,
            tags=[common.as_dict(item.get("category")).get("label")],
            posted_at=normalize.parse_date(item.get("created")),
            raw={"salary_is_predicted": predicted},
        )


def _country(query: JobQuery | None, credentials: Mapping[str, Any] | None) -> str | None:
    """Aranacak ülke ucu; aramada istenen ülke desteklenmiyorsa None (boş sonuç)."""
    if query and query.country:
        code = (normalize.country_code(query.country) or "").lower()
        return code if code in COUNTRY_CURRENCY else None
    configured = common.as_text((credentials or {}).get("country")).strip().lower()
    return configured if configured in COUNTRY_CURRENCY else DEFAULT_COUNTRY


PROVIDERS = (Adzuna(),)

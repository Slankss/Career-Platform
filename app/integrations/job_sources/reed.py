"""Reed arama API'si (ücretsiz anahtar; yalnız Birleşik Krallık ilanları).

Sistem ayarı `jobs.reed`: `{"api_key": "..."}`. Yalnız özet döndürür.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from app.integrations.job_sources import _common as common
from app.integrations.job_sources import normalize
from app.integrations.job_sources.base import JobQuery, NormalizedJob

API_URL = "https://www.reed.co.uk/api/1.0/search"
MAX_PAGE_SIZE = 100


class Reed(common.BaseSource):
    name = "reed"
    label = "Reed"
    kind = "api"
    mode = "live_search"
    min_interval_minutes = 10
    needs_key = True
    attribution = "Reed.co.uk"
    attribution_url = "https://www.reed.co.uk"
    homepage = "https://www.reed.co.uk/developers/jobseeker"
    credential_service = "jobs.reed"
    credential_fields = (common.CredentialField("api_key", "Reed API anahtarı"),)
    description = "Yalnız Birleşik Krallık ilanları; her meslekten. Sonuçlar özet metindir."

    def fetch(
        self,
        *,
        query: JobQuery | None = None,
        credentials: Mapping[str, Any] | None = None,
        target: Mapping[str, Any] | None = None,
    ) -> list[NormalizedJob]:
        key = self.credential(credentials)
        if query and query.country and normalize.country_code(query.country) != "GB":
            return []
        size = common.page_size(query, MAX_PAGE_SIZE)
        params: dict[str, Any] = {
            "resultsToTake": size,
            "resultsToSkip": (common.page_number(query) - 1) * size,
        }
        keywords = common.keywords_text(query)
        if keywords:
            params["keywords"] = keywords
        if query and query.location:
            params["locationName"] = query.location
        data = common.expect_dict(common.get_json(API_URL, params=params, auth=(key, "")))
        jobs = common.collect(self._job(item) for item in common.as_dicts(data.get("results")))
        return common.since_only(jobs, query)

    def _job(self, item: dict[str, Any]) -> NormalizedJob | None:
        return self.job(
            job_id=item.get("jobId"),
            url=item.get("jobUrl"),
            title=item.get("jobTitle"),
            company=item.get("employerName"),
            location=item.get("locationName"),
            country="GB",
            salary=normalize.salary_from_numbers(
                item.get("minimumSalary"),
                item.get("maximumSalary"),
                currency=common.as_text(item.get("currency")) or "GBP",
                period="year",
            ),
            html=item.get("jobDescription"),
            is_snippet=True,
            posted_at=normalize.parse_date(item.get("date")),
            expires_at=normalize.parse_date(item.get("expirationDate")),
        )


PROVIDERS = (Reed(),)

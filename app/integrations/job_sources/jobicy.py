"""Jobicy uzaktan çalışma ilanları (anahtarsız).

Hedef (isteğe bağlı): `{"geo": "turkiye", "industry": "..."}`.

Besleme son 7 günü kapsar; listede görünmeyen ilan kapanmış sayılmaz (`expires_at` kullanılır).
Kaynak, zamanlanmış çekimlerin saat başına (dakika 00) denk getirilmemesini ister.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from app.integrations.job_sources import _common as common
from app.integrations.job_sources import normalize
from app.integrations.job_sources.base import JobQuery, NormalizedJob

API_URL = "https://jobicy.com/api/v2/remote-jobs"
PAGE_SIZE = 50
_FILTER_RE = re.compile(r"[a-z0-9][a-z0-9\-]{1,40}")


class Jobicy(common.BaseSource):
    name = "jobicy"
    label = "Jobicy"
    kind = "feed"
    min_interval_minutes = 360
    attribution = "Jobicy"
    attribution_url = "https://jobicy.com"
    homepage = "https://jobicy.com"
    description = (
        "Her meslekten uzaktan çalışma ilanları (son 7 gün). Bölge süzgeci desteklenir (ör. turkiye). "
        "Kaynak adı ve bağlantısı gösterilir; çekimler saat başına denk getirilmez."
    )

    def fetch(
        self,
        *,
        query: JobQuery | None = None,
        credentials: Mapping[str, Any] | None = None,
        target: Mapping[str, Any] | None = None,
    ) -> list[NormalizedJob]:
        params: dict[str, Any] = {"count": PAGE_SIZE}
        for key in ("geo", "industry"):
            value = common.as_text((target or {}).get(key)).lower()
            if _FILTER_RE.fullmatch(value):
                params[key] = value
        keywords = common.keywords_text(query)
        if keywords:
            params["tag"] = keywords
        data = common.expect_dict(common.get_json(API_URL, params=params))
        jobs = common.collect(self._job(item) for item in common.as_dicts(data.get("jobs")))
        return common.since_only(jobs, query)

    def _job(self, item: dict[str, Any]) -> NormalizedJob | None:
        geo = common.as_text(item.get("jobGeo"))
        return self.job(
            job_id=item.get("id"),
            url=item.get("url"),
            title=item.get("jobTitle"),
            company=item.get("companyName"),
            location=geo,
            remote=True,
            regions=[geo or "Anywhere"],
            employment_hints=[item.get("jobType")],
            seniority_hints=[common.as_text(item.get("jobLevel"))],
            salary=_salary(item),
            html=item.get("jobDescription"),
            text="" if item.get("jobDescription") else item.get("jobExcerpt"),
            tags=item.get("jobIndustry"),
            posted_at=normalize.parse_date(item.get("pubDate")),
            expires_at=normalize.parse_date(item.get("expiryDate")),
        )


def _salary(item: dict[str, Any]) -> normalize.Salary:
    currency = common.as_text(item.get("salaryCurrency"))
    annual = normalize.salary_from_numbers(
        item.get("annualSalaryMin"), item.get("annualSalaryMax"), currency=currency, period="year"
    )
    if not annual.is_empty:
        return annual
    return normalize.salary_from_numbers(
        item.get("salaryMin"),
        item.get("salaryMax"),
        currency=currency,
        period=common.as_text(item.get("salaryPeriod")),
    )


PROVIDERS = (Jobicy(),)

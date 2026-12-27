"""Ashby herkese açık ilan ucu (anahtarsız). Hedef: `{"slug": "<pano adı>"}`."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from app.integrations.job_sources import _common as common
from app.integrations.job_sources import normalize
from app.integrations.job_sources.base import JobQuery, NormalizedJob

API_URL = "https://api.ashbyhq.com/posting-api/job-board/{slug}"
_CAMEL_RE = re.compile(r"(?<=[a-z])(?=[A-Z])")


class Ashby(common.BaseSource):
    name = "ashby"
    label = "Ashby"
    kind = "ats"
    requires_target = True
    min_interval_minutes = 360
    homepage = "https://www.ashbyhq.com"
    description = "Şirketin Ashby panosundaki açık ilanlar; varsa maaş aralığıyla."

    def fetch(
        self,
        *,
        query: JobQuery | None = None,
        credentials: Mapping[str, Any] | None = None,
        target: Mapping[str, Any] | None = None,
    ) -> list[NormalizedJob]:
        slug = self.slug(target)
        data = common.expect_dict(
            common.get_json(API_URL.format(slug=slug), params={"includeCompensation": "true"})
        )
        company = common.company_name(target, slug)
        listed = [item for item in common.as_dicts(data.get("jobs")) if item.get("isListed") is not False]
        return common.apply_query(common.collect(self._job(item, company) for item in listed), query)

    def _job(self, item: dict[str, Any], company: str) -> NormalizedJob | None:
        address = common.as_dict(common.as_dict(item.get("address")).get("postalAddress"))
        secondary = [
            common.as_text(x.get("location")) for x in common.as_dicts(item.get("secondaryLocations"))
        ]
        location = common.as_text(item.get("location"))
        workplace = common.as_text(item.get("workplaceType")).lower()
        return self.job(
            job_id=item.get("id"),
            url=item.get("jobUrl"),
            apply_url=item.get("applyUrl"),
            title=item.get("title"),
            company=company,
            location=location,
            country=address.get("addressCountry"),
            city=address.get("addressLocality"),
            remote=True if workplace == "remote" or item.get("isRemote") is True else None,
            hybrid=True if workplace == "hybrid" else None,
            onsite=True if workplace == "onsite" else None,
            regions=[location, common.as_text(address.get("addressCountry")), *secondary],
            employment_hints=[_CAMEL_RE.sub(" ", common.as_text(item.get("employmentType")))],
            salary=_salary(common.as_dict(item.get("compensation"))),
            html=item.get("descriptionHtml"),
            text=item.get("descriptionPlain"),
            tags=[item.get("department"), item.get("team")],
            posted_at=normalize.parse_date(item.get("publishedAt")),
            raw={"department": item.get("department"), "team": item.get("team"), "secondary": secondary[:20]},
        )


def _salary(compensation: dict[str, Any]) -> normalize.Salary:
    for component in common.as_dicts(compensation.get("summaryComponents")):
        if component.get("compensationType") == "Salary":
            pay = normalize.salary_from_numbers(
                component.get("minValue"),
                component.get("maxValue"),
                currency=common.as_text(component.get("currencyCode")),
                period=common.as_text(component.get("interval")),
            )
            if not pay.is_empty:
                return pay
    return normalize.parse_salary(common.as_text(compensation.get("scrapeableCompensationSalarySummary")))


PROVIDERS = (Ashby(),)

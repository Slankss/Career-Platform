"""Lever ilan uçları (anahtarsız). Hedef: `{"slug": "<site>"}`; AB'de barındırılan panolar ayrı kaynaktır."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from app.integrations.job_sources import _common as common
from app.integrations.job_sources import normalize
from app.integrations.job_sources.base import JobQuery, NormalizedJob

PAGE_SIZE = 100
MAX_PAGES = 30
_WORKPLACE = {"remote": "remote", "hybrid": "hybrid", "on-site": "onsite", "onsite": "onsite"}


class Lever(common.BaseSource):
    name = "lever"
    label = "Lever"
    kind = "ats"
    requires_target = True
    min_interval_minutes = 360
    homepage = "https://www.lever.co"
    description = "Şirketin Lever panosundaki açık ilanlar, tam açıklamayla."
    api_host = "api.lever.co"

    def fetch(
        self,
        *,
        query: JobQuery | None = None,
        credentials: Mapping[str, Any] | None = None,
        target: Mapping[str, Any] | None = None,
    ) -> list[NormalizedJob]:
        slug = self.slug(target)
        company = common.company_name(target, slug)
        items: list[dict[str, Any]] = []
        for page in range(MAX_PAGES):
            payload = common.get_json(
                f"https://{self.api_host}/v0/postings/{slug}",
                params={"mode": "json", "skip": page * PAGE_SIZE, "limit": PAGE_SIZE},
            )
            batch = common.expect_list(payload)
            items.extend(common.as_dicts(batch))
            if len(batch) < PAGE_SIZE:
                break
        return common.apply_query(common.collect(self._job(item, company) for item in items), query)

    def _job(self, item: dict[str, Any], company: str) -> NormalizedJob | None:
        categories = common.as_dict(item.get("categories"))
        locations = common.as_strings(categories.get("allLocations"))
        location = ", ".join(dict.fromkeys(locations)) or common.as_text(categories.get("location"))
        workplace = _WORKPLACE.get(common.as_text(item.get("workplaceType")).lower())
        pay = common.as_dict(item.get("salaryRange"))
        return self.job(
            job_id=item.get("id"),
            url=item.get("hostedUrl"),
            apply_url=item.get("applyUrl"),
            title=item.get("text"),
            company=company,
            location=location,
            country=item.get("country"),
            remote=True if workplace == "remote" else None,
            hybrid=True if workplace == "hybrid" else None,
            onsite=True if workplace == "onsite" else None,
            employment_hints=[categories.get("commitment")],
            salary=normalize.salary_from_numbers(
                pay.get("min"), pay.get("max"), currency=pay.get("currency"), period=pay.get("interval")
            ),
            html=_description(item),
            tags=[categories.get("team"), categories.get("department")],
            posted_at=normalize.parse_date(item.get("createdAt")),
            raw={"categories": categories, "workplaceType": item.get("workplaceType")},
        )


class LeverEU(Lever):
    name = "lever_eu"
    label = "Lever (AB)"
    description = "AB'de barındırılan Lever panoları (jobs.eu.lever.co)."
    api_host = "api.eu.lever.co"


def _description(item: dict[str, Any]) -> str:
    """Açıklama üç parçadır: giriş, başlıklı listeler ve kapanış."""
    parts = [common.as_text(item.get("description"))]
    for section in common.as_dicts(item.get("lists")):
        parts.append(f"<h3>{normalize.escape(common.as_text(section.get('text')))}</h3>")
        parts.append(f"<ul>{common.as_text(section.get('content'))}</ul>")
    parts.append(common.as_text(item.get("additional")))
    return "".join(part for part in parts if part)


PROVIDERS = (Lever(), LeverEU())

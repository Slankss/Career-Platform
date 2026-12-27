"""Workable kariyer sayfası ucu (anahtarsız). Hedef: `{"slug": "<hesap alt adı>"}`.

Belgelenen `www.workable.com/api/accounts/{sub}` adresi bu uca yönlenir; doğrudan hedef kullanılır.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from app.integrations.job_sources import _common as common
from app.integrations.job_sources import normalize
from app.integrations.job_sources.base import JobQuery, NormalizedJob

API_URL = "https://apply.workable.com/api/v1/widget/accounts/{slug}"


class Workable(common.BaseSource):
    name = "workable"
    label = "Workable"
    kind = "ats"
    requires_target = True
    # Sık istekte 429 verdiği bildiriliyor; günde en çok iki tarama.
    min_interval_minutes = 720
    homepage = "https://www.workable.com"
    description = "Şirketin Workable kariyer sayfasındaki açık ilanlar, tam açıklamayla."

    def fetch(
        self,
        *,
        query: JobQuery | None = None,
        credentials: Mapping[str, Any] | None = None,
        target: Mapping[str, Any] | None = None,
    ) -> list[NormalizedJob]:
        slug = self.slug(target)
        data = common.expect_dict(common.get_json(API_URL.format(slug=slug), params={"details": "true"}))
        company = common.as_text(data.get("name")) or common.company_name(target, slug)
        jobs = common.collect(self._job(item, company) for item in common.as_dicts(data.get("jobs")))
        return common.apply_query(jobs, query)

    def _job(self, item: dict[str, Any], company: str) -> NormalizedJob | None:
        places = [_place(item)] + [_place(extra) for extra in common.as_dicts(item.get("locations"))]
        location = "; ".join(dict.fromkeys(place for place in places if place))
        return self.job(
            job_id=item.get("shortcode") or item.get("code"),
            url=item.get("url") or item.get("shortlink"),
            apply_url=item.get("application_url"),
            title=item.get("title"),
            company=company,
            location=location,
            country=item.get("country"),
            city=item.get("city"),
            remote=True if item.get("telecommuting") is True else None,
            employment_hints=[item.get("employment_type")],
            seniority_hints=[common.as_text(item.get("experience"))],
            html=item.get("description"),
            tags=[item.get("department"), item.get("function"), item.get("industry")],
            posted_at=normalize.parse_date(item.get("published_on") or item.get("created_at")),
            raw={"department": item.get("department"), "experience": item.get("experience")},
        )


def _place(item: dict[str, Any]) -> str:
    parts = [common.as_text(item.get(key)) for key in ("city", "state", "region", "country")]
    return ", ".join(dict.fromkeys(part for part in parts if part))


PROVIDERS = (Workable(),)

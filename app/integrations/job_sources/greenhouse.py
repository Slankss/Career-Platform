"""Greenhouse iş panosu (anahtarsız, herkese açık). Hedef: `{"slug": "<pano belirteci>"}`."""

from __future__ import annotations

import html as htmllib
from collections.abc import Mapping
from typing import Any

from app.integrations.job_sources import _common as common
from app.integrations.job_sources import normalize
from app.integrations.job_sources.base import JobQuery, NormalizedJob

API_URL = "https://boards-api.greenhouse.io/v1/boards/{slug}/jobs"


class Greenhouse(common.BaseSource):
    name = "greenhouse"
    label = "Greenhouse"
    kind = "ats"
    requires_target = True
    min_interval_minutes = 360
    homepage = "https://www.greenhouse.com"
    description = "Şirketin Greenhouse panosundaki açık ilanların tamamı, tam açıklamayla."

    def fetch(
        self,
        *,
        query: JobQuery | None = None,
        credentials: Mapping[str, Any] | None = None,
        target: Mapping[str, Any] | None = None,
    ) -> list[NormalizedJob]:
        slug = self.slug(target)
        data = common.expect_dict(common.get_json(API_URL.format(slug=slug), params={"content": "true"}))
        fallback = common.company_name(target, slug)
        jobs = common.collect(self._job(item, fallback) for item in common.as_dicts(data.get("jobs")))
        return common.apply_query(jobs, query)

    def _job(self, item: dict[str, Any], fallback: str) -> NormalizedJob | None:
        departments = [common.as_text(d.get("name")) for d in common.as_dicts(item.get("departments"))]
        offices = [common.as_text(o.get("name")) for o in common.as_dicts(item.get("offices"))]
        return self.job(
            job_id=item.get("id"),
            url=item.get("absolute_url"),
            title=item.get("title"),
            company=common.as_text(item.get("company_name")) or fallback,
            location=common.as_dict(item.get("location")).get("name"),
            # Greenhouse açıklamayı HTML varlıklarıyla kaçışlı gönderir.
            html=htmllib.unescape(common.as_text(item.get("content"))),
            tags=departments,
            posted_at=normalize.parse_date(item.get("first_published") or item.get("updated_at")),
            expires_at=normalize.parse_date(item.get("application_deadline")),
            raw={
                "departments": departments,
                "offices": offices,
                "requisition_id": item.get("requisition_id"),
            },
        )


PROVIDERS = (Greenhouse(),)

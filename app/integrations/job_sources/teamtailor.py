"""Teamtailor kariyer sitesi RSS beslemesi (anahtarsız). Hedef: `{"slug": "<kariyer alan adı>"}`.

Teamtailor siteleri çoğunlukla şirketin kendi alan adındadır (ör. `kariyer.ornek.com`); bu yüzden hedef
bir pano adı değil alan adıdır.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from xml.etree.ElementTree import Element

from app.integrations.job_sources import _common as common
from app.integrations.job_sources import normalize
from app.integrations.job_sources.base import JobQuery, NormalizedJob

PAGE_SIZE = 200
MAX_PAGES = 10
_REMOTE_STATUS = {"fully": "remote", "hybrid": "hybrid", "none": "onsite"}


class Teamtailor(common.BaseSource):
    name = "teamtailor"
    label = "Teamtailor"
    kind = "ats"
    requires_target = True
    min_interval_minutes = 360
    homepage = "https://www.teamtailor.com"
    description = "Şirketin Teamtailor kariyer sitesindeki ilanlar. Hedef, kariyer sitesinin alan adıdır."

    def fetch(
        self,
        *,
        query: JobQuery | None = None,
        credentials: Mapping[str, Any] | None = None,
        target: Mapping[str, Any] | None = None,
    ) -> list[NormalizedJob]:
        host = self.host(target)
        jobs: list[NormalizedJob | None] = []
        for page in range(MAX_PAGES):
            root = common.get_xml(
                f"https://{host}/jobs.rss", params={"per_page": PAGE_SIZE, "offset": page * PAGE_SIZE}
            )
            channel = next(common.children(root, "channel"), root)
            company = common.company_name(target, common.child_text(channel, "title"))
            items = list(common.children(channel, "item"))
            jobs.extend(self._job(item, company) for item in items)
            if len(items) < PAGE_SIZE:
                break
        return common.apply_query(common.collect(jobs), query)

    def _job(self, item: Element, company: str) -> NormalizedJob | None:
        places = [_place(node) for node in common.descendants(item, "location")]
        status = _REMOTE_STATUS.get(common.child_text(item, "remoteStatus").lower())
        first = next(common.descendants(item, "location"), None)
        link = common.child_text(item, "link")
        return self.job(
            job_id=common.child_text(item, "guid") or link,
            url=link,
            title=common.child_text(item, "title"),
            company=company,
            location="; ".join(dict.fromkeys(place for place in places if place)),
            country=common.child_text(first, "country") if first is not None else None,
            city=common.child_text(first, "city") if first is not None else None,
            remote=True if status == "remote" else None,
            hybrid=True if status == "hybrid" else None,
            onsite=True if status == "onsite" else None,
            html=common.child_text(item, "description"),
            tags=[common.child_text(item, "department"), common.child_text(item, "role")],
            posted_at=normalize.parse_date(common.child_text(item, "pubDate")),
        )


def _place(node: Element) -> str:
    parts = [
        common.child_text(node, "city") or common.child_text(node, "name"),
        common.child_text(node, "country"),
    ]
    return ", ".join(dict.fromkeys(part for part in parts if part))


PROVIDERS = (Teamtailor(),)

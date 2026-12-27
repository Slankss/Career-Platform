"""Arbeitnow iş panosu (anahtarsız, Avrupa ağırlıklı). Hedef (isteğe bağlı): `{"max_pages": 3}`."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from app.integrations.job_sources import _common as common
from app.integrations.job_sources import normalize
from app.integrations.job_sources.base import JobQuery, NormalizedJob

API_URL = "https://www.arbeitnow.com/api/job-board-api"
DEFAULT_PAGES = 3
MAX_PAGES = 10


class Arbeitnow(common.BaseSource):
    name = "arbeitnow"
    label = "Arbeitnow"
    kind = "feed"
    # Kaynak saatlik güncellenir ve "kötüye kullanmayın" der; sayfa başına 300 ilan gelir.
    min_interval_minutes = 360
    attribution = "Arbeitnow"
    attribution_url = "https://www.arbeitnow.com"
    homepage = "https://www.arbeitnow.com"
    description = "Avrupa (özellikle Almanya) ilanları; her meslekten, tam açıklamayla. Maaş bilgisi vermez."

    def fetch(
        self,
        *,
        query: JobQuery | None = None,
        credentials: Mapping[str, Any] | None = None,
        target: Mapping[str, Any] | None = None,
    ) -> list[NormalizedJob]:
        items: list[dict[str, Any]] = []
        for page in range(1, _pages(target) + 1):
            data = common.expect_dict(common.get_json(API_URL, params={"page": page}))
            batch = common.as_dicts(data.get("data"))
            items.extend(batch)
            if not batch or not common.as_dict(data.get("links")).get("next"):
                break
            if query and query.since and _oldest(batch, query):
                break
        return common.apply_query(common.collect(self._job(item) for item in items), query)

    def _job(self, item: dict[str, Any]) -> NormalizedJob | None:
        return self.job(
            job_id=item.get("slug"),
            url=item.get("url"),
            title=item.get("title"),
            company=item.get("company_name"),
            location=item.get("location"),
            remote=True if item.get("remote") is True else None,
            employment_hints=[item.get("job_types")],
            seniority_hints=common.as_strings(item.get("job_types")),
            html=item.get("description"),
            tags=item.get("tags"),
            posted_at=normalize.parse_date(item.get("created_at")),
        )


def _pages(target: Mapping[str, Any] | None) -> int:
    value = (target or {}).get("max_pages", DEFAULT_PAGES)
    if isinstance(value, bool) or not isinstance(value, int):
        return DEFAULT_PAGES
    return max(1, min(value, MAX_PAGES))


def _oldest(batch: list[dict[str, Any]], query: JobQuery) -> bool:
    """Liste yeniden eskiye sıralıdır: sayfanın son ilanı alt sınırdan eskiyse sonraki sayfa gereksizdir."""
    last = normalize.parse_date(batch[-1].get("created_at"))
    return bool(last and query.since and last < query.since)


PROVIDERS = (Arbeitnow(),)

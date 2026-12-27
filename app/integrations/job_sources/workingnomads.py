"""Working Nomads uzaktan çalışma ilanları (anahtarsız JSON; resmî belge ve koşul metni bulunamadı)."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from app.integrations.job_sources import _common as common
from app.integrations.job_sources import normalize
from app.integrations.job_sources.base import JobQuery, NormalizedJob

API_URL = "https://www.workingnomads.com/api/exposed_jobs/"
_ID_RE = re.compile(r"/(\d{3,})/?(?:$|\?)")


class WorkingNomads(common.BaseSource):
    name = "workingnomads"
    label = "Working Nomads"
    kind = "feed"
    # Yayınlanmış bir sınır yok; belgesiz uç olduğu için seyrek çekilir.
    min_interval_minutes = 720
    attribution = "Working Nomads"
    attribution_url = "https://www.workingnomads.com"
    homepage = "https://www.workingnomads.com"
    description = (
        "Her meslekten uzaktan çalışma ilanları. Kaynağın yayınlanmış kullanım koşulu yoktur; "
        "seyrek çekilir ve kaynak bağlantısıyla gösterilir."
    )

    def fetch(
        self,
        *,
        query: JobQuery | None = None,
        credentials: Mapping[str, Any] | None = None,
        target: Mapping[str, Any] | None = None,
    ) -> list[NormalizedJob]:
        items = common.as_dicts(common.expect_list(common.get_json(API_URL)))
        return common.apply_query(common.collect(self._job(item) for item in items), query)

    def _job(self, item: dict[str, Any]) -> NormalizedJob | None:
        url = common.as_text(item.get("url"))
        match = _ID_RE.search(url)
        location = common.as_text(item.get("location"))
        return self.job(
            job_id=match.group(1) if match else (normalize.stable_id(url) if url else ""),
            url=url,
            title=item.get("title"),
            company=item.get("company_name"),
            location=location,
            remote=True,
            regions=[location] if location else [],
            html=item.get("description"),
            tags=[item.get("category_name"), *common.as_text(item.get("tags")).split(",")],
            posted_at=normalize.parse_date(item.get("pub_date")),
        )


PROVIDERS = (WorkingNomads(),)

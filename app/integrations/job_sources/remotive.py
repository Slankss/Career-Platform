"""Remotive uzaktan çalışma ilanları (anahtarsız, düşük sıklık).

Kullanım koşulu: günde en çok 4 çekim (dakikada 2'den fazlası engellenir), kaynak adı ve bağlantısı
zorunlu, ilanlar başka iş panolarına aktarılmaz. Genel uç az sayıda ilan döndürür.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from app.integrations.job_sources import _common as common
from app.integrations.job_sources import normalize
from app.integrations.job_sources.base import JobQuery, NormalizedJob

API_URL = "https://remotive.com/api/remote-jobs"


class Remotive(common.BaseSource):
    name = "remotive"
    label = "Remotive"
    kind = "feed"
    # Günde en çok 4 çekim isteniyor; pay bırakmak için günde iki.
    min_interval_minutes = 720
    attribution = "Remotive"
    attribution_url = "https://remotive.com"
    homepage = "https://remotive.com"
    description = (
        "Uzaktan çalışma ilanları; az sayıda ilan verir. Günde en çok iki kez çekilir, kaynak adı ve "
        "bağlantısı gösterilir."
    )

    def fetch(
        self,
        *,
        query: JobQuery | None = None,
        credentials: Mapping[str, Any] | None = None,
        target: Mapping[str, Any] | None = None,
    ) -> list[NormalizedJob]:
        params: dict[str, Any] = {}
        keywords = common.keywords_text(query)
        if keywords:
            params["search"] = keywords
        data = common.expect_dict(common.get_json(API_URL, params=params or None, retries=0))
        jobs = common.collect(self._job(item) for item in common.as_dicts(data.get("jobs")))
        return common.since_only(jobs, query)

    def _job(self, item: dict[str, Any]) -> NormalizedJob | None:
        location = common.as_text(item.get("candidate_required_location"))
        return self.job(
            job_id=item.get("id"),
            url=item.get("url"),
            title=item.get("title"),
            company=item.get("company_name"),
            location=location,
            remote=True,
            regions=[location or "Worldwide"],
            employment_hints=[item.get("job_type")],
            salary=normalize.parse_salary(common.as_text(item.get("salary"))),
            html=item.get("description"),
            tags=[item.get("category"), *common.as_strings(item.get("tags"))],
            posted_at=normalize.parse_date(item.get("publication_date")),
        )


PROVIDERS = (Remotive(),)

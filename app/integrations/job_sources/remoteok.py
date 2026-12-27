"""Remote OK ilan beslemesi (anahtarsız).

Kullanım koşulu: ilan Remote OK'e takip edilebilir (nofollow olmayan) bağlantıyla ve kaynak adıyla
gösterilir; logo izinsiz kullanılmaz. `attribution_url` ve ilanın `url` alanı bu bağlantıdır.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from app.integrations.job_sources import _common as common
from app.integrations.job_sources import normalize
from app.integrations.job_sources.base import JobQuery, NormalizedJob

API_URL = "https://remoteok.com/api"


class RemoteOK(common.BaseSource):
    name = "remoteok"
    label = "Remote OK"
    kind = "feed"
    min_interval_minutes = 360
    attribution = "Remote OK"
    attribution_url = "https://remoteok.com"
    homepage = "https://remoteok.com"
    description = (
        "Uzaktan çalışma ilanları (çoğu teknoloji, bir kısmı başka alanlardan). İlan, Remote OK'e takip "
        "edilebilir bağlantı ve kaynak adıyla gösterilir."
    )

    def fetch(
        self,
        *,
        query: JobQuery | None = None,
        credentials: Mapping[str, Any] | None = None,
        target: Mapping[str, Any] | None = None,
    ) -> list[NormalizedJob]:
        # İlk öğe ilan değil kullanım koşulu notudur; kimliği olmadığı için kendiliğinden atlanır.
        items = common.as_dicts(common.expect_list(common.get_json(API_URL)))
        return common.apply_query(common.collect(self._job(item) for item in items), query)

    def _job(self, item: dict[str, Any]) -> NormalizedJob | None:
        location = common.as_text(item.get("location"))
        return self.job(
            job_id=item.get("id"),
            url=item.get("url"),
            apply_url=item.get("apply_url"),
            title=item.get("position"),
            company=item.get("company"),
            location=location,
            remote=True,
            regions=[location] if location else [],
            salary=normalize.salary_from_numbers(
                item.get("salary_min"), item.get("salary_max"), currency="USD", period="year"
            ),
            html=item.get("description"),
            tags=item.get("tags"),
            posted_at=normalize.parse_date(item.get("date") or item.get("epoch")),
        )


PROVIDERS = (RemoteOK(),)

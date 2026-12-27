"""Jooble arama API'si (ücretsiz anahtar, günde 100 istek; anahtar ülke alan adına özeldir).

Sistem ayarı `jobs.jooble`: `{"api_key": "...", "host": "tr.jooble.org"}` (`host` isteğe bağlı).
Yalnız özet döndürür; tam metin için ilana gidilir.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from app.integrations.job_sources import _common as common
from app.integrations.job_sources import normalize
from app.integrations.job_sources.base import JobQuery, NormalizedJob

DEFAULT_HOST = "jooble.org"
MAX_PAGE_SIZE = 50
_HOST_RE = re.compile(r"(?:[a-z]{2}\.)?jooble\.org")
_KEY_RE = re.compile(r"[A-Za-z0-9\-]{8,100}")


class Jooble(common.BaseSource):
    name = "jooble"
    label = "Jooble"
    kind = "api"
    mode = "live_search"
    # Günde 100 istek hakkı var; aynı arama 15 dakikadan sık yinelenmez.
    min_interval_minutes = 15
    needs_key = True
    attribution = "Jooble"
    attribution_url = "https://jooble.org"
    homepage = "https://jooble.org/api/about"
    credential_service = "jobs.jooble"
    credential_fields = (
        common.CredentialField("api_key", "Jooble API anahtarı"),
        common.CredentialField(
            "host",
            "Jooble alan adı",
            secret=False,
            required=False,
            help="Anahtarın alındığı ülke alan adı, ör. tr.jooble.org. Boşsa jooble.org.",
        ),
    )
    description = (
        "Çok ülkeli ilan araması; her meslekten ilan içerir. Ücretsiz anahtarla günde 100 istek. "
        "Türkiye ilanları için tr.jooble.org anahtarı gerekir. Sonuçlar özet metindir."
    )

    def fetch(
        self,
        *,
        query: JobQuery | None = None,
        credentials: Mapping[str, Any] | None = None,
        target: Mapping[str, Any] | None = None,
    ) -> list[NormalizedJob]:
        key = self.credential(credentials)
        host = common.as_text((credentials or {}).get("host")).strip().lower() or DEFAULT_HOST
        if not _KEY_RE.fullmatch(key) or not _HOST_RE.fullmatch(host):
            raise common.KeyRequired("Jooble anahtarı ya da alan adı geçersiz; anahtar gerekli.")
        body = {
            "keywords": common.keywords_text(query),
            "location": (query.location if query and query.location else ""),
            "page": str(common.page_number(query)),
            "ResultOnPage": str(common.page_size(query, MAX_PAGE_SIZE)),
        }
        data = common.expect_dict(common.post_json(f"https://{host}/api/{key}", json=body))
        jobs = common.collect(self._job(item) for item in common.as_dicts(data.get("jobs")))
        return common.since_only(jobs, query)

    def _job(self, item: dict[str, Any]) -> NormalizedJob | None:
        link = common.as_text(item.get("link"))
        return self.job(
            job_id=item.get("id") or (normalize.stable_id(link) if link else ""),
            url=link,
            title=normalize.html_to_text(common.as_text(item.get("title"))),
            company=item.get("company"),
            location=item.get("location"),
            workplace_hints=[common.as_text(item.get("type"))],
            employment_hints=[item.get("type")],
            salary=normalize.parse_salary(common.as_text(item.get("salary"))),
            html=item.get("snippet"),
            is_snippet=True,
            posted_at=normalize.parse_date(item.get("updated")),
            raw={"origin": item.get("source")},
        )


PROVIDERS = (Jooble(),)

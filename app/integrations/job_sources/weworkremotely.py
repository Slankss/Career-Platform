"""We Work Remotely RSS beslemesi (anahtarsız; VARSAYILAN OLARAK KAPALI).

RSS için atıf yeterli görünse de sitenin API koşulları veriyi kopyalamayı ve saklamayı yasaklıyor;
koşul sayfası doğrulanamadı. Yönetici koşulları okuyup açmadıkça bu kaynak çalıştırılmaz.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any
from xml.etree.ElementTree import Element

from app.integrations.job_sources import _common as common
from app.integrations.job_sources import normalize
from app.integrations.job_sources.base import JobQuery, NormalizedJob

FEED_URL = "https://weworkremotely.com/remote-jobs.rss"
_FLAG_RE = re.compile(r"[\U0001F1E6-\U0001F1FF]+")
_AND_RE = re.compile(r"^\s*and\s+", re.I)


class WeWorkRemotely(common.BaseSource):
    name = "weworkremotely"
    label = "We Work Remotely"
    kind = "feed"
    min_interval_minutes = 720
    attribution = "We Work Remotely"
    attribution_url = "https://weworkremotely.com"
    homepage = "https://weworkremotely.com"
    enabled_by_default = False
    description = (
        "Uzaktan çalışma ilanları (RSS). Kullanım koşulları belirsiz olduğu için kapalı gelir; açmadan "
        "önce sitenin koşullarını okuyun."
    )

    def fetch(
        self,
        *,
        query: JobQuery | None = None,
        credentials: Mapping[str, Any] | None = None,
        target: Mapping[str, Any] | None = None,
    ) -> list[NormalizedJob]:
        root = common.get_xml(FEED_URL)
        items = common.descendants(root, "item")
        return common.apply_query(common.collect(self._job(item) for item in items), query)

    def _job(self, item: Element) -> NormalizedJob | None:
        company, _, title = common.child_text(item, "title").partition(": ")
        if not title:
            company, title = "", company
        region = common.child_text(item, "region")
        countries = _names(common.child_text(item, "country"))
        guid = common.child_text(item, "guid")
        link = normalize.strip_tracking(common.child_text(item, "link")) or normalize.http_url(guid)
        return self.job(
            job_id=guid or link,
            url=link,
            title=title,
            company=company,
            location=region,
            remote=True,
            # Ülke listesi verilmişse bağlayıcı olan odur: "Anywhere in the World" yazsa bile ilan
            # yalnız sayılan ülkelere açıktır.
            regions=countries or ([region] if region else []),
            employment_hints=[common.child_text(item, "type")],
            html=common.child_text(item, "description"),
            tags=[common.child_text(item, "category"), *_names(common.child_text(item, "skills"))],
            posted_at=normalize.parse_date(common.child_text(item, "pubDate")),
            expires_at=normalize.parse_date(common.child_text(item, "expires_at")),
        )


def _names(value: str) -> list[str]:
    """`"🇩🇪 Germany, 🇫🇷 France, and 🇹🇷 Türkiye"` -> adlar (bayraklar ve sondaki "and" atılır)."""
    names = (_AND_RE.sub("", name).strip() for name in _FLAG_RE.sub("", value).split(","))
    return [name for name in names if name]


PROVIDERS = (WeWorkRemotely(),)

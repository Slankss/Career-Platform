"""Workday kariyer sitesi ilan ucu (anahtarsız). Hedef: `{"slug": "<kiracı>.wd<N>.<site>"}`.

Ör. `https://ornek.wd3.myworkdayjobs.com/Kariyer` için pano adı `ornek.wd3.Kariyer` olur (site adı
büyük/küçük harfe duyarlıdır). Kariyer sayfasının kendi kullandığı JSON ucu okunur; belgesizdir ve haber
verilmeden değişebilir.

Liste ucu 20'şer ilan verir; kimlik, tarih ve açıklama içermez. Açıklama ilan başına ayrı istekle gelir:
her taramada en çok `detail_limit` ilanın ayrıntısı çekilir, `known_ids` içindekiler atlanır. Ayrıntısı
çekilmeyen ilan özet sayılır.

Birçok işveren bu ucu bot korumasının (Cloudflare sınaması) arkasında tutar. Bu durum ayrı bir hata olarak
bildirilir; yeniden denenmez ve tarayıcı taklit edilmez.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from app.core import http
from app.core.text import normalize_ws
from app.core.timeutil import utcnow
from app.integrations.job_sources import _common as common
from app.integrations.job_sources import normalize
from app.integrations.job_sources.base import JobQuery, NormalizedJob

API_URL = "https://{host}/wday/cxs/{tenant}/{site}"
PUBLIC_URL = "https://{host}/{site}{path}"
#: Ucun kabul ettiği en büyük sayfa boyu.
PAGE_SIZE = 20
#: Tarama başına en çok liste isteği (25 x 20 = 500 ilan).
MAX_PAGES = 25
DEFAULT_DETAIL_LIMIT = 40
BLOCKED_CODE = "blocked"
BLOCKED_MESSAGE = (
    "Bu işveren Workday kariyer sayfasının otomatik okunmasını engelliyor. İlanları izlemek için sayfayı "
    "“Sayfa takibi”ne ekleyin ya da işverenin e-posta ilan bildirimlerini kullanın."
)
_HEADERS = {"Accept": "application/json", "Accept-Language": "en-US"}
_TENANT_RE = re.compile(r"[a-z0-9][a-z0-9\-]{0,62}")
_POD_RE = re.compile(r"wd\d{1,4}")
_SITE_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_\-]{0,99}")
#: `/job/<konum>/<unvan>_<talep no>`; yol parçaları dışında hiçbir şey (sorgu, çapa, "..") kabul edilmez.
_PATH_RE = re.compile(r"/job(?:/[\w.~%\-]{1,200}){1,4}")
_MANY_LOCATIONS_RE = re.compile(r"\d+\s+locations?", re.I)
_DAYS_AGO_RE = re.compile(r"posted (\d{1,3}) days? ago")


@dataclass(frozen=True, slots=True)
class _Board:
    host: str
    tenant: str
    site: str

    @property
    def api(self) -> str:
        return API_URL.format(host=self.host, tenant=self.tenant, site=self.site)


class Workday(common.BaseSource):
    name = "workday"
    label = "Workday"
    kind = "ats"
    requires_target = True
    min_interval_minutes = 720
    #: Pano adının site bölümü büyük/küçük harfe duyarlıdır.
    slug_case_sensitive = True
    homepage = "https://www.workday.com"
    description = (
        "Şirketin Workday kariyer sitesindeki ilanlar. Pano adı `kiracı.wdN.site` biçimindedir; kariyer "
        "sayfasının adresini yapıştırmak yeterlidir. Bazı işverenler otomatik okumayı engeller; o durumda "
        "sayfa takibi ya da e-posta bildirimi kullanılır."
    )

    def canonical_slug(self, slug: str) -> str:
        """Kiracı ve `wdN` harfe duyarsızdır (küçültülür); site adı olduğu gibi kalır."""
        parts = slug.split(".", 2)
        return ".".join([*(part.lower() for part in parts[:2]), *parts[2:]])

    def fetch(
        self,
        *,
        query: JobQuery | None = None,
        credentials: Mapping[str, Any] | None = None,
        target: Mapping[str, Any] | None = None,
    ) -> list[NormalizedJob]:
        board = self._board(target)
        deadline = common.Deadline()
        items, truncated = self._list(board, deadline)
        known = _known_ids(target)
        budget = _detail_limit(target)
        company = common.company_name(target, board.tenant)
        jobs: list[NormalizedJob | None] = []
        for item in items:
            path = _path(item.get("externalPath"))
            info: dict[str, Any] = {}
            wanted = path and common.as_text(item.get("title")) and _job_id(path) not in known
            if wanted and budget > 0 and not deadline.passed:
                info, budget = self._detail(board, path, budget)
            jobs.append(self._job(board, item, path, info, company))
        return common.job_list(common.apply_query(common.collect(jobs), query), truncated=truncated)

    def _board(self, target: Mapping[str, Any] | None) -> _Board:
        parts = self.slug(target).split(".", 2)
        if len(parts) != 3:
            raise common.TargetRequired("Workday pano adı `kiracı.wdN.site` biçiminde olmalı.")
        tenant, pod, site = parts[0].lower(), parts[1].lower(), parts[2]
        if not (_TENANT_RE.fullmatch(tenant) and _POD_RE.fullmatch(pod) and _SITE_RE.fullmatch(site)):
            raise common.TargetRequired("Workday pano adı geçersiz.")
        return _Board(host=f"{tenant}.{pod}.myworkdayjobs.com", tenant=tenant, site=site)

    def _list(self, board: _Board, deadline: common.Deadline) -> tuple[list[dict[str, Any]], bool]:
        """İlan satırları ve listenin üst sınırda kesilip kesilmediği (ham satır sayısına göre)."""
        items: list[dict[str, Any]] = []
        seen: set[str] = set()
        total: int | None = None
        complete = False
        for page in range(MAX_PAGES):
            deadline.check()
            body = {"appliedFacets": {}, "limit": PAGE_SIZE, "offset": page * PAGE_SIZE, "searchText": ""}
            data = common.expect_dict(fetch_json(f"{board.api}/jobs", method="POST", json=body))
            if page == 0:
                # Toplam yalnız ilk sayfada güvenilirdir; sonraki sayfalarda 0 gelebilir.
                batch = common.as_dicts(common.expect_list(data.get("jobPostings")))
                total = _count(data.get("total"))
            else:
                batch = common.as_dicts(data.get("jobPostings"))
            fresh = [item for item in batch if common.as_text(item.get("externalPath")) not in seen]
            seen.update(common.as_text(item.get("externalPath")) for item in fresh)
            items.extend(fresh)
            # Yeni kayıt gelmiyorsa uç `offset` değerini yok sayıyordur; aynı sayfa yeniden istenmez.
            if total is not None and len(items) >= total:
                complete = True
                break
            if not fresh or len(batch) < PAGE_SIZE:
                # Toplam bilinmiyorsa kısa sayfa listenin sonudur; biliniyor ve ulaşılmadıysa liste eksiktir.
                complete = total is None and bool(fresh or page == 0)
                break
        return items, not complete

    def _detail(self, board: _Board, path: str, budget: int) -> tuple[dict[str, Any], int]:
        """İlan ayrıntısı. Tek ilanın hatası taramayı bozmaz; engel ya da sınırda kalanlar bırakılır."""
        try:
            data = fetch_json(f"{board.api}{path}", max_seconds=common.BOARD_REQUEST_SECONDS)
        except common.RateLimited:
            return {}, 0
        except common.SourceError as error:
            return {}, 0 if error.code in (BLOCKED_CODE, "unauthorized") else budget - 1
        except http.HttpError:
            return {}, budget - 1
        return common.as_dict(common.as_dict(data).get("jobPostingInfo")), budget - 1

    def _job(
        self, board: _Board, item: dict[str, Any], path: str, info: dict[str, Any], company: str
    ) -> NormalizedJob | None:
        html = common.as_text(info.get("jobDescription"))
        place = common.as_dict(info.get("jobRequisitionLocation"))
        country = common.as_text(common.as_dict(place.get("country")).get("alpha2Code"))
        posted_text = common.as_text(item.get("postedOn")) or common.as_text(info.get("postedOn"))
        return self.job(
            job_id=_job_id(path),
            url=PUBLIC_URL.format(host=board.host, site=board.site, path=path) if path else "",
            title=common.as_text(item.get("title")) or info.get("title"),
            company=company,
            location=_location(item, info),
            country=country or common.as_text(common.as_dict(info.get("country")).get("descriptor")),
            workplace_hints=[
                common.as_text(info.get("remoteType")) or common.as_text(item.get("remoteType"))
            ],
            employment_hints=[info.get("timeType"), item.get("timeType")],
            html=html,
            is_snippet=not html,
            posted_at=normalize.parse_date(info.get("startDate")) or _posted(posted_text),
            expires_at=_end_of_day(info.get("endDate")),
            raw={
                "jobReqId": common.as_text(info.get("jobReqId"))
                or next(iter(common.as_strings(item.get("bulletFields"))), ""),
                "postedOn": posted_text,
            },
        )


def fetch_json(url: str, **kwargs: Any) -> Any:
    """`common.get_json` karşılığı; farkı, bot engelini istek sınırından ayırmak için yanıt başlıklarına
    bakmasıdır. Engel geçici değildir: istek yinelenmez."""
    kwargs.setdefault("max_bytes", common.MAX_FEED_BYTES)
    kwargs.setdefault("timeout", common.FEED_TIMEOUT)
    kwargs.setdefault("retries", 0)
    kwargs.setdefault("max_seconds", common.BOARD_REQUEST_SECONDS)
    response = http.fetch(url, headers=_HEADERS, **kwargs)
    if is_challenge(response):
        raise common.SourceError(BLOCKED_MESSAGE, code=BLOCKED_CODE)
    common.raise_for_source(response)
    try:
        return response.json()
    except http.HttpError:
        raise common.BadResponse("Kaynak geçerli JSON döndürmedi.") from None


def is_challenge(response: http.HttpResponse) -> bool:
    """Yanıt bir bot sınaması mı? (`cf-mitigated: challenge`, ya da JSON ucunda HTML gövdeli 403/429.)"""
    headers = {str(key).lower(): str(value).lower() for key, value in response.headers.items()}
    if "challenge" in headers.get("cf-mitigated", ""):
        return True
    return (
        response.status_code in (403, 429)
        and "retry-after" not in headers
        and headers.get("content-type", "").startswith("text/html")
    )


def _path(value: Any) -> str:
    path = common.as_text(value)
    return path if _PATH_RE.fullmatch(path) and ".." not in path else ""


def _job_id(path: str) -> str:
    """Yolun son parçası (`<unvan>_<talep no>`). Aynı talep yeniden yayımlanabildiği için talep
    numarası tek başına kimlik olmaz."""
    return path.rsplit("/", 1)[-1] if path else ""


def _location(item: dict[str, Any], info: dict[str, Any]) -> str:
    places = [common.as_text(info.get("location")), *common.as_strings(info.get("additionalLocations"))]
    joined = "; ".join(dict.fromkeys(normalize_ws(place) for place in places if normalize_ws(place)))
    if joined:
        return joined
    listed = normalize_ws(common.as_text(item.get("locationsText")))
    # Çok konumlu ilanda liste yalnız "2 Locations" der; bu bir yer adı değildir.
    return "" if _MANY_LOCATIONS_RE.fullmatch(listed) else listed


def _posted(text: str) -> datetime | None:
    """ "Posted 9 Days Ago" gibi göreli metinden gün duyarlıklı tarih. "30+ Days Ago" bir alt sınırdır,
    tarih sayılmaz; tanınmayan metin None döner."""
    folded = normalize_ws(text).lower()
    if folded == "posted today":
        days = 0
    elif folded == "posted yesterday":
        days = 1
    elif found := _DAYS_AGO_RE.fullmatch(folded):
        days = int(found.group(1))
    else:
        return None
    return utcnow().replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=days)


def _end_of_day(value: Any) -> datetime | None:
    """Son başvuru günü (yalnız tarih) o günün sonuna dek geçerlidir."""
    moment = normalize.parse_date(value) if isinstance(value, str) else None
    return moment + timedelta(days=1, seconds=-1) if moment else None


def _count(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None


def _known_ids(target: Mapping[str, Any] | None) -> set[str]:
    value = (target or {}).get("known_ids")
    return {str(item) for item in value} if isinstance(value, list | tuple | set | frozenset) else set()


def _detail_limit(target: Mapping[str, Any] | None) -> int:
    value = (target or {}).get("detail_limit", DEFAULT_DETAIL_LIMIT)
    return max(0, min(int(value), 200)) if isinstance(value, int) and not isinstance(value, bool) else 0


PROVIDERS = (Workday(),)

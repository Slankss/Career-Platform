"""Oracle Recruiting Cloud (Fusion HCM) kariyer sitesi ilan ucu (anahtarsız).

Hedef: `{"slug": "<alan adı>__<site numarası>"}`, ör. `ehxx.fa.em2.oraclecloud.com__CX_1`. İkisi de
kariyer sayfasının adresinden okunur: `https://<alan adı>/hcmUI/CandidateExperience/en/sites/<site>/...`.
Alan adında alt çizgi olmadığı için ad ilk `__` yerinden bölünür; site numarası büyük/küçük harfe
duyarlıdır.

Liste ucu 25'er ilan verir ve açıklama içermez; açıklama ilan başına ayrı istekle gelir. Her taramada en
çok `detail_limit` ilanın ayrıntısı çekilir, `known_ids` içindekiler atlanır. Ayrıntısı çekilmeyen ilan
özet sayılır. Yanlış site numarası hata vermez, boş liste döner.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Any

from app.core import http
from app.core.text import normalize_ws
from app.integrations.job_sources import _common as common
from app.integrations.job_sources import normalize
from app.integrations.job_sources.base import JobQuery, NormalizedJob

# Sorgu elle kurulur: uç `finder` değerindeki `;` ve `,` ayraçlarını bu biçimde bekler. Adrese giren
# her parça (alan adı, site, ilan kimliği) önce desenle doğrulanır.
LIST_URL = (
    "https://{host}/hcmRestApi/resources/latest/recruitingCEJobRequisitions?onlyData=true"
    "&expand=requisitionList.secondaryLocations"
    "&finder=findReqs;siteNumber={site},limit={limit},offset={offset},sortBy=POSTING_DATES_DESC"
)
DETAIL_URL = (
    "https://{host}/hcmRestApi/resources/latest/recruitingCEJobRequisitionDetails?expand=all&onlyData=true"
    "&finder=ById;Id=%22{job_id}%22,siteNumber={site}"
)
PUBLIC_URL = "https://{host}/hcmUI/CandidateExperience/en/sites/{site}/job/{job_id}"
PAGE_SIZE = 25
#: Tarama başına en çok liste isteği (20 x 25 = en yeni 500 ilan).
MAX_PAGES = 20
DEFAULT_DETAIL_LIMIT = 40
_SEPARATOR = "__"
_HOST_RE = re.compile(r"(?=.{1,80}$)(?:[a-z0-9](?:[a-z0-9\-]{0,61}[a-z0-9])?\.)+oraclecloud\.com")
_SITE_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_\-]{0,49}")
#: İlan kimliği çoğunlukla sayıdır ama harfli de olabilir (ör. "MLB5JR003108").
_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_\-]{0,63}")
_DATE_ONLY_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
_WORKPLACE = {"ORA_REMOTE": "remote", "ORA_HYBRID": "hybrid", "ORA_ON_SITE": "onsite"}
_BODY_FIELDS = ("ExternalDescriptionStr", "ExternalResponsibilitiesStr", "ExternalQualificationsStr")


class OracleHcm(common.BaseSource):
    name = "oraclehcm"
    label = "Oracle Recruiting"
    kind = "ats"
    requires_target = True
    min_interval_minutes = 720
    #: Pano adının site bölümü büyük/küçük harfe duyarlıdır.
    slug_case_sensitive = True
    homepage = "https://www.oracle.com/human-capital-management/recruiting/"
    description = (
        "Şirketin Oracle Recruiting Cloud kariyer sitesindeki ilanlar. Pano adı `alan-adı__site` "
        "biçimindedir (ör. ehxx.fa.em2.oraclecloud.com__CX_1); kariyer sayfasının adresini yapıştırmak "
        "yeterlidir."
    )

    def canonical_slug(self, slug: str) -> str:
        """Alan adı harfe duyarsızdır (küçültülür); site numarası olduğu gibi kalır."""
        host, separator, site = slug.partition(_SEPARATOR)
        return f"{host.lower()}{separator}{site}"

    def fetch(
        self,
        *,
        query: JobQuery | None = None,
        credentials: Mapping[str, Any] | None = None,
        target: Mapping[str, Any] | None = None,
    ) -> list[NormalizedJob]:
        host, site = self._board(target)
        deadline = common.Deadline()
        items, truncated = self._list(host, site, deadline)
        known = _known_ids(target)
        budget = _detail_limit(target)
        company = common.company_name(target, host.split(".", 1)[0])
        jobs: list[NormalizedJob | None] = []
        for item in items:
            job_id = _job_id(item.get("Id"))
            detail: dict[str, Any] = {}
            wanted = job_id and common.as_text(item.get("Title")) and job_id not in known
            if wanted and budget > 0 and not deadline.passed:
                detail, budget = self._detail(host, site, job_id, budget)
            jobs.append(self._job(host, site, job_id, item, detail, company))
        return common.job_list(common.apply_query(common.collect(jobs), query), truncated=truncated)

    def _board(self, target: Mapping[str, Any] | None) -> tuple[str, str]:
        host, separator, site = self.slug(target).partition(_SEPARATOR)
        host = host.lower()
        if not separator:
            raise common.TargetRequired("Oracle Recruiting pano adı `alan-adı__site` biçiminde olmalı.")
        if not _HOST_RE.fullmatch(host) or not _SITE_RE.fullmatch(site):
            raise common.TargetRequired("Oracle Recruiting pano adı geçersiz.")
        return host, site

    def _list(self, host: str, site: str, deadline: common.Deadline) -> tuple[list[dict[str, Any]], bool]:
        """İlan satırları ve listenin üst sınırda kesilip kesilmediği (ham satır sayısına göre)."""
        items: list[dict[str, Any]] = []
        seen: set[str] = set()
        complete = False
        for page in range(MAX_PAGES):
            deadline.check()
            url = LIST_URL.format(host=host, site=site, limit=PAGE_SIZE, offset=page * PAGE_SIZE)
            data = common.expect_dict(common.get_json(url, max_seconds=common.BOARD_REQUEST_SECONDS))
            # Dış zarf tek öğeli bir arama kaydıdır; ilanlar onun `requisitionList` alanındadır.
            search = next(iter(common.as_dicts(common.expect_list(data.get("items")))), {})
            batch = common.as_dicts(search.get("requisitionList"))
            fresh = [item for item in batch if common.as_text(item.get("Id")) not in seen]
            seen.update(common.as_text(item.get("Id")) for item in fresh)
            items.extend(fresh)
            total = _count(search.get("TotalJobsCount"))
            # Yeni kayıt gelmiyorsa uç `offset` değerini yok sayıyordur; aynı sayfa yeniden istenmez.
            if total is not None and len(items) >= total:
                complete = True
                break
            if not fresh or len(batch) < PAGE_SIZE:
                complete = total is None and bool(fresh or page == 0)
                break
        return items, not complete

    def _detail(self, host: str, site: str, job_id: str, budget: int) -> tuple[dict[str, Any], int]:
        """İlan ayrıntısı. Tek ilanın hatası taramayı bozmaz; sınır aşımında kalan ayrıntılar bırakılır."""
        try:
            data = common.get_json(
                DETAIL_URL.format(host=host, site=site, job_id=job_id),
                retries=0,
                max_seconds=common.BOARD_REQUEST_SECONDS,
            )
        except common.RateLimited:
            return {}, 0
        except http.HttpError:
            return {}, budget - 1
        return next(iter(common.as_dicts(common.as_dict(data).get("items"))), {}), budget - 1

    def _job(
        self,
        host: str,
        site: str,
        job_id: str,
        item: dict[str, Any],
        detail: dict[str, Any],
        company: str,
    ) -> NormalizedJob | None:
        def field(name: str) -> Any:
            value = detail.get(name)
            return item.get(name) if value in (None, "") else value

        html = "".join(common.as_text(detail.get(name)) for name in _BODY_FIELDS)
        workplace = _WORKPLACE.get(common.as_text(field("WorkplaceTypeCode")))
        return self.job(
            job_id=job_id,
            url=PUBLIC_URL.format(host=host, site=site, job_id=job_id) if job_id else "",
            title=common.as_text(item.get("Title")) or detail.get("Title"),
            company=company,
            location=_location(item, detail),
            country=field("PrimaryLocationCountry"),
            remote=True if workplace == "remote" else None,
            hybrid=True if workplace == "hybrid" else None,
            onsite=True if workplace == "onsite" else None,
            workplace_hints=[common.as_text(field("WorkplaceType"))],
            employment_hints=[field("JobSchedule"), field("ContractType"), field("JobType")],
            seniority_hints=[
                common.as_text(detail.get("JobLevel")),
                common.as_text(item.get("ManagerLevel")),
            ],
            html=html,
            text="" if html else common.as_text(field("ShortDescriptionStr")),
            is_snippet=not html,
            tags=[detail.get("Category"), field("JobFamily"), field("JobFunction"), field("Department")],
            posted_at=normalize.parse_date(detail.get("ExternalPostedStartDate"))
            or normalize.parse_date(item.get("PostedDate")),
            expires_at=_deadline(detail.get("ExternalPostedEndDate"))
            or _deadline(item.get("PostingEndDate")),
            raw={
                "siteNumber": site,
                "requisitionId": common.as_text(detail.get("RequisitionId")),
                "legalEmployer": common.as_text(field("LegalEmployer")),
            },
        )


def _job_id(value: Any) -> str:
    """Kimlik adres yoluna ve sorguya yazılır; desene uymayan kayıt atlanır."""
    job_id = common.as_text(value).strip()
    return job_id if _ID_RE.fullmatch(job_id) else ""


def _location(item: dict[str, Any], detail: dict[str, Any]) -> str:
    places = [common.as_text(detail.get("PrimaryLocation")) or common.as_text(item.get("PrimaryLocation"))]
    extra = common.as_dicts(detail.get("secondaryLocations")) or common.as_dicts(
        item.get("secondaryLocations")
    )
    places += [common.as_text(place.get("Name")) for place in extra]
    return "; ".join(dict.fromkeys(normalize_ws(place) for place in places if normalize_ws(place)))


def _deadline(value: Any) -> datetime | None:
    """Yayın bitişi. Yalnız tarih verilmişse ilan o günün sonuna dek geçerlidir."""
    if not isinstance(value, str):
        return None
    moment = normalize.parse_date(value)
    if moment and _DATE_ONLY_RE.fullmatch(value.strip()):
        return moment + timedelta(days=1, seconds=-1)
    return moment


def _count(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None


def _known_ids(target: Mapping[str, Any] | None) -> set[str]:
    value = (target or {}).get("known_ids")
    return {str(item) for item in value} if isinstance(value, list | tuple | set | frozenset) else set()


def _detail_limit(target: Mapping[str, Any] | None) -> int:
    value = (target or {}).get("detail_limit", DEFAULT_DETAIL_LIMIT)
    return max(0, min(int(value), 200)) if isinstance(value, int) and not isinstance(value, bool) else 0


PROVIDERS = (OracleHcm(),)

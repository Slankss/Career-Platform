"""SmartRecruiters ilan ucu (anahtarsız). Hedef: `{"slug": "<şirket kimliği>"}`.

Liste ucu açıklama vermez; açıklama ilan başına ayrı istekle gelir. İstek sayısını sınırlamak için
her taramada en çok `detail_limit` ilanın ayrıntısı çekilir ve `known_ids` içindekiler atlanır
(çağıran, açıklaması zaten kayıtlı ilanların kimliklerini verir). Ayrıntısı çekilmeyen ilan özet sayılır.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from app.core import http
from app.integrations.job_sources import _common as common
from app.integrations.job_sources import normalize
from app.integrations.job_sources.base import JobQuery, NormalizedJob

API_URL = "https://api.smartrecruiters.com/v1/companies/{slug}/postings"
PUBLIC_URL = "https://jobs.smartrecruiters.com/{slug}/{job_id}"
PAGE_SIZE = 100
MAX_PAGES = 20
DEFAULT_DETAIL_LIMIT = 40
_SECTIONS = ("companyDescription", "jobDescription", "qualifications", "additionalInformation")


class SmartRecruiters(common.BaseSource):
    name = "smartrecruiters"
    label = "SmartRecruiters"
    kind = "ats"
    requires_target = True
    min_interval_minutes = 360
    homepage = "https://www.smartrecruiters.com"
    description = (
        "Şirketin SmartRecruiters ilanları. Ülke süzgeci hedefte `country` ile verilebilir (ör. tr)."
    )

    def fetch(
        self,
        *,
        query: JobQuery | None = None,
        credentials: Mapping[str, Any] | None = None,
        target: Mapping[str, Any] | None = None,
    ) -> list[NormalizedJob]:
        slug = self.slug(target)
        items = self._list(slug, _country(target, query))
        known = {str(value) for value in (target or {}).get("known_ids") or ()}
        budget = _detail_limit(target)
        company = common.company_name(target, slug)
        jobs: list[NormalizedJob | None] = []
        for item in items:
            detail: dict[str, Any] = {}
            if budget > 0 and common.as_text(item.get("id")) not in known:
                detail, budget = self._detail(slug, item, budget)
            jobs.append(self._job(slug, item, detail, company))
        return common.apply_query(common.collect(jobs), query)

    def _list(self, slug: str, country: str | None) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        for page in range(MAX_PAGES):
            params: dict[str, Any] = {"limit": PAGE_SIZE, "offset": page * PAGE_SIZE}
            if country:
                params["country"] = country
            data = common.expect_dict(common.get_json(API_URL.format(slug=slug), params=params))
            batch = common.as_dicts(data.get("content"))
            items.extend(batch)
            total = data.get("totalFound")
            if len(batch) < PAGE_SIZE or (isinstance(total, int) and len(items) >= total):
                break
        return items

    def _detail(self, slug: str, item: dict[str, Any], budget: int) -> tuple[dict[str, Any], int]:
        """İlan ayrıntısı. Tek ilanın hatası taramayı bozmaz; sınır aşımında kalan ayrıntılar bırakılır."""
        job_id = common.as_text(item.get("id"))
        if not job_id.isalnum():
            return {}, budget
        try:
            detail = common.as_dict(common.get_json(f"{API_URL.format(slug=slug)}/{job_id}", retries=1))
        except common.RateLimited:
            return {}, 0
        except http.HttpError:
            return {}, budget - 1
        return detail, budget - 1

    def _job(
        self, slug: str, item: dict[str, Any], detail: dict[str, Any], company: str
    ) -> NormalizedJob | None:
        place = common.as_dict(item.get("location"))
        job_id = common.as_text(item.get("id"))
        html = _description(detail)
        parts = [common.as_text(place.get(key)) for key in ("city", "region")]
        location = ", ".join(part for part in parts if part) or common.as_text(place.get("fullLocation"))
        country = normalize.country_code(common.as_text(place.get("country")))
        return self.job(
            job_id=job_id,
            url=detail.get("postingUrl") or PUBLIC_URL.format(slug=slug, job_id=job_id),
            apply_url=detail.get("applyUrl"),
            title=item.get("name"),
            company=common.as_text(common.as_dict(item.get("company")).get("name")) or company,
            location=", ".join(part for part in (location, country) if part),
            country=country,
            city=place.get("city"),
            remote=True if place.get("remote") is True else None,
            hybrid=True if place.get("hybrid") is True else None,
            onsite=True if place.get("remote") is False and place.get("hybrid") is False else None,
            employment_hints=[common.as_dict(item.get("typeOfEmployment")).get("label")],
            seniority_hints=[common.as_text(common.as_dict(item.get("experienceLevel")).get("id"))],
            html=html,
            is_snippet=not html,
            tags=[
                common.as_dict(item.get("department")).get("label"),
                common.as_dict(item.get("function")).get("label"),
                common.as_dict(item.get("industry")).get("label"),
            ],
            posted_at=normalize.parse_date(item.get("releasedDate")),
            raw={"refNumber": item.get("refNumber"), "location": place},
        )


def _country(target: Mapping[str, Any] | None, query: JobQuery | None) -> str | None:
    value = common.as_text((target or {}).get("country")) or (query.country if query else None) or ""
    code = normalize.country_code(value)
    return code.lower() if code else None


def _detail_limit(target: Mapping[str, Any] | None) -> int:
    value = (target or {}).get("detail_limit", DEFAULT_DETAIL_LIMIT)
    return max(0, min(int(value), 200)) if isinstance(value, int) and not isinstance(value, bool) else 0


def _description(detail: dict[str, Any]) -> str:
    sections = common.as_dict(common.as_dict(detail.get("jobAd")).get("sections"))
    parts: list[str] = []
    for key in _SECTIONS:
        section = common.as_dict(sections.get(key))
        text = common.as_text(section.get("text"))
        if text:
            title = normalize.escape(common.as_text(section.get("title")))
            parts.append((f"<h3>{title}</h3>" if title else "") + text)
    return "".join(parts)


PROVIDERS = (SmartRecruiters(),)

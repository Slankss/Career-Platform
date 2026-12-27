"""Recruitee kariyer sitesi ucu. Hedef: `{"slug": "<şirket alt adı>"}`.

Bu uç 10 Şubat 2027'den sonra belirteç isteyecek. O güne dek anahtarsız çalışır; 401 yanıtı
"anahtar gerekli" olarak bildirilir. Belirteç verilirse (`credentials["api_key"]`) istekle gönderilir.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from app.integrations.job_sources import _common as common
from app.integrations.job_sources import normalize
from app.integrations.job_sources.base import JobQuery, NormalizedJob

API_URL = "https://{slug}.recruitee.com/api/offers/"
_KEY_MESSAGE = "Recruitee artık anahtar istiyor (10 Şubat 2027 sonrası); anahtar gerekli."


class Recruitee(common.BaseSource):
    name = "recruitee"
    label = "Recruitee"
    kind = "ats"
    requires_target = True
    min_interval_minutes = 720
    homepage = "https://recruitee.com"
    description = (
        "Şirketin Recruitee kariyer sitesindeki ilanlar. 10 Şubat 2027'den sonra kaynak anahtar isteyecek; "
        'o tarihten sonra anahtarsız çekimler "anahtar gerekli" olarak bildirilir.'
    )
    #: Anahtar zorunlu değildir (`needs_key` False kalır); yönetici girerse sistem ayarından okunur.
    credential_service = "jobs.recruitee"
    credential_fields = (
        common.CredentialField(
            "api_key", "Recruitee belirteci", required=False, help="Yalnız 401 alınırsa gerekir."
        ),
    )

    def fetch(
        self,
        *,
        query: JobQuery | None = None,
        credentials: Mapping[str, Any] | None = None,
        target: Mapping[str, Any] | None = None,
    ) -> list[NormalizedJob]:
        slug = self.slug(target)
        if "." in slug or "_" in slug:
            raise common.TargetRequired("Recruitee pano adı geçersiz.")
        token = common.as_text((credentials or {}).get("api_key")).strip()
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        try:
            data = common.expect_dict(common.get_json(API_URL.format(slug=slug.lower()), headers=headers))
        except common.SourceError as exc:
            if exc.code == "unauthorized":
                raise common.KeyRequired(_KEY_MESSAGE) from None
            raise
        company = common.company_name(target)
        jobs = common.collect(
            self._job(item, company or slug) for item in common.as_dicts(data.get("offers"))
        )
        return common.apply_query(jobs, query)

    def _job(self, item: dict[str, Any], company: str) -> NormalizedJob | None:
        if common.as_text(item.get("status")) not in ("", "published"):
            return None
        pay = common.as_dict(item.get("salary"))
        html = common.as_text(item.get("description"))
        requirements = common.as_text(item.get("requirements"))
        if requirements:
            html += "<h3>Requirements</h3>" + requirements
        return self.job(
            job_id=item.get("id"),
            url=item.get("careers_url"),
            apply_url=item.get("careers_apply_url"),
            title=item.get("title"),
            company=common.as_text(item.get("company_name")) or company,
            location=item.get("location"),
            country=item.get("country_code") or item.get("country"),
            city=item.get("city"),
            remote=True if item.get("remote") is True else None,
            hybrid=True if item.get("hybrid") is True else None,
            onsite=True if item.get("on_site") is True else None,
            employment_hints=[item.get("employment_type_code")],
            seniority_hints=[common.as_text(item.get("experience_code")).replace("_", " ")],
            salary=normalize.salary_from_numbers(
                pay.get("min"), pay.get("max"), currency=pay.get("currency"), period=pay.get("period")
            ),
            html=html,
            tags=[item.get("department")],
            posted_at=normalize.parse_date(item.get("published_at") or item.get("created_at")),
        )


PROVIDERS = (Recruitee(),)

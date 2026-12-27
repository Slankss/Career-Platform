"""Personio açık pozisyon XML beslemesi (anahtarsız).

Hedef: `{"slug": "<şirket alt adı>"}` (`<alt ad>.jobs.personio.de`) ya da tam alan adı
(`<alt ad>.jobs.personio.com`). İsteğe bağlı `language` (varsayılan `en`).
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any
from xml.etree.ElementTree import Element

from app.integrations.job_sources import _common as common
from app.integrations.job_sources import normalize
from app.integrations.job_sources.base import JobQuery, NormalizedJob

_HOST_RE = re.compile(r"[a-z0-9][a-z0-9\-]{0,62}\.jobs\.personio\.(?:de|com)")
_LANGUAGE_RE = re.compile(r"[a-z]{2}")


class Personio(common.BaseSource):
    name = "personio"
    label = "Personio"
    kind = "ats"
    requires_target = True
    min_interval_minutes = 360
    homepage = "https://www.personio.com"
    description = "Şirketin Personio kariyer sayfasındaki açık pozisyonlar, tam açıklamayla."

    def fetch(
        self,
        *,
        query: JobQuery | None = None,
        credentials: Mapping[str, Any] | None = None,
        target: Mapping[str, Any] | None = None,
    ) -> list[NormalizedJob]:
        host = self._host(target)
        language = common.as_text((target or {}).get("language")).lower()
        root = common.get_xml(
            f"https://{host}/xml", params={"language": language if _LANGUAGE_RE.fullmatch(language) else "en"}
        )
        company = common.company_name(target)
        jobs = common.collect(self._job(node, host, company) for node in common.descendants(root, "position"))
        return common.apply_query(jobs, query)

    def _host(self, target: Mapping[str, Any] | None) -> str:
        slug = self.slug(target).lower()
        host = slug if "." in slug else f"{slug}.jobs.personio.de"
        if not _HOST_RE.fullmatch(host):
            raise common.TargetRequired("Personio pano adı geçersiz.")
        return host

    def _job(self, node: Element, host: str, company: str) -> NormalizedJob | None:
        job_id = common.child_text(node, "id")
        offices = [common.child_text(node, "office")]
        offices += [(extra.text or "").strip() for extra in common.descendants(node, "office")]
        return self.job(
            job_id=job_id,
            url=f"https://{host}/job/{job_id}" if job_id.isalnum() else "",
            title=common.child_text(node, "name"),
            company=company or common.child_text(node, "subcompany") or host.split(".", 1)[0],
            location="; ".join(dict.fromkeys(office for office in offices if office)),
            employment_hints=[common.child_text(node, "schedule"), common.child_text(node, "employmentType")],
            seniority_hints=[common.child_text(node, "seniority")],
            html=_description(node),
            tags=[
                common.child_text(node, "department"),
                common.child_text(node, "recruitingCategory"),
                *common.child_text(node, "keywords").split(","),
            ],
            posted_at=normalize.parse_date(common.child_text(node, "createdAt")),
            raw={"occupation": common.child_text(node, "occupationCategory")},
        )


def _description(node: Element) -> str:
    parts: list[str] = []
    for section in common.descendants(node, "jobDescription"):
        title = normalize.escape(common.child_text(section, "name"))
        parts.append((f"<h3>{title}</h3>" if title else "") + common.child_text(section, "value"))
    return "".join(parts) or normalize.unescape_if_escaped(common.child_text(node, "jobDescriptionCombined"))


PROVIDERS = (Personio(),)

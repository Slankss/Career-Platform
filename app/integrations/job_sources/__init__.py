"""İlan kaynakları. Her kaynak `base.JobProvider` sözleşmesine uyar ve `registry` ile kaydedilir.

Kaynak başına bir dosya: dosya `PROVIDERS = (Kaynak(),)` tanımlar ve adı `SOURCE_MODULES` listesine
eklenir. `load_sources()` `create_app` içinde çalışır; içe aktarma anında kayıt yapılmaz.
"""

import importlib

from app.integrations.job_sources.base import JobProvider, JobQuery, NormalizedJob
from app.integrations.job_sources.registry import get, list_providers, register, unregister

__all__ = [
    "SOURCE_MODULES",
    "JobProvider",
    "JobQuery",
    "NormalizedJob",
    "get",
    "list_providers",
    "load_sources",
    "register",
    "unregister",
]

#: Kaynak dosyaları (bu paketteki modül adları): şirket panoları, anahtarsız beslemeler, anahtarlı aramalar.
SOURCE_MODULES: tuple[str, ...] = (
    "greenhouse",
    "lever",
    "ashby",
    "workable",
    "smartrecruiters",
    "teamtailor",
    "personio",
    "recruitee",
    "workday",
    "successfactors",
    "oraclehcm",
    "himalayas",
    "jobicy",
    "arbeitnow",
    "remoteok",
    "remotive",
    "workingnomads",
    "hackernews",
    "weworkremotely",
    "jooble",
    "adzuna",
    "careerjet",
    "reed",
)


def load_sources() -> None:
    """`SOURCE_MODULES` içindeki dosyaların `PROVIDERS` listesini kaydeder (yinelenebilir)."""
    for module_name in SOURCE_MODULES:
        module = importlib.import_module(f"{__name__}.{module_name}")
        for provider in getattr(module, "PROVIDERS", ()):
            register(provider)

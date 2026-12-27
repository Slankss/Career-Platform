"""İlanlar testlerinin ortak fikstürleri: sahte ilan kaynakları ve CV köprüsü."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from typing import Any

import pytest

from app.integrations import job_sources
from app.integrations.job_sources.base import JobQuery, NormalizedJob
from app.modules.jobs import bridge


class FakeSource:
    """Ağ kullanmayan ilan kaynağı; `jobs` listesini döner ya da `error` fırlatır."""

    attribution: str | None = None
    needs_key = False
    min_interval_minutes = 60
    audience = "general"
    mode = "poll"

    def __init__(self, name: str, jobs: list[NormalizedJob] | None = None, **attrs: Any):
        self.name = name
        self.label = attrs.pop("label", name.replace("_", " ").title())
        self.jobs = list(jobs or [])
        self.error: Exception | None = None
        self.calls: list[dict[str, Any]] = []
        for key, value in attrs.items():
            setattr(self, key, value)

    def fetch(
        self,
        *,
        query: JobQuery | None = None,
        credentials: Mapping[str, Any] | None = None,
        target: Mapping[str, Any] | None = None,
    ) -> list[NormalizedJob]:
        self.calls.append({"query": query, "credentials": credentials, "target": target})
        if self.error is not None:
            raise self.error
        return list(self.jobs)


def make_normalized(source: str = "fake_feed", number: int = 1, **fields: Any) -> NormalizedJob:
    fields.setdefault("source_job_id", f"n-{number}")
    fields.setdefault("url", f"https://ilan.example.com/{source}/{number}")
    fields.setdefault("title", "Muhasebe Uzmanı")
    fields.setdefault("company_name", "Örnek Mali Müşavirlik")
    fields.setdefault("description_text", "Bordro, e-fatura ve genel muhasebe deneyimi aranıyor.")
    return NormalizedJob(source=source, **fields)


@pytest.fixture
def sources(app: Any) -> Iterator[Callable[..., FakeSource]]:
    """Test boyunca yalnız burada kaydedilen kaynaklar görünür; bitince gerçek kayıt geri yüklenir."""
    from app.integrations.job_sources import registry

    saved = dict(registry._providers)
    registry._providers.clear()

    def _register(name: str, jobs: list[NormalizedJob] | None = None, **attrs: Any) -> FakeSource:
        source = FakeSource(name, jobs, **attrs)
        job_sources.register(source)
        return source

    yield _register
    registry._providers.clear()
    registry._providers.update(saved)


@pytest.fixture
def resume(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """CV köprüsünü sahteler: `resume["skills"]` ve `resume["text"]` eşleşmede kullanılır."""
    state: dict[str, Any] = {"skills": [], "text": ""}
    monkeypatch.setattr(bridge, "resume_skills", lambda _user_id: list(state["skills"]))
    monkeypatch.setattr(bridge, "resume_text", lambda _user_id: str(state["text"]))
    return state

"""İlan kaynağı kaydı. Kaynaklar `job_sources.load_sources()` ile (dosyalarındaki `PROVIDERS`) kaydedilir."""

from __future__ import annotations

from app.integrations.job_sources.base import JobProvider

_providers: dict[str, JobProvider] = {}


def register(provider: JobProvider) -> JobProvider:
    """Kaynağı adıyla kaydeder (aynı ad yeniden kaydedilirse üzerine yazılır)."""
    name = getattr(provider, "name", "")
    if not name:
        raise ValueError("İlan kaynağının `name` alanı boş olamaz.")
    _providers[name] = provider
    return provider


def get(name: str) -> JobProvider | None:
    return _providers.get(name)


def list_providers(audience: str | None = None, mode: str | None = None) -> list[JobProvider]:
    """Kayıtlı kaynaklar; `audience` ("general"|"tech") ve `mode` ("poll"|"live_search") ile süzülebilir."""
    result = list(_providers.values())
    if audience is not None:
        result = [p for p in result if p.audience == audience]
    if mode is not None:
        result = [p for p in result if p.mode == mode]
    return sorted(result, key=lambda p: p.name)


def unregister(name: str) -> None:
    _providers.pop(name, None)


def reset() -> None:
    """Tüm kayıtları siler (yalnız testler için)."""
    _providers.clear()

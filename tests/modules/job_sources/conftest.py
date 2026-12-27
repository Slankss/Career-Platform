"""İlan kaynağı testlerinin ortak fikstürleri."""

from __future__ import annotations

import pytest

from app.integrations.job_sources import detect


@pytest.fixture(autouse=True)
def pauses(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Aynı siteye art arda isteklerin arasındaki nezaket beklemesini kaydeder; testte beklenmez."""
    recorded: list[float] = []
    monkeypatch.setattr(detect, "_pause", recorded.append, raising=False)
    return recorded

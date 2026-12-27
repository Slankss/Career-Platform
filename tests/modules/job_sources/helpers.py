"""İlan kaynağı testlerinin ortak yardımcıları: elle yazılmış örnek yanıtlar ve sahte HTTP kayıtları."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import responses

FIXTURES = Path(__file__).resolve().parent / "fixtures"


def read(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def load(name: str) -> Any:
    return json.loads(read(name))


def query_of(call: Any) -> dict[str, str]:
    """Kaydedilen isteğin sorgu parametreleri (tek değerli)."""
    return {key: values[0] for key, values in parse_qs(urlsplit(call.request.url).query).items()}


def queries() -> list[dict[str, str]]:
    return [query_of(call) for call in responses.calls]


def by_id(jobs: list[Any]) -> dict[str, Any]:
    return {job.source_job_id: job for job in jobs}

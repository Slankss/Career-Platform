"""Bozuk kayıtlar: kaynağın bir alanı beklenmeyen türde gelirse kayıt atlanır ya da alan boş kalır.

Tek bir bozuk ilan bütün çekimi düşürmemeli. Kaynakların yanıtı `common.get_json` üzerinden sahte verilir;
her alan sırayla ve rastgele (sabit tohumla) beklenmeyen değerlerle değiştirilir.
"""

from __future__ import annotations

import copy
import random
from typing import Any

import pytest

from app.core import http
from app.integrations import job_sources
from app.integrations.job_sources import _common as common
from app.integrations.job_sources import normalize as n
from app.integrations.job_sources import url_import, workday
from app.integrations.job_sources.base import JobQuery

from .helpers import load, read

JUNK: tuple[Any, ...] = (
    None, 0, -1, 1.5, True, False, "", "x", "<b>", [], {}, [1], {"a": 1}, "9" * 400, 10**30, float("inf"),
    ["a", None, 3], {"name": None}, "\x00", "2026-99-99", [[["x"]]],
)  # fmt: skip
#: kaynak adı -> (örnek dosyası, kimlik bilgisi, hedef)
CASES: dict[str, tuple[str, dict[str, Any], dict[str, Any]]] = {
    "greenhouse": ("greenhouse.json", {}, {"slug": "ornek"}),
    "lever": ("lever.json", {}, {"slug": "ornek"}),
    "ashby": ("ashby.json", {}, {"slug": "ornek"}),
    "workable": ("workable.json", {}, {"slug": "ornek"}),
    "recruitee": ("recruitee.json", {}, {"slug": "ornek"}),
    "smartrecruiters": ("smartrecruiters_list.json", {}, {"slug": "ornek", "detail_limit": 2}),
    "workday": ("workday_list.json", {}, {"slug": "ornek.wd3.Kariyer", "detail_limit": 3}),
    "oraclehcm": (
        "oraclehcm_list.json",
        {},
        {"slug": "ehxx.fa.em2.oraclecloud.com__CX_1", "detail_limit": 3},
    ),
    "himalayas": ("himalayas.json", {}, {"max_pages": 1}),
    "jobicy": ("jobicy.json", {}, {}),
    "arbeitnow": ("arbeitnow.json", {}, {"max_pages": 1}),
    "remoteok": ("remoteok.json", {}, {}),
    "remotive": ("remotive.json", {}, {}),
    "workingnomads": ("workingnomads.json", {}, {}),
    "hackernews": ("hackernews_comments.json", {}, {"story_id": "1", "max_pages": 1}),
    "jooble": ("jooble.json", {"api_key": "abcdefgh1234"}, {}),
    "adzuna": ("adzuna.json", {"app_id": "abcd1234", "app_key": "k"}, {}),
    "careerjet": ("careerjet.json", {"api_key": "k"}, {"user_ip": "8.8.8.8", "user_agent": "Tarayıcı"}),
    "reed": ("reed.json", {"api_key": "k"}, {}),
}
#: Açıklamayı ayrı istekle alan kaynaklar: kaynak adı -> (ayrıntı örneği, ayrıntı adresini ayırt eden parça)
DETAILS: dict[str, tuple[str, str]] = {
    "smartrecruiters": ("smartrecruiters_detail.json", "/postings/"),
    "workday": ("workday_detail.json", "/job/"),
    "oraclehcm": ("oraclehcm_detail.json", "recruitingCEJobRequisitionDetails"),
}
ROUNDS = 60


def mutate(node: Any, rng: random.Random, rate: float) -> Any:
    """Ağacın her değerini `rate` olasılıkla beklenmeyen bir değerle değiştirir."""
    if isinstance(node, dict):
        return {
            key: rng.choice(JUNK) if rng.random() < rate else mutate(value, rng, rate)
            for key, value in node.items()
        }
    if isinstance(node, list):
        return [rng.choice(JUNK) if rng.random() < rate else mutate(value, rng, rate) for value in node]
    return node


def paths(node: Any, prefix: tuple[Any, ...] = ()) -> list[tuple[Any, ...]]:
    """Ağaçtaki her değerin yolu (sözlük anahtarları ve liste sıraları)."""
    found: list[tuple[Any, ...]] = [prefix] if prefix else []
    children = node.items() if isinstance(node, dict) else enumerate(node) if isinstance(node, list) else ()
    for key, value in children:
        found.extend(paths(value, (*prefix, key)))
    return found


def replaced(node: Any, path: tuple[Any, ...], value: Any) -> Any:
    clone = copy.deepcopy(node)
    target = clone
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value
    return clone


@pytest.fixture(autouse=True)
def registered_sources():
    job_sources.load_sources()


def fetch(name: str, payload: Any, monkeypatch: pytest.MonkeyPatch, *, detail: Any = None) -> None:
    """Sahte yanıtla çekim yapar; yalnız `HttpError` (kaynak hatası) kabul edilir."""
    _fixture, credentials, target = CASES[name]
    marker = DETAILS.get(name, DETAILS["smartrecruiters"])[1]

    def fake_get_json(url: str, **_kwargs: Any) -> Any:
        return detail if detail is not None and marker in url else payload

    monkeypatch.setattr(common, "get_json", fake_get_json)
    # Workday yanıt başlıklarına baktığı için kendi okuyucusunu kullanır.
    monkeypatch.setattr(workday, "fetch_json", fake_get_json)
    provider = job_sources.get(name)
    for query in (None, JobQuery(keywords=("uzman",), country="TR", remote_only=True)):
        try:
            jobs = provider.fetch(query=query, credentials=credentials, target=target)
        except http.HttpError:
            continue
        assert all(job.title and job.source_job_id and job.url for job in jobs)


@pytest.mark.parametrize("name", sorted(CASES))
class TestEveryFieldMayBeWrong:
    def test_each_value_replaced_in_turn(self, name, monkeypatch):
        base = load(CASES[name][0])
        for path in paths(base):
            for junk in (None, 7, True, "x", [], {}, [3], {"a": None}):
                fetch(name, replaced(base, path, junk), monkeypatch)

    def test_random_damage(self, name, monkeypatch):
        base = load(CASES[name][0])
        detail = load(DETAILS.get(name, DETAILS["smartrecruiters"])[0])
        rng = random.Random(f"bozuk-{name}")
        for _ in range(ROUNDS):
            rate = rng.choice((0.03, 0.15, 0.4))
            fetch(name, mutate(base, rng, rate), monkeypatch, detail=mutate(detail, rng, rate))


@pytest.mark.parametrize("name", sorted(DETAILS))
class TestEveryDetailFieldMayBeWrong:
    def test_each_value_replaced_in_turn(self, name, monkeypatch):
        base = load(CASES[name][0])
        detail = load(DETAILS[name][0])
        for path in paths(detail):
            for junk in (None, 7, True, "x", [], {}, [3], {"a": None}):
                fetch(name, base, monkeypatch, detail=replaced(detail, path, junk))


class TestJsonLdFromAnyPage:
    """JSON-LD saldırganın sayfasından gelir; hiçbir alanın türüne güvenilmez."""

    def test_every_field_may_be_wrong(self):
        posting = url_import.find_job_posting(read("page_jobposting_jsonld.html"))
        assert posting is not None
        rng = random.Random("bozuk-json-ld")
        for path in paths(posting):
            for junk in JUNK:
                url_import.job_from_json_ld(replaced(posting, path, junk), "https://ornek.example/ilan/1")
        for _ in range(ROUNDS * 5):
            url_import.job_from_json_ld(mutate(posting, rng, 0.3), "https://ornek.example/ilan/1")


class TestHelpersAcceptAnyType:
    @pytest.mark.parametrize("value", [None, 0, 5, 1.5, True, [], ["a"], {}, {"a": 1}])
    def test_text_helpers(self, value):
        assert n.country_code(value) is None
        assert n.currency_code(value) is None
        assert n.salary_period(value) is None
        assert n.employment_type(value) is None
        assert n.employment_type([value]) is None
        assert n.workplace_type(value) == "unknown"
        assert n.salary_from_numbers(50, 60, currency=value, period=value) == n.Salary(50.0, 60.0, None, None)

    def test_employment_type_reads_nested_lists_of_text(self):
        assert n.employment_type(["Full-time", None, 3], None) == "full_time"
        assert n.employment_type([["Part-time"]]) is None  # iç içe liste beklenen biçim değildir

    def test_as_strings(self):
        assert common.as_strings(["a", 1, None, "b", ["c"]]) == ["a", "b"]
        for value in (None, 5, True, "ab", {"a": 1}):
            assert common.as_strings(value) == []

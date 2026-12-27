"""Ücretsiz anahtarlı arama kaynakları: anahtar yokken bildirim, istek biçimi, ayrıştırma, hata yolları.

Bu kaynaklara gerçek istek hiç atılmaz; yanıtlar belgelenen biçimde elle yazılmıştır.
"""

from __future__ import annotations

import base64
import json
import re
from datetime import UTC, datetime

import pytest
import responses

from app.integrations import job_sources
from app.integrations.job_sources import _common as common
from app.integrations.job_sources import adzuna, careerjet, reed
from app.integrations.job_sources.base import JobQuery

from .helpers import by_id, load, queries

SECRET = "gizli-anahtar-0123456789"
VISITOR = {"user_ip": "203.0.113.7", "user_agent": "Mozilla/5.0 (deneme)"}
JOOBLE_URL = f"https://tr.jooble.org/api/{SECRET}"
ADZUNA_URL = re.compile(r"https://api\.adzuna\.com/v1/api/jobs/[a-z]{2}/search/\d+")

#: kaynak adı -> (geçerli kimlik bilgisi, hedef, yöntem, adres, boş yanıt)
APIS: dict[str, tuple[dict, dict | None, str, object, str]] = {
    "jooble": ({"api_key": SECRET, "host": "tr.jooble.org"}, None, "POST", JOOBLE_URL, '{"jobs": []}'),
    "adzuna": ({"app_id": "a1b2c3d4", "app_key": SECRET}, None, "GET", ADZUNA_URL, '{"results": []}'),
    "careerjet": ({"api_key": SECRET}, VISITOR, "GET", careerjet.API_URL, '{"type": "JOBS", "jobs": []}'),
    "reed": ({"api_key": SECRET}, None, "GET", reed.API_URL, '{"results": []}'),
}
ALL = sorted(APIS)


@pytest.fixture(autouse=True)
def _sources():
    job_sources.load_sources()


def provider(name: str):
    found = job_sources.get(name)
    assert found is not None, name
    return found


def fetch(name: str, **kwargs):
    credentials, target, _method, _url, _empty = APIS[name]
    return provider(name).fetch(credentials=credentials, target=target, **kwargs)


def basic(user: str) -> str:
    return "Basic " + base64.b64encode(f"{user}:".encode()).decode()


class TestCommonBehaviour:
    @pytest.mark.parametrize("name", ALL)
    def test_metadata(self, name):
        source = provider(name)
        assert source.needs_key is True
        assert source.mode == "live_search"
        assert source.audience == "general"
        assert source.kind == "api"
        assert source.credential_service == f"jobs.{name}"
        assert source.attribution
        assert source.attribution_url.startswith("https://")
        assert any(field.required and field.secret for field in source.credential_fields)

    @pytest.mark.parametrize("name", ALL)
    @pytest.mark.parametrize("credentials", [None, {}, {"api_key": "", "app_id": " ", "app_key": None}])
    @responses.activate
    def test_missing_key_is_reported_not_failed(self, name, credentials):
        source = provider(name)
        status = source.status(credentials, APIS[name][1])

        assert (status.ready, status.code) == (False, "needs_key")
        assert status.message.startswith("Anahtar gerekli")
        with pytest.raises(common.KeyRequired) as caught:
            source.fetch(credentials=credentials, target=APIS[name][1])
        assert "anahtar gerekli" in caught.value.message
        assert len(responses.calls) == 0

    @pytest.mark.parametrize("name", ALL)
    def test_ready_with_credentials(self, name):
        status = provider(name).status(APIS[name][0], APIS[name][1])
        assert (status.ready, status.code) == (True, "ok")

    @pytest.mark.parametrize("name", ALL)
    @responses.activate
    def test_empty_result(self, name):
        _credentials, _target, method, url, empty = APIS[name]
        responses.add(method, url, body=empty)
        assert fetch(name, query=JobQuery(keywords=["yok böyle bir iş"])) == []

    @pytest.mark.parametrize("name", ALL)
    @pytest.mark.parametrize(
        ("status", "error", "code"),
        [
            (401, common.SourceError, "unauthorized"),
            (403, common.SourceError, "unauthorized"),
            (429, common.RateLimited, "rate_limited"),
            (500, common.SourceError, "http_error"),
        ],
    )
    @responses.activate
    def test_error_statuses_never_leak_the_key(self, name, status, error, code):
        _credentials, _target, method, url, _empty = APIS[name]
        responses.add(method, url, status=status, body=f"key {SECRET} rejected")
        with pytest.raises(error) as caught:
            fetch(name)

        assert caught.value.code == code
        for text in (str(caught.value), caught.value.message, repr(caught.value.args)):
            assert SECRET not in text
            assert "http" not in text.lower().replace(f"(http {status})", "")
        assert caught.value.__cause__ is None

    @pytest.mark.parametrize("name", ALL)
    @responses.activate
    def test_malformed_body(self, name):
        _credentials, _target, method, url, _empty = APIS[name]
        responses.add(method, url, body="<html>Service unavailable")
        with pytest.raises(common.BadResponse):
            fetch(name)

    @pytest.mark.parametrize("name", ALL)
    @responses.activate
    def test_unexpected_shape(self, name):
        _credentials, _target, method, url, _empty = APIS[name]
        responses.add(method, url, json=[1, 2, 3])
        with pytest.raises(common.BadResponse):
            fetch(name)


class TestJooble:
    @responses.activate
    def test_request_and_parsing(self):
        responses.post(JOOBLE_URL, json=load("jooble.json"))
        query = JobQuery(keywords=["muhasebe", "uzmanı"], location="İstanbul", page=2, limit=500)
        jobs = by_id(fetch("jooble", query=query))

        assert json.loads(responses.calls[0].request.body) == {
            "keywords": "muhasebe uzmanı",
            "location": "İstanbul",
            "page": "2",
            "ResultOnPage": "50",
        }
        accountant = jobs["1234567890123456789"]
        assert accountant.title == "Muhasebe Uzmanı"  # vurgulama etiketleri unvandan atılır
        assert accountant.company_name == "Örnek Mali Müşavirlik"
        assert (accountant.country, accountant.city, accountant.tr_eligible) == ("TR", "İstanbul", "yes")
        assert (accountant.salary_min, accountant.salary_max, accountant.salary_currency) == (
            45000,
            60000,
            "TRY",
        )
        assert (accountant.employment_type, accountant.seniority) == ("full_time", "mid")
        assert accountant.is_snippet is True
        assert accountant.description_text.startswith("Genel muhasebe kayıtlarını")
        assert accountant.posted_at == datetime(2026, 12, 20, tzinfo=UTC)
        assert accountant.raw == {"origin": "ornek-ilan-sitesi.com"}
        assert accountant.attribution == "Jooble"
        assert "-987654321" in jobs

    @responses.activate
    def test_default_host_and_since(self):
        responses.post(f"https://jooble.org/api/{SECRET}", json=load("jooble.json"))
        query = JobQuery(since=datetime(2026, 12, 10, tzinfo=UTC))
        jobs = provider("jooble").fetch(credentials={"api_key": SECRET}, query=query)

        assert [job.source_job_id for job in jobs] == ["1234567890123456789"]

    @pytest.mark.parametrize(
        "credentials",
        [
            {"api_key": SECRET, "host": "evil.example"},
            {"api_key": SECRET, "host": "tr.jooble.org.evil.example"},
            {"api_key": "../../admin", "host": "tr.jooble.org"},
            {"api_key": "kısa"},
        ],
    )
    @responses.activate
    def test_invalid_key_or_host_never_reaches_the_network(self, credentials):
        with pytest.raises(common.KeyRequired):
            provider("jooble").fetch(credentials=credentials)
        assert len(responses.calls) == 0

    @responses.activate
    def test_post_is_not_retried(self):
        """Günde 100 istek hakkı var: 429'da kota yeniden denemeyle harcanmaz."""
        responses.post(JOOBLE_URL, status=429)
        with pytest.raises(common.RateLimited):
            fetch("jooble")
        assert len(responses.calls) == 1


class TestAdzuna:
    @responses.activate
    def test_request_and_parsing(self):
        responses.get("https://api.adzuna.com/v1/api/jobs/gb/search/1", json=load("adzuna.json"))
        jobs = by_id(fetch("adzuna", query=JobQuery(keywords=["nurse"], location="Leeds", limit=10)))

        assert queries() == [
            {
                "app_id": "a1b2c3d4",
                "app_key": SECRET,
                "results_per_page": "10",
                "content-type": "application/json",
                "what": "nurse",
                "where": "Leeds",
            }
        ]
        nurse = jobs["5012345678"]
        assert nurse.title == "Senior Nurse Practitioner"
        assert nurse.company_name == "Example Health Trust"
        assert (nurse.country, nurse.location_raw) == ("GB", "Leeds, West Yorkshire")
        assert (nurse.salary_min, nurse.salary_max) == (42000, 48000)
        assert (nurse.salary_currency, nurse.salary_period) == ("GBP", "year")
        assert (nurse.employment_type, nurse.seniority, nurse.is_snippet) == ("full_time", "senior", True)
        assert nurse.tags == ["Healthcare & Nursing Jobs"]
        assert nurse.attribution == "Adzuna"

        payroll = jobs["5012345679"]
        # Tahmini maaş gerçek maaş gibi gösterilmez.
        assert (payroll.salary_min, payroll.salary_currency) == (None, None)
        assert payroll.raw == {"salary_is_predicted": True}
        # "Assistant" görevin adıdır, kademe değil.
        assert (payroll.employment_type, payroll.seniority) == ("part_time", None)

    @responses.activate
    def test_country_comes_from_query_then_settings(self):
        responses.get(ADZUNA_URL, json={"results": []})
        source = provider("adzuna")
        credentials = {**APIS["adzuna"][0], "country": "NL"}

        source.fetch(credentials=credentials, query=JobQuery(country="Almanya", page=3))
        source.fetch(credentials=credentials)
        source.fetch(credentials={**credentials, "country": "zz"})

        paths = [call.request.url.split("?")[0].split("/jobs/")[1] for call in responses.calls]
        assert paths == ["de/search/3", "nl/search/1", "gb/search/1"]

    @responses.activate
    def test_unsupported_country_returns_nothing_without_a_request(self):
        """Türkiye Adzuna'nın ülkeleri arasında değildir."""
        assert fetch("adzuna", query=JobQuery(country="TR")) == []
        assert len(responses.calls) == 0
        assert "tr" not in adzuna.COUNTRY_CURRENCY

    @responses.activate
    def test_invalid_app_id_is_refused(self):
        with pytest.raises(common.KeyRequired):
            provider("adzuna").fetch(credentials={"app_id": "a/../b", "app_key": SECRET})
        assert len(responses.calls) == 0


class TestCareerjet:
    def test_results_are_never_bulk_stored(self):
        source = provider("careerjet")
        assert (source.mode, source.storable) == ("live_search", False)
        assert all(provider(name).storable for name in ALL if name != "careerjet")

    @responses.activate
    def test_request_and_parsing(self):
        responses.get(careerjet.API_URL, json=load("careerjet.json"))
        query = JobQuery(keywords=["iş güvenliği"], location="Bursa", page=40, limit=1000)
        jobs = fetch("careerjet", query=query)

        assert queries() == [
            {
                "locale_code": "tr_TR",
                "keywords": "iş güvenliği",
                "location": "Bursa",
                "page": "10",
                "page_size": "100",
                "user_ip": "203.0.113.7",
                "user_agent": "Mozilla/5.0 (deneme)",
            }
        ]
        request = responses.calls[0].request
        assert request.headers["Authorization"] == basic(SECRET)
        assert SECRET not in request.url

        safety, purchasing = jobs
        assert safety.title == "İş Sağlığı ve Güvenliği Uzmanı"
        assert safety.url == "https://jobviewtrack.com/tr-tr/job-1a2b3c/isg-uzmani"
        assert len(safety.source_job_id) == 24  # kaynak kimlik vermez; adresten kararlı kimlik üretilir
        assert (safety.country, safety.city, safety.is_snippet) == ("TR", "Bursa", True)
        assert (safety.salary_min, safety.salary_max) == (55000, 70000)
        assert (safety.salary_currency, safety.salary_period) == ("TRY", "month")
        assert safety.posted_at == datetime(2026, 12, 21, 7, 0, tzinfo=UTC)
        assert safety.attribution == "Careerjet"
        assert (purchasing.salary_min, purchasing.salary_currency, purchasing.salary_period) == (
            40000,
            "TRY",
            "month",
        )
        assert fetch("careerjet", query=query)[0].source_job_id == safety.source_job_id

    @pytest.mark.parametrize(
        "target",
        [
            None,
            {},
            {"user_ip": "203.0.113.7"},
            {"user_agent": "Mozilla"},
            {"user_ip": "kötü", "user_agent": "M"},
        ],
    )
    @responses.activate
    def test_visitor_context_is_mandatory(self, target):
        with pytest.raises(common.SourceError) as caught:
            provider("careerjet").fetch(credentials=APIS["careerjet"][0], target=target)
        assert caught.value.code == "needs_context"
        assert len(responses.calls) == 0

    @responses.activate
    def test_location_suggestions_are_not_jobs(self):
        responses.get(careerjet.API_URL, json={"type": "LOCATIONS", "locations": ["Bursa", "Burdur"]})
        assert fetch("careerjet", query=JobQuery(location="Bur")) == []

    @responses.activate
    def test_locale_is_validated(self):
        responses.get(careerjet.API_URL, json={"type": "JOBS", "jobs": []})
        source = provider("careerjet")
        source.fetch(credentials={"api_key": SECRET, "locale": "de_DE"}, target=VISITOR)
        source.fetch(credentials={"api_key": SECRET, "locale": "../x"}, target=VISITOR)

        assert [q["locale_code"] for q in queries()] == ["de_DE", "tr_TR"]


class TestReed:
    @responses.activate
    def test_request_and_parsing(self):
        responses.get(reed.API_URL, json=load("reed.json"))
        query = JobQuery(
            keywords=["teacher"], location="Manchester", country="United Kingdom", page=3, limit=25
        )
        jobs = by_id(fetch("reed", query=query))

        assert queries() == [
            {
                "resultsToTake": "25",
                "resultsToSkip": "50",
                "keywords": "teacher",
                "locationName": "Manchester",
            }
        ]
        assert responses.calls[0].request.headers["Authorization"] == basic(SECRET)
        teacher = jobs["56000111"]
        assert (teacher.title, teacher.company_name) == ("Primary School Teacher", "Example Schools Trust")
        assert (teacher.country, teacher.city) == ("GB", "Manchester")
        assert (teacher.salary_min, teacher.salary_max) == (31000, 38000)
        assert (teacher.salary_currency, teacher.salary_period) == ("GBP", "year")
        assert teacher.posted_at == datetime(2026, 12, 14, tzinfo=UTC)
        assert teacher.expires_at == datetime(2027, 1, 25, tzinfo=UTC)
        assert teacher.is_snippet is True

        care = jobs["56000112"]
        assert (care.salary_min, care.salary_currency, care.expires_at) == (None, None, None)

    @responses.activate
    def test_only_united_kingdom(self):
        assert fetch("reed", query=JobQuery(country="TR")) == []
        assert len(responses.calls) == 0

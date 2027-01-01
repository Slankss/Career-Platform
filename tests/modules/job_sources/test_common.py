"""Kaynakların ortak altyapısı: kayıt, sözleşme, ilan kurucu, süzme ve mimari sınırlar."""

from __future__ import annotations

import ast
import importlib
from datetime import UTC, datetime
from pathlib import Path

import pytest
import responses

from app.core import http
from app.core.enums import EmploymentType, Seniority, TrEligible, WorkplaceType
from app.integrations import job_sources
from app.integrations.job_sources import _common as common
from app.integrations.job_sources import normalize
from app.integrations.job_sources.base import JobProvider, JobQuery, NormalizedJob

PACKAGE = Path(job_sources.__file__).resolve().parent
ATS = {
    "greenhouse",
    "lever",
    "lever_eu",
    "ashby",
    "workable",
    "smartrecruiters",
    "teamtailor",
    "personio",
    "recruitee",
    "workday",
    "successfactors",
    "oraclehcm",
}
FEEDS = {
    "himalayas",
    "jobicy",
    "arbeitnow",
    "remoteok",
    "remotive",
    "workingnomads",
    "hackernews",
    "weworkremotely",
}
KEYED = {"jooble", "adzuna", "careerjet", "reed"}


@pytest.fixture(autouse=True)
def _sources():
    job_sources.load_sources()


class TestRegistration:
    def test_every_free_source_is_registered(self):
        names = {source.name for source in job_sources.list_providers()}
        assert names == ATS | FEEDS | KEYED

    def test_every_source_file_is_listed_and_exports_providers(self):
        helpers = {"__init__", "_common", "base", "registry", "normalize", "detect", "email_alerts"}
        helpers |= {"url_import", "text_import", "page_watch"}
        files = {path.stem for path in PACKAGE.glob("*.py")} - helpers

        assert files == set(job_sources.SOURCE_MODULES)
        for module_name in job_sources.SOURCE_MODULES:
            module = importlib.import_module(f"app.integrations.job_sources.{module_name}")
            assert isinstance(module.PROVIDERS, tuple), module_name
            assert module.PROVIDERS, module_name

    def test_sources_satisfy_the_provider_contract(self):
        for source in job_sources.list_providers():
            assert isinstance(source, JobProvider), source.name
            assert source.audience in ("general", "tech")
            assert source.mode in ("poll", "live_search")
            assert isinstance(source.min_interval_minutes, int)
            assert source.min_interval_minutes >= 1
            assert isinstance(source.needs_key, bool)
            assert source.attribution is None or isinstance(source.attribution, str)

    def test_groups(self):
        def names(**filters):
            return {source.name for source in job_sources.list_providers(**filters)}

        assert names(mode="live_search") == KEYED
        assert names(audience="tech") == {"hackernews"}
        assert {source.name for source in job_sources.list_providers() if source.needs_key} == KEYED
        assert {s.name for s in job_sources.list_providers() if s.kind == "ats"} == ATS
        assert {s.name for s in job_sources.list_providers() if not s.enabled_by_default} == {
            "weworkremotely"
        }
        assert {s.name for s in job_sources.list_providers() if not s.storable} == {"careerjet"}

    def test_credential_services_match_the_contract(self):
        services = {s.credential_service for s in job_sources.list_providers() if s.credential_service}
        assert services == {
            "jobs.jooble",
            "jobs.adzuna",
            "jobs.careerjet",
            "jobs.himalayas",
            "jobs.reed",
            "jobs.recruitee",
        }

    def test_credential_services_are_known_system_setting_keys(self):
        """Yönetici ekranı anahtarı `core.credentials` sözleşmesindeki adla saklar; ad orada da olmalı."""
        from app.core import credentials

        services = {s.credential_service for s in job_sources.list_providers() if s.credential_service}
        assert services <= set(credentials.SYSTEM_SETTING_KEYS)

    def test_recruitee_key_is_optional_but_configurable(self):
        source = job_sources.get("recruitee")
        assert source.needs_key is False
        assert source.credential_service == "jobs.recruitee"
        assert [f.name for f in source.credential_fields] == ["api_key"]

    def test_copy_is_profession_neutral(self):
        """Kaynak açıklamaları kullanıcının yazılımcı olduğunu varsaymaz."""
        for source in job_sources.list_providers():
            text = f"{source.label} {source.description}".lower()
            for word in ("geliştirici", "developer", "repo", "stack", "kod "):
                assert word not in text, (source.name, word)


class TestArchitectureBoundaries:
    """Kaynaklar veritabanına dokunmaz ve yalnız `core.http` ile istek yapar."""

    FORBIDDEN = ("requests", "urllib.request", "urllib3", "httpx", "socket", "http.client", "sqlalchemy",
                 "app.extensions", "app.models", "app.db", "flask", "flask_login", "xml.dom",
                 "lxml")  # fmt: skip

    @staticmethod
    def _imports(path: Path) -> set[str]:
        found: set[str] = set()
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                found.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                found.add(node.module)
                found.update(f"{node.module}.{alias.name}" for alias in node.names)
        return found

    @pytest.mark.parametrize("path", sorted(PACKAGE.glob("*.py")), ids=lambda path: path.stem)
    def test_no_database_or_raw_network_imports(self, path):
        for name in self._imports(path):
            assert not any(name == bad or name.startswith(bad + ".") for bad in self.FORBIDDEN), (
                path.name,
                name,
            )

    @pytest.mark.parametrize("path", sorted(PACKAGE.glob("*.py")), ids=lambda path: path.stem)
    def test_xml_is_parsed_only_with_defusedxml(self, path):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and (node.module or "").startswith("xml.etree"):
                # Yalnız tür adları alınabilir; ayrıştırıcı işlevler defusedxml'den gelir.
                assert {alias.name for alias in node.names} <= {"Element", "ParseError"}, path.name

    def test_importing_the_package_registers_nothing(self):
        from app.integrations.job_sources import registry

        registry.reset()
        importlib.reload(importlib.import_module("app.integrations.job_sources.greenhouse"))
        assert job_sources.list_providers() == []
        job_sources.load_sources()
        assert job_sources.get("greenhouse") is not None


def build(**fields):
    defaults = {"job_id": 7, "url": "https://ornek.example/ilan/7", "title": "Muhasebe Uzmanı"}
    return common.build_job("deneme", **{**defaults, **fields})


class TestBuildJob:
    def test_minimal_job_has_safe_defaults(self):
        job = build()

        assert isinstance(job, NormalizedJob)
        assert (job.source, job.source_job_id, job.title) == ("deneme", "7", "Muhasebe Uzmanı")
        assert (job.workplace_type, job.tr_eligible) == (WorkplaceType.UNKNOWN, TrEligible.UNKNOWN)
        assert (job.company_name, job.location_raw, job.description_html, job.description_text) == (
            "",
            "",
            "",
            "",
        )
        assert (job.country, job.city, job.apply_url, job.employment_type) == (None, None, None, None)
        assert (job.salary_min, job.salary_max, job.salary_currency, job.salary_period) == (
            None,
            None,
            None,
            None,
        )
        assert (job.tags, job.raw, job.is_snippet) == ([], {}, False)
        assert job.seniority == Seniority.MID

    @pytest.mark.parametrize(
        "fields",
        [
            {"job_id": None},
            {"job_id": ""},
            {"job_id": True},
            {"job_id": {"x": 1}},
            {"title": ""},
            {"title": None},
            {"title": "   "},
            {"title": ["liste"]},
            {"url": ""},
            {"url": None},
            {"url": "javascript:alert(1)"},
            {"url": "/goreli"},
            {"url": 42},
        ],
    )
    def test_records_without_identity_are_skipped(self, fields):
        assert build(**fields) is None

    def test_missing_url_is_allowed_only_when_asked(self):
        job = build(url="", allow_missing_url=True)
        assert job is not None
        assert job.url == ""

    def test_text_fields_are_cleaned_and_bounded(self):
        job = build(
            job_id="  uzun  kimlik " + "x" * 300,
            title="  Satış &amp; Pazarlama\n Uzmanı " + "y" * 400,
            company="Örnek &amp; Ortakları   A.Ş.",
            location="  İstanbul ,  Türkiye ",
            apply_url="javascript:alert(1)",
        )

        assert len(job.source_job_id) == 200
        assert job.source_job_id.startswith("uzun kimlik")
        assert job.title.startswith("Satış & Pazarlama Uzmanı")
        assert len(job.title) == 300
        assert job.company_name == "Örnek & Ortakları A.Ş."
        assert job.location_raw == "İstanbul , Türkiye"
        assert job.apply_url is None

    def test_explicit_fields_win_over_parsed_location(self):
        job = build(location="Berlin, Germany", country="Türkiye", city="Ankara")
        assert (job.country, job.city, job.tr_eligible) == ("TR", "Ankara", "yes")

    def test_description_html_is_sanitised_and_text_is_derived(self):
        job = build(html='<p onclick="x()">Görev <b>tanımı</b></p><script>alert(1)</script>')
        assert job.description_html == "<p>Görev <b>tanımı</b></p>"
        assert job.description_text == "Görev tanımı"

    def test_plain_text_becomes_escaped_html(self):
        job = build(text="İlk satır\n<b>kalın değil</b>")
        assert job.description_text == "İlk satır\n<b>kalın değil</b>"
        assert job.description_html == "<p>İlk satır<br>&lt;b&gt;kalın değil&lt;/b&gt;</p>"

    def test_classification_uses_hints_and_text(self):
        job = build(
            title="Satın Alma Elemanı",
            location="Remote",
            regions=["Worldwide"],
            employment_hints=["Part-time", None],
            seniority_hints=["Entry level"],
            html="<p>Tedarikçi görüşmeleri, SAP ve Excel.</p>",
            tags=["Satın alma", "satın alma", ""],
        )

        assert (job.workplace_type, job.tr_eligible) == (WorkplaceType.REMOTE, TrEligible.YES)
        assert (job.employment_type, job.seniority) == (EmploymentType.PART_TIME, Seniority.JUNIOR)
        assert job.tags == ["Satın alma"]
        assert {"SAP", "Microsoft Excel"} <= set(job.skills)

    def test_salary_fields(self):
        job = build(salary=normalize.Salary(1000, 2000, "EUR", "month"))
        assert (job.salary_min, job.salary_max, job.salary_currency, job.salary_period) == (
            1000,
            2000,
            "EUR",
            "month",
        )
        empty = build(salary=normalize.Salary(None, None, "EUR", "month"))
        assert (empty.salary_currency, empty.salary_period) == (None, None)

    def test_raw_is_copied(self):
        raw = {"a": 1}
        job = build(raw=raw)
        raw["a"] = 2
        assert job.raw == {"a": 1}


def make(job_id, **overrides):
    job = build(job_id=job_id, **overrides)
    assert job is not None
    return job


class TestCollectAndQuery:
    def test_collect_drops_none_and_duplicates(self):
        jobs = common.collect([make(1), None, make(2), make(1, title="Kopya")])
        assert [(job.source_job_id, job.title) for job in jobs] == [
            ("1", "Muhasebe Uzmanı"),
            ("2", "Muhasebe Uzmanı"),
        ]

    def test_apply_query(self):
        old = datetime(2026, 11, 1, tzinfo=UTC)
        new = datetime(2026, 12, 20, tzinfo=UTC)
        jobs = [
            make(1, title="Hemşire", location="İzmir", posted_at=old),
            make(2, title="Remote Nurse Educator", location="Remote, Germany", posted_at=new),
            make(3, title="Şoför", company="Sağlık Lojistik", tags=["hemşire servisi"], posted_at=None),
        ]

        def ids(query):
            return [job.source_job_id for job in common.apply_query(jobs, query)]

        assert ids(None) == ["1", "2", "3"]
        assert ids(JobQuery()) == ["1", "2", "3"]
        assert ids(JobQuery(keywords=["HEMŞİRE"])) == ["1", "3"]  # Türkçe büyük/küçük harf katlanır
        assert ids(JobQuery(keywords=["nurse", "şoför"])) == ["2", "3"]  # sözcüklerden biri yeter
        assert ids(JobQuery(keywords=["", "  "])) == ["1", "2", "3"]
        assert ids(JobQuery(remote_only=True)) == ["2"]
        assert ids(JobQuery(country="Türkiye")) == ["1", "3"]  # ülkesi bilinmeyen ilan elenmez
        assert ids(JobQuery(since=datetime(2026, 12, 1, tzinfo=UTC))) == ["2", "3"]  # tarihsiz ilan elenmez

    def test_since_only(self):
        jobs = [make(1, posted_at=datetime(2026, 11, 1, tzinfo=UTC)), make(2, posted_at=None)]
        since = JobQuery(since=datetime(2026, 12, 1, tzinfo=UTC), keywords=["yok"])
        assert [job.source_job_id for job in common.since_only(jobs, since)] == ["2"]
        assert common.since_only(jobs, None) == jobs

    def test_paging_helpers_are_bounded(self):
        assert common.page_size(None, 50) == 50
        assert common.page_size(JobQuery(limit=500), 100) == 100
        assert common.page_size(JobQuery(limit=0), 100) == 50
        assert common.page_size(JobQuery(limit=-4), 100) == 1
        assert common.page_number(JobQuery(page=-2)) == 1
        assert common.page_number(None) == 1
        assert (
            common.keywords_text(JobQuery(keywords=[" iş  güvenliği ", "", "uzmanı"]))
            == "iş güvenliği uzmanı"
        )


class TestRequestHelpers:
    URL = "https://api.ornek.example/ilanlar"

    @responses.activate
    def test_statuses_map_to_source_errors(self):
        for status, error, code in (
            (404, common.SourceNotFound, "not_found"),
            (401, common.SourceError, "unauthorized"),
            (429, common.RateLimited, "rate_limited"),
            (503, common.SourceError, "http_error"),
        ):
            responses.upsert(responses.GET, self.URL, status=status)
            with pytest.raises(error) as caught:
                common.get_json(self.URL, params={"api_key": "gizli-deger"})
            assert caught.value.code == code
            assert isinstance(caught.value, http.HttpError)
            assert "gizli-deger" not in str(caught.value)
            assert "ornek.example" not in str(caught.value)

    @responses.activate
    def test_retry_after_is_parsed(self):
        responses.get(self.URL, status=429, headers={"retry-after": "120"})
        with pytest.raises(common.RateLimited) as caught:
            common.request(self.URL)
        assert caught.value.retry_after == 120

        responses.upsert(
            responses.GET, self.URL, status=429, headers={"Retry-After": "Wed, 21 Oct 2026 07:28:00 GMT"}
        )
        with pytest.raises(common.RateLimited) as caught:
            common.request(self.URL)
        assert caught.value.retry_after is None

    @responses.activate
    def test_xml_external_entities_are_refused(self):
        payload = '<?xml version="1.0"?><!DOCTYPE r [<!ENTITY x SYSTEM "file:///etc/passwd">]><r>&x;</r>'
        responses.get(self.URL, body=payload)
        with pytest.raises(common.BadResponse):
            common.get_xml(self.URL)

    @responses.activate
    def test_xml_helpers_ignore_namespaces(self):
        responses.get(self.URL, body='<r xmlns:t="urn:t"><t:a> bir </t:a><b><t:a>iki</t:a></b></r>')
        root = common.get_xml(self.URL)

        assert common.child_text(root, "a") == "bir"
        assert common.child_text(root, "yok") == ""
        assert [node.text.strip() for node in common.descendants(root, "a")] == ["bir", "iki"]

    def test_shape_helpers(self):
        assert common.as_dicts([{"a": 1}, "x", None, 3]) == [{"a": 1}]
        assert common.as_dicts({"a": 1}) == []
        assert common.as_dict("x") == {}
        assert [common.as_text(v) for v in ("a", 5, 1.5, None, True, ["x"], {"a": 1})] == [
            "a",
            "5",
            "1.5",
            "",
            "",
            "",
            "",
        ]
        with pytest.raises(common.BadResponse):
            common.expect_dict([])
        with pytest.raises(common.BadResponse):
            common.expect_list({})


class TestRobots:
    PAGE = "https://ornek.example/kariyer/ilan-1"
    ROBOTS = "https://ornek.example/robots.txt"

    @pytest.mark.parametrize(
        ("body", "allowed"),
        [
            ("User-agent: *\nDisallow:\n", True),
            ("User-agent: *\nDisallow: /kariyer/\n", False),
            ("User-agent: *\nDisallow: /\nAllow: /kariyer/\n", True),
            ("User-agent: *\nDisallow: /yonetim/\n", True),
            ("", True),
        ],
    )
    @responses.activate
    def test_rules(self, body, allowed):
        responses.get(self.ROBOTS, body=body)
        assert common.robots_allows(self.PAGE) is allowed

    @pytest.mark.parametrize("status", [404, 403])
    @responses.activate
    def test_missing_robots_file_allows(self, status):
        responses.get(self.ROBOTS, status=status)
        assert common.robots_allows(self.PAGE) is True

    def test_private_or_invalid_address_is_never_allowed(self, dns):
        dns["ic.ornek"] = ["10.0.0.5"]
        assert common.robots_allows("http://ic.ornek/kariyer") is False
        assert common.robots_allows("kariyer") is False

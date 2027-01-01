"""Şirket panosu (ATS) kaynakları: ayrıştırma, sayfalama, hata/429, boş ve bozuk yanıt."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime

import pytest
import responses

from app.core import http
from app.integrations import job_sources
from app.integrations.job_sources import _common as common
from app.integrations.job_sources import smartrecruiters
from app.integrations.job_sources.base import JobQuery

from .helpers import by_id, load, queries, read


@pytest.fixture(autouse=True)
def _sources():
    job_sources.load_sources()


def provider(name: str):
    found = job_sources.get(name)
    assert found is not None, name
    return found


#: kaynak adı -> (hedef, uç adresi, boş yanıt, yanıt türü: json | xml | html)
BOARDS: dict[str, tuple[dict, str, str, str]] = {
    "greenhouse": (
        {"slug": "ornekas"},
        "https://boards-api.greenhouse.io/v1/boards/ornekas/jobs",
        '{"jobs": []}',
        "json",
    ),
    "lever": ({"slug": "ornek"}, "https://api.lever.co/v0/postings/ornek", "[]", "json"),
    "lever_eu": ({"slug": "ornek"}, "https://api.eu.lever.co/v0/postings/ornek", "[]", "json"),
    "ashby": (
        {"slug": "ornek"},
        "https://api.ashbyhq.com/posting-api/job-board/ornek",
        '{"jobs": []}',
        "json",
    ),
    "workable": (
        {"slug": "orneksaglik"},
        "https://apply.workable.com/api/v1/widget/accounts/orneksaglik",
        '{"name": "Örnek", "jobs": []}',
        "json",
    ),
    "smartrecruiters": (
        {"slug": "OrnekLojistik"},
        "https://api.smartrecruiters.com/v1/companies/OrnekLojistik/postings",
        '{"content": [], "totalFound": 0}',
        "json",
    ),
    "teamtailor": (
        {"slug": "kariyer.ornekperakende.com"},
        "https://kariyer.ornekperakende.com/jobs.rss",
        "<rss><channel><title>Örnek</title></channel></rss>",
        "xml",
    ),
    "personio": ({"slug": "ornek"}, "https://ornek.jobs.personio.de/xml", "<workzag-jobs/>", "xml"),
    "recruitee": (
        {"slug": "ornekenerji"},
        "https://ornekenerji.recruitee.com/api/offers/",
        '{"offers": []}',
        "json",
    ),
    "workday": (
        {"slug": "ornekbanka.wd3.Kariyer"},
        "https://ornekbanka.wd3.myworkdayjobs.com/wday/cxs/ornekbanka/Kariyer/jobs",
        '{"total": 0, "jobPostings": []}',
        "json",
    ),
    "successfactors": (
        {"slug": "kariyer.ornekmarket.com.tr"},
        "https://kariyer.ornekmarket.com.tr/search/",
        """<html><script>j2w.init({"ssoCompanyId" : 'ornekmarke'});</script><p>İlan bulunamadı.</p></html>""",
        "html",
    ),
    "oraclehcm": (
        {"slug": "ehxx.fa.em2.oraclecloud.com__CX_1"},
        "https://ehxx.fa.em2.oraclecloud.com/hcmRestApi/resources/latest/recruitingCEJobRequisitions",
        '{"items": [{"TotalJobsCount": 0, "requisitionList": []}], "count": 1}',
        "json",
    ),
}
ALL = sorted(BOARDS)
#: Liste ucu GET olmayan kaynaklar.
METHODS = {"workday": "POST"}


class TestCommonBehaviour:
    @pytest.mark.parametrize("name", ALL)
    def test_metadata(self, name):
        source = provider(name)
        assert source.audience == "general"
        assert source.mode == "poll"
        assert source.needs_key is False
        assert source.kind == "ats"
        assert source.requires_target is True
        assert source.min_interval_minutes >= 360
        assert source.label
        assert source.description

    @pytest.mark.parametrize("name", ALL)
    def test_target_is_required(self, name):
        source = provider(name)
        status = source.status(None, None)
        assert (status.ready, status.code) == (False, "needs_target")
        with pytest.raises(common.TargetRequired):
            source.fetch()
        assert source.status(None, BOARDS[name][0]).ready is True

    @pytest.mark.parametrize("name", ALL)
    @pytest.mark.parametrize("slug", ["../admin", "a/b", "a b", "ornek?x=1", "ornek#x", "@evil.example"])
    @responses.activate
    def test_unsafe_slug_never_reaches_the_network(self, name, slug):
        with pytest.raises(common.TargetRequired):
            provider(name).fetch(target={"slug": slug})
        assert len(responses.calls) == 0

    @pytest.mark.parametrize("name", ALL)
    @responses.activate
    def test_empty_board(self, name):
        target, url, empty, _kind = BOARDS[name]
        responses.add(METHODS.get(name, "GET"), url, body=empty)
        assert provider(name).fetch(target=target) == []

    @pytest.mark.parametrize("name", ALL)
    @responses.activate
    def test_not_found(self, name):
        target, url, _empty, _kind = BOARDS[name]
        responses.add(METHODS.get(name, "GET"), url, status=404, body="yok")
        with pytest.raises(common.SourceNotFound) as caught:
            provider(name).fetch(target=target)
        assert isinstance(caught.value, http.HttpError)
        assert "http" not in caught.value.message.lower().replace("(http 404)", "")

    @pytest.mark.parametrize("name", ALL)
    @responses.activate
    def test_rate_limited(self, name):
        target, url, _empty, _kind = BOARDS[name]
        responses.add(METHODS.get(name, "GET"), url, status=429, headers={"Retry-After": "7"})
        with pytest.raises(common.RateLimited) as caught:
            provider(name).fetch(target=target)
        assert caught.value.retry_after == 7
        assert caught.value.code == "rate_limited"

    @pytest.mark.parametrize("name", ALL)
    @responses.activate
    def test_server_error(self, name):
        target, url, _empty, _kind = BOARDS[name]
        responses.add(METHODS.get(name, "GET"), url, status=500, body="hata")
        with pytest.raises(common.SourceError) as caught:
            provider(name).fetch(target=target)
        assert caught.value.code == "http_error"

    @pytest.mark.parametrize("name", ALL)
    @responses.activate
    def test_malformed_body(self, name):
        target, url, _empty, _kind = BOARDS[name]
        responses.add(METHODS.get(name, "GET"), url, body="<<< ne json ne xml {")
        with pytest.raises(common.BadResponse):
            provider(name).fetch(target=target)

    @pytest.mark.parametrize("name", [n for n in ALL if BOARDS[n][3] == "json"])
    @responses.activate
    def test_unexpected_json_shape(self, name):
        target, url, _empty, _kind = BOARDS[name]
        responses.add(METHODS.get(name, "GET"), url, json="metin" if name.startswith("lever") else ["liste"])
        with pytest.raises(common.BadResponse):
            provider(name).fetch(target=target)

    @pytest.mark.parametrize("name", [n for n in ALL if BOARDS[n][3] == "xml"])
    @responses.activate
    def test_entity_expansion_is_refused(self, name):
        target, url, _empty, _kind = BOARDS[name]
        bomb = (
            '<?xml version="1.0"?><!DOCTYPE lolz [<!ENTITY lol "lol">'
            '<!ENTITY lol2 "&lol;&lol;&lol;&lol;">]><rss><channel><title>&lol2;</title></channel></rss>'
        )
        responses.add(METHODS.get(name, "GET"), url, body=bomb)
        with pytest.raises(common.BadResponse):
            provider(name).fetch(target=target)

    @pytest.mark.parametrize("name", ALL)
    def test_private_address_is_blocked(self, name, dns):
        target, url, _empty, _kind = BOARDS[name]
        dns[re.sub(r"^https://([^/]+).*$", r"\1", url)] = ["10.0.0.5"]
        with pytest.raises(http.BlockedUrlError):
            provider(name).fetch(target=target)


class TestGreenhouse:
    @responses.activate
    def test_parses_board(self):
        responses.get(BOARDS["greenhouse"][1], json=load("greenhouse.json"))
        jobs = by_id(provider("greenhouse").fetch(target={"slug": "ornekas", "company_name": "Örnek"}))

        assert queries() == [{"content": "true"}]
        assert sorted(jobs) == ["4011001", "4011002"]  # unvansız, adresi geçersiz ve bozuk kayıtlar atlanır
        first = jobs["4011001"]
        assert first.source == "greenhouse"
        assert first.title == "Kıdemli Muhasebe Uzmanı"
        assert first.company_name == "Örnek A.Ş."
        assert first.url == "https://boards.greenhouse.io/ornekas/jobs/4011001"
        assert (first.country, first.city, first.tr_eligible) == ("TR", "İstanbul", "yes")
        assert first.seniority == "senior"
        assert first.posted_at == datetime(2026, 12, 1, 5, 0, tzinfo=UTC)
        assert first.expires_at == datetime(2027, 1, 31, 20, 59, 59, tzinfo=UTC)
        assert first.tags == ["Finans"]
        assert first.is_snippet is False
        assert first.attribution is None
        assert first.raw["requisition_id"] == "FIN-12"

    @responses.activate
    def test_description_is_unescaped_and_sanitised(self):
        responses.get(BOARDS["greenhouse"][1], json=load("greenhouse.json"))
        job = by_id(provider("greenhouse").fetch(target={"slug": "ornekas"}))["4011001"]

        assert "<h2>Görev tanımı</h2>" in job.description_html
        assert "<strong>Excel</strong>" in job.description_html
        for forbidden in ("<script", "alert(1)", "<img", "izleme.example"):
            assert forbidden not in job.description_html
        assert "Aylık kapanışları yürütür" in job.description_text
        assert "<" not in job.description_text
        assert {"Microsoft Excel", "SAP"} <= set(job.skills)

    @responses.activate
    def test_company_falls_back_to_target_then_slug(self):
        responses.get(BOARDS["greenhouse"][1], json=load("greenhouse.json"))
        named = by_id(provider("greenhouse").fetch(target={"slug": "ornekas", "company_name": "Örnek"}))
        plain = by_id(provider("greenhouse").fetch(target={"slug": "ornekas"}))

        assert named["4011002"].company_name == "Örnek"
        assert plain["4011002"].company_name == "ornekas"
        assert (named["4011002"].workplace_type, named["4011002"].tr_eligible) == ("remote", "no")

    @responses.activate
    def test_query_filters_client_side(self):
        responses.get(BOARDS["greenhouse"][1], json=load("greenhouse.json"))
        source = provider("greenhouse")
        target = {"slug": "ornekas"}

        assert [
            j.source_job_id for j in source.fetch(target=target, query=JobQuery(keywords=["muhasebe"]))
        ] == ["4011001"]
        assert [j.source_job_id for j in source.fetch(target=target, query=JobQuery(remote_only=True))] == [
            "4011002"
        ]
        recent = JobQuery(since=datetime(2026, 12, 5, tzinfo=UTC))
        assert [j.source_job_id for j in source.fetch(target=target, query=recent)] == ["4011002"]


class TestLever:
    @responses.activate
    def test_parses_postings(self):
        responses.get(BOARDS["lever"][1], json=load("lever.json"))
        jobs = by_id(provider("lever").fetch(target={"slug": "ornek", "company_name": "Örnek Holding"}))

        assert len(jobs) == 2
        hr = jobs["a1b2c3d4-0001-4000-8000-000000000001"]
        assert hr.title == "İnsan Kaynakları Uzmanı"
        assert hr.company_name == "Örnek Holding"
        assert hr.apply_url.endswith("/apply")
        assert hr.location_raw == "Istanbul / Maslak, Ankara"
        assert (hr.country, hr.workplace_type, hr.tr_eligible) == ("TR", "hybrid", "yes")
        assert (hr.employment_type, hr.seniority) == ("full_time", "mid")
        assert (hr.salary_min, hr.salary_max, hr.salary_currency, hr.salary_period) == (
            60000,
            80000,
            "TRY",
            "month",
        )
        assert hr.posted_at == datetime(2026, 12, 1, 16, 1, 40, tzinfo=UTC)
        assert hr.tags == ["İşe alım", "İnsan Kaynakları"]
        # Açıklama üç parçadan kurulur: giriş, başlıklı liste, kapanış.
        assert "<h3>Aranan nitelikler</h3>" in hr.description_html
        assert "<li>En az 3 yıl deneyim</li>" in hr.description_html
        assert "özel sağlık sigortası" in hr.description_text

        intern = jobs["a1b2c3d4-0002-4000-8000-000000000002"]
        assert (intern.country, intern.city, intern.workplace_type) == ("DE", "Berlin", "onsite")
        assert (intern.employment_type, intern.seniority, intern.tr_eligible) == (
            "internship",
            "intern",
            "unknown",
        )
        assert intern.salary_min is None
        assert intern.salary_currency is None

    @responses.activate
    def test_pages_until_a_short_page(self):
        def page(request):
            skip = int(re.search(r"skip=(\d+)", request.url).group(1))
            size = 100 if skip == 0 else 3
            body = [
                {
                    "id": f"id-{skip + i}",
                    "text": f"Satış Temsilcisi {skip + i}",
                    "hostedUrl": f"https://jobs.lever.co/ornek/id-{skip + i}",
                }
                for i in range(size)
            ]
            return 200, {}, json.dumps(body)

        responses.add_callback(responses.GET, BOARDS["lever"][1], callback=page)
        jobs = provider("lever").fetch(target={"slug": "ornek"})

        assert len(jobs) == 103
        assert [(q["skip"], q["limit"], q["mode"]) for q in queries()] == [
            ("0", "100", "json"),
            ("100", "100", "json"),
        ]

    @responses.activate
    def test_eu_host_is_a_separate_source(self):
        responses.get(BOARDS["lever_eu"][1], json=load("lever.json"))
        jobs = provider("lever_eu").fetch(target={"slug": "ornek"})

        assert {job.source for job in jobs} == {"lever_eu"}
        assert responses.calls[0].request.url.startswith("https://api.eu.lever.co/")


class TestAshby:
    @responses.activate
    def test_parses_board(self):
        responses.get(BOARDS["ashby"][1], json=load("ashby.json"))
        jobs = by_id(provider("ashby").fetch(target={"slug": "ornek", "company_name": "Örnek"}))

        assert queries() == [{"includeCompensation": "true"}]
        assert len(jobs) == 2  # listelenmeyen ilan atlanır
        marketing = jobs["7458d4e9-0000-4000-8000-00000000aaaa"]
        assert (marketing.workplace_type, marketing.employment_type) == ("remote", "full_time")
        # İkincil konumlarda Türkiye var: bölge kısıtlı uzaktan ilan olsa da başvurulabilir.
        assert marketing.tr_eligible == "yes"
        assert marketing.seniority == "manager"
        assert (marketing.salary_min, marketing.salary_max) == (70000, 90000)
        assert (marketing.salary_currency, marketing.salary_period) == ("EUR", "year")
        assert marketing.description_text == "Own the regional marketing plan."
        assert marketing.tags == ["Marketing", "Growth"]

        office = jobs["7458d4e9-0000-4000-8000-00000000bbbb"]
        assert (office.country, office.city, office.workplace_type) == ("GB", "London", "onsite")
        assert office.employment_type == "part_time"
        # Bileşen listesi boşsa özet metinden okunur.
        assert (office.salary_min, office.salary_max, office.salary_currency) == (28000, 32000, "GBP")


class TestWorkable:
    @responses.activate
    def test_parses_account(self):
        responses.get(BOARDS["workable"][1], json=load("workable.json"))
        jobs = by_id(provider("workable").fetch(target={"slug": "orneksaglik"}))

        assert queries() == [{"details": "true"}]
        assert sorted(jobs) == ["81B46579FE", "AA11BB22CC"]
        nurse = jobs["81B46579FE"]
        assert nurse.company_name == "Örnek Sağlık"  # hesap adı yanıttan alınır
        assert nurse.title == "Yoğun Bakım Hemşiresi"
        assert (nurse.country, nurse.city, nurse.tr_eligible) == ("TR", "İzmir", "yes")
        assert nurse.location_raw == "İzmir, Turkey"
        assert nurse.apply_url == "https://apply.workable.com/j/81B46579FE/apply"
        assert (nurse.employment_type, nurse.seniority) == ("full_time", "senior")
        assert nurse.posted_at == datetime(2026, 12, 5, tzinfo=UTC)
        assert "Health Care Provider" in nurse.tags

        remote = jobs["AA11BB22CC"]
        assert (remote.workplace_type, remote.employment_type, remote.country) == ("remote", "contract", None)
        assert remote.tr_eligible == "unknown"


class TestSmartRecruiters:
    LIST = BOARDS["smartrecruiters"][1]

    @responses.activate
    def test_list_with_details(self):
        responses.get(self.LIST, json=load("smartrecruiters_list.json"))
        responses.get(f"{self.LIST}/744000168870879", json=load("smartrecruiters_detail.json"))
        responses.get(f"{self.LIST}/744000168870880", status=500)
        responses.get(f"{self.LIST}/744000168870881", json={})
        jobs = by_id(provider("smartrecruiters").fetch(target={"slug": "OrnekLojistik", "detail_limit": 5}))

        assert queries()[0] == {"limit": "100", "offset": "0"}
        sales = jobs["744000168870879"]
        assert sales.company_name == "Örnek Lojistik"
        assert sales.url == "https://jobs.smartrecruiters.com/OrnekLojistik/744000168870879-satis-uzmani"
        assert (sales.country, sales.city, sales.workplace_type, sales.tr_eligible) == (
            "TR",
            "İstanbul",
            "hybrid",
            "yes",
        )
        # Unvandaki kademe ("uzman"), kaynağın düzey etiketinden ("mid_senior_level") önce gelir.
        assert (sales.employment_type, sales.seniority) == ("full_time", "mid")
        assert sales.is_snippet is False
        assert "<h3>İş tanımı</h3>" in sales.description_html
        assert "Müzakere becerisi" in sales.description_text
        assert sales.tags == ["Sales", "Logistics"]

        # Ayrıntısı alınamayan ilan atılmaz: özet olarak, herkese açık adresiyle döner.
        fleet = jobs["744000168870880"]
        assert fleet.is_snippet is True
        assert fleet.description_text == ""
        assert fleet.url == "https://jobs.smartrecruiters.com/OrnekLojistik/744000168870880"
        assert (fleet.workplace_type, fleet.seniority) == ("onsite", "junior")
        assert jobs["744000168870881"].workplace_type == "remote"

    @responses.activate
    def test_known_ids_and_budget_limit_detail_requests(self):
        responses.get(self.LIST, json=load("smartrecruiters_list.json"))
        responses.get(f"{self.LIST}/744000168870880", json=load("smartrecruiters_detail.json"))
        target = {"slug": "OrnekLojistik", "detail_limit": 1, "known_ids": ["744000168870879"]}
        jobs = provider("smartrecruiters").fetch(target=target)

        assert len(jobs) == 3
        assert [call.request.url.split("?")[0].rsplit("/", 1)[-1] for call in responses.calls] == [
            "postings",
            "744000168870880",
        ]

    @responses.activate
    def test_rate_limit_on_detail_keeps_the_list(self):
        responses.get(self.LIST, json=load("smartrecruiters_list.json"))
        responses.get(re.compile(re.escape(self.LIST) + r"/\d+"), status=429)
        jobs = provider("smartrecruiters").fetch(target={"slug": "OrnekLojistik", "detail_limit": 10})

        assert len(jobs) == 3
        assert all(job.is_snippet for job in jobs)
        detail_urls = {c.request.url for c in responses.calls if c.request.url.split("?")[0] != self.LIST}
        assert len(detail_urls) == 1  # sınır aşılınca kalan ayrıntılar istenmez

    @responses.activate
    def test_country_filter_and_pagination(self):
        def page(request):
            offset = int(re.search(r"offset=(\d+)", request.url).group(1))
            count = 100 if offset == 0 else 20
            content = [
                {"id": str(1000 + offset + i), "name": f"Depo Görevlisi {offset + i}"} for i in range(count)
            ]
            return 200, {}, json.dumps({"totalFound": 120, "content": content})

        responses.add_callback(responses.GET, self.LIST, callback=page)
        target = {"slug": "OrnekLojistik", "country": "Türkiye", "detail_limit": 0}
        jobs = provider("smartrecruiters").fetch(target=target)

        assert len(jobs) == 120
        assert [(q["offset"], q["country"]) for q in queries()] == [("0", "tr"), ("100", "tr")]

    def test_detail_limit_is_bounded(self):
        assert smartrecruiters._detail_limit({"detail_limit": 9999}) == 200
        assert smartrecruiters._detail_limit({"detail_limit": -3}) == 0
        assert smartrecruiters._detail_limit({"detail_limit": "çok"}) == 0
        assert smartrecruiters._detail_limit(None) == smartrecruiters.DEFAULT_DETAIL_LIMIT


class TestTeamtailor:
    @responses.activate
    def test_parses_feed(self):
        responses.get(BOARDS["teamtailor"][1], body=read("teamtailor.rss"))
        jobs = by_id(provider("teamtailor").fetch(target={"slug": "https://Kariyer.OrnekPerakende.com/jobs"}))

        assert queries() == [{"per_page": "200", "offset": "0"}]
        assert len(jobs) == 2
        manager = jobs["e3b0c442-98fc-4c14-9afb-000000000501"]
        assert manager.title == "Mağaza Müdürü"
        assert manager.company_name == "Örnek Perakende"  # kanal başlığı
        assert manager.url == "https://kariyer.ornekperakende.com/jobs/501-magaza-muduru"
        assert (manager.country, manager.city, manager.workplace_type) == ("TR", "Bursa", "onsite")
        assert (manager.seniority, manager.tr_eligible) == ("manager", "yes")
        assert manager.description_html == "<p>Mağaza ekibini yönetir, satış hedeflerini izler.</p>"
        assert manager.posted_at == datetime(2026, 12, 15, 8, 30, tzinfo=UTC)
        assert manager.tags == ["Mağazacılık", "Yönetim"]
        assert jobs["e3b0c442-98fc-4c14-9afb-000000000502"].workplace_type == "remote"

    @pytest.mark.parametrize("slug", ["localhost", "ornek", "10.0.0.5", "kariyer.ornek.com:8080", "-x.com"])
    @responses.activate
    def test_target_must_be_a_domain(self, slug):
        with pytest.raises(common.TargetRequired):
            provider("teamtailor").fetch(target={"slug": slug})
        assert len(responses.calls) == 0


class TestPersonio:
    @responses.activate
    def test_parses_positions(self):
        responses.get(BOARDS["personio"][1], body=read("personio.xml"))
        jobs = by_id(provider("personio").fetch(target={"slug": "ornek"}))

        assert queries() == [{"language": "en"}]
        assert sorted(jobs) == ["1234567", "1234568"]  # kimliği adres yoluna yazılamayan kayıt atlanır
        accountant = jobs["1234567"]
        assert accountant.title == "Financial Accountant (m/w/d)"
        assert accountant.company_name == "Ornek GmbH"
        assert accountant.url == "https://ornek.jobs.personio.de/job/1234567"
        assert accountant.location_raw == "Berlin; Hamburg"
        assert (accountant.employment_type, accountant.seniority) == ("full_time", "mid")
        assert "<h3>Your tasks</h3>" in accountant.description_html
        assert "Reconcile accounts" in accountant.description_text
        assert accountant.tags[:2] == ["Finance", "Accounting"]
        assert "DATEV" in accountant.tags
        assert accountant.posted_at == datetime(2026, 12, 2, 9, 15, tzinfo=UTC)

        student = jobs["1234568"]
        assert student.company_name == "ornek"
        assert (student.seniority, student.country, student.city) == ("intern", "DE", "München")

    @responses.activate
    def test_com_host_and_language(self):
        responses.get("https://ornek.jobs.personio.com/xml", body="<workzag-jobs/>")
        target = {"slug": "ornek.jobs.personio.com", "language": "DE"}

        assert provider("personio").fetch(target=target) == []
        assert queries() == [{"language": "de"}]

    @responses.activate
    def test_foreign_host_is_refused(self):
        with pytest.raises(common.TargetRequired):
            provider("personio").fetch(target={"slug": "ornek.jobs.personio.de.evil.example"})
        assert len(responses.calls) == 0


class TestRecruitee:
    URL = BOARDS["recruitee"][1]

    @responses.activate
    def test_parses_offers(self):
        responses.get(self.URL, json=load("recruitee.json"))
        jobs = provider("recruitee").fetch(target={"slug": "OrnekEnerji"})

        assert len(jobs) == 1  # taslak ilan atlanır
        job = jobs[0]
        assert (job.source_job_id, job.title, job.company_name) == (
            "905001",
            "Hukuk Müşaviri",
            "Örnek Enerji",
        )
        assert (job.country, job.city, job.workplace_type, job.tr_eligible) == (
            "TR",
            "Ankara",
            "hybrid",
            "yes",
        )
        assert (job.employment_type, job.seniority) == ("full_time", "mid")
        assert (job.salary_min, job.salary_max, job.salary_currency, job.salary_period) == (
            90000,
            120000,
            "TRY",
            "month",
        )
        assert "<h3>Requirements</h3>" in job.description_html
        assert "Baro kaydı" in job.description_text
        assert job.posted_at == datetime(2026, 12, 11, 8, 0, tzinfo=UTC)
        assert "Authorization" not in responses.calls[0].request.headers

    @responses.activate
    def test_unauthorised_is_reported_as_key_needed(self):
        """Kaynak 10 Şubat 2027'den sonra belirteç ister: 401 hata değil "anahtar gerekli" bildirimidir."""
        responses.get(self.URL, status=401)
        with pytest.raises(common.KeyRequired) as caught:
            provider("recruitee").fetch(target={"slug": "ornekenerji"})
        assert caught.value.code == "needs_key"
        assert "anahtar gerekli" in caught.value.message

    @responses.activate
    def test_token_is_sent_when_configured(self):
        responses.get(self.URL, json={"offers": []})
        provider("recruitee").fetch(
            target={"slug": "ornekenerji"}, credentials={"api_key": "  belirtec-123 "}
        )

        assert responses.calls[0].request.headers["Authorization"] == "Bearer belirtec-123"

    @responses.activate
    def test_dotted_slug_is_refused(self):
        with pytest.raises(common.TargetRequired):
            provider("recruitee").fetch(target={"slug": "ornek.evil"})
        assert len(responses.calls) == 0

"""ATS algılama: adres ve HTML desenleri, kariyer sayfasının güvenli çekimi, şirket sitesinden keşif."""

from __future__ import annotations

import pytest
import requests
import responses

from app.core import http
from app.integrations import job_sources
from app.integrations.job_sources import detect
from app.integrations.job_sources.detect import AtsMatch

from .helpers import read

SITE = "https://www.ornekmobilya.example"


def allow_robots(origin: str = SITE) -> None:
    responses.get(f"{origin}/robots.txt", body="User-agent: *\nDisallow: /yonetim/\n")


class TestPatterns:
    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            ("https://boards.greenhouse.io/acme", ("greenhouse", "acme")),
            ("https://job-boards.greenhouse.io/acme/jobs/4011001", ("greenhouse", "acme")),
            ("https://job-boards.eu.greenhouse.io/acme-eu", ("greenhouse", "acme-eu")),
            (
                '<iframe src="https://boards.greenhouse.io/embed/job_board?for=acmecorp&amp;b=x">',
                ("greenhouse", "acmecorp"),
            ),
            (
                '<script src="https://boards.greenhouse.io/embed/job_board/js?for=acme"></script>',
                ("greenhouse", "acme"),
            ),
            ("https://boards-api.greenhouse.io/v1/boards/acme/jobs", ("greenhouse", "acme")),
            ("https://jobs.lever.co/trendyol/cd8320e1-4783", ("lever", "trendyol")),
            ("https://jobs.eu.lever.co/acme", ("lever_eu", "acme")),
            ("https://api.eu.lever.co/v0/postings/acme?mode=json", ("lever_eu", "acme")),
            ("https://jobs.ashbyhq.com/Ashby/7458d4e9", ("ashby", "Ashby")),
            ("https://apply.workable.com/orneksaglik/", ("workable", "orneksaglik")),
            ("https://apply.workable.com/api/v1/widget/accounts/orneksaglik", ("workable", "orneksaglik")),
            (
                "https://jobs.smartrecruiters.com/DeliveryHero/744000168870879",
                ("smartrecruiters", "DeliveryHero"),
            ),
            ("https://careers.smartrecruiters.com/OrnekLojistik", ("smartrecruiters", "OrnekLojistik")),
            ("https://ornekenerji.recruitee.com/o/hukuk-musaviri", ("recruitee", "ornekenerji")),
            ("https://Ornek.jobs.personio.de/job/1234567", ("personio", "ornek")),
            ("https://ornek.jobs.personio.com/?language=en", ("personio", "ornek.jobs.personio.com")),
            ("https://ornek.teamtailor.com/jobs", ("teamtailor", "ornek.teamtailor.com")),
            ("https://ornek.wd3.myworkdayjobs.com/en-US/External", ("workday", "ornek.wd3.External")),
            ("https://ornek.wd103.myworkdayjobs.com/Kariyer/job/1", ("workday", "ornek.wd103.Kariyer")),
            # Kiracı küçük harfe çevrilir, site adı yazıldığı gibi kalır; dil parçası site sayılmaz.
            (
                "https://Ornek.WD5.myworkdayjobs.com/tr-TR/Kariyer_Sitesi/job/Istanbul/Uzman_R-1",
                ("workday", "ornek.wd5.Kariyer_Sitesi"),
            ),
            ("https://ornek.wd5.myworkdayjobs.com/2?q=istanbul", ("workday", "ornek.wd5.2")),
            ("https://ornek.wd3.myworkdayjobs.com/External/login", ("workday", "ornek.wd3.External")),
            (
                "https://ornek.wd3.myworkdayjobs.com/wday/cxs/ornek/External/jobs",
                ("workday", "ornek.wd3.External"),
            ),
            (
                "https://ornek.wd3.myworkdayjobs.com/wday/cxs/ornek/External/job/Istanbul/Uzman_R-1",
                ("workday", "ornek.wd3.External"),
            ),
            (
                "https://EHXX.fa.em2.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1/job/227121",
                ("oraclehcm", "ehxx.fa.em2.oraclecloud.com__CX_1"),
            ),
            (
                "https://fa-etuy-saasfaeuraprod1.fa.ocs.oraclecloud.com/hcmUI/CandidateExperience/tr/sites/"
                "OrnekKariyer/jobs?mode=location",
                ("oraclehcm", "fa-etuy-saasfaeuraprod1.fa.ocs.oraclecloud.com__OrnekKariyer"),
            ),
            (
                '<a href="https://ehxx.fa.em2.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX/'
                'requisitions?location=T%C3%BCrkiye">Açık pozisyonlar</a>',
                ("oraclehcm", "ehxx.fa.em2.oraclecloud.com__CX"),
            ),
            ("https://ornek.bamboohr.com/careers", ("bamboohr", "ornek")),
        ],
    )
    def test_known_patterns(self, text, expected):
        match = detect.detect_in_text(text)
        assert match == AtsMatch(*expected)
        assert tuple(match) == expected  # `ats_type, slug = ...` biçiminde açılabilir

    @pytest.mark.parametrize(
        "text",
        [
            "",
            None,
            "https://www.ornek.com.tr/kariyer",
            "https://boards.greenhouse.io/embed/job_board",  # `for=` yok: ayrılmış yol adı pano sayılmaz
            "https://www.recruitee.com/pricing",
            "https://app.teamtailor.com/login",
            "https://jobs.lever.co/",
            "https://www.bamboohr.com/",
            "https://evilgreenhouse.io/acme",
            "https://ornek.wd3.myworkdayjobs.com/",
            "https://ornek.wd3.myworkdayjobs.com/en-US",  # yalnız dil parçası: site adı yok
            "https://ornek.wd3.myworkdayjobs.com/wday/cxs/ornek",
            "https://www.wd3.myworkdayjobs.com/External",
            "https://ehxx.fa.em2.oraclecloud.com/hcmUI/CandidateExperience/en/job/7484",  # site numarası yok
            "https://ehxx.fa.em2.oraclecloud.com/hcmRestApi/resources/latest/recruitingCEJobRequisitions",
            "https://ornek.oraclecloud.example/hcmUI/CandidateExperience/en/sites/CX_1",
            "https://career5.successfactors.eu/career?company=Ornek",  # eski site: çekilebilen uç yok
            "greenhouse lever ashby workable",
        ],
    )
    def test_non_matches(self, text):
        assert detect.detect_in_text(text) is None

    def test_supported_types_map_to_registered_sources(self):
        job_sources.load_sources()
        registered = {source.name for source in job_sources.list_providers() if source.kind == "ats"}

        assert registered == detect.SUPPORTED_ATS
        assert AtsMatch("greenhouse", "acme").supported is True
        assert AtsMatch("workday", "x.wd1.y").supported is True
        assert AtsMatch("bamboohr", "x").supported is False
        assert not detect.SUPPORTED_ATS & detect.RECOGNISED_ONLY

    def test_fetchable_board_wins_over_recognised_only(self):
        html = read("page_careers_greenhouse.html")
        assert html.index("bamboohr") < html.index("greenhouse")
        assert detect.detect_in_text(html) == AtsMatch("greenhouse", "ornekmobilya")
        assert detect.detect_in_text('<a href="https://ornek.bamboohr.com/careers">') == AtsMatch(
            "bamboohr", "ornek"
        )

    def test_html_entities_are_decoded(self):
        html = '<a href="https:&#x2F;&#x2F;jobs.lever.co&#x2F;ornek">İlanlar</a>'
        assert detect.detect_in_text(html) == AtsMatch("lever", "ornek")

    def test_slug_never_contains_markup_or_path_tricks(self):
        hostile = 'https://jobs.lever.co/"><script>alert(1)</script> https://boards.greenhouse.io/../../admin'
        assert detect.detect_in_text(hostile) is None


class TestDetectAts:
    @responses.activate
    def test_url_alone_needs_no_request(self):
        assert detect.detect_ats("https://jobs.lever.co/ornek?lever-source=site") == AtsMatch(
            "lever", "ornek"
        )
        assert len(responses.calls) == 0

    @responses.activate
    def test_given_html_is_not_fetched(self):
        match = detect.detect_ats(f"{SITE}/kariyer", html=read("page_careers_greenhouse.html"))
        assert match == AtsMatch("greenhouse", "ornekmobilya")
        assert detect.detect_ats(f"{SITE}/kariyer", html="<p>İlan yok</p>") is None
        assert len(responses.calls) == 0

    def test_teamtailor_mark_uses_the_page_host(self):
        html = '<link rel="stylesheet" href="https://assets-aws.teamtailor-cdn.com/assets/packs/career.css">'
        match = detect.detect_ats("https://Kariyer.OrnekPerakende.com/jobs", html=html)
        assert match == AtsMatch("teamtailor", "kariyer.ornekperakende.com")

    @pytest.mark.parametrize(
        "mark",
        [
            """<script>j2w.init({"ssoCompanyId" : 'ornekmarke', "ssoUrl" : 'https://career55.sapsf.eu'});</script>""",
            '<link rel="stylesheet" href="//rmkcdn.successfactors.com/a1b2/platform/csb/css/header.css">',
            '<script src="/platform/js/j2w/min/j2w.core.min.js"></script>',
            '<img src="https://rmk-map-12.jobs2web.com/map/pin.png">',
        ],
    )
    def test_successfactors_marks_use_the_page_host(self, mark):
        match = detect.detect_ats(
            "https://Kariyer.OrnekMarket.com.tr/search/?q=", html=f"<html>{mark}</html>"
        )
        assert match == AtsMatch("successfactors", "kariyer.ornekmarket.com.tr")
        assert match.supported is True

    def test_successfactors_needs_a_site_mark_and_a_branded_host(self):
        link = '<a href="https://career5.successfactors.eu/career?company=Ornek">Kariyer</a>'
        mark = """<script>j2w.init({"ssoCompanyId" : 'Ornek'});</script>"""
        # Yalnız SuccessFactors'a bağlantı veren sayfa markalı kariyer sitesi değildir.
        assert detect.detect_ats("https://www.ornek.com.tr/kariyer", html=link) is None
        # SuccessFactors'ın kendi adresi ya da adresi bilinmeyen içerik pano olarak önerilmez.
        assert detect.detect_ats("https://career5.successfactors.eu/career?company=Ornek", html=mark) is None
        assert detect.detect_ats(f"<html>{mark}</html>") is None
        # Bilinen bir ATS adresi varsa o önceliklidir.
        both = mark + '<a href="https://jobs.lever.co/ornek">İlanlar</a>'
        assert detect.detect_ats("https://kariyer.ornek.com.tr", html=both) == AtsMatch("lever", "ornek")

    @responses.activate
    def test_successfactors_site_is_found_from_its_careers_address(self):
        site = "https://kariyer.ornekmarket.com.tr"
        allow_robots(site)
        responses.get(f"{site}/", body=read("successfactors_search.html"), content_type="text/html")
        assert detect.detect_ats("kariyer.ornekmarket.com.tr") == AtsMatch(
            "successfactors", "kariyer.ornekmarket.com.tr"
        )

    @responses.activate
    def test_fetches_the_page_once_through_core_http(self):
        allow_robots()
        responses.get(f"{SITE}/kariyer", body=read("page_careers_greenhouse.html"), content_type="text/html")
        assert detect.detect_ats(f"{SITE}/kariyer") == AtsMatch("greenhouse", "ornekmobilya")

        assert [call.request.url for call in responses.calls] == [f"{SITE}/robots.txt", f"{SITE}/kariyer"]
        agent = responses.calls[1].request.headers["User-Agent"]
        assert agent == http.user_agent()
        assert "@" not in agent

    @responses.activate
    def test_redirect_target_is_inspected(self):
        allow_robots()
        responses.get(
            f"{SITE}/kariyer", status=302, headers={"Location": "https://jobs.eu.lever.co/ornekmobilya"}
        )
        responses.get("https://jobs.eu.lever.co/ornekmobilya", body="<html>JS ile yüklenen sayfa</html>")
        assert detect.detect_ats(f"{SITE}/kariyer") == AtsMatch("lever_eu", "ornekmobilya")

    @responses.activate
    def test_robots_disallow_is_respected(self):
        responses.get(f"{SITE}/robots.txt", body="User-agent: *\nDisallow: /kariyer\n")
        assert detect.detect_ats(f"{SITE}/kariyer") is None
        assert [call.request.url for call in responses.calls] == [f"{SITE}/robots.txt"]

    @pytest.mark.parametrize("status", [404, 403, 500])
    @responses.activate
    def test_unreachable_page_is_not_an_error(self, status):
        allow_robots()
        responses.get(f"{SITE}/kariyer", status=status)
        assert detect.detect_ats(f"{SITE}/kariyer") is None

    @responses.activate
    def test_network_failure_is_not_an_error(self):
        responses.get(f"{SITE}/robots.txt", status=404)
        responses.get(f"{SITE}/kariyer", body=requests.ConnectionError("bağlantı yok"))
        assert detect.detect_ats(f"{SITE}/kariyer") is None

    @responses.activate
    def test_oversized_page_is_not_an_error(self):
        allow_robots()
        responses.get(f"{SITE}/kariyer", body="x" * (detect.PAGE_MAX_BYTES + 10))
        assert detect.detect_ats(f"{SITE}/kariyer") is None

    @pytest.mark.parametrize(
        "url",
        [
            "http://127.0.0.1:8080/kariyer",
            "http://ic.ornek/kariyer",
            "file:///etc/passwd",
            "ftp://ornek.com/x",
        ],
    )
    @responses.activate
    def test_private_or_non_http_address_is_blocked(self, url, dns):
        dns["ic.ornek"] = ["10.0.0.5"]
        with pytest.raises(http.BlockedUrlError):
            detect.detect_ats(url)
        assert len(responses.calls) == 0

    @responses.activate
    def test_redirect_to_private_address_is_blocked(self, dns):
        dns["ic.ornek"] = ["192.168.1.10"]
        allow_robots()
        responses.get(f"{SITE}/kariyer", status=302, headers={"Location": "http://ic.ornek/gizli"})
        with pytest.raises(http.BlockedUrlError):
            detect.detect_ats(f"{SITE}/kariyer")


class TestDiscovery:
    def test_careers_candidates(self):
        urls = detect.careers_candidates("ornekmobilya.example")
        assert urls[:2] == ["https://ornekmobilya.example/kariyer", "https://ornekmobilya.example/careers"]
        assert "https://kariyer.ornekmobilya.example" in urls
        assert len(urls) == len(detect.CAREER_PATHS) + len(detect.CAREER_SUBDOMAINS)
        assert detect.careers_candidates("") == []
        assert detect.careers_candidates("geçersiz adres") == []

    def test_find_careers_link(self):
        link = detect.find_careers_link(read("page_company_home.html"), f"{SITE}/")
        # Başka sitenin kariyer sayfası izlenmez; aynı sitedeki bağlantı seçilir.
        assert link == f"{SITE}/hakkimizda/kariyer-firsatlari"
        assert detect.find_careers_link("<a href='/urunler'>Ürünler</a>", SITE) is None
        external = '<a href="https://jobs.ashbyhq.com/ornek">Bize katıl</a>'
        assert detect.find_careers_link(external, SITE) == "https://jobs.ashbyhq.com/ornek"
        assert detect.find_careers_link('<a href="javascript:alert(1)">Kariyer</a>', SITE) is None

    @responses.activate
    def test_discover_follows_the_careers_link(self):
        allow_robots()
        responses.get(f"{SITE}", body=read("page_company_home.html"))
        responses.get(f"{SITE}/hakkimizda/kariyer-firsatlari", body=read("page_careers_greenhouse.html"))
        match = detect.discover_ats("www.ornekmobilya.example")

        assert match == AtsMatch("greenhouse", "ornekmobilya")
        pages = [c.request.url for c in responses.calls if not c.request.url.endswith("/robots.txt")]
        assert pages == [f"{SITE}/", f"{SITE}/hakkimizda/kariyer-firsatlari"]

    @responses.activate
    def test_discover_tries_known_paths_and_respects_the_page_budget(self):
        responses.get("https://ornekmobilya.example/robots.txt", status=404)
        responses.get("https://ornekmobilya.example", body="<p>Kariyer bağlantısı olmayan ana sayfa</p>")
        responses.get("https://ornekmobilya.example/kariyer", status=404)
        responses.get(
            "https://ornekmobilya.example/careers", body='<a href="https://ornek.recruitee.com">İlanlar</a>'
        )

        assert detect.discover_ats("ornekmobilya.example", max_pages=2) is None
        assert detect.discover_ats("ornekmobilya.example", max_pages=3) == AtsMatch("recruitee", "ornek")

    @responses.activate
    def test_discover_returns_none_for_a_private_site(self, dns):
        dns["ic.ornek.example"] = ["10.1.2.3"]
        assert detect.discover_ats("ic.ornek.example") is None
        assert detect.discover_ats("") is None
        assert len(responses.calls) == 0

"""SAP SuccessFactors kaynağı: arama sayfası + ilan sayfası, sayfalama, robots.txt ve bozuk HTML."""

from __future__ import annotations

import random
import re
from datetime import UTC, datetime

import pytest
import responses

from app.core import http
from app.integrations import job_sources
from app.integrations.job_sources import _common as common
from app.integrations.job_sources import successfactors

from .helpers import by_id, queries, read

HOST = "kariyer.ornekmarket.com.tr"
SITE = f"https://{HOST}"
SEARCH = f"{SITE}/search/"
ROBOTS = f"{SITE}/robots.txt"
EDIRNE = f"{SITE}/job/Edirne-Edirne-Sat%C4%B1%C5%9F-Dan%C4%B1%C5%9Fman%C4%B1/1379458355/"
SAMSUN = f"{SITE}/job/Samsun-Samsun-Ma%C4%9Faza-M%C3%BCd%C3%BCr%C3%BC/1375712655/"
TARGET = {"slug": HOST}
#: Gerçek sitelerin robots.txt dosyası: RSS ucu (`/services/`) yasak, arama ve ilan sayfaları serbest.
ROBOTS_BODY = "User-agent: *\nDisallow: /talentcommunity/\nDisallow: /services/\n"
EMPTY = """<html><script>j2w.init({"ssoCompanyId" : 'ornekmarke'});</script><p>İlan yok.</p></html>"""
HTML = "text/html;charset=UTF-8"


@pytest.fixture(autouse=True)
def _sources():
    job_sources.load_sources()


def source() -> successfactors.SuccessFactors:
    found = job_sources.get("successfactors")
    assert found is not None
    return found


def allow_robots() -> None:
    responses.get(ROBOTS, body=ROBOTS_BODY)


def paths() -> list[str]:
    return [call.request.url.removeprefix(SITE).split("?")[0] for call in responses.calls]


def row(number: int, location: str = "Ankara, TR") -> str:
    return (
        f'<tr class="data-row"><td><a href="/job/Kasiyer-{number}/{number}/" class="jobTitle-link">'
        f'Kasiyer {number}</a></td><td><span class="jobLocation">{location}</span></td>'
        '<td><span class="jobDate">28 Ara 2026</span></td></tr>'
    )


def results(numbers: range, label: str = "") -> str:
    rows = "".join(row(number) for number in numbers)
    return (
        f'<html><span class="paginationLabel">{label}</span><table id="searchresults">{rows}</table></html>'
    )


class TestFetch:
    @responses.activate
    def test_search_page_with_job_pages(self):
        allow_robots()
        responses.get(SEARCH, body=read("successfactors_search.html"), content_type=HTML)
        responses.get(EDIRNE, body=read("successfactors_job.html"), content_type=HTML)
        responses.get(SAMSUN, status=500)
        jobs = by_id(source().fetch(target=TARGET))

        assert queries()[1] == {"sortColumn": "referencedate", "sortDirection": "desc", "startrow": "0"}
        assert "q=&" in responses.calls[1].request.url
        assert responses.calls[1].request.headers["User-Agent"] == http.user_agent()
        # Toplam (2) ilk sayfada tamamlandığı için ikinci arama sayfası istenmez; RSS ve eski XML
        # beslemesi hiç kullanılmaz.
        assert paths()[:3] == ["/robots.txt", "/search/", EDIRNE.removeprefix(SITE)]
        assert set(paths()[3:]) == {SAMSUN.removeprefix(SITE)}
        # Başka siteye giden, ilan olmayan ve bağlantısız satırlar atlanır.
        assert sorted(jobs) == ["1375712655", "1379458355"]

        sales = jobs["1379458355"]
        assert sales.source == "successfactors"
        assert sales.title == "Edirne Mağazası - Satış Danışmanı"
        assert sales.url == EDIRNE
        assert sales.company_name == "Örnek Market"
        assert sales.location_raw == "Edirne, TR"
        assert (sales.country, sales.city, sales.tr_eligible) == ("TR", "Edirne", "yes")
        assert sales.is_snippet is False
        assert "81 ilde 800'ü aşkın mağazamızla" in sales.description_text
        assert "Müşteri memnuniyeti & ekip ruhu" in sales.description_text
        assert "- Kasa ve reyon düzeninin sağlanması" in sales.description_text
        # Biçim kuralları ve açıklama bloğunun dışındaki metin açıklamaya girmez.
        assert "display:none" not in sales.description_text
        assert "ikinci blok" not in sales.description_text
        assert "style=" not in sales.description_html
        # Makinece okunur tarih (datePosted) yerelleştirilmiş satır tarihinden önce gelir.
        assert sales.posted_at == datetime(2027, 1, 1, 2, 0, tzinfo=UTC)
        assert sales.raw == {"listedDate": "1 Oca 2027"}

        # Sayfası alınamayan ilan atılmaz: özet olarak, satırdaki bilgilerle döner.
        manager = jobs["1375712655"]
        assert manager.is_snippet is True
        assert manager.description_text == ""
        assert manager.url == SAMSUN
        assert manager.company_name == "Örnek Market"  # şirket adı sitenin diğer ilan sayfasından
        assert (manager.city, manager.seniority) == ("Samsun", "manager")
        assert manager.posted_at == datetime(2026, 12, 28, tzinfo=UTC)

    @responses.activate
    def test_company_name_prefers_the_target_then_falls_back_to_the_host(self):
        allow_robots()
        responses.get(SEARCH, body=read("successfactors_search.html"), content_type=HTML)
        named = source().fetch(target={"slug": HOST.upper(), "company_name": "Örnek A.Ş.", "detail_limit": 0})
        bare = source().fetch(target={**TARGET, "detail_limit": 0})

        assert {job.company_name for job in named} == {"Örnek A.Ş."}
        assert {job.company_name for job in bare} == {HOST}
        assert all(job.is_snippet for job in bare)

    @responses.activate
    def test_known_ids_and_budget_limit_page_requests(self):
        allow_robots()
        responses.get(SEARCH, body=results(range(1, 6)))
        responses.get(re.compile(re.escape(SITE) + r"/job/.+"), body=read("successfactors_job.html"))
        jobs = source().fetch(target={**TARGET, "detail_limit": 2, "known_ids": ["1", "3"]})

        assert len(jobs) == 5
        assert paths()[3:] == ["/job/Kasiyer-2/2/", "/job/Kasiyer-4/4/"]

    @pytest.mark.parametrize("status", [429, 403])
    @responses.activate
    def test_refusal_on_a_job_page_keeps_the_list_and_stops_pages(self, status):
        allow_robots()
        responses.get(SEARCH, body=results(range(1, 6)))
        responses.get(re.compile(re.escape(SITE) + r"/job/.+"), status=status)
        jobs = source().fetch(target=TARGET)

        assert len(jobs) == 5
        assert all(job.is_snippet for job in jobs)
        assert set(paths()[3:]) == {"/job/Kasiyer-1/1/"}

    @responses.activate
    def test_page_without_charset_is_read_as_utf8(self):
        allow_robots()
        body = read("successfactors_search.html").encode("utf-8")
        responses.get(SEARCH, body=body, content_type="text/html")
        jobs = by_id(source().fetch(target={**TARGET, "detail_limit": 0}))
        assert jobs["1375712655"].title == "Samsun Mağaza Müdürü"

    def test_detail_limit_is_bounded(self):
        assert successfactors._detail_limit({"detail_limit": 9999}) == 200
        assert successfactors._detail_limit({"detail_limit": -3}) == 0
        assert successfactors._detail_limit({"detail_limit": 2.5}) == 0
        assert successfactors._detail_limit(None) == successfactors.DEFAULT_DETAIL_LIMIT
        assert successfactors._known_ids({"known_ids": None}) == set()


class TestPagination:
    @staticmethod
    def pages(available: int, label: str = "", size: int = 25):
        def page(request):
            start = int(re.search(r"startrow=(\d+)", request.url).group(1))
            return 200, {}, results(range(start, min(start + size, available)), label)

        return page

    @responses.activate
    def test_rows_of_twenty_five_until_the_total(self):
        allow_robots()
        label = "Sonuçlar <b>1 – 25</b> - <b>60</b>"
        responses.add_callback(responses.GET, SEARCH, callback=self.pages(60, label))
        jobs = source().fetch(target={**TARGET, "detail_limit": 0})

        assert len(jobs) == 60
        assert [query["startrow"] for query in queries()[1:]] == ["0", "25", "50"]

    @responses.activate
    def test_full_last_page_needs_no_extra_request_when_the_total_is_shown(self):
        allow_robots()
        responses.add_callback(responses.GET, SEARCH, callback=self.pages(50, "Results 1 – 25 of 50"))
        assert len(source().fetch(target={**TARGET, "detail_limit": 0})) == 50
        assert [query["startrow"] for query in queries()[1:]] == ["0", "25"]

    @responses.activate
    def test_missing_total_reads_on_until_an_empty_page(self):
        """Toplam yazmıyorsa kısa sayfa son sayılmaz (site az satır veriyor olabilir); boş sayfa sondur."""
        allow_robots()
        responses.add_callback(responses.GET, SEARCH, callback=self.pages(30))
        jobs = source().fetch(target={**TARGET, "detail_limit": 0})
        assert len(jobs) == 30
        assert jobs.truncated is False
        assert [query["startrow"] for query in queries()[1:]] == ["0", "25", "30"]

    @responses.activate
    def test_smaller_pages_are_followed_by_row_count(self):
        """Sayfa boyu 25 değilse sonraki sayfa, o ana dek görülen satır sayısından başlar."""
        allow_robots()
        responses.add_callback(responses.GET, SEARCH, callback=self.pages(25, "1 – 10 / 25", size=10))
        assert len(source().fetch(target={**TARGET, "detail_limit": 0})) == 25
        assert [query["startrow"] for query in queries()[1:]] == ["0", "10", "20"]

    @responses.activate
    def test_stops_when_startrow_is_ignored(self):
        allow_robots()
        responses.get(SEARCH, body=results(range(25), "1 – 25 / 900"))
        assert len(source().fetch(target={**TARGET, "detail_limit": 0})) == 25
        assert len(responses.calls) == 3

    @responses.activate
    def test_page_cap(self, monkeypatch):
        monkeypatch.setattr(successfactors, "MAX_PAGES", 2)
        allow_robots()
        responses.add_callback(responses.GET, SEARCH, callback=self.pages(4000, "1 – 25 / 4000"))
        assert len(source().fetch(target={**TARGET, "detail_limit": 0})) == 50
        assert len(responses.calls) == 3

    @responses.activate
    def test_error_on_a_later_page_fails_the_whole_fetch(self):
        """Yarım liste dönmez: eksik liste, sitede görünmeyen ilanların kapatılmasına yol açardı."""
        allow_robots()
        responses.get(SEARCH, body=results(range(25), "1 – 25 / 60"))
        responses.get(SEARCH, status=500)
        with pytest.raises(common.SourceError) as caught:
            source().fetch(target={**TARGET, "detail_limit": 0})
        assert caught.value.code == "http_error"


class TestSiteRules:
    @responses.activate
    def test_site_without_jobs_is_an_empty_board(self):
        allow_robots()
        responses.get(SEARCH, body=EMPTY)
        assert source().fetch(target=TARGET) == []

    @pytest.mark.parametrize(
        "body", ["", "<html><h1>Hoş geldiniz</h1><a href='/job/x/1/'>İlan</a></html>", "{}"]
    )
    @responses.activate
    def test_other_kind_of_site_is_a_bad_response_not_an_empty_board(self, body):
        allow_robots()
        responses.get(SEARCH, body=body)
        with pytest.raises(common.BadResponse):
            source().fetch(target=TARGET)

    @responses.activate
    def test_robots_disallow_stops_before_the_search_page(self):
        responses.get(ROBOTS, body="User-agent: *\nDisallow: /search/\n")
        with pytest.raises(common.SourceError) as caught:
            source().fetch(target=TARGET)

        assert caught.value.code == "blocked"
        assert "robots.txt" in caught.value.message
        assert paths() == ["/robots.txt"]

    @responses.activate
    def test_robots_disallow_on_job_pages_leaves_snippets(self):
        responses.get(ROBOTS, body="User-agent: *\nDisallow: /job/\n")
        responses.get(SEARCH, body=results(range(1, 4)))
        jobs = source().fetch(target=TARGET)

        assert len(jobs) == 3
        assert all(job.is_snippet for job in jobs)
        assert paths() == ["/robots.txt", "/search/", "/search/"]  # robots.txt bir kez okunur

    @pytest.mark.parametrize(
        "href",
        [
            "https://evil.example/job/Kasiyer/1/",
            "//evil.example/job/Kasiyer/1/",
            f"http://{HOST}/job/Kasiyer/1/",
            f"https://{HOST}:8443/job/Kasiyer/1/",
            f"https://user@evil.example\\@{HOST}/job/Kasiyer/1/",
            "/job/Kasiyer/../../admin/1/",
            "/job/Kasiyer/abc/",
            "/services/rss/job/?locale=tr_TR",
            "javascript:alert(1)",
            "https://[bozuk/job/Kasiyer/1/",
            "",
        ],
    )
    @responses.activate
    def test_hostile_link_is_dropped_without_a_request(self, href):
        allow_robots()
        link = f'<tr class="data-row"><td><a class="jobTitle-link" href="{href}">Kasiyer</a></td></tr>'
        responses.get(SEARCH, body=f'<table id="searchresults">{link}</table>')
        assert source().fetch(target=TARGET) == []
        assert paths() == ["/robots.txt", "/search/"]

    @pytest.mark.parametrize(
        "slug",
        [
            "kariyer",
            "kariyer.ornek.c",
            "-kariyer.ornek.com",
            "kariyer_x.ornek.com",
            "10.0.0.5",
            "a" * 98 + ".com",
        ],
    )
    @responses.activate
    def test_malformed_host_never_reaches_the_network(self, slug):
        with pytest.raises(common.TargetRequired):
            source().fetch(target={"slug": slug})
        assert len(responses.calls) == 0


class TestParsing:
    def test_title_links_outside_result_rows_are_still_read(self):
        """Farklı şablonlar: satır tablosu olmasa da unvan bağlantıları ilan sayılır."""
        html = (
            '<ul><li class="job-tile job-id-11"><a class="jobTitle-link" href="/job/Depo-Gorevlisi/11/">'
            'Depo Görevlisi</a><span class="jobLocation">İzmir, TR</span></li></ul>'
            '<div><a class="jobTitle-link" href="/job/Sofor/12/">Şoför</a></div>'
            '<div><a class="jobTitle-link" href="/job/Sofor/12/">Şoför</a></div>'
        )
        parser = successfactors._SearchParser()
        successfactors._feed(parser, html)
        rows = [successfactors._row(HOST, SEARCH, raw) for raw in parser.rows]

        assert [(found["id"], found["title"], found["location"]) for found in rows if found] == [
            ("11", "Depo Görevlisi", "İzmir, TR"),
            ("12", "Şoför", ""),
            ("12", "Şoför", ""),
        ]

    def test_description_keeps_nested_markup_and_stops_at_its_own_end(self):
        html = (
            '<span class="jobdescription"><p>Bir <span>iki <span>üç</span></span> &lt;dört&gt;<br/></p>'
            "<script>alert(1)</script></span><p>dışarıda</p>"
        )
        parser = successfactors._JobParser()
        successfactors._feed(parser, html)
        assert "".join(parser.body) == "<p>Bir <span>iki <span>üç</span></span> &lt;dört&gt;<br/></p>"

    def test_description_is_capped(self):
        parser = successfactors._JobParser()
        successfactors._feed(parser, '<span class="jobdescription">' + "<p>uzun metin</p>" * 100_000)
        assert len("".join(parser.body)) <= successfactors.MAX_BODY_CHARS + 20

    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            ("1 Oca 2027", datetime(2027, 1, 1, tzinfo=UTC)),
            ("28 Ara 2026", datetime(2026, 12, 28, tzinfo=UTC)),
            ("3 Şub 2026", datetime(2026, 2, 3, tzinfo=UTC)),
            ("15 Ağustos 2026", datetime(2026, 8, 15, tzinfo=UTC)),
            ("Jan 1, 2027", datetime(2027, 1, 1, tzinfo=UTC)),
            ("Dec 28 2026", datetime(2026, 12, 28, tzinfo=UTC)),
            ("31 Şub 2026", None),
            ("1 Xyz 2026", None),
            ("1 Oca 1980", None),
            ("dün", None),
            ("", None),
        ],
    )
    def test_listed_date(self, text, expected):
        assert successfactors._listed_date(text) == expected

    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            ("Sonuçlar 1 – 25 - 50", 50),
            ("Results 1 – 25 of 1,250", 1250),
            ("1.250 sonuçtan 1 – 25", 1250),
            ("", None),
        ],
    )
    def test_total(self, text, expected):
        assert successfactors._total(text) == expected

    def test_damaged_pages_never_raise_anything_but_a_source_error(self):
        """Sayfa içeriği güvenilmezdir: kesik, karışık ya da anlamsız HTML yalnız kaynak hatası verebilir."""
        rng = random.Random("bozuk-successfactors")
        search, job = read("successfactors_search.html"), read("successfactors_job.html")
        junk = (
            "<",
            ">",
            "<tr class=",
            '"',
            "</span>",
            "<![CDATA[",
            "<!--",
            "&#x110000;",
            "\x00",
            "<a href='[",
        )

        def damaged(text: str) -> str:
            cut = rng.randrange(len(text))
            return text[:cut] + rng.choice(junk) + text[cut + rng.randrange(40) :]

        for _ in range(150):
            with responses.RequestsMock(assert_all_requests_are_fired=False) as fake:
                fake.get(ROBOTS, body=ROBOTS_BODY)
                fake.get(SEARCH, body=damaged(search))
                fake.get(re.compile(re.escape(SITE) + r"/job/.+"), body=damaged(job))
                try:
                    jobs = source().fetch(target=TARGET)
                except http.HttpError:
                    continue
                assert all(
                    found.title and found.source_job_id and found.url.startswith(SITE) for found in jobs
                )

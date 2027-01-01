"""Workday kaynağı: liste + ayrıntı, sayfalama, bot engeli, göreli tarih ve pano adı denetimi."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest
import responses

from app.core import http, timeutil
from app.integrations import job_sources
from app.integrations.job_sources import _common as common
from app.integrations.job_sources import workday

from .helpers import by_id, load

API = "https://ornekbanka.wd3.myworkdayjobs.com/wday/cxs/ornekbanka/Kariyer"
LIST = f"{API}/jobs"
SITE = "https://ornekbanka.wd3.myworkdayjobs.com/Kariyer"
FINANCE = "/job/Besiktas-Istanbul-Turkey/Finans-Kontrol-Uzmani_R-294167"
SALES = "/job/Ankara/Bolge-Satis-Muduru_R-295681-1"
DEPOT = "/job/Izmir/Depo-Sorumlusu_R-290011"
TARGET = {"slug": "ornekbanka.wd3.Kariyer", "company_name": "Örnek Banka"}
NOW = datetime(2027, 1, 1, 15, 30, tzinfo=UTC)
CHALLENGE = {"status": 429, "body": "<html>Just a moment...</html>", "content_type": "text/html"}


@pytest.fixture(autouse=True)
def _sources():
    job_sources.load_sources()


def source() -> workday.Workday:
    found = job_sources.get("workday")
    assert found is not None
    return found


def bodies() -> list[dict]:
    return [json.loads(call.request.body) for call in responses.calls if call.request.method == "POST"]


def detail_paths() -> list[str]:
    return [call.request.url.removeprefix(API) for call in responses.calls if call.request.method == "GET"]


def posting(number: int) -> dict:
    return {"title": f"Şube Görevlisi {number}", "externalPath": f"/job/Istanbul/Sube-Gorevlisi_R-{number}"}


class TestFetch:
    @responses.activate
    def test_list_with_details(self):
        responses.post(LIST, json=load("workday_list.json"))
        responses.get(f"{API}{FINANCE}", json=load("workday_detail.json"))
        responses.get(f"{API}{SALES}", status=500)
        extra = {"jobPostingInfo": {"additionalLocations": ["Izmir", "Manisa"], "remoteType": "Hybrid"}}
        responses.get(f"{API}{DEPOT}", json=extra)
        with timeutil.frozen(NOW):
            jobs = by_id(source().fetch(target=TARGET))

        assert bodies() == [{"appliedFacets": {}, "limit": 20, "offset": 0, "searchText": ""}]
        request = responses.calls[0].request
        assert request.headers["Accept"] == "application/json"
        assert request.headers["User-Agent"] == http.user_agent()  # tarayıcı taklit edilmez
        # Yolu olmayan, yolu bozuk ve unvansız kayıtlar atlanır; onlar için ayrıntı da istenmez.
        assert sorted(jobs) == [
            "Bolge-Satis-Muduru_R-295681-1",
            "Depo-Sorumlusu_R-290011",
            "Finans-Kontrol-Uzmani_R-294167",
        ]
        assert detail_paths() == [FINANCE, SALES, DEPOT]

        finance = jobs["Finans-Kontrol-Uzmani_R-294167"]
        assert finance.source == "workday"
        assert finance.title == "Finans Kontrol Uzmanı"
        assert finance.company_name == "Örnek Banka"  # tüzel kişilik adı (hiringOrganization) kullanılmaz
        assert finance.url == f"{SITE}{FINANCE}"
        assert finance.location_raw == "Besiktas, Istanbul Turkey"
        assert (finance.country, finance.tr_eligible) == ("TR", "yes")
        assert finance.employment_type == "full_time"
        assert finance.is_snippet is False
        assert "20+ mağazanın gider denetimi" in finance.description_text
        assert "style=" not in finance.description_html
        # Mutlak tarih (startDate) göreli metinden ("Posted Yesterday") önce gelir.
        assert finance.posted_at == datetime(2026, 12, 31, tzinfo=UTC)
        assert finance.expires_at == datetime(2027, 1, 7, 23, 59, 59, tzinfo=UTC)
        assert finance.raw["jobReqId"] == "R-294167"

        # Ayrıntısı alınamayan ilan atılmaz: özet olarak, herkese açık adresiyle döner.
        sales = jobs["Bolge-Satis-Muduru_R-295681-1"]
        assert sales.is_snippet is True
        assert sales.description_text == ""
        assert sales.url == f"{SITE}{SALES}"
        assert sales.location_raw == ""  # "2 Locations" bir yer adı değildir
        assert sales.employment_type == "full_time"
        assert sales.posted_at == datetime(2026, 12, 23, tzinfo=UTC)  # "Posted 9 Days Ago"
        assert sales.raw["jobReqId"] == "R-295681"

        depot = jobs["Depo-Sorumlusu_R-290011"]
        assert depot.location_raw == "Izmir; Manisa"
        assert depot.workplace_type == "hybrid"
        assert depot.posted_at is None  # "Posted 30+ Days Ago" bir tarih değildir

    @responses.activate
    def test_tenant_is_lowercased_and_site_keeps_its_case(self):
        responses.post(LIST, json={"total": 0, "jobPostings": []})
        assert source().fetch(target={"slug": "OrnekBanka.WD3.Kariyer"}) == []
        assert responses.calls[0].request.url == LIST

    @responses.activate
    def test_company_name_falls_back_to_the_tenant(self):
        responses.post(LIST, json={"total": 1, "jobPostings": [posting(1)]})
        jobs = source().fetch(target={"slug": "ornekbanka.wd3.Kariyer", "detail_limit": 0})
        assert [job.company_name for job in jobs] == ["ornekbanka"]

    @responses.activate
    def test_known_ids_and_budget_limit_detail_requests(self):
        responses.post(LIST, json=load("workday_list.json"))
        responses.get(f"{API}{SALES}", json=load("workday_detail.json"))
        target = {**TARGET, "detail_limit": 1, "known_ids": ["Finans-Kontrol-Uzmani_R-294167"]}
        jobs = source().fetch(target=target)

        assert len(jobs) == 3
        assert detail_paths() == [SALES]

    @pytest.mark.parametrize(
        "path",
        [
            "/job/Istanbul/Uzman_R-1?x=1",
            "/job/Istanbul/Uzman_R-1#x",
            "/job/../../admin",
            "//evil.example/job/Uzman_R-1",
            "/job/Istanbul/Uzman R-1",
            "/admin/Uzman_R-1",
            "https://evil.example/job/Uzman_R-1",
            "/job/",
            7,
            None,
        ],
    )
    @responses.activate
    def test_hostile_path_is_dropped_without_a_request(self, path):
        responses.post(LIST, json={"total": 1, "jobPostings": [{"title": "Uzman", "externalPath": path}]})
        assert source().fetch(target=TARGET) == []
        assert len(responses.calls) == 1

    def test_detail_limit_is_bounded(self):
        assert workday._detail_limit({"detail_limit": 9999}) == 200
        assert workday._detail_limit({"detail_limit": -3}) == 0
        assert workday._detail_limit({"detail_limit": "çok"}) == 0
        assert workday._detail_limit(None) == workday.DEFAULT_DETAIL_LIMIT
        assert workday._known_ids({"known_ids": 7}) == set()


class TestPagination:
    @staticmethod
    def pages(sizes: dict[int, int], totals: dict[int, int]):
        def page(request):
            offset = json.loads(request.body)["offset"]
            rows = [posting(offset + index) for index in range(sizes.get(offset, 0))]
            return 200, {}, json.dumps({"total": totals.get(offset, 0), "jobPostings": rows})

        return page

    @responses.activate
    def test_pages_of_twenty_until_the_first_page_total(self):
        # Toplam yalnız ilk sayfada güvenilirdir: sonraki sayfalarda 0 gelse de sayfalama sürer.
        responses.add_callback(responses.POST, LIST, callback=self.pages({0: 20, 20: 20, 40: 5}, {0: 45}))
        jobs = source().fetch(target={**TARGET, "detail_limit": 0})

        assert len(jobs) == 45
        assert [(body["limit"], body["offset"]) for body in bodies()] == [(20, 0), (20, 20), (20, 40)]

    @responses.activate
    def test_full_last_page_needs_no_extra_request(self):
        responses.add_callback(responses.POST, LIST, callback=self.pages({0: 20, 20: 20}, {0: 40}))
        assert len(source().fetch(target={**TARGET, "detail_limit": 0})) == 40
        assert len(responses.calls) == 2

    @responses.activate
    def test_stops_when_the_offset_is_ignored(self):
        same = {"total": 400, "jobPostings": [posting(index) for index in range(20)]}
        responses.post(LIST, json=same)
        assert len(source().fetch(target={**TARGET, "detail_limit": 0})) == 20
        assert len(responses.calls) == 2

    @responses.activate
    def test_page_cap(self, monkeypatch):
        monkeypatch.setattr(workday, "MAX_PAGES", 3)
        sizes = dict.fromkeys(range(0, 400, 20), 20)
        responses.add_callback(responses.POST, LIST, callback=self.pages(sizes, {0: 400}))
        assert len(source().fetch(target={**TARGET, "detail_limit": 0})) == 60
        assert len(responses.calls) == 3

    @responses.activate
    def test_error_on_a_later_page_fails_the_whole_fetch(self):
        """Yarım liste dönmez: eksik liste, panoda görünmeyen ilanların kapatılmasına yol açardı."""
        responses.post(LIST, json={"total": 45, "jobPostings": [posting(index) for index in range(20)]})
        responses.post(LIST, status=500)
        with pytest.raises(common.SourceError) as caught:
            source().fetch(target={**TARGET, "detail_limit": 0})
        assert caught.value.code == "http_error"

    @responses.activate
    def test_missing_list_key_is_a_bad_response_not_an_empty_board(self):
        responses.post(LIST, json={"total": 3})
        with pytest.raises(common.BadResponse):
            source().fetch(target=TARGET)


class TestBotProtection:
    @pytest.mark.parametrize(
        "response",
        [
            {**CHALLENGE, "headers": {"cf-mitigated": "challenge"}},
            {**CHALLENGE, "status": 403, "headers": {"CF-Mitigated": "challenge", "Server": "cloudflare"}},
            CHALLENGE,  # başlık olmasa da JSON ucunun HTML gövdeli 429 yanıtı engeldir
            {**CHALLENGE, "status": 403},
        ],
    )
    @responses.activate
    def test_challenge_is_reported_as_blocked_and_never_retried(self, response):
        responses.post(LIST, **response)
        with pytest.raises(common.SourceError) as caught:
            source().fetch(target=TARGET)

        error = caught.value
        assert isinstance(error, http.HttpError)
        assert not isinstance(error, common.RateLimited)
        assert error.code == "blocked"
        assert "otomatik okunmasını engelliyor" in error.message
        assert "Sayfa takibi" in error.message
        assert "e-posta" in error.message
        assert "http" not in error.message.lower()
        assert len(responses.calls) == 1

    @responses.activate
    def test_plain_rate_limit_is_not_a_challenge(self):
        responses.post(LIST, status=429, body="Too Many Requests", headers={"Retry-After": "30"})
        with pytest.raises(common.RateLimited) as caught:
            source().fetch(target=TARGET)
        assert caught.value.retry_after == 30
        assert len(responses.calls) == 1  # POST yinelenmez

    @responses.activate
    def test_plain_forbidden_is_not_a_challenge(self):
        responses.post(LIST, status=403, json={"errorCode": "HTTP_403"})
        with pytest.raises(common.SourceError) as caught:
            source().fetch(target=TARGET)
        assert caught.value.code == "unauthorized"

    @pytest.mark.parametrize(
        "response",
        [
            {**CHALLENGE, "headers": {"cf-mitigated": "challenge"}},
            {"status": 429, "body": "Too Many Requests"},
            {"status": 403, "json": {"errorCode": "HTTP_403"}},
        ],
    )
    @responses.activate
    def test_block_on_detail_keeps_the_list_and_stops_details(self, response):
        responses.post(LIST, json=load("workday_list.json"))
        responses.get(f"{API}{FINANCE}", **response)
        jobs = source().fetch(target=TARGET)

        assert len(jobs) == 3
        assert all(job.is_snippet for job in jobs)
        assert detail_paths() == [FINANCE]  # ne aynı ilan yeniden denenir ne de kalanlar istenir


class TestHelpers:
    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            ("Posted Today", datetime(2027, 1, 1, tzinfo=UTC)),
            ("Posted Yesterday", datetime(2026, 12, 31, tzinfo=UTC)),
            ("Posted 2 Days Ago", datetime(2026, 12, 30, tzinfo=UTC)),
            ("posted  9 days ago ", datetime(2026, 12, 23, tzinfo=UTC)),
            ("Posted 1 Day Ago", datetime(2026, 12, 31, tzinfo=UTC)),
            ("Posted 30+ Days Ago", None),
            ("Bugün yayımlandı", None),
            ("Posted 9999 Days Ago", None),
            ("", None),
        ],
    )
    def test_relative_posting_text(self, text, expected):
        with timeutil.frozen(NOW):
            assert workday._posted(text) == expected

    @pytest.mark.parametrize(
        "slug",
        [
            "ornekbanka",
            "ornekbanka.wd3",
            "ornekbanka.xx3.Kariyer",
            "ornekbanka.wd3.Kari.yer",
            "-x.wd3.Kariyer",
        ],
    )
    @responses.activate
    def test_malformed_board_name_never_reaches_the_network(self, slug):
        with pytest.raises(common.TargetRequired):
            source().fetch(target={"slug": slug})
        assert len(responses.calls) == 0

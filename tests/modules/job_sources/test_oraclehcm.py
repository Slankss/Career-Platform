"""Oracle Recruiting Cloud kaynağı: liste + ayrıntı, sayfalama, kimlik ve pano adı denetimi."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime

import pytest
import responses

from app.integrations import job_sources
from app.integrations.job_sources import _common as common
from app.integrations.job_sources import oraclehcm

from .helpers import by_id, load, queries

HOST = "ehxx.fa.em2.oraclecloud.com"
BASE = f"https://{HOST}/hcmRestApi/resources/latest"
LIST = f"{BASE}/recruitingCEJobRequisitions"
DETAIL = f"{BASE}/recruitingCEJobRequisitionDetails"
PUBLIC = f"https://{HOST}/hcmUI/CandidateExperience/en/sites/CX_1/job"
TARGET = {"slug": f"{HOST}__CX_1", "company_name": "Örnek Otelcilik"}


@pytest.fixture(autouse=True)
def _sources():
    job_sources.load_sources()


def source() -> oraclehcm.OracleHcm:
    found = job_sources.get("oraclehcm")
    assert found is not None
    return found


def finders(url: str = LIST) -> list[str]:
    return [
        query["finder"]
        for call, query in zip(responses.calls, queries(), strict=True)
        if call.request.url.startswith(f"{url}?")
    ]


def search(rows: list[dict], total: int | None) -> dict:
    return {"items": [{"TotalJobsCount": total, "requisitionList": rows}], "count": 1, "hasMore": False}


def requisition(number: int) -> dict:
    return {"Id": str(number), "Title": f"Kat Görevlisi {number}", "PrimaryLocationCountry": "TR"}


class TestFetch:
    @responses.activate
    def test_list_with_details(self):
        responses.get(LIST, json=load("oraclehcm_list.json"))
        responses.get(DETAIL, json=load("oraclehcm_detail.json"))
        jobs = by_id(source().fetch(target={**TARGET, "detail_limit": 1}))

        # Sorgu, ucun beklediği ayraçlarla (`;` ve `,`) kodlanmadan gider.
        assert responses.calls[0].request.url == (
            f"{LIST}?onlyData=true&expand=requisitionList.secondaryLocations"
            "&finder=findReqs;siteNumber=CX_1,limit=25,offset=0,sortBy=POSTING_DATES_DESC"
        )
        assert responses.calls[1].request.url == (
            f"{DETAIL}?expand=all&onlyData=true&finder=ById;Id=%22227121%22,siteNumber=CX_1"
        )
        assert len(responses.calls) == 2
        # Kimliksiz, kimliği bozuk ve unvansız kayıtlar atlanır; kimlik sayı olmak zorunda değildir.
        assert sorted(jobs) == ["227121", "3324", "MLB5JR003108"]

        sales = jobs["227121"]
        assert sales.source == "oraclehcm"
        assert sales.title == "Etkinlik Satış Yöneticisi"
        assert sales.company_name == "Örnek Otelcilik"
        assert sales.url == f"{PUBLIC}/227121"
        assert sales.location_raw == "Istanbul, Türkiye; Sisli, Istanbul, Türkiye"
        assert (sales.country, sales.city, sales.tr_eligible) == ("TR", "İstanbul", "yes")
        assert (sales.workplace_type, sales.employment_type) == ("onsite", "full_time")
        assert sales.is_snippet is False
        # Açıklama, görevler, nitelikler sırasıyla birleşir; şirket içi ve tanıtım alanları alınmaz.
        text = sales.description_text
        assert text.index("Unvan:") < text.index("Görevler") < text.index("Aradığımız nitelikler")
        assert "şirket içi" not in text
        assert "Ödüllü" not in text
        assert "style=" not in sales.description_html
        assert sales.tags == ["Satış ve Pazarlama"]
        assert sales.posted_at == datetime(2026, 12, 22, 13, 38, 44, tzinfo=UTC)
        assert sales.expires_at == datetime(2027, 1, 31, 23, 59, 59, tzinfo=UTC)
        assert sales.raw == {"siteNumber": "CX_1", "requisitionId": "300006212330750", "legalEmployer": ""}

        # Ayrıntısı çekilmeyen ilan özet olarak, listedeki kısa metniyle döner.
        planner = jobs["3324"]
        assert planner.is_snippet is True
        assert planner.description_text == "Haftalık üretim planının hazırlanması."
        assert (planner.city, planner.workplace_type) == ("Tekirdağ", "hybrid")
        assert planner.tags == ["Planlama"]
        assert planner.posted_at == datetime(2026, 12, 28, tzinfo=UTC)
        assert planner.expires_at is None
        assert jobs["MLB5JR003108"].url == f"{PUBLIC}/MLB5JR003108"

    @responses.activate
    def test_company_name_falls_back_to_the_host_label(self):
        responses.get(LIST, json=search([requisition(1)], 1))
        jobs = source().fetch(target={"slug": f"{HOST.upper()}__CX_1", "detail_limit": 0})
        assert [job.company_name for job in jobs] == ["ehxx"]
        assert responses.calls[0].request.url.startswith(f"{LIST}?")  # alan adı küçük harfe çevrilir

    @responses.activate
    def test_known_ids_and_budget_limit_detail_requests(self):
        responses.get(LIST, json=load("oraclehcm_list.json"))
        responses.get(DETAIL, json=load("oraclehcm_detail.json"))
        jobs = source().fetch(target={**TARGET, "detail_limit": 1, "known_ids": ["227121"]})

        assert len(jobs) == 3
        assert finders(DETAIL) == ['ById;Id="3324",siteNumber=CX_1']

    @responses.activate
    def test_detail_errors_keep_the_list(self):
        responses.get(LIST, json=load("oraclehcm_list.json"))
        responses.get(DETAIL, status=500)
        jobs = source().fetch(target=TARGET)

        assert len(jobs) == 3
        assert all(job.is_snippet for job in jobs)
        assert len(finders(DETAIL)) == 3  # tek ilanın hatası diğer ayrıntıları engellemez

    @responses.activate
    def test_rate_limit_on_detail_stops_further_details(self):
        responses.get(LIST, json=load("oraclehcm_list.json"))
        responses.get(DETAIL, status=429)
        jobs = source().fetch(target=TARGET)

        assert len(jobs) == 3
        assert set(finders(DETAIL)) == {'ById;Id="227121",siteNumber=CX_1'}

    @responses.activate
    def test_empty_detail_envelope_leaves_a_snippet(self):
        responses.get(LIST, json=search([requisition(1)], 1))
        responses.get(DETAIL, json={"items": [], "count": 0})
        jobs = source().fetch(target=TARGET)
        assert [(job.source_job_id, job.is_snippet) for job in jobs] == [("1", True)]

    @pytest.mark.parametrize(
        "job_id", ['1",siteNumber=X', "1;x", "1/../2", "1 2", "a&b=c", "%22", "", None, 1.5]
    )
    @responses.activate
    def test_hostile_id_is_dropped_without_a_detail_request(self, job_id):
        responses.get(LIST, json=search([{"Id": job_id, "Title": "Uzman"}], 1))
        assert source().fetch(target=TARGET) == []
        assert len(responses.calls) == 1

    @responses.activate
    def test_numeric_id_is_accepted(self):
        responses.get(LIST, json=search([{"Id": 7484, "Title": "Uzman"}], 1))
        jobs = source().fetch(target={**TARGET, "detail_limit": 0})
        assert [job.url for job in jobs] == [f"{PUBLIC}/7484"]

    def test_detail_limit_is_bounded(self):
        assert oraclehcm._detail_limit({"detail_limit": 9999}) == 200
        assert oraclehcm._detail_limit({"detail_limit": -3}) == 0
        assert oraclehcm._detail_limit({"detail_limit": True}) == 0
        assert oraclehcm._detail_limit(None) == oraclehcm.DEFAULT_DETAIL_LIMIT
        assert oraclehcm._known_ids({"known_ids": "227121"}) == set()


class TestPagination:
    @staticmethod
    def pages(total: int | None, available: int):
        def page(request):
            offset = int(re.search(r"offset=(\d+)", request.url).group(1))
            rows = [requisition(number) for number in range(offset, min(offset + 25, available))]
            return 200, {}, json.dumps(search(rows, total))

        return page

    @responses.activate
    def test_pages_of_twenty_five_until_the_total(self):
        responses.add_callback(responses.GET, LIST, callback=self.pages(60, 60))
        jobs = source().fetch(target={**TARGET, "detail_limit": 0})

        assert len(jobs) == 60
        assert finders() == [
            f"findReqs;siteNumber=CX_1,limit=25,offset={offset},sortBy=POSTING_DATES_DESC"
            for offset in (0, 25, 50)
        ]

    @responses.activate
    def test_full_last_page_needs_no_extra_request(self):
        responses.add_callback(responses.GET, LIST, callback=self.pages(50, 50))
        assert len(source().fetch(target={**TARGET, "detail_limit": 0})) == 50
        assert len(responses.calls) == 2

    @responses.activate
    def test_missing_total_stops_on_a_short_page(self):
        responses.add_callback(responses.GET, LIST, callback=self.pages(None, 30))
        assert len(source().fetch(target={**TARGET, "detail_limit": 0})) == 30
        assert len(responses.calls) == 2

    @responses.activate
    def test_stops_when_the_offset_is_ignored(self):
        responses.get(LIST, json=search([requisition(number) for number in range(25)], 500))
        assert len(source().fetch(target={**TARGET, "detail_limit": 0})) == 25
        assert len(responses.calls) == 2

    @responses.activate
    def test_page_cap(self, monkeypatch):
        monkeypatch.setattr(oraclehcm, "MAX_PAGES", 2)
        responses.add_callback(responses.GET, LIST, callback=self.pages(4000, 4000))
        assert len(source().fetch(target={**TARGET, "detail_limit": 0})) == 50
        assert len(responses.calls) == 2

    @responses.activate
    def test_wrong_site_number_is_an_empty_board(self):
        """Uç yanlış site numarasında hata vermez: 200 ve sıfır ilan döner."""
        responses.get(LIST, json=search([], 0))
        assert source().fetch(target=TARGET) == []

    @pytest.mark.parametrize("payload", [{"count": 1}, {"items": None}, {"items": {"requisitionList": []}}])
    @responses.activate
    def test_missing_envelope_is_a_bad_response_not_an_empty_board(self, payload):
        responses.get(LIST, json=payload)
        with pytest.raises(common.BadResponse):
            source().fetch(target=TARGET)


class TestBoardName:
    @pytest.mark.parametrize(
        "slug",
        [
            HOST,  # site numarası yok
            f"{HOST}__",
            f"{HOST}_CX_1",
            "__CX_1",
            "evil.example__CX_1",  # yalnız Oracle Cloud alan adları
            "oraclecloud.com.evil.example__CX_1",
            "evil-oraclecloud.com__CX_1",
            "oraclecloud.com__CX_1",
            f"{HOST}__CX.1",
            f"{HOST}__-CX",
            f"-x.{HOST}__CX_1",
        ],
    )
    @responses.activate
    def test_malformed_board_name_never_reaches_the_network(self, slug):
        with pytest.raises(common.TargetRequired):
            source().fetch(target={"slug": slug})
        assert len(responses.calls) == 0

    @responses.activate
    def test_site_number_may_contain_the_separator(self):
        """Alan adında alt çizgi olmaz; ad ilk `__` yerinden bölünür."""
        responses.get(LIST, json=search([], 0))
        assert source().fetch(target={"slug": f"{HOST}__Ornek__Kariyer"}) == []
        assert finders() == ["findReqs;siteNumber=Ornek__Kariyer,limit=25,offset=0,sortBy=POSTING_DATES_DESC"]

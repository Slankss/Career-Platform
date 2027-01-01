"""Şirket panosu bağlayıcılarının "liste tam mı, üst sınırda mı kesildi" kararı.

Karar, panoda artık görünmeyen ilanların kapatılıp kapatılmayacağını belirler: kesilmiş bir listeyi tam
saymak yayındaki ilanları kapatır. Bu yüzden döngünün her çıkışı ayrı ayrı sınanır.
"""

from __future__ import annotations

import re

import pytest

from app.integrations.job_sources import _common as common
from app.integrations.job_sources import oraclehcm, workday
from app.integrations.job_sources import successfactors as sf


def workday_rows(start: int, count: int) -> list[dict]:
    return [{"externalPath": f"/job/x/T_{n}", "title": "t"} for n in range(start, start + count)]


@pytest.mark.parametrize(
    ("pages", "total", "expected"),
    [
        (lambda p: workday_rows(p * 20, [20, 20, 5][p] if p < 3 else 0), 45, (45, False)),
        (lambda p: workday_rows(p * 20, 20), 600, (500, True)),
        (lambda p: [], 0, (0, False)),
        (lambda p: workday_rows(0, 20), 40, (20, True)),  # uç `offset` değerini yok sayıyor
        (lambda p: workday_rows(p * 20, 20), 500, (500, False)),
    ],
    ids=["toplama-ulasti", "ust-sinir", "bos-pano", "offset-yok-sayildi", "tam-500"],
)
def test_workday_list(monkeypatch, pages, total, expected):
    def fake(url, **kwargs):
        page = kwargs["json"]["offset"] // 20
        return {"total": total if page == 0 else 0, "jobPostings": pages(page)}

    monkeypatch.setattr(workday, "fetch_json", fake)
    board = workday._Board("a.wd3.myworkdayjobs.com", "a", "S")
    items, truncated = workday.Workday()._list(board, common.Deadline())
    assert (len(items), truncated) == expected


def oracle_rows(start: int, count: int) -> list[dict]:
    return [{"Id": str(n), "Title": "t"} for n in range(start, start + count)]


@pytest.mark.parametrize(
    ("pages", "expected"),
    [
        (lambda p: {"items": [{"requisitionList": [], "TotalJobsCount": 0}]}, (0, False)),
        (
            lambda p: {
                "items": [{"requisitionList": oracle_rows(p * 25, 25 if p == 0 else 5), "TotalJobsCount": 30}]
            },
            (30, False),
        ),
        (
            lambda p: {"items": [{"requisitionList": oracle_rows(p * 25, 25), "TotalJobsCount": 600}]},
            (500, True),
        ),
    ],
    ids=["bos-pano", "toplama-ulasti", "ust-sinir"],
)
def test_oracle_list(monkeypatch, pages, expected):
    def fake(url, **kwargs):
        return pages(int(re.search(r"offset=(\d+)", url).group(1)) // 25)

    monkeypatch.setattr(common, "get_json", fake)
    items, truncated = oraclehcm.OracleHcm()._list("e.fa.em2.oraclecloud.com", "CX_1", common.Deadline())
    assert (len(items), truncated) == expected


def sf_page(ids, label: str) -> str:
    rows = "".join(
        f'<tr class="data-row"><td><a class="jobTitle-link" href="/job/x/{n}/">T{n}</a></td></tr>'
        for n in ids
    )
    shown = f'<span class="paginationLabel">{label}</span>' if label else ""
    return (
        f'<html><script src="/platform/js/j2w/x.js"></script>{shown}'
        f'<table id="searchresults">{rows}</table></html>'
    )


class _Response:
    def __init__(self, text: str):
        self.content = text.encode()
        self.text = text
        self.headers = {"content-type": "text/html; charset=utf-8"}


@pytest.mark.parametrize(
    ("pages", "expected"),
    [
        (
            lambda o: sf_page(range(o, min(o + 25, 50)), f"Results {o + 1} – {min(o + 25, 50)} of 50"),
            (50, False),
        ),
        (lambda o: sf_page(range(o, o + 25), f"Results {o + 1} – {o + 25} of 600"), (500, True)),
        (lambda o: sf_page(range(o, min(o + 10, 40)), ""), (40, False)),  # etiket yok, sayfa başına 10 satır
        (lambda o: sf_page([], ""), (0, False)),
        (lambda o: sf_page(range(o, o + 25), f"Résultats {o + 1} – {o + 25} sur 1 234"), (500, True)),
        (lambda o: sf_page(range(o, o + 25), f"Results {o + 1} – {o + 25}"), (500, True)),  # yalnız aralık
        (lambda o: sf_page(range(25), "Results 1 – 25 of 50"), (25, True)),  # `startrow` yok sayılıyor
    ],
    ids=[
        "toplama-ulasti",
        "ust-sinir",
        "etiketsiz",
        "bos",
        "bosluklu-binlik",
        "yalniz-aralik",
        "startrow-yok",
    ],
)
def test_successfactors_rows(monkeypatch, pages, expected):
    def fake(url, **kwargs):
        return _Response(pages(int(re.search(r"startrow=(\d+)", url).group(1))))

    monkeypatch.setattr(common, "request", fake)
    rows, truncated = sf.SuccessFactors()._rows("kariyer.ornek.com.tr", common.Deadline())
    assert (len(rows), truncated) == expected


def test_expired_deadline_fails_the_list_instead_of_returning_half_of_it():
    board = workday._Board("a.wd3.myworkdayjobs.com", "a", "S")
    with pytest.raises(common.SourceError) as caught:
        workday.Workday()._list(board, common.Deadline(0))
    assert caught.value.code == "timeout"


def test_canonical_slugs_keep_only_the_site_part_case_sensitive():
    assert workday.Workday().canonical_slug("Acme.WD3.Careers") == "acme.wd3.Careers"
    assert oraclehcm.OracleHcm().canonical_slug("EHXX.fa.em2.OracleCloud.com__CX_1") == (
        "ehxx.fa.em2.oraclecloud.com__CX_1"
    )

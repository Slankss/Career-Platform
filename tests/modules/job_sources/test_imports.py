"""Tek ilan içe aktarma: adresten (JSON-LD, sonra düz metin) ve yapıştırılan metinden."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
import requests
import responses

from app.core.errors import DomainError
from app.integrations.job_sources import text_import, url_import

from .helpers import read

PAGE = "https://kariyer.ornektekstil.example/ilan/mali-isler-muduru"
ROBOTS = "https://kariyer.ornektekstil.example/robots.txt"


def serve(body: str, *, url: str = PAGE, status: int = 200) -> None:
    responses.get(ROBOTS, status=404)
    responses.get(url, body=body, status=status, content_type="text/html; charset=utf-8")


class TestBlockedSites:
    @pytest.mark.parametrize(
        "url",
        [
            "https://www.linkedin.com/jobs/view/4012345678/",
            "https://tr.linkedin.com/jobs/view/x-4012345678",
            "https://lnkd.in/dAbCdEf",
            "https://tr.indeed.com/viewjob?jk=abcdef0123456789",
            "https://www.indeed.com/viewjob?jk=abcdef0123456789",
            "https://www.kariyer.net/is-ilani/ornek-3456789",
            "https://www.glassdoor.com/job-listing/x",
            "https://www.youthall.com/tr/ornek/ilan",
            "https://www.secretcv.com/ilan/1",
            "https://www.eleman.net/is-ilani/1",
            "https://www.yenibiris.com/is-ilani/1",
        ],
    )
    @responses.activate
    def test_forbidden_sites_ask_for_pasted_text(self, url):
        assert url_import.is_blocked(url) is True
        with pytest.raises(DomainError) as caught:
            url_import.import_from_url(url)

        assert caught.value.code == url_import.PASTE_CODE
        assert "metni yapıştırın" in str(caught.value)
        assert len(responses.calls) == 0  # robots.txt dahil hiçbir istek yapılmaz

    @pytest.mark.parametrize(
        "url",
        [
            "https://boards.greenhouse.io/acme/jobs/1",
            "https://kariyer.ornek.com.tr/ilan/1",
            "https://notlinkedin.example/jobs/1",
            "https://linkedin.ornek.example/jobs/1",
        ],
    )
    def test_other_sites_are_allowed(self, url):
        assert url_import.is_blocked(url) is False

    @responses.activate
    def test_redirect_to_a_forbidden_site_is_discarded(self):
        responses.get("https://kisa.example/robots.txt", status=404)
        responses.get(
            "https://kisa.example/abc",
            status=302,
            headers={"Location": "https://www.linkedin.com/jobs/view/1/"},
        )
        responses.get("https://www.linkedin.com/jobs/view/1/", body=read("page_jobposting_jsonld.html"))
        with pytest.raises(DomainError) as caught:
            url_import.import_from_url("https://kisa.example/abc")
        assert caught.value.code == url_import.PASTE_CODE


class TestUrlValidation:
    @pytest.mark.parametrize(
        "url", ["", "   ", "ilan", "ftp://ornek.com/ilan", "javascript:alert(1)", "//ornek.com"]
    )
    @responses.activate
    def test_invalid_address(self, url):
        with pytest.raises(DomainError) as caught:
            url_import.import_from_url(url)
        assert caught.value.code == "url_invalid"
        assert len(responses.calls) == 0

    @pytest.mark.parametrize(
        "url", ["http://127.0.0.1/ilan", "http://ic.ornek/ilan", "http://169.254.169.254/latest"]
    )
    @responses.activate
    def test_private_address(self, url, dns):
        dns["ic.ornek"] = ["10.0.0.5"]
        with pytest.raises(DomainError) as caught:
            url_import.import_from_url(url)
        assert caught.value.code == "url_blocked"
        assert len(responses.calls) == 0


class TestJsonLd:
    @responses.activate
    def test_job_posting_is_preferred(self):
        serve(read("page_jobposting_jsonld.html"))
        job = url_import.import_from_url(PAGE + "?utm_source=bulten&gh_src=abc#basvuru")

        # İzleme parametreleri çekimden önce atılır.
        assert [call.request.url for call in responses.calls] == [ROBOTS, PAGE]
        assert (job.source, job.url) == ("url_import", PAGE)
        assert job.title == "Mali İşler Müdürü"
        assert job.company_name == "Örnek Tekstil A.Ş."
        assert (job.country, job.city, job.tr_eligible) == ("TR", "Denizli", "yes")
        assert job.location_raw == "Denizli, TR"
        assert (job.employment_type, job.seniority) == ("full_time", "manager")
        assert (job.salary_min, job.salary_max) == (120000, 150000)
        assert (job.salary_currency, job.salary_period) == ("TRY", "month")
        assert job.posted_at == datetime(2026, 12, 10, tzinfo=UTC)
        assert job.expires_at == datetime(2027, 1, 31, 20, 59, tzinfo=UTC)
        assert job.raw == {"import": "json_ld"}
        assert job.is_snippet is False
        # Kaçışlı gelen açıklama açılır ve temizlenir.
        assert "<li>SMMM belgesi</li>" in job.description_html
        assert "script" not in job.description_html
        assert "alert" not in job.description_html
        assert job.description_text.startswith("Finans ekibini yönetir")

    @responses.activate
    def test_same_url_gives_the_same_id(self):
        serve(read("page_jobposting_jsonld.html"))
        first = url_import.import_from_url(PAGE)
        second = url_import.import_from_url(PAGE + "?utm_medium=email")
        assert first.source_job_id == second.source_job_id
        assert len(first.source_job_id) == 24

    def test_find_job_posting_shapes(self):
        def page(payload: str) -> str:
            return f'<script type="application/ld+json">{payload}</script>'

        direct = page('{"@type": "JobPosting", "title": "Aşçı"}')
        listed = page('[{"@type": "WebSite"}, {"@type": "JobPosting", "title": "Garson"}]')
        assert url_import.find_job_posting(direct)["title"] == "Aşçı"
        assert url_import.find_job_posting(listed)["title"] == "Garson"
        assert url_import.find_job_posting(page('{"@type": "Article"}')) is None
        assert url_import.find_job_posting(page("{bozuk")) is None
        assert url_import.find_job_posting("<p>veri yok</p>") is None
        deep = page('{"@graph": ' * 12 + "[]" + "}" * 12)
        assert url_import.find_job_posting(deep) is None  # derin iç içe veri taranmaz

    def test_remote_posting_with_applicant_requirements(self):
        posting = {
            "@type": "JobPosting",
            "title": "Remote Translator",
            "hiringOrganization": "Çeviri Evi",
            "jobLocationType": "TELECOMMUTE",
            "applicantLocationRequirements": [{"@type": "Country", "name": "Germany"}, {"name": "Austria"}],
            "employmentType": "CONTRACTOR",
            "baseSalary": {"currency": "EUR", "value": {"value": 25, "unitText": "HOUR"}},
            "description": "<p>Translate documents from German to Turkish.</p>",
        }
        job = url_import.job_from_json_ld(posting, "https://ceviri.example/jobs/7")

        assert (job.company_name, job.workplace_type, job.tr_eligible) == ("Çeviri Evi", "remote", "no")
        assert job.location_raw == "Germany, Austria"
        assert job.employment_type == "contract"
        assert (job.salary_min, job.salary_max, job.salary_currency, job.salary_period) == (
            25,
            None,
            "EUR",
            "hour",
        )

    def test_posting_without_title_is_rejected(self):
        assert url_import.job_from_json_ld({"@type": "JobPosting"}, "https://ornek.example/jobs/1") is None


class TestPageTextFallback:
    @responses.activate
    def test_main_text_is_extracted_without_json_ld(self):
        serve(read("page_plain.html"))
        job = url_import.import_from_url(PAGE)

        assert job.title == "Kalite Kontrol Teknisyeni"
        assert job.company_name == "Örnek Gıda"
        assert job.raw == {"import": "page_text"}
        assert "numune alacak" in job.description_text
        assert "Ana sayfa" not in job.description_text  # gezinme ve alt bilgi metne girmez
        assert job.employment_type == "full_time"
        assert job.description_html.startswith("<p>")
        assert {"HACCP", "ISO 22000"} <= set(job.skills)

    @responses.activate
    def test_page_without_content_asks_for_pasted_text(self):
        serve("<html><head><title>Yükleniyor</title></head><body><div id='app'></div></body></html>")
        with pytest.raises(DomainError) as caught:
            url_import.import_from_url(PAGE)
        assert caught.value.code == url_import.PASTE_CODE


class TestFetchFailures:
    @responses.activate
    def test_robots_disallow(self):
        responses.get(ROBOTS, body="User-agent: *\nDisallow: /ilan/\n")
        with pytest.raises(DomainError) as caught:
            url_import.import_from_url(PAGE)
        assert caught.value.code == url_import.PASTE_CODE
        assert [call.request.url for call in responses.calls] == [ROBOTS]

    @pytest.mark.parametrize("status", [403, 404, 410, 500])
    @responses.activate
    def test_error_status(self, status):
        serve("hata", status=status)
        with pytest.raises(DomainError) as caught:
            url_import.import_from_url(PAGE)
        assert caught.value.code == url_import.PASTE_CODE
        assert f"HTTP {status}" in str(caught.value)

    @responses.activate
    def test_network_error_and_oversized_page(self):
        responses.get(ROBOTS, status=404)
        responses.get(PAGE, body=requests.ConnectionError("yok"))
        with pytest.raises(DomainError) as unreachable:
            url_import.import_from_url(PAGE)
        assert unreachable.value.code == url_import.PASTE_CODE
        assert "kariyer.ornektekstil" not in str(unreachable.value)

        responses.replace(responses.GET, PAGE, body="x" * (url_import.PAGE_MAX_BYTES + 1))
        with pytest.raises(DomainError) as large:
            url_import.import_from_url(PAGE)
        assert "çok büyük" in str(large.value)


POSTING = """Pozisyon: Bordro Uzmanı
Şirket: Örnek Danışmanlık
Konum: Ankara (Hibrit)

Aylık bordro süreçlerini yürütecek, SGK bildirgelerini hazırlayacak tam zamanlı bir çalışma arkadaşı arıyoruz.
En az 3 yıl deneyim beklenir. Başvuru: https://ornekdanismanlik.example/kariyer/bordro?utm_source=x
"""


class TestTextImport:
    def test_labelled_fields(self):
        job = text_import.job_from_text(POSTING)

        assert (job.source, job.title, job.company_name) == ("manual", "Bordro Uzmanı", "Örnek Danışmanlık")
        assert (job.location_raw, job.country, job.city) == ("Ankara (Hibrit)", "TR", "Ankara")
        assert (job.workplace_type, job.employment_type, job.seniority) == ("hybrid", "full_time", "mid")
        assert job.url == "https://ornekdanismanlik.example/kariyer/bordro"
        assert job.description_text.startswith("Pozisyon: Bordro Uzmanı")
        assert job.description_html.startswith("<p>Pozisyon: Bordro Uzmanı<br>")
        assert job.is_snippet is False
        assert len(job.source_job_id) == 24

    @pytest.mark.parametrize(
        ("first_lines", "expected"),
        [
            ("Diş Hekimi Asistanı @ Gülüş Kliniği", ("Diş Hekimi Asistanı", "Gülüş Kliniği")),
            ("Warehouse Supervisor at Example Logistics", ("Warehouse Supervisor", "Example Logistics")),
            ("Grafik Tasarımcı | Renk Ajans", ("Grafik Tasarımcı", "Renk Ajans")),
            ("Avukat\nÖrnek Hukuk Bürosu", ("Avukat", "Örnek Hukuk Bürosu")),
            ("Makine Mühendisi\nİstanbul, Türkiye", ("Makine Mühendisi", "")),
            ("Satış Danışmanı\nTam zamanlı", ("Satış Danışmanı", "")),
            ("Job title: Pastry Chef\nEmployer: Tatlı Evi", ("Pastry Chef", "Tatlı Evi")),
        ],
    )
    def test_title_and_company_guess(self, first_lines, expected):
        body = (
            first_lines
            + "\n\nİş tanımı: ekibimizle birlikte çalışacak, sorumluluk alabilen arkadaşlar arıyoruz."
        )
        job = text_import.job_from_text(body)
        assert (job.title, job.company_name) == expected

    def test_explicit_values_override_the_guess(self):
        job = text_import.job_from_text(
            POSTING,
            title=" İK Uzmanı ",
            company="Başka Şirket",
            location="İzmir",
            url="https://x.example/i?trk=1",
        )
        assert (job.title, job.company_name, job.city) == ("İK Uzmanı", "Başka Şirket", "İzmir")
        assert job.url == "https://x.example/i"

    def test_posting_without_a_link_is_accepted(self):
        job = text_import.job_from_text(
            "Kasiyer\nÖrnek Market\n\nVardiyalı çalışacak kasiyer aranıyor, deneyim şartı yok."
        )
        assert (job.title, job.company_name, job.url) == ("Kasiyer", "Örnek Market", "")

    def test_same_text_gives_the_same_id(self):
        assert (
            text_import.job_from_text(POSTING).source_job_id
            == text_import.job_from_text(POSTING + "\n\n").source_job_id
        )
        assert (
            text_import.job_from_text(POSTING).source_job_id
            != text_import.job_from_text(POSTING + "ek").source_job_id
        )

    @pytest.mark.parametrize("text", [None, "", "   \n ", "Kısa metin"])
    def test_too_short(self, text):
        with pytest.raises(DomainError) as caught:
            text_import.job_from_text(text)
        assert caught.value.code == "text_too_short"

    def test_missing_title_asks_the_user(self):
        long_sentence = "Şirketimiz kırk yıldır sektörde faaliyet göstermektedir ve " * 5
        with pytest.raises(DomainError) as caught:
            text_import.job_from_text(long_sentence)
        assert caught.value.code == "title_missing"
        assert text_import.job_from_text(long_sentence, title="Usta").title == "Usta"

    def test_html_in_pasted_text_is_escaped(self):
        job = text_import.job_from_text(
            "Temizlik Görevlisi\n\n<script>alert(1)</script> ofis temizliği yapılacaktır, tam zamanlı."
        )
        assert "<script" not in job.description_html
        assert "&lt;script&gt;" in job.description_html

    def test_very_long_text_is_bounded(self):
        job = text_import.job_from_text("Aşçı\n\n" + "çok uzun metin " * 20_000)
        assert len(job.description_text) <= 60_000

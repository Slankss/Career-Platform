"""İnceleme turunda bulunan hataların regresyon testleri.

Başlıklar: güvenilmez HTML'de karesel süre (servis dışı bırakma), meslekten bağımsız sınıflandırma,
konum ve maaş ayrıştırma, bağlantı temizliği ve gizlilik, ATS algılama nezaketi, metin içe aktarma.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

import pytest
import responses

from app.core import http
from app.integrations.job_sources import _common as common
from app.integrations.job_sources import detect, email_alerts, text_import, url_import
from app.integrations.job_sources import normalize as n
from app.integrations.job_sources.detect import AtsMatch
from app.integrations.job_sources.normalize import Salary

#: Karesel çalışan eski kod bu girdilerde onlarca saniye sürüyordu; doğrusal kod milisaniyeler sürer.
BUDGET_SECONDS = 2.0


def elapsed(call: Callable[[], Any]) -> float:
    started = time.perf_counter()
    call()
    return time.perf_counter() - started


class TestHostileHtmlStaysLinear:
    """Sayfa ve açıklama HTML'i saldırganın elindedir: kapanmayan etiketler işçiyi kilitlememeli."""

    @pytest.mark.parametrize(
        "html",
        ['<a href="x">' * 40_000, "<a " * 150_000, '<a href="/kariyer">Kariyer' * 30_000],
        ids=["kapanmayan-baglanti", "kapanmayan-etiket", "kariyer-baglantilari"],
    )
    def test_find_careers_link(self, html):
        assert elapsed(lambda: detect.find_careers_link(html, "https://ornek.example")) < BUDGET_SECONDS

    @pytest.mark.parametrize(
        "text",
        [
            "boards.greenhouse.io/embed/job_board?" * 20_000,
            "a-" * 400_000,
            "www.recruitee.com www.bamboohr.com x.jobs.personio.io " + "a-" * 100_000,
        ],
        ids=["gomulu-pano", "uzun-ad", "uzun-ad-ve-alan-adlari"],
    )
    def test_detect_in_text(self, text):
        assert elapsed(lambda: detect.detect_in_text(text)) < BUDGET_SECONDS * 2

    @pytest.mark.parametrize(
        "html",
        ['<script type="application/ld+json">' * 40_000, "<script " * 150_000],
        ids=["kapanmayan-betik", "kapanmayan-etiket"],
    )
    def test_find_job_posting(self, html):
        assert elapsed(lambda: url_import.find_job_posting(html)) < BUDGET_SECONDS

    @pytest.mark.parametrize("html", ["<title>" * 28_000, "<title " * 28_000, "<meta " * 33_000])
    def test_page_title_and_meta(self, html):
        assert elapsed(lambda: (url_import._page_title(html), url_import._meta(html))) < BUDGET_SECONDS

    @pytest.mark.parametrize("html", ["<li " * 30_000, "< " * 60_000, "</p " * 30_000])
    def test_html_to_text(self, html):
        assert elapsed(lambda: n.html_to_text(html)) < BUDGET_SECONDS


class TestDeeplyNestedDescriptions:
    """Temizleyici iç içe derinliğe göre karesel süre harcar; aşırı derin girdi düz metne indirilir."""

    @pytest.mark.parametrize("opening", ["<div>", "<ul><li>", "<span>", "<table><tr><td>", "<x-y>"])
    def test_cleaning_stays_fast(self, opening):
        html = opening * (100_000 // len(opening)) + "Depo sorumlusu aranıyor"
        assert elapsed(lambda: (n.clean_html(html), n.html_to_text(html))) < BUDGET_SECONDS

    def test_too_deep_markup_becomes_escaped_text(self):
        html = "<div>" * (n.MAX_HTML_DEPTH + 1) + "Vardiya <b>amiri</b> &amp; ekip <script>alert(1)</script>"
        assert n.html_to_text(html) == "Vardiya amiri & ekip alert(1)"
        assert n.clean_html(html) == "<p>Vardiya amiri &amp; ekip alert(1)</p>"

    def test_ordinary_markup_is_kept(self):
        # Kapanışı yazılmamış uzun listeler geçerli HTML'dir; iç içe sayılmaz.
        html = "<ul>" + "<li>Madde" * 500 + "</ul>" + "<p>Paragraf" * 500
        cleaned = n.clean_html(html)
        assert cleaned.count("<li>") == 500
        assert cleaned.count("<p>") == 500
        nested = "<div>" * 50 + "<strong>Metin</strong>" + "</div>" * 50
        assert "<strong>Metin</strong>" in n.clean_html(nested)


class TestJsonLdScan:
    POSTING = '{"@type": "JobPosting", "title": "Eczacı"}'

    def test_block_after_an_unrelated_block(self):
        html = (
            '<script type="application/ld+json">{"@type": "Organization"}</script>'
            f"<SCRIPT TYPE='application/ld+json' id=\"x\">{self.POSTING}</SCRIPT>"
        )
        assert url_import.find_job_posting(html) == {"@type": "JobPosting", "title": "Eczacı"}

    def test_other_script_types_are_ignored(self):
        html = f'<script type="text/javascript">{self.POSTING}</script><script>{self.POSTING}</script>'
        assert url_import.find_job_posting(html) is None

    def test_unclosed_block_is_ignored(self):
        assert url_import.find_job_posting(f'<script type="application/ld+json">{self.POSTING}') is None

    def test_title_and_meta_are_still_read(self):
        html = (
            "<html><head><TITLE lang='tr'>Eczacı &amp; Teknisyen | Örnek</TITLE>"
            "<meta content=\"Eczacı\" property=\"og:title\"><META NAME='og:site_name' CONTENT='Örnek Eczane'>"
            "</head></html>"
        )
        assert url_import._page_title(html) == "Eczacı & Teknisyen | Örnek"
        assert url_import._meta(html) == {"og:title": "Eczacı", "og:site_name": "Örnek Eczane"}


class TestSeniorityIsNotARoleName:
    @pytest.mark.parametrize(
        "title",
        [
            "Medical Assistant",
            "Teaching Assistant",
            "Administrative Assistant",
            "Diş Hekimi Asistanı",
            "Araştırma Asistanı",
            "Assistant Professor",
            "Satış Asistanı",
        ],
    )
    def test_assistant_is_a_role_not_a_level(self, title):
        assert n.seniority(title) is None

    @pytest.mark.parametrize(
        ("title", "expected"),
        [
            ("Assistant Manager", "manager"),
            ("Uzman Yardımcısı", "junior"),
            ("Junior Assistant Buyer", "junior"),
            ("Chief Accountant", "lead"),
            ("Chief Engineer", "lead"),
            ("Baş Aşçı", "lead"),
            ("Baş Muhasebeci", "lead"),
            ("Baş Uzman", "senior"),
            ("Chief Financial Officer", "executive"),
            ("Chief People & Culture Officer", "executive"),
            ("Chief Executive", "executive"),
            ("Chief of Staff", "executive"),
        ],
    )
    def test_levels(self, title, expected):
        assert n.seniority(title) == expected


class TestEmploymentType:
    @pytest.mark.parametrize(
        "text",
        ["Serbest Muhasebeci Mali Müşavir", "Serbest Bölge Operasyon Uzmanı", "Sürekli İyileştirme Uzmanı"],
    )
    def test_occupation_words_are_not_employment_types(self, text):
        assert n.employment_type(text) is None

    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            ("Serbest çalışan çevirmen", "freelance"),
            ("Serbest zamanlı", "freelance"),
            ("Sürekli / Tam zamanlı", "full_time"),
            ("Sürekli kadro", "full_time"),
        ],
    )
    def test_explicit_phrases_still_work(self, text, expected):
        assert n.employment_type(text) == expected

    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            (
                "Tedarikçilerle contract görüşmelerini yürütecek, stajyerlere yol gösterecek "
                "tam zamanlı bir satın alma uzmanı arıyoruz.",
                "full_time",
            ),
            ("You will review every contract and mentor our interns. This is a full-time role.", "full_time"),
            ("Part-time, hafta sonu çalışacak kasiyer.", "part_time"),
            ("Uzun dönem staj yapacak öğrenciler arıyoruz; sonrasında tam zamanlı teklif.", "internship"),
            ("6 aylık belirli süreli sözleşme ile çalışacak hemşire.", "contract"),
            ("Depoda görev alacak arkadaşlar arıyoruz.", None),
            ("We sell permanent makeup and temp tattoos.", None),
            ("", None),
            (None, None),
        ],
    )
    def test_free_text_uses_only_explicit_phrases(self, text, expected):
        assert n.employment_type_in_text(text) == expected


class TestWorkplaceInFreeText:
    @pytest.mark.parametrize(
        "text",
        [
            "We build distributed systems for customers worldwide and work with remote teams.",
            "Dünya genelinde müşterilere hizmet veriyoruz; hybrid cloud deneyimi beklenir.",
            "Anywhere you look, our stores are growing. Evden eve nakliyat şoförü.",
            "",
        ],
    )
    def test_incidental_words_do_not_decide(self, text):
        assert n.workplace_type_in_text(text) == "unknown"

    @pytest.mark.parametrize(
        ("texts", "expected"),
        [
            (("This is a fully remote position.",), "remote"),
            (("Customer Support Specialist (Remote)",), "remote"),
            (("Remote - Payroll Specialist",), "remote"),
            (("Muhasebe Uzmanı", "Uzaktan çalışma imkanı sunuyoruz."), "remote"),
            (("Evden çalışacak çağrı merkezi temsilcisi",), "remote"),
            (("Haftada üç gün ofis, hibrit çalışma modeli.",), "hybrid"),
            (("Hybrid working: two days in our Leeds office.",), "hybrid"),
            (("Nurse - Hybrid",), "hybrid"),
            (("This is an on-site role in our warehouse.",), "onsite"),
            (("Ofisten çalışacak ekip arkadaşı.",), "onsite"),
            ((None, "Remote"), "remote"),
        ],
    )
    def test_explicit_phrases(self, texts, expected):
        assert n.workplace_type_in_text(*texts) == expected


class TestLocation:
    @pytest.mark.parametrize(
        ("raw", "country", "city"),
        [
            ("Springfield, IL", "US", "Springfield"),
            ("Chicago, IL", "US", "Chicago"),
            ("Tel Aviv, IL", "IL", "Tel Aviv"),
            ("Milan, IT", "IT", "Milan"),
            ("Berlin, DE", "DE", "Berlin"),
            ("Remote in Turkey", "TR", None),
            ("Londra", "GB", "London"),
            ("Münih, Almanya", "DE", "Munich"),
            ("Bakü", "AZ", "Baku"),
        ],
    )
    def test_cases(self, raw, country, city):
        place = n.parse_location(raw)
        assert (place.country, place.city) == (country, city)

    def test_a_lone_state_code_stays_unknown(self):
        assert n.parse_location("IL").country is None
        assert n.country_code("IL") == "IL"  # kaynağın ayrı ülke alanında kod açıktır


class TestTrEligible:
    @pytest.mark.parametrize(
        "restriction",
        ["Worldwide, excluding Turkey", "Global (except Türkiye)", "Anywhere - Türkiye hariç"],
    )
    def test_explicit_exclusion(self, restriction):
        assert n.tr_eligible(None, "remote", [restriction]) == "no"

    def test_inclusion_is_unchanged(self):
        assert n.tr_eligible(None, "remote", ["Europe, Turkey"]) == "yes"
        assert n.tr_eligible(None, "remote", ["Worldwide"]) == "yes"


class TestSalary:
    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            ("CHF 120'000", Salary(120000, None, "CHF", None)),
            ("CHF 95’000 - 110’000 per year", Salary(95000, 110000, "CHF", "year")),
            ("between 3000 and 4000 euro per month", Salary(3000, 4000, "EUR", "month")),
            ("aylık 45.000 lira", Salary(45000, None, "TRY", "month")),
            ("2500 dolar", Salary(2500, None, "USD", None)),
            # İlk sayı maaş değil süredir: 12 ile 50.000 aynı aralığın iki ucu olamaz.
            ("12 ay sözleşme, 50.000 TL", Salary(50000, None, "TRY", "month")),
            ("$50 - $60k", Salary(50000, 60000, "USD", None)),
            ("35 - 45 TL/saat", Salary(35, 45, "TRY", "hour")),
        ],
    )
    def test_cases(self, text, expected):
        assert n.parse_salary(text) == expected


class TestLinks:
    @pytest.mark.parametrize(
        ("url", "expected"),
        [
            # Sorgunun kendisi kimlik olabilir; anahtarsız parça atılmaz.
            ("https://ornek.com/ilan?12345", "https://ornek.com/ilan?12345"),
            # İmzalı ya da özenle kodlanmış sorgu aynen korunur.
            ("https://ornek.com/i?q=a%20b&sig=a%3Ab&utm_source=x", "https://ornek.com/i?q=a%20b&sig=a%3Ab"),
            ("https://ornek.com/i?a=&utm_medium=x", "https://ornek.com/i?a="),
            # Tek sayfa uygulamalarında ilan yolu parça kimliğindedir.
            ("https://ornek.com/kariyer#/ilan/123", "https://ornek.com/kariyer#/ilan/123"),
            ("https://ornek.com/kariyer#!/ilan/123", "https://ornek.com/kariyer#!/ilan/123"),
            ("https://ornek.com/kariyer#basvuru", "https://ornek.com/kariyer"),
            ("https://kisi:parola@ornek.com/ilan", ""),
            ("https://linkedin.com@kotu.example/ilan", ""),
        ],
    )
    def test_strip_tracking(self, url, expected):
        assert n.strip_tracking(url) == expected

    @pytest.mark.parametrize(
        "url",
        [
            "https://kisi:parola@ornek.com/ilan",
            "https://linkedin.com@kotu.example/ilan",
            "https://ornek.com/ilan\nSet-Cookie: a=b",
            "https://ornek.com/il\tan",
            "https://ornek.com:99999/ilan",
        ],
    )
    def test_http_url_refuses_deceptive_or_broken_addresses(self, url):
        assert n.http_url(url) == ""

    def test_http_url_encodes_spaces(self):
        assert n.http_url("https://ornek.com/ilan adi/1") == "https://ornek.com/ilan%20adi/1"

    @pytest.mark.parametrize(
        ("url", "expected"),
        [
            (
                "https://ornek.com/jobs/5?id=5&email=ayse%40ornek.com&token=abc&uid=991",
                "https://ornek.com/jobs/5?id=5",
            ),
            ("https://ornek.com/jobs/5?gh_jid=41&u=ayse@ornek.com", "https://ornek.com/jobs/5?gh_jid=41"),
            (
                "https://ornek.com/jobs/5?ilan=7&h=" + "a1B2" * 12,
                "https://ornek.com/jobs/5?ilan=7",
            ),
            (
                "https://ornek.com/jobs/5?id=0d9f8c1e-7a44-4e0b-9c55-0a1b2c3d4e5f",
                "https://ornek.com/jobs/5?id=0d9f8c1e-7a44-4e0b-9c55-0a1b2c3d4e5f",
            ),
            ("https://ornek.com/jobs/5", "https://ornek.com/jobs/5"),
            ("", ""),
        ],
    )
    def test_strip_private_params(self, url, expected):
        assert n.strip_private_params(url) == expected


class TestAlertLinks:
    def test_personal_parameters_never_reach_the_job_link(self):
        html = (
            '<p><a href="https://kariyer.ornek.example/jobs/778?utm_source=alert'
            '&email=ayse%40ornek.com&token=s3cr3t&uid=42">Depo Sorumlusu</a></p><p>Örnek Lojistik</p>'
        )
        (job,) = email_alerts.parse_generic(html=html)
        assert job.url == "https://kariyer.ornek.example/jobs/778"
        assert "ayse" not in job.url
        assert "s3cr3t" not in job.url

    def test_hash_routed_jobs_stay_distinct(self):
        html = (
            '<p><a href="https://ornek.example/careers/#/jobs/11">Eczacı</a></p>'
            '<p><a href="https://ornek.example/careers/#/jobs/12">Eczane Teknisyeni</a></p>'
        )
        jobs = email_alerts.parse_generic(html=html)
        assert [job.title for job in jobs] == ["Eczacı", "Eczane Teknisyeni"]
        assert [job.url for job in jobs] == [
            "https://ornek.example/careers/#/jobs/11",
            "https://ornek.example/careers/#/jobs/12",
        ]


class TestDetectInput:
    def test_html_as_first_argument_is_scanned_without_a_request(self):
        assert detect.detect_ats("<html><body>ilan yok</body></html>") is None
        assert detect.detect_ats(
            '<p>Açık pozisyonlar: <a href="https://jobs.lever.co/ornek">tıklayın</a></p>'
        ) == (AtsMatch("lever", "ornek"))

    @responses.activate
    def test_bare_domain_gets_a_scheme(self):
        responses.get("https://ornek.example/robots.txt", status=404)
        responses.get(
            "https://ornek.example/kariyer", body='<a href="https://apply.workable.com/ornek/">x</a>'
        )
        assert detect.detect_ats("ornek.example/kariyer") == AtsMatch("workable", "ornek")

    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            ("https://jobs.ashbyhq.com/ornek.ai/7458d4e9", ("ashby", "ornek.ai")),
            ("Panomuz: jobs.ashbyhq.com/ornek.", ("ashby", "ornek")),
        ],
    )
    def test_ashby_names_may_contain_dots(self, text, expected):
        assert tuple(detect.detect_in_text(text)) == expected

    @pytest.mark.parametrize(
        "text", ["https://jobs.ashbyhq.com/Ornek%20Saglik", "https://jobs.lever.co/ornek%2Fgizli"]
    )
    def test_percent_encoded_names_are_not_cut_short(self, text):
        assert detect.detect_in_text(text) is None


class TestDomainPrefilter:
    def test_every_pattern_has_a_known_domain(self):
        # Alan adı ön süzgeçte yoksa desen hiç çalışmaz; yeni desen eklenince süzgeç de güncellenmeli.
        domains = [name.replace("\\", "") for name in detect._ATS_DOMAIN_RE.pattern.split("|")]
        for pattern, _build in detect._PATTERNS:
            source = pattern.pattern.replace("\\", "")
            assert sum(domain in source for domain in domains) == 1, pattern.pattern

    def test_mixed_case_domains_are_found(self):
        assert detect.detect_in_text("HTTPS://JOBS.LEVER.CO/ornek") == AtsMatch("lever", "ornek")
        assert detect.detect_in_text("https://Ornek.Jobs.Personio.DE/") == AtsMatch("personio", "ornek")


class TestCareersLink:
    BASE = "https://www.ornek.example"

    @pytest.mark.parametrize(
        ("html", "expected"),
        [
            ('<a class="m" href="/kariyer"><span>Kariyer</span></a>', "https://www.ornek.example/kariyer"),
            ("<a href=/careers>Join us</a>", "https://www.ornek.example/careers"),
            ("<A HREF='https://jobs.lever.co/ornek'>We are hiring</A>", "https://jobs.lever.co/ornek"),
            ('<a href="/hakkimizda">Hakkımızda</a><a href="/x">Açık pozisyonlar</a>', f"{BASE}/x"),
            ('<a href="https://baska.example/careers">Careers</a>', None),
            ('<a href="javascript:void(0)">Kariyer</a>', None),
            ('<a href="mailto:ik@ornek.example">Kariyer</a>', None),
            ("", None),
        ],
    )
    def test_cases(self, html, expected):
        assert detect.find_careers_link(html, self.BASE) == expected


class TestPoliteness:
    SITE = "https://www.ornekmobilya.example"

    @responses.activate
    def test_robots_is_read_once_per_site_and_requests_are_spaced(self, pauses):
        responses.get(f"{self.SITE}/robots.txt", body="User-agent: *\nDisallow: /yonetim/\n")
        responses.get(self.SITE, body='<a href="/ekip">Ekip</a>')
        responses.get(f"{self.SITE}/kariyer", status=404)
        responses.get(f"{self.SITE}/careers", body='<a href="https://ornek.recruitee.com/">ilanlar</a>')

        assert detect.discover_ats("www.ornekmobilya.example") == AtsMatch("recruitee", "ornek")

        urls = [call.request.url for call in responses.calls]
        assert urls.count(f"{self.SITE}/robots.txt") == 1
        assert [url for url in urls if not url.endswith("/robots.txt")] == [
            f"{self.SITE}/",
            f"{self.SITE}/kariyer",
            f"{self.SITE}/careers",
        ]
        # İlk sayfadan sonraki her sayfa çekiminden önce beklenir.
        assert pauses == [detect.HOST_DELAY_SECONDS, detect.HOST_DELAY_SECONDS]

    @responses.activate
    def test_disallowed_pages_are_skipped_using_the_cached_rules(self):
        responses.get(
            f"{self.SITE}/robots.txt", body="User-agent: *\nDisallow: /kariyer\nDisallow: /careers\n"
        )
        responses.get(self.SITE, body="<p>Hoş geldiniz</p>")
        responses.get(f"{self.SITE}/jobs", body='<a href="https://jobs.lever.co/ornek">x</a>')

        assert detect.discover_ats("www.ornekmobilya.example") == AtsMatch("lever", "ornek")
        fetched = [call.request.url for call in responses.calls]
        assert f"{self.SITE}/kariyer" not in fetched
        assert f"{self.SITE}/careers" not in fetched
        assert fetched.count(f"{self.SITE}/robots.txt") == 1


class TestRobotsStatus:
    PAGE = "https://ornek.example/kariyer/ilan-1"
    ROBOTS = "https://ornek.example/robots.txt"

    @pytest.mark.parametrize("status", [500, 502, 503])
    @responses.activate
    def test_server_error_means_do_not_fetch(self, status, monkeypatch):
        # RFC 9309: robots.txt'ye ulaşılamıyorsa (5xx) site tümüyle yasak sayılır.
        monkeypatch.setattr(http, "_sleep", lambda _seconds: None)
        responses.get(self.ROBOTS, status=status)
        assert common.robots_allows(self.PAGE) is False

    @pytest.mark.parametrize("status", [401, 403, 404, 410])
    @responses.activate
    def test_missing_file_means_allowed(self, status):
        responses.get(self.ROBOTS, status=status)
        assert common.robots_allows(self.PAGE) is True

    @responses.activate
    def test_cache_keeps_one_request_per_site(self):
        responses.get(self.ROBOTS, body="User-agent: *\nDisallow: /ozel/\n")
        cache: dict[str, Any] = {}
        assert common.robots_allows(self.PAGE, cache=cache) is True
        assert common.robots_allows("https://ornek.example/ozel/1", cache=cache) is False
        assert len(responses.calls) == 1


class TestTextImportGuesses:
    TAIL = "\n\nEkibimizle birlikte çalışacak, sorumluluk alabilen arkadaşlar arıyoruz; yol ve yemek dahil."

    @pytest.mark.parametrize(
        ("head", "title", "company"),
        [
            # En yaygın şirket ekleri noktayla biter; cümle sanılmamalı.
            (
                "Muhasebe Uzmanı\nÖrnek Gıda San. ve Tic. A.Ş.",
                "Muhasebe Uzmanı",
                "Örnek Gıda San. ve Tic. A.Ş.",
            ),
            ("Depo Elemanı\nÖrnek Lojistik Ltd. Şti.", "Depo Elemanı", "Örnek Lojistik Ltd. Şti."),
            ("Nurse\nExample Care Inc.", "Nurse", "Example Care Inc."),
            # Tire sonrası konum ya da çalışma türü şirket değildir.
            ("Garson - İstanbul", "Garson", ""),
            ("Kasiyer - Yarı zamanlı", "Kasiyer", ""),
            ("Garson - Örnek Restoran", "Garson", "Örnek Restoran"),
            # Bölüm başlıkları ve cümleler unvan değildir; ilk unvana benzeyen satır alınır.
            ("Hakkımızda\nKaynakçı\nÖrnek Çelik", "Kaynakçı", "Örnek Çelik"),
            ("İş İlanı\nVeteriner Hekim", "Veteriner Hekim", ""),
            (
                "Merhaba, geçen hafta konuştuğumuz ilan aşağıda.\nSenior Welder\nExample Steel",
                "Senior Welder",
                "Example Steel",
            ),
        ],
    )
    def test_title_and_company(self, head, title, company):
        job = text_import.job_from_text(head + self.TAIL)
        assert (job.title, job.company_name) == (title, company)

    def test_place_line_under_the_title_becomes_the_location(self):
        job = text_import.job_from_text("Makine Mühendisi\nÖrnek Makina A.Ş.\nBursa, Türkiye" + self.TAIL)
        assert (job.title, job.company_name) == ("Makine Mühendisi", "Örnek Makina A.Ş.")
        assert (job.location_raw, job.country, job.city) == ("Bursa, Türkiye", "TR", "Bursa")

    def test_place_after_a_dash_becomes_the_location(self):
        job = text_import.job_from_text("Garson - İzmir" + self.TAIL)
        assert (job.title, job.city) == ("Garson", "İzmir")

    def test_only_sentences_means_the_user_types_the_title(self):
        text = (
            "Hakkımızda\nŞirketimiz 1990 yılında kurulmuştur ve sektöründe öncüdür.\n"
            "Aradığımız kişi ekip çalışmasına yatkın olmalıdır."
        )
        with pytest.raises(text_import.DomainError) as caught:
            text_import.job_from_text(text)
        assert caught.value.code == "title_missing"

    def test_incidental_words_in_the_body_do_not_classify_the_job(self):
        job = text_import.job_from_text(
            "Satın Alma Uzmanı\nÖrnek Perakende\n\nTedarikçilerle contract görüşmelerini yürütecek, "
            "remote ekiplerle ve distributed depolarla çalışacak, stajyerlere yol gösterecek biri aranıyor."
        )
        assert (job.workplace_type, job.employment_type) == ("unknown", None)


class TestUrlImportClassification:
    def test_page_text_is_classified_only_by_explicit_phrases(self):
        body = (
            "Operasyon ekibimiz distributed depolarla ve remote tedarikçilerle çalışır. Aday, contract "
            "süreçlerini takip edecek ve stajyerlere destek olacaktır. " * 3
        )
        html = (
            "<html><head><title>Operasyon Uzmanı</title></head><body><main><article>"
            f"<h1>Operasyon Uzmanı</h1><p>{body}</p><p>{body}</p></article></main></body></html>"
        )
        job = url_import.job_from_page_text(html, "https://ornek.example/ilan/1")
        assert job is not None
        assert (job.workplace_type, job.employment_type) == ("unknown", None)

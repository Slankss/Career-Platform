"""İş uyarısı e-postaları: LinkedIn, Indeed, kariyer.net ve genel yedek. Örnek iletiler elle yazılmıştır.

Ayrıştırıcılar saf işlevlerdir: bağlantıları açmaz, yalnız unvan, şirket, konum ve bağlantı çıkarır.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
import responses

from app.integrations.job_sources import email_alerts

from .helpers import by_id, read

RECEIVED = datetime(2026, 12, 20, 6, 30, tzinfo=UTC)


class TestKindDetection:
    @pytest.mark.parametrize(
        ("sender", "kind"),
        [
            ("jobalerts-noreply@linkedin.com", "linkedin"),
            ("LinkedIn Job Alerts <jobs-listings@em.linkedin.com>", "linkedin"),
            ("alert@indeed.com", "indeed"),
            ("Indeed <donotreply@match.indeed.com>", "indeed"),
            ("ilan@kariyer.net", "kariyernet"),
            ("Kariyer.net <bilgi@mail.kariyer.net>", "kariyernet"),
            ("ik@ornek.com.tr", "generic"),
            ("sahte@linkedin.com.evil.example", "generic"),
            ("sahte@notlinkedin.com", "generic"),
            ("", "generic"),
            (None, "generic"),
        ],
    )
    def test_sender_decides_the_kind(self, sender, kind):
        assert email_alerts.detect_alert_kind(sender) == kind


class TestLinkedIn:
    def parse(self):
        return email_alerts.parse_alert(
            sender="jobalerts-noreply@linkedin.com", html=read("alert_linkedin.html"), received_at=RECEIVED
        )

    def test_cards(self):
        jobs = by_id(self.parse())

        assert sorted(jobs) == ["4012345678", "4012345679"]
        analyst = jobs["4012345678"]
        assert analyst.source == "linkedin_alert"
        assert analyst.title == "Siber Güvenlik Analisti"
        assert (analyst.company_name, analyst.location_raw) == ("Örnek Bankası", "İstanbul, Türkiye (Hibrit)")
        assert (analyst.country, analyst.city, analyst.workplace_type) == ("TR", "İstanbul", "hybrid")
        assert analyst.tr_eligible == "yes"
        assert analyst.posted_at == RECEIVED
        assert analyst.attribution == "LinkedIn iş uyarısı e-postası"
        # İki ayrı satırdaki şirket ve konum, slug'lı bağlantıdaki kimlik.
        supply = jobs["4012345679"]
        assert (supply.title, supply.company_name, supply.location_raw) == (
            "Tedarik Zinciri Uzmanı",
            "Acme Lojistik",
            "Ankara, Türkiye",
        )

    def test_links_are_canonical_and_free_of_tracking(self):
        for job in self.parse():
            assert job.url == f"https://www.linkedin.com/jobs/view/{job.source_job_id}/"
            assert job.apply_url is None
            for marker in ("trackingId", "refId", "trk", "lipi", "midToken", "/comm/", "?"):
                assert marker not in job.url

    def test_items_are_minimal_snippets(self):
        for job in self.parse():
            assert job.is_snippet is True
            assert (job.description_text, job.description_html) == ("", "")
            assert job.raw == {}
            assert job.salary_min is None

    def test_lookalike_hosts_and_script_links_are_ignored(self):
        html = read("alert_linkedin.html")
        assert "linkedin.com.evil.example" in html
        assert "javascript:" in html
        jobs = email_alerts.parse_linkedin(html=html)

        assert all(job.url.startswith("https://www.linkedin.com/jobs/view/") for job in jobs)
        assert len(jobs) == 2

    def test_plain_text_body(self):
        text = (
            "Yeni ilanlar\n\n"
            "Laboratuvar Teknikeri\nÖrnek İlaç\nKocaeli, Türkiye\n"
            "View job: https://www.linkedin.com/comm/jobs/view/4099999999/?trk=eml&refId=abc\n\n"
            "Unsubscribe: https://www.linkedin.com/comm/psettings/email-unsubscribe\n"
        )
        (job,) = email_alerts.parse_linkedin(text=text)

        assert (job.source_job_id, job.title) == ("4099999999", "Laboratuvar Teknikeri")
        assert (job.company_name, job.city) == ("Örnek İlaç", "Kocaeli")
        assert job.url == "https://www.linkedin.com/jobs/view/4099999999/"


class TestIndeed:
    def test_cards(self):
        jobs = by_id(email_alerts.parse_alert(sender="alert@indeed.com", html=read("alert_indeed.html")))

        assert sorted(jobs) == ["0123456789abcdef", "abcdef0123456789"]  # kimliksiz sponsorlu ilan atlanır
        nurse = jobs["abcdef0123456789"]
        assert nurse.source == "indeed_alert"
        assert (nurse.title, nurse.company_name, nurse.location_raw) == (
            "Ameliyathane Hemşiresi",
            "Örnek Hastanesi",
            "Ankara",
        )
        assert nurse.url == "https://tr.indeed.com/viewjob?jk=abcdef0123456789"
        assert nurse.salary_min is None  # maaş satırı konum sanılmaz, ilan özet kalır

        dialysis = jobs["0123456789abcdef"]
        assert (dialysis.company_name, dialysis.location_raw, dialysis.city) == (
            "Şifa Diyaliz Merkezi",
            "Çankaya, Ankara",
            "Ankara",
        )
        # İzleme alt alan adı yerine sitenin kendi ilan adresi yazılır.
        assert dialysis.url == "https://www.indeed.com/viewjob?jk=0123456789abcdef"

    def test_same_job_listed_twice_is_one_item(self):
        html = (
            '<div><a href="https://tr.indeed.com/rc/clk/dl?jk=aaaaaaaaaaaaaaaa&from=ja">Eczacı</a></div>'
            "<div>Örnek Eczanesi - Bursa</div>"
            '<div><a href="https://tr.indeed.com/viewjob?jk=AAAAAAAAAAAAAAAA">İlanı gör</a></div>'
        )
        (job,) = email_alerts.parse_indeed(html=html)
        assert (job.title, job.company_name, job.city) == ("Eczacı", "Örnek Eczanesi", "Bursa")


class TestKariyerNet:
    def test_cards(self):
        jobs = by_id(
            email_alerts.parse_alert(sender="ilan@mail.kariyer.net", html=read("alert_kariyernet.html"))
        )

        assert sorted(jobs) == ["3456789", "3456790"]
        hr = jobs["3456789"]
        assert hr.source == "kariyernet_alert"
        assert (hr.title, hr.company_name, hr.city) == ("İnsan Kaynakları Uzmanı", "Örnek Holding", "İzmir")
        assert hr.url == "https://www.kariyer.net/is-ilani/ornek-holding-insan-kaynaklari-uzmani-3456789"
        assert "utm_" not in hr.url
        assert hr.attribution == "kariyer.net iş uyarısı e-postası"
        site = jobs["3456790"]
        assert (site.title, site.seniority, site.workplace_type) == ("Şantiye Şefi", "lead", "onsite")
        assert (site.company_name, site.city) == ("Yapı Örnek İnşaat", "Antalya")


class TestGeneric:
    def test_plain_text_alert(self):
        jobs = email_alerts.parse_alert(
            sender="bulten@orneklojistik.example", text=read("alert_generic.txt"), received_at=RECEIVED
        )

        assert [job.title for job in jobs] == ["Depo Sorumlusu", "Muhasebe Stajyeri"]
        depot, intern = jobs
        assert depot.source == "email_alert"
        assert (depot.company_name, depot.location_raw, depot.city) == (
            "Örnek Lojistik",
            "Kocaeli",
            "Kocaeli",
        )
        assert depot.url == "https://kariyer.orneklojistik.example/jobs/1234-depo-sorumlusu?ref=bulten"
        assert (intern.company_name, intern.workplace_type, intern.seniority) == (
            "Örnek Lojistik",
            "remote",
            "intern",
        )
        assert intern.url == "https://kariyer.orneklojistik.example/jobs/1235-muhasebe-stajyeri"
        # Liste, ayar ve abonelik bağlantıları ilan sayılmaz.
        assert all("unsubscribe" not in job.url and "settings" not in job.url for job in jobs)

    def test_known_sender_with_an_unknown_layout_falls_back(self):
        link = "https://kariyer.ornek.example/jobs/77-veteriner-hekim?utm_source=x"
        html = f'<p><a href="{link}">Veteriner Hekim</a></p><p>Pati Kliniği · Eskişehir</p>'
        (job,) = email_alerts.parse_alert(sender="jobalerts-noreply@linkedin.com", html=html)

        assert (job.source, job.title, job.company_name, job.city) == (
            "email_alert",
            "Veteriner Hekim",
            "Pati Kliniği",
            "Eskişehir",
        )

    def test_ats_links_are_recognised(self):
        html = (
            '<li><a href="https://boards.greenhouse.io/ornek/jobs/4011001?gh_src=mail">Finans Analisti</a>'
            " Örnek A.Ş. | Ankara</li>"
            '<li><a href="https://ornek.example/kariyer?gh_jid=4011002">Hukuk Stajyeri</a>'
            " Örnek A.Ş. | İstanbul</li>"
        )
        jobs = email_alerts.parse_generic(html=html)

        assert [(job.title, job.company_name, job.city) for job in jobs] == [
            ("Finans Analisti", "Örnek A.Ş.", "Ankara"),
            ("Hukuk Stajyeri", "Örnek A.Ş.", "İstanbul"),
        ]
        assert jobs[0].url == "https://boards.greenhouse.io/ornek/jobs/4011001"


class TestRobustness:
    @pytest.mark.parametrize(
        "kwargs",
        [
            {},
            {"html": "", "text": ""},
            {"html": "<p>Bu hafta yeni ilan yok.</p>"},
            {"text": "Merhaba,\n\nBu hafta yeni ilan yok.\n"},
            {"html": "<<<>>> <a href= <table><tr><td"},
            {"html": '<a href="https://[bozuk/jobs/view/1">İlan</a>'},
            {"html": '<a href="mailto:ik@ornek.example">İlan</a><a href="/jobs/1">Göreli</a>'},
        ],
    )
    def test_unrecognised_mail_is_an_empty_result(self, kwargs):
        for sender in (
            "jobalerts-noreply@linkedin.com",
            "alert@indeed.com",
            "ilan@kariyer.net",
            "x@ornek.example",
        ):
            assert email_alerts.parse_alert(sender=sender, **kwargs) == []

    @responses.activate
    def test_links_are_never_opened(self):
        """`responses` etkinken kayıtsız her istek hata verir: ayrıştırma hiçbir bağlantıyı açmamalıdır."""
        for name, sender in (
            ("alert_linkedin.html", "jobalerts-noreply@linkedin.com"),
            ("alert_indeed.html", "alert@indeed.com"),
            ("alert_kariyernet.html", "ilan@kariyer.net"),
        ):
            assert email_alerts.parse_alert(sender=sender, html=read(name))
        assert email_alerts.parse_alert(sender="x@ornek.example", text=read("alert_generic.txt"))
        assert len(responses.calls) == 0

    def test_script_and_style_content_is_not_read(self):
        html = (
            '<style>a[href*="/jobs/view/1234567"]{color:red}</style>'
            '<script>var u = "https://www.linkedin.com/jobs/view/1234567890/";</script>'
            '<p><a href="https://www.linkedin.com/jobs/view/4000000001/">Çevre Mühendisi</a></p>'
            "<p>Yeşil Enerji</p>"
        )
        (job,) = email_alerts.parse_linkedin(html=html)
        assert (job.source_job_id, job.title, job.company_name) == (
            "4000000001",
            "Çevre Mühendisi",
            "Yeşil Enerji",
        )

    def test_markup_in_titles_is_not_kept(self):
        link = "https://www.linkedin.com/jobs/view/4000000002/"
        html = f'<p><a href="{link}"><b>Öğretmen</b> &amp; Eğitmen</a></p>'
        (job,) = email_alerts.parse_linkedin(html=html)
        assert job.title == "Öğretmen & Eğitmen"

    def test_number_of_items_is_bounded(self):
        cards = "".join(
            f'<p><a href="https://www.linkedin.com/jobs/view/{4_100_000_000 + i}/">Garson {i}</a></p>'
            for i in range(300)
        )
        assert len(email_alerts.parse_linkedin(html=cards)) == email_alerts.MAX_JOBS

    def test_one_card_does_not_borrow_details_from_the_next(self):
        html = (
            '<p><a href="https://www.linkedin.com/jobs/view/4000000010/">Şoför</a></p>'
            '<p><a href="https://www.linkedin.com/jobs/view/4000000011/">Forklift Operatörü</a></p>'
            "<p>Liman İşletmesi · Mersin</p>"
        )
        jobs = by_id(email_alerts.parse_linkedin(html=html))

        assert (jobs["4000000010"].company_name, jobs["4000000010"].location_raw) == ("", "")
        assert (jobs["4000000011"].company_name, jobs["4000000011"].city) == ("Liman İşletmesi", "Mersin")

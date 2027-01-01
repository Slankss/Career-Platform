"""İş uyarısı e-postaları: LinkedIn, Indeed, kariyer.net, Glassdoor, Türk ilan siteleri ve genel yedek.

Örnek iletiler elle yazılmıştır (gerçek ileti değildir). Ayrıştırıcılar saf işlevlerdir: bağlantıları
açmaz, yalnız ilan kartında yazanları (unvan, şirket, konum, bağlantı, varsa maaş ve etiketler) çıkarır.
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

    def test_items_are_snippets_holding_only_the_card_lines(self):
        jobs = by_id(self.parse())

        for job in jobs.values():
            assert job.is_snippet is True
            assert job.raw == {}
            assert job.salary_min is None
            assert job.tags == []
        # Açıklama, e-postadaki kartta yazanların dökümüdür; düğme metni ("View job") yazılmaz.
        assert jobs["4012345678"].description_text.splitlines() == [
            "Örnek Bankası · İstanbul, Türkiye (Hibrit)",
            "Actively recruiting",
        ]
        assert jobs["4012345679"].description_text.splitlines() == [
            "Acme Lojistik",
            "Ankara, Türkiye",
            "3 school alumni",
        ]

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
        # Maaş satırı konum sanılmaz; maaş alanlarına yazılır, ilan özet kalır.
        assert (nurse.salary_min, nurse.salary_max, nurse.salary_currency) == (45_000, 55_000, "TRY")
        assert nurse.is_snippet is True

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


# --- Karttaki ek bilgiler ------------------------------------------------------------------------------

LINKEDIN_DIGEST = """<html><head><title>LinkedIn</title></head><body><table>
<tr><td><h2>Your job alert for security analyst in Istanbul</h2></td></tr>
<tr><td>30+ new jobs match your preferences.</td></tr>
<tr><td><a
 href="https://www.linkedin.com/comm/jobs/view/4100000001/?trackingId=a%3D&amp;refId=b"
>Security Analyst</a></td></tr>
<tr><td>Acme Security · Istanbul (Hybrid)</td></tr>
<tr><td>$85K/yr - $120K/yr</td></tr>
<tr><td>Easy Apply</td></tr>
<tr><td><a href="https://www.linkedin.com/comm/jobs/view/4100000001/?trk=btn">View job</a></td></tr>
<tr><td><a href="https://www.linkedin.com/comm/jobs/view/4100000002/">SOC Engineer</a></td></tr>
<tr><td>Beta Bank · Ankara, Türkiye · On-site · Full-time</td></tr>
<tr><td><a href="https://www.linkedin.com/comm/jobs/view/4100000003/">Güvenlik Stajyeri</a></td></tr>
<tr><td>Gama Teknoloji</td></tr>
<tr><td>İzmir, Türkiye (Uzaktan)</td></tr>
<tr><td>Actively recruiting</td></tr>
<tr><td><a href="https://www.linkedin.com/comm/jobs/search?keywords=x">See all jobs</a></td></tr>
<tr><td>Bu e-posta size gönderildi. <a href="https://www.linkedin.com/comm/psettings/email-unsubscribe">Unsubscribe</a></td></tr>
</table></body></html>"""


class TestCardDetails:
    def parse(self, subject=None):
        return by_id(
            email_alerts.parse_alert(
                sender="jobalerts-noreply@linkedin.com",
                subject=subject,
                html=LINKEDIN_DIGEST,
                received_at=RECEIVED,
            )
        )

    def test_company_location_and_workplace_in_parentheses(self):
        analyst = self.parse()["4100000001"]

        assert (analyst.company_name, analyst.location_raw) == ("Acme Security", "Istanbul (Hybrid)")
        assert (analyst.city, analyst.country, analyst.workplace_type) == ("İstanbul", "TR", "hybrid")

    def test_salary_line_fills_the_salary_fields(self):
        analyst = self.parse()["4100000001"]

        assert (analyst.salary_min, analyst.salary_max) == (85_000, 120_000)
        assert (analyst.salary_currency, analyst.salary_period) == ("USD", "year")
        # Maaş satırı şirket ya da konum sanılmaz.
        assert "$" not in analyst.company_name + analyst.location_raw

    def test_easy_apply_becomes_a_tag(self):
        jobs = self.parse()

        assert email_alerts.EASY_APPLY_TAG in jobs["4100000001"].tags
        assert email_alerts.EASY_APPLY_TAG not in jobs["4100000002"].tags

    def test_labels_after_the_location_are_not_the_location(self):
        soc = self.parse()["4100000002"]

        assert (soc.company_name, soc.location_raw, soc.city) == ("Beta Bank", "Ankara, Türkiye", "Ankara")
        assert (soc.workplace_type, soc.employment_type) == ("onsite", "full_time")

    def test_turkish_workplace_label(self):
        intern = self.parse()["4100000003"]

        assert (intern.company_name, intern.city) == ("Gama Teknoloji", "İzmir")
        assert (intern.location_raw, intern.workplace_type) == ("İzmir, Türkiye (Uzaktan)", "remote")

    @pytest.mark.parametrize(
        ("line", "workplace"),
        [
            ("Örnek A.Ş. · Bursa (Hibrit)", "hybrid"),
            ("Örnek A.Ş. · Bursa (Ofisten)", "onsite"),
            ("Örnek A.Ş. · Bursa (On-site)", "onsite"),
            ("Örnek A.Ş. · Bursa · İş Yerinde", "onsite"),
            ("Örnek A.Ş. · Türkiye (Remote)", "remote"),
            ("Örnek A.Ş. · Türkiye (Uzaktan)", "remote"),
            ("Örnek A.Ş. · Bursa", "unknown"),
        ],
    )
    def test_workplace_labels(self, line, workplace):
        link = "https://www.linkedin.com/jobs/view/4100000010/"
        html = f'<p><a href="{link}">Kalite Mühendisi</a></p><p>{line}</p>'
        (job,) = email_alerts.parse_linkedin(html=html)

        assert (job.company_name, job.workplace_type) == ("Örnek A.Ş.", workplace)

    @pytest.mark.parametrize(
        ("line", "employment"),
        [("Tam zamanlı", "full_time"), ("Yarı zamanlı", "part_time"), ("Part-time", "part_time")],
    )
    def test_employment_label_line_is_a_hint_not_a_location(self, line, employment):
        html = (
            '<div><a href="https://tr.indeed.com/viewjob?jk=aaaaaaaaaaaaaaaa">Kasiyer</a></div>'
            f"<div>Örnek Market</div><div>{line}</div><div>Adana</div>"
        )
        (job,) = email_alerts.parse_indeed(html=html)

        assert (job.company_name, job.location_raw, job.employment_type) == (
            "Örnek Market",
            "Adana",
            employment,
        )

    def test_card_lines_are_kept_as_a_short_honest_text(self):
        jobs = self.parse()

        assert jobs["4100000001"].description_text.splitlines() == [
            "Acme Security · Istanbul (Hybrid)",
            "$85K/yr - $120K/yr",
            "Easy Apply",
        ]
        # Düğme metni ve altbilgi karta karışmaz.
        last = jobs["4100000003"].description_text
        assert last.splitlines() == ["Gama Teknoloji", "İzmir, Türkiye (Uzaktan)", "Actively recruiting"]
        assert all(job.is_snippet for job in jobs.values())
        assert all(len(job.description_text) <= 1600 for job in jobs.values())
        assert all("View job" not in job.description_text for job in jobs.values())

    def test_indeed_summary_and_salary_are_kept(self):
        jobs = by_id(email_alerts.parse_alert(sender="alert@indeed.com", html=read("alert_indeed.html")))
        nurse = jobs["abcdef0123456789"]

        assert (nurse.salary_min, nurse.salary_max) == (45_000, 55_000)
        assert (nurse.salary_currency, nurse.salary_period) == ("TRY", "month")
        assert "Ameliyathane ekibimize katılacak" in nurse.description_text
        assert "Easily apply" in nurse.description_text
        assert nurse.tags == [email_alerts.EASY_APPLY_TAG]
        assert nurse.is_snippet is True
        # Maaşı yazmayan kartta maaş uydurulmaz.
        assert jobs["0123456789abcdef"].salary_min is None
        assert jobs["0123456789abcdef"].tags == []

    def test_company_name_linked_to_its_page_is_still_the_company(self):
        html = (
            '<p><a href="https://www.linkedin.com/jobs/view/4100000050/">Harita Mühendisi</a></p>'
            '<p><a href="https://www.linkedin.com/company/ornek-harita">Örnek Harita</a></p>'
            "<p>Trabzon, Türkiye</p>"
            '<p><a href="https://www.linkedin.com/company/ornek-harita/jobs">Şirketin diğer ilanları</a></p>'
            "<p>LinkedIn Corporation, 1000 West Maude Avenue</p>"
        )
        (job,) = email_alerts.parse_linkedin(html=html)

        assert (job.company_name, job.city) == ("Örnek Harita", "Trabzon")
        # Karttan sonraki bağlantılı satır ve altbilgi özet metne karışmaz.
        assert job.description_text.splitlines() == ["Örnek Harita", "Trabzon, Türkiye"]

    def test_plain_text_card_keeps_its_salary_line(self):
        text = (
            "Depo Şefi\nÖrnek Lojistik\nGebze, Kocaeli\n45.000 - 60.000 TL / ay\nKolay Başvuru\n"
            "View job: https://www.linkedin.com/comm/jobs/view/4100000020/?trk=eml\n"
        )
        (job,) = email_alerts.parse_linkedin(text=text)

        assert (job.title, job.company_name, job.city) == ("Depo Şefi", "Örnek Lojistik", "Kocaeli")
        assert (job.salary_min, job.salary_max, job.salary_currency) == (45_000, 60_000, "TRY")
        assert job.tags == [email_alerts.EASY_APPLY_TAG]


class TestLinkedInSearchPhrase:
    @pytest.mark.parametrize(
        ("subject", "phrase"),
        [
            ("“security analyst”: 30+ new jobs", "security analyst"),
            ('"veri analisti": 5 yeni iş ilanı', "veri analisti"),
            ("veri analisti için 12 yeni iş ilanı", "veri analisti"),
            ("Siber güvenlik için iş uyarınız", "Siber güvenlik"),
            ("İş uyarınız: hemşire", "hemşire"),
            ("Your job alert for nurse in Ankara", "nurse in Ankara"),
            ("3 new jobs for data engineer", "data engineer"),
        ],
    )
    def test_phrase_from_the_subject(self, subject, phrase):
        html = '<p><a href="https://www.linkedin.com/jobs/view/4100000030/">Uzman</a></p><p>Örnek A.Ş.</p>'
        (job,) = email_alerts.parse_alert(sender="jobalerts-noreply@linkedin.com", subject=subject, html=html)

        assert job.raw == {"alert": {"search": phrase}}
        assert f"Uyarı: {phrase}" in job.tags

    def test_phrase_from_the_heading_when_the_subject_says_nothing(self):
        jobs = email_alerts.parse_alert(
            sender="jobalerts-noreply@linkedin.com", subject="Sizin için yeni ilanlar", html=LINKEDIN_DIGEST
        )

        assert {job.raw["alert"]["search"] for job in jobs} == {"security analyst in Istanbul"}

    def test_no_phrase_means_no_tag_and_empty_raw(self):
        html = '<p><a href="https://www.linkedin.com/jobs/view/4100000031/">Uzman</a></p><p>Örnek A.Ş.</p>'
        for subject in (None, "", "Hoş geldiniz", "x" * 5000):
            (job,) = email_alerts.parse_alert(
                sender="jobalerts-noreply@linkedin.com", subject=subject, html=html
            )
            assert (job.raw, job.tags) == ({}, [])

    def test_other_senders_do_not_get_a_search_phrase(self):
        html = '<div><a href="https://tr.indeed.com/viewjob?jk=bbbbbbbbbbbbbbbb">Kasiyer</a></div>'
        (job,) = email_alerts.parse_alert(
            sender="alert@indeed.com", subject="Your job alert for kasiyer", html=html
        )
        assert job.raw == {}


# --- Yeni uyarı türleri --------------------------------------------------------------------------------

GLASSDOOR_LISTING = (
    "https://www.glassdoor.com/job-listing/veri-analisti-ornek-teknoloji-JV_IC2297851_KO0,13_KE14,29.htm"
    "?jl=1010116324041&amp;utm_source=jobalert&amp;utm_medium=email&amp;src=GD_JOB_AD"
)
GLASSDOOR_PARTNER = (
    "https://www.glassdoor.com.tr/partner/jobListing.htm"
    "?pos=102&amp;ao=1136043&amp;jobListingId=1009876543210&amp;cb=1700000000"
)
GLASSDOOR_HTML = f"""<html><body>
<h1>Veri analisti ilanları</h1>
<table>
<tr><td><a href="{GLASSDOOR_LISTING}">Veri Analisti</a></td></tr>
<tr><td>Örnek Teknoloji</td></tr>
<tr><td>4,1 ★</td></tr>
<tr><td>İstanbul</td></tr>
<tr><td>₺60.000 - ₺80.000 (Glassdoor tahmini)</td></tr>
<tr><td>Easy Apply</td></tr>
<tr><td><a href="{GLASSDOOR_PARTNER}">İş Zekâsı Uzmanı</a></td></tr>
<tr><td>Beta Perakende · Ankara</td></tr>
<tr><td><a href="https://www.glassdoor.com/Job/index.htm">Tüm ilanları gör</a>
 <a href="https://www.glassdoor.com/profile/unsubscribe.htm?token=abc">Abonelikten çık</a></td></tr>
<tr><td><a href="https://www.glassdoor.com.evil.example/job-listing/x.htm?jl=1010116324999">Sahte</a></td></tr>
</table></body></html>"""

YENIBIRIS_HTML = """<html><body><div>
<p>Aramanıza uygun yeni ilanlar</p>
<div><a
 href="https://www.yenibiris.com/is-ilani/insan-kaynaklari-kidemli-uzmani/1216143?utm_source=mail&amp;c=alarm"
>İnsan Kaynakları Kıdemli Uzmanı</a></div>
<div>Örnek Holding</div><div>İstanbul(Avr.)</div><div>Tam Zamanlı</div>
<div><a
 href="https://www.yenibiris.com/is-ilani/insan-kaynaklari-kidemli-uzmani/1216143">İlanı İncele</a></div>
<div><a href="https://www.yenibiris.com/is-ilanlari/insan-kaynaklari">Tüm ilanlar</a></div>
</div></body></html>"""

ELEMAN_HTML = """<html><body><ul>
<li><a
 href="https://www.eleman.net/is-ilani/servis-elemani-garson-i4822694?ref=eposta">Servis Elemanı (Garson)</a>
<br>Örnek Restoran<br>Antalya<br>25.000 TL - 30.000 TL aylık<br>Hızlı Başvuru</li>
<li><a href="https://www.eleman.net/is-ilanlari/garson">Benzer ilanlar</a></li>
</ul></body></html>"""

YOUTHALL_HTML = """<html><body>
<p><a
 href="https://www.youthall.com/tr/OrnekBank/yaz-donemi-staj-programi_39/?utm_source=bulten"
>Yaz Dönemi Staj Programı</a></p>
<p>OrnekBank</p><p>İstanbul</p><p>Staj</p>
<p><a href="https://www.youthall.com/tr/talent-programs/ornek-yetenek-programi">Yetenek programları</a></p>
</body></html>"""

TOPTALENT_HTML = """<html><body>
<div><a
 href="https://toptalent.co/ornek-gida-start-internship-program-118312?utm_medium=email"
>Start Internship Program</a></div>
<div>Örnek Gıda</div><div>İstanbul · Hibrit</div>
<div><a href="https://toptalent.co/ornek-kimya-go-reinforcers">Program sayfası</a></div>
</body></html>"""

SECRETCV_HTML = """<html><body>
<div><a href="https://www.secretcv.com/1888978?utm_source=ilanmail">Satış Danışmanı</a></div>
<div>Örnek Mağazacılık</div><div>Bursa</div>
<div><a href="https://www.secretcv.com/is-ilanlari">Tüm ilanlar</a></div>
</body></html>"""


class TestNewKinds:
    @pytest.mark.parametrize(
        ("sender", "kind", "source"),
        [
            ("noreply@glassdoor.com", "glassdoor", "glassdoor_alert"),
            ("Glassdoor Jobs <noreply@mail.glassdoor.com>", "glassdoor", "glassdoor_alert"),
            ("noreply@glassdoor.com.tr", "glassdoor", "glassdoor_alert"),
            ("ilan@yenibiris.com", "yenibiris", "yenibiris_alert"),
            ("bulten@mail.eleman.net", "eleman", "eleman_alert"),
            ("info@youthall.com", "youthall", "youthall_alert"),
            ("hello@toptalent.co", "toptalent", "toptalent_alert"),
            ("ilan@secretcv.com", "secretcv", "secretcv_alert"),
            ("bildirim@isinolsun.com", "isinolsun", "isinolsun_alert"),
            ("sahte@glassdoor.com.evil.example", "generic", "email_alert"),
            ("sahte@notyenibiris.com", "generic", "email_alert"),
            ("sahte@toptalent.co.evil.example", "generic", "email_alert"),
        ],
    )
    def test_sender_decides_the_kind_and_source(self, sender, kind, source):
        assert email_alerts.detect_alert_kind(sender) == kind
        assert email_alerts.ALERT_SOURCES[kind] == source

    def test_every_kind_is_fully_registered(self):
        kinds = set(email_alerts.ALERT_SOURCES)
        assert set(email_alerts.ALERT_DOMAINS.values()) == kinds - {"generic"}
        assert set(email_alerts._ATTRIBUTION) == kinds
        assert set(email_alerts._MATCHERS) == kinds
        # `JobPosting.source` 40 karakterdir; kaynak adları tekildir.
        sources = list(email_alerts.ALERT_SOURCES.values())
        assert len(set(sources)) == len(sources)
        assert all(len(source) <= 40 and source.endswith("_alert") for source in sources)

    def test_glassdoor(self):
        jobs = by_id(
            email_alerts.parse_alert(
                sender="noreply@glassdoor.com", html=GLASSDOOR_HTML, received_at=RECEIVED
            )
        )

        assert sorted(jobs) == ["1009876543210", "1010116324041"]
        analyst = jobs["1010116324041"]
        assert analyst.source == "glassdoor_alert"
        assert (analyst.title, analyst.company_name, analyst.city) == (
            "Veri Analisti",
            "Örnek Teknoloji",
            "İstanbul",
        )
        assert analyst.url == (
            "https://www.glassdoor.com/job-listing/"
            "veri-analisti-ornek-teknoloji-JV_IC2297851_KO0,13_KE14,29.htm?jl=1010116324041"
        )
        assert (analyst.salary_min, analyst.salary_max, analyst.salary_currency) == (60_000, 80_000, "TRY")
        assert analyst.tags == [email_alerts.EASY_APPLY_TAG]
        assert analyst.attribution == "Glassdoor iş uyarısı e-postası"
        assert (analyst.is_snippet, analyst.posted_at) == (True, RECEIVED)
        # Ülke alan adı ve ortak (partner) bağlantısı: yalnız ilan kimliği kalır.
        bi = jobs["1009876543210"]
        assert (bi.title, bi.company_name, bi.city) == ("İş Zekâsı Uzmanı", "Beta Perakende", "Ankara")
        assert bi.url == "https://www.glassdoor.com.tr/partner/jobListing.htm?jobListingId=1009876543210"

    def test_yenibiris(self):
        (job,) = email_alerts.parse_alert(sender="ilan@yenibiris.com", html=YENIBIRIS_HTML)

        assert (job.source, job.source_job_id) == ("yenibiris_alert", "1216143")
        assert job.url == "https://www.yenibiris.com/is-ilani/insan-kaynaklari-kidemli-uzmani/1216143"
        assert (job.title, job.company_name) == ("İnsan Kaynakları Kıdemli Uzmanı", "Örnek Holding")
        assert (job.city, job.employment_type) == ("İstanbul", "full_time")
        assert job.attribution == "Yenibiris iş uyarısı e-postası"

    def test_eleman(self):
        (job,) = email_alerts.parse_alert(sender="bulten@mail.eleman.net", html=ELEMAN_HTML)

        assert (job.source, job.source_job_id) == ("eleman_alert", "4822694")
        assert job.url == "https://www.eleman.net/is-ilani/servis-elemani-garson-i4822694"
        assert (job.title, job.company_name, job.city) == (
            "Servis Elemanı (Garson)",
            "Örnek Restoran",
            "Antalya",
        )
        assert (job.salary_min, job.salary_max, job.salary_period) == (25_000, 30_000, "month")
        assert job.tags == [email_alerts.EASY_APPLY_TAG]

    def test_youthall(self):
        (job,) = email_alerts.parse_alert(sender="info@youthall.com", html=YOUTHALL_HTML)

        assert (job.source, job.source_job_id) == ("youthall_alert", "ornekbank/yaz-donemi-staj-programi_39")
        assert job.url == "https://www.youthall.com/tr/OrnekBank/yaz-donemi-staj-programi_39"
        assert (job.title, job.company_name, job.city) == (
            "Yaz Dönemi Staj Programı",
            "OrnekBank",
            "İstanbul",
        )
        assert job.employment_type == "internship"

    def test_toptalent(self):
        (job,) = email_alerts.parse_alert(sender="hello@toptalent.co", html=TOPTALENT_HTML)

        assert (job.source, job.source_job_id) == ("toptalent_alert", "118312")
        assert job.url == "https://toptalent.co/ornek-gida-start-internship-program-118312"
        assert (job.title, job.company_name) == ("Start Internship Program", "Örnek Gıda")
        assert (job.city, job.workplace_type, job.employment_type) == ("İstanbul", "hybrid", "internship")

    def test_secretcv(self):
        (job,) = email_alerts.parse_alert(sender="ilan@secretcv.com", html=SECRETCV_HTML)

        assert (job.source, job.source_job_id) == ("secretcv_alert", "1888978")
        assert job.url == "https://www.secretcv.com/1888978"
        assert (job.title, job.company_name, job.city) == ("Satış Danışmanı", "Örnek Mağazacılık", "Bursa")

    def test_isinolsun_uses_the_generic_rule_on_its_own_domain(self):
        html = (
            '<p><a href="https://www.isinolsun.com/is-ilani/garson-kadikoy-987654?utm_source=mail">Garson</a></p>'
            "<p>Örnek Kafe · Kadıköy, İstanbul</p>"
            '<p><a href="https://baska.example/jobs/12-asci">Aşçı</a></p>'
        )
        (job,) = email_alerts.parse_alert(sender="bildirim@isinolsun.com", html=html)

        assert (job.source, job.title, job.company_name) == ("isinolsun_alert", "Garson", "Örnek Kafe")
        assert job.url == "https://www.isinolsun.com/is-ilani/garson-kadikoy-987654"

    def test_plain_text_bodies(self):
        text = (
            "Yeni ilanlar\n\n"
            "Muhasebe Elemanı\nÖrnek Mali Müşavirlik\nKonya\n"
            "İlana git: https://www.eleman.net/is-ilani/muhasebe-elemani-i4900001?ref=eposta\n\n"
            "Ön Muhasebe Uzmanı\nBeta Danışmanlık\nKayseri\n"
            "İlana git: https://www.eleman.net/is-ilani/on-muhasebe-uzmani-i4900002\n"
        )
        jobs = by_id(email_alerts.parse_alert(sender="bulten@eleman.net", text=text))

        assert sorted(jobs) == ["4900001", "4900002"]
        assert (jobs["4900002"].title, jobs["4900002"].company_name, jobs["4900002"].city) == (
            "Ön Muhasebe Uzmanı",
            "Beta Danışmanlık",
            "Kayseri",
        )

    @pytest.mark.parametrize(
        ("kind", "href"),
        [
            ("glassdoor", "https://www.glassdoor.com/Job/istanbul-jobs-SRCH_IL.0,8.htm?jl=1010116324041"),
            ("glassdoor", "https://www.glassdoor.com/job-listing/x.htm?jl=abc"),
            ("glassdoor", "https://www.glassdoor.com/job-listing/x.htm"),
            ("glassdoor", "https://notglassdoor.com/job-listing/x.htm?jl=1010116324041"),
            ("yenibiris", "https://www.yenibiris.com/is-ilanlari/muhasebe"),
            ("yenibiris", "https://www.yenibiris.com/is-ilani/muhasebe"),
            ("eleman", "https://www.eleman.net/is-ilani/garson-4822694"),
            ("eleman", "https://www.eleman.net/firma/ornek-i123456"),
            ("youthall", "https://www.youthall.com/tr/talent-programs/ornek-program"),
            ("youthall", "https://www.youthall.com/tr/OrnekBank/"),
            ("toptalent", "https://toptalent.co/ornek-kimya-go-reinforcers"),
            ("toptalent", "https://toptalent.co/blog/yazi-2024"),
            ("secretcv", "https://www.secretcv.com/is-ilanlari"),
            ("secretcv", "https://www.secretcv.com/firma/1888978"),
            ("isinolsun", "https://baska.example/jobs/12"),
            ("secretcv", "javascript:alert(1)"),
            ("toptalent", "mailto:ik@toptalent.co"),
        ],
    )
    def test_non_job_links_are_not_matched(self, kind, href):
        assert email_alerts._MATCHERS[kind](href) is None


# --- Tıklama izleme bağlantıları ------------------------------------------------------------------------


class TestTrackingRedirects:
    def test_real_address_is_decoded_from_the_tracking_link(self):
        wrapped = (
            "https://click.mail.glassdoor.com/track/click?upn=abc123&amp;"
            "url=https%3A%2F%2Fwww.glassdoor.com%2Fjob-listing%2Fveri-analisti-JV_KO0%2C13.htm"
            "%3Fjl%3D1010116324041%26utm_source%3Djobalert"
        )
        html = f'<p><a href="{wrapped}">Veri Analisti</a></p><p>Örnek Teknoloji · İzmir</p>'
        (job,) = email_alerts.parse_alert(sender="noreply@glassdoor.com", html=html)

        assert (job.source, job.source_job_id, job.title) == (
            "glassdoor_alert",
            "1010116324041",
            "Veri Analisti",
        )
        assert job.url == "https://www.glassdoor.com/job-listing/veri-analisti-JV_KO0,13.htm?jl=1010116324041"

    @pytest.mark.parametrize("param", ["url", "u", "redirect", "target", "URL", "redirect_url"])
    def test_common_parameter_names(self, param):
        inner = "https%3A%2F%2Fwww.yenibiris.com%2Fis-ilani%2Fik-uzmani%2F1216143%3Futm_source%3Dx"
        html = (
            f'<p><a href="https://izleme.gonderici.example/c/abc?id=7&amp;{param}={inner}">İK Uzmanı</a></p>'
        )
        (job,) = email_alerts.parse_alert(sender="ilan@yenibiris.com", html=html)

        assert job.source == "yenibiris_alert"
        assert job.url == "https://www.yenibiris.com/is-ilani/ik-uzmani/1216143"

    def test_double_encoded_address(self):
        inner = (
            "https%253A%252F%252Fwww.linkedin.com%252Fcomm%252Fjobs%252Fview%252F4100000040%252F%253Ft%253Dx"
        )
        html = f'<p><a href="https://t.example/r?target={inner}">Jeoloji Mühendisi</a></p><p>Örnek Maden</p>'
        (job,) = email_alerts.parse_alert(sender="jobalerts-noreply@linkedin.com", html=html)

        assert (job.source, job.url) == ("linkedin_alert", "https://www.linkedin.com/jobs/view/4100000040/")

    def test_generic_rule_uses_the_inner_address_not_the_tracker(self):
        html = (
            '<p><a href="https://click.bulten.example/ls/click?u=https%3A%2F%2Fkariyer.ornek.example'
            "%2Fjobs%2F77-veteriner-hekim%3Futm_source%3Dx%26email%3Dkisi%2540ornek.example"
            '">Veteriner Hekim</a></p>'
            "<p>Pati Kliniği · Eskişehir</p>"
        )
        (job,) = email_alerts.parse_alert(sender="bulten@ornek.example", html=html)

        assert (job.source, job.title, job.city) == ("email_alert", "Veteriner Hekim", "Eskişehir")
        assert job.url.startswith("https://kariyer.ornek.example/jobs/77-veteriner-hekim")
        assert "click.bulten.example" not in job.url
        assert "kisi" not in job.url  # alıcıya özel parametre kayda yazılmaz

    def test_lookalike_host_inside_a_tracking_link_is_ignored(self):
        inner = "https%3A%2F%2Fwww.linkedin.com.evil.example%2Fjobs%2Fview%2F4100000041%2F"
        html = f'<p><a href="https://t.example/r?url={inner}">Sahte ilan</a></p>'

        assert email_alerts.parse_linkedin(html=html) == []

    @pytest.mark.parametrize(
        "href",
        [
            "https://t.example/r?url=javascript%3Aalert(1)",
            "https://t.example/r?url=data%3Atext%2Fhtml%2Cx",
            "https://t.example/r?url=aHR0cHM6Ly93d3cubGlua2VkaW4uY29tL2pvYnMvdmlldy80MTAwMDAwMDQyLw",
            "https://t.example/r?url=%2Fjobs%2Fview%2F4100000042%2F",
            "https://t.example/ls/click?upn=u001.abcDEF-ghi_jkl",
            "https://t.example/r?url=https%3A%2F%2F%5Bbozuk%2Fjobs%2Fview%2F4100000042",
            "https://t.example/r?" + "&".join(f"p{i}=https%3A%2F%2Fx.example" for i in range(200)),
        ],
    )
    def test_opaque_or_unsafe_redirects_keep_the_old_behaviour(self, href):
        html = f'<p><a href="{href}">İlan</a></p><p>Örnek A.Ş.</p>'
        for sender in ("jobalerts-noreply@linkedin.com", "x@ornek.example"):
            assert email_alerts.parse_alert(sender=sender, html=html) == []

    @responses.activate
    def test_tracking_links_are_never_opened(self):
        inner = "https%3A%2F%2Fwww.secretcv.com%2F1888978"
        html = f'<p><a href="https://click.example/c?url={inner}">Satış Danışmanı</a></p>'
        assert email_alerts.parse_alert(sender="ilan@secretcv.com", html=html)
        for sender, body in (
            ("noreply@glassdoor.com", GLASSDOOR_HTML),
            ("ilan@yenibiris.com", YENIBIRIS_HTML),
            ("bulten@eleman.net", ELEMAN_HTML),
            ("info@youthall.com", YOUTHALL_HTML),
            ("hello@toptalent.co", TOPTALENT_HTML),
            ("ilan@secretcv.com", SECRETCV_HTML),
            ("jobalerts-noreply@linkedin.com", LINKEDIN_DIGEST),
        ):
            assert email_alerts.parse_alert(sender=sender, html=body)
        assert len(responses.calls) == 0


# --- Kesilmiş ve kötü niyetli gövdeler ----------------------------------------------------------------


def _digest(count: int) -> str:
    """`count` kartlı, tam bir HTML özet."""
    link = "https://www.linkedin.com/comm/jobs/view/{}/?trackingId=t"
    cards = "".join(
        f'<tr><td><a href="{link.format(4_200_000_000 + i)}">Uzman {i}</a></td></tr>'
        f"<tr><td>Şirket {i} · Ankara, Türkiye</td></tr>"
        for i in range(count)
    )
    footer = '<tr><td><a href="https://www.linkedin.com/comm/psettings/email-unsubscribe">Unsubscribe</a></td></tr>'
    return f"<html><body><table>{cards}{footer}</table></body></html>"


class TestTruncatedBodies:
    def test_complete_digest_keeps_every_card(self):
        jobs = email_alerts.parse_linkedin(html=_digest(5))

        assert [job.title for job in jobs] == [f"Uzman {i}" for i in range(5)]
        assert jobs[-1].company_name == "Şirket 4"

    def test_cut_inside_a_link_address_does_not_invent_a_job(self):
        html = _digest(3)
        cut = html[: html.index("4200000002") + 6]  # kimliğin ortası: ".../jobs/view/420000"
        jobs = email_alerts.parse_linkedin(html=cut)

        assert [job.source_job_id for job in jobs] == ["4200000000", "4200000001"]

    def test_cut_inside_a_title_drops_the_half_card(self):
        html = _digest(3)
        cut = html[: html.index("Uzman 2") + 3]  # "Uzm"
        jobs = email_alerts.parse_linkedin(html=cut)

        assert [job.title for job in jobs] == ["Uzman 0", "Uzman 1"]

    def test_cut_before_the_company_line_drops_the_half_card(self):
        html = _digest(3)
        cut = html[: html.index("Şirket 2")]
        jobs = email_alerts.parse_linkedin(html=cut)

        # Şirketi yazılmadan biten son kart yarım kayıt olarak eklenmez.
        assert [job.title for job in jobs] == ["Uzman 0", "Uzman 1"]
        assert all(job.company_name for job in jobs)

    def test_cut_inside_a_tag_or_entity_is_tolerated(self):
        html = _digest(4)
        for marker in ("<tr><td>Şirket 3", "Şirket 3 ·", "</table>", "</body>"):
            cut = html[: html.index(marker) + 2]
            jobs = email_alerts.parse_linkedin(html=cut)
            assert [job.title for job in jobs][:3] == ["Uzman 0", "Uzman 1", "Uzman 2"]
        assert email_alerts.parse_linkedin(html=html[: html.index("Uzman 0")] + "&am") == []

    def test_plain_text_part_fills_in_what_the_cut_html_lost(self):
        html = _digest(3)
        cut = html[: html.index("Şirket 2")]
        text = "".join(
            f"Uzman {i}\nŞirket {i}\nAnkara, Türkiye\n"
            f"View job: https://www.linkedin.com/comm/jobs/view/{4_200_000_000 + i}/?trk=eml\n\n"
            for i in range(3)
        )
        jobs = by_id(email_alerts.parse_alert(sender="jobalerts-noreply@linkedin.com", html=cut, text=text))

        assert sorted(jobs) == ["4200000000", "4200000001", "4200000002"]
        assert (jobs["4200000002"].title, jobs["4200000002"].company_name) == ("Uzman 2", "Şirket 2")
        # Aynı ilan iki gövdede de varsa tek kayıt olur.
        full = email_alerts.parse_alert(sender="jobalerts-noreply@linkedin.com", html=html, text=text)
        assert len(full) == 3

    def test_fragment_without_document_tags_is_not_treated_as_cut(self):
        html = '<p><a href="https://www.linkedin.com/jobs/view/4200000100/">Şoför</a></p>'
        (job,) = email_alerts.parse_linkedin(html=html)
        assert job.title == "Şoför"


class TestHostileInput:
    def test_huge_body_is_bounded(self):
        card = (
            '<p><a href="https://www.linkedin.com/jobs/view/4300000001/">Kaynakçı</a></p><p>Örnek Tersane</p>'
        )
        html = card + "<p>" + "A" * (email_alerts.MAX_BODY_CHARS + 50_000) + "</p>"
        html += '<p><a href="https://www.linkedin.com/jobs/view/4300000002/">Sınırın ötesinde</a></p>'
        jobs = email_alerts.parse_linkedin(html=html)

        assert [job.source_job_id for job in jobs] == ["4300000001"]
        assert all(len(job.description_text) <= 1600 for job in jobs)

    def test_huge_plain_text_and_long_lines(self):
        text = (
            "x" * 500_000 + "\n" + "Kaynakçı\nÖrnek Tersane\nhttps://www.linkedin.com/jobs/view/4300000003/\n"
        )
        text += ("y" * 2_000 + "\n") * 2_000
        (job,) = email_alerts.parse_linkedin(text=text)
        assert (job.title, job.company_name) == ("Kaynakçı", "Örnek Tersane")

    def test_deeply_nested_tags(self):
        depth = 20_000
        html = (
            "<div>" * depth
            + '<a href="https://www.linkedin.com/jobs/view/4300000004/"><b><i><span>Tornacı</span></i></b></a>'
            + "</div>" * depth
            + "<table>" * depth
        )
        (job,) = email_alerts.parse_linkedin(html=html)
        assert job.title == "Tornacı"

    @pytest.mark.parametrize(
        "href",
        [
            "javascript:alert(1)",
            "JaVaScRiPt:alert(document.cookie)//https://www.linkedin.com/jobs/view/4300000005/",
            "data:text/html,<script>alert(1)</script>",
            "vbscript:msgbox(1)",
            "file:///etc/passwd",
            "//www.linkedin.com/jobs/view/4300000005/",
            "https://user:pass@evil.example/?x=https://www.linkedin.com/jobs/view/4300000005/",
            "https://www.linkedin.com@evil.example/jobs/view/4300000005/",
            "https://evil.example/https://www.linkedin.com/jobs/view/4300000005/",
        ],
    )
    def test_script_and_disguised_links_are_never_stored(self, href):
        html = f'<p><a href="{href}">Kötü bağlantı</a></p><p>Örnek A.Ş.</p>'
        for sender in ("jobalerts-noreply@linkedin.com", "noreply@glassdoor.com", "x@ornek.example"):
            for job in email_alerts.parse_alert(sender=sender, html=html):
                # Siteye özgü kural bu bağlantıyı tanımaz; kalan yalnız genel kuralın http(s) adresidir.
                assert job.source == "email_alert"
                assert job.url.startswith("https://")
                assert "javascript" not in job.url.lower()
        assert email_alerts.parse_linkedin(html=html) == []

    def test_markup_and_scripts_in_card_lines_do_not_reach_the_text(self):
        html = (
            '<p><a href="https://www.linkedin.com/jobs/view/4300000006/">Aşçı<script>alert(1)</script></a></p>'
            "<p>Örnek <b>Otel</b> &lt;img src=x onerror=alert(1)&gt; · Muğla</p>"
            "<p><style>p{color:red}</style>Easy Apply</p>"
        )
        (job,) = email_alerts.parse_linkedin(html=html)

        assert job.title == "Aşçı"
        assert "alert(1)</script>" not in job.description_text
        assert "<img" not in job.description_html
        assert "<script" not in job.description_html
        assert "color:red" not in job.description_text
        assert job.tags == [email_alerts.EASY_APPLY_TAG]

    def test_many_links_and_long_hrefs_stay_fast(self):
        long_href = (
            "https://t.example/r?url=https%3A%2F%2Fwww.linkedin.com%2Fjobs%2Fview%2F4300000007%2F"
            + "a" * 10_000
        )
        html = "".join(f'<a href="https://t.example/{i}?q={"%25" * 300}">x</a>' for i in range(3_000))
        html += f'<p><a href="{long_href}">Uzun</a></p>'
        assert email_alerts.parse_linkedin(html=html) == []

    def test_null_bytes_and_control_characters(self):
        html = '<p><a href="https://www.linkedin.com/jobs/view/4300000008/">Tesis\x00atçı\x07</a></p><p>\x00\x01</p>'
        jobs = email_alerts.parse_linkedin(html=html)
        assert len(jobs) <= 1

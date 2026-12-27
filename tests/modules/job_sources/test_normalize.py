"""Ortak normalleştirme yardımcıları: konum, çalışma biçimi, Türkiye uygunluğu, kıdem, tür, maaş, tarih."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone

import pytest

from app.core.enums import EmploymentType, SalaryPeriod, Seniority
from app.integrations.job_sources import normalize as n
from app.integrations.job_sources.normalize import Location, Salary


class TestHtml:
    def test_clean_html_keeps_structure_and_drops_active_content(self):
        dirty = (
            '<h2 onclick="x()">Görev</h2><p style="color:red">Metin <b>kalın</b></p>'
            '<script>alert(1)</script><iframe src="https://evil.example"></iframe>'
            '<img src="https://izleme.example/p.gif"><a href="javascript:alert(1)">kötü</a>'
            '<a href="https://ornek.example/ilan" target="_blank">iyi</a>'
        )
        clean = n.clean_html(dirty)

        assert "<h2>Görev</h2><p>Metin <b>kalın</b></p>" in clean
        for forbidden in ("script", "alert", "iframe", "img", "onclick", "style", "javascript", "target"):
            assert forbidden not in clean
        assert '<a href="https://ornek.example/ilan" rel="noopener noreferrer nofollow">iyi</a>' in clean
        assert n.clean_html(None) == ""
        assert n.clean_html("") == ""

    def test_html_to_text_keeps_lines_and_list_items(self):
        html = (
            "<h3>Aranan nitelikler</h3><ul><li>Excel</li><li>İngilizce &amp; Almanca</li></ul>"
            "<p>Son&nbsp;gün: cuma</p>"
        )
        assert n.html_to_text(html) == "Aranan nitelikler\n\n- Excel\n- İngilizce & Almanca\nSon gün: cuma"
        assert n.html_to_text("<script>alert(1)</script><p>Metin</p>") == "Metin"

    def test_text_to_html_escapes(self):
        assert n.text_to_html("İlk satır\nikinci <b>\n\nYeni paragraf") == (
            "<p>İlk satır<br>ikinci &lt;b&gt;</p><p>Yeni paragraf</p>"
        )
        assert n.text_to_html("") == ""

    def test_squeeze_lines(self):
        assert n.squeeze_lines("  a   b \r\n\r\n\r\n\n c \n") == "a b\n\nc"
        assert len(n.squeeze_lines("x" * 100_000)) == n.MAX_DESCRIPTION_CHARS

    def test_unescape_if_escaped_only_touches_fully_escaped_html(self):
        assert n.unescape_if_escaped("&lt;p&gt;Metin&lt;/p&gt;") == "<p>Metin</p>"
        assert n.unescape_if_escaped("<p>a &lt; b</p>") == "<p>a &lt; b</p>"
        assert n.unescape_if_escaped(None) == ""


class TestLocation:
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("İstanbul, Türkiye", Location("TR", "İstanbul")),
            ("Istanbul / Maslak", Location("TR", "İstanbul")),
            ("ISTANBUL", Location("TR", "İstanbul")),
            ("Kadıköy, İstanbul", Location("TR", "İstanbul")),
            ("Izmir / Hybrid", Location("TR", "İzmir")),
            ("Gebze", Location("TR", "Kocaeli")),
            ("Ankara", Location("TR", "Ankara")),
            ("Eskisehir Organize Sanayi, Turkey", Location("TR", "Eskişehir")),
            ("Remote - Turkey", Location("TR", None, True)),
            ("Uzaktan", Location(None, None, True)),
            ("Berlin, Germany", Location("DE", "Berlin")),
            ("Lyon, France", Location("FR", "Lyon")),
            ("San Francisco, CA", Location("US", "San Francisco")),
            ("Austin, TX, United States", Location("US", "Austin")),
            ("New York City (Flatiron)", Location("US", "New York City")),
            ("London", Location("GB", "London")),
            ("UK", Location("GB", None)),
            ("Remote (US only)", Location("US", None, True)),
            ("USA, Canada", Location(None, None)),
            ("EMEA", Location(None, None)),
            ("Europe", Location(None, None)),
            ("CA", Location(None, None)),
            ("Hindistan", Location("IN", None)),
            ("", Location()),
            (None, Location()),
            ("12345", Location()),
        ],
    )
    def test_parse_location(self, raw, expected):
        assert n.parse_location(raw) == expected

    @pytest.mark.parametrize(
        ("value", "code"),
        [("Türkiye", "TR"), ("turkey", "TR"), ("tr", "TR"), ("UK", "GB"), ("Almanya", "DE"),
         ("United States", "US"),
         ("XX", None), ("", None), (None, None), ("Narnia", None)],
    )  # fmt: skip
    def test_country_code(self, value, code):
        assert n.country_code(value) == code

    @pytest.mark.parametrize(
        ("texts", "flags", "expected"),
        [
            (("Remote",), {}, "remote"),
            (("Uzaktan çalışma",), {}, "remote"),
            (("Work from home",), {}, "remote"),
            (("Hibrit, İstanbul",), {}, "hybrid"),
            (("Remote or hybrid",), {}, "hybrid"),
            (("On-site",), {}, "onsite"),
            (("Ofisten",), {}, "onsite"),
            (("İstanbul",), {}, "unknown"),
            ((), {}, "unknown"),
            ((None, ""), {}, "unknown"),
            (("İstanbul",), {"remote": True}, "remote"),
            (("Remote",), {"hybrid": True}, "hybrid"),
            (("Remote",), {"onsite": True}, "onsite"),
            (("İstanbul",), {"remote": False, "hybrid": False}, "onsite"),
            (("Remote-first team",), {"remote": False}, "remote"),
        ],
    )
    def test_workplace_type(self, texts, flags, expected):
        assert n.workplace_type(*texts, **flags) == expected


class TestTrEligible:
    @pytest.mark.parametrize(
        ("country", "workplace", "restrictions", "expected"),
        [
            # Türkiye'deki ilan, çalışma biçimi ne olursa olsun
            ("TR", "onsite", None, "yes"),
            ("TR", "remote", ["Turkey"], "yes"),
            (None, "unknown", ["İstanbul"], "yes"),
            # Dünyaya ya da Türkiye'yi kapsayan bölgeye açık uzaktan ilan
            (None, "remote", ["Worldwide"], "yes"),
            (None, "remote", ["Anywhere"], "yes"),
            (None, "remote", ["Anywhere in the world"], "yes"),
            (None, "remote", ["EMEA"], "yes"),
            (None, "remote", ["Germany", "Türkiye", "Poland"], "yes"),
            (None, "remote", "Europe, Middle East", "yes"),
            # Başka bölgeyle sınırlı uzaktan ilan
            ("US", "remote", ["US only"], "no"),
            (None, "remote", ["United States"], "no"),
            (None, "remote", ["USA", "Canada"], "no"),
            (None, "remote", ["North America"], "no"),
            (None, "remote", ["LATAM"], "no"),
            (None, "remote", ["Anywhere in the US"], "no"),
            (None, "remote", ["Worldwide, must be based in the EU"], "no"),
            ("DE", "remote", [], "no"),
            (None, "remote", ["European Union"], "no"),
            # Karar verilemeyenler
            (None, "remote", ["Europe"], "unknown"),
            (None, "remote", [], "unknown"),
            (None, "remote", None, "unknown"),
            ("DE", "onsite", ["Berlin"], "unknown"),
            ("DE", "hybrid", None, "unknown"),
            (None, "unknown", ["United States"], "unknown"),
        ],
    )
    def test_cases(self, country, workplace, restrictions, expected):
        assert n.tr_eligible(country, workplace, restrictions) == expected


class TestSeniority:
    @pytest.mark.parametrize(
        ("title", "expected"),
        [
            # Yazılım dışı unvanlar da çözülür
            ("Stajyer Avukat", "intern"),
            ("Muhasebe Stajyeri", "intern"),
            ("Werkstudent Personalwesen", "intern"),
            ("Uzman Yardımcısı", "junior"),
            ("Junior Accountant", "junior"),
            ("Yeni Mezun Mühendis", "junior"),
            ("Muhasebe Uzmanı", "mid"),
            ("İnsan Kaynakları Uzmanı", "mid"),
            ("Senior Nurse Practitioner", "senior"),
            ("Kıdemli Siber Güvenlik Uzmanı", "senior"),
            ("Sr. Financial Analyst", "senior"),
            ("Uzman Doktor", "senior"),
            ("Vardiya Amiri", "lead"),
            ("Şantiye Şefi", "lead"),
            ("Takım Lideri", "lead"),
            ("Sorumlu Hemşire", "lead"),
            ("Satış Müdürü", "manager"),
            ("Mağaza Müdürü", "manager"),
            ("Head of Legal", "manager"),
            ("Operations Director", "manager"),
            ("Genel Müdür Yardımcısı", "executive"),
            ("Chief Financial Officer", "executive"),
            ("CFO", "executive"),
            ("VP of Sales", "executive"),
            # Görevin adı olan "yönetici/manager" kademe sayılmaz
            ("Proje Yöneticisi", None),
            ("Product Manager", None),
            ("Müşteri Yöneticisi", None),
            ("Key Account Manager", None),
            ("Sosyal Medya Yöneticisi", None),
            ("Yönetici Asistanı", None),
            ("Executive Assistant", None),
            ("Lead Generation Specialist", None),
            # Kademe belirtmeyen unvanlar
            ("Yoğun Bakım Hemşiresi", None),
            ("Öğretmen", None),
            ("Garson", None),
            ("", None),
            (None, None),
        ],
    )
    def test_from_title(self, title, expected):
        assert n.seniority(title) == expected

    def test_every_result_is_a_known_level(self):
        levels = {level.value for level in Seniority}
        for title in ("CEO", "Müdür", "Şef", "Stajyer", "Kıdemli", "Junior", "Uzman"):
            assert n.seniority(title) in levels

    @pytest.mark.parametrize(
        ("hint", "expected"),
        [
            ("Entry level", "junior"),
            ("mid_senior_level", "senior"),
            ("Mid-level", "mid"),
            (["Any", "Senior"], "senior"),
            ("Director", "manager"),
            ("Internship", "intern"),
            ("experienced", "mid"),
            ("Any", None),
            (None, None),
        ],
    )
    def test_source_hint_is_used_when_title_is_silent(self, hint, expected):
        assert n.seniority("Hemşire", hint) == expected

    def test_title_wins_over_hint(self):
        assert n.seniority("Junior Buyer", "Senior") == "junior"

    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            ("En az 1 yıl deneyim", "junior"),
            ("En az 3 yıllık deneyim sahibi", "mid"),
            ("At least 2 years of relevant experience", "mid"),
            ("8+ years of experience in procurement", "senior"),
            ("5-7 yıl tecrübe", "senior"),
            ("Şirketimiz 30 yıldır faaliyet gösteriyor", None),
            ("99 years of experience", None),
            ("", None),
        ],
    )
    def test_years_of_experience_is_the_last_resort(self, text, expected):
        assert n.seniority("Satın Alma Elemanı", None, text) == expected


class TestEmploymentType:
    @pytest.mark.parametrize(
        ("texts", "expected"),
        [
            (("Full-time",), "full_time"),
            (("full_time",), "full_time"),
            (("FullTime".replace("T", " T"),), "full_time"),
            (("Tam zamanlı",), "full_time"),
            (("Vollzeit",), "full_time"),
            (("Yarı zamanlı kasiyer",), "part_time"),
            (("Part time",), "part_time"),
            (("Sözleşmeli personel",), "contract"),
            (("Contractor",), "contract"),
            (("Stajyer",), "internship"),
            (("Working student",), "internship"),
            (("Freelance çevirmen",), "freelance"),
            (("Freiberufler / selbstständiger",), "freelance"),
            (("Dönemsel işçi",), "temporary"),
            (("Seasonal",), "temporary"),
            ((["Full-Time", None, ""],), "full_time"),
            (("Full-time", "Internship"), "internship"),  # en belirleyici olan seçilir
            (("permanent",), "full_time"),
            (("Hemşire",), None),
            ((None,), None),
            ((), None),
        ],
    )
    def test_cases(self, texts, expected):
        assert n.employment_type(*texts) == expected
        assert expected is None or expected in {kind.value for kind in EmploymentType}


class TestSalary:
    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            ("45.000 - 60.000 TL / ay", Salary(45000, 60000, "TRY", "month")),
            ("₺120.000 yıllık", Salary(120000, None, "TRY", "year")),
            ("40.000 TL aylık", Salary(40000, None, "TRY", "month")),
            ("$50k - $70k", Salary(50000, 70000, "USD", None)),
            ("$175k-$190k", Salary(175000, 190000, "USD", None)),
            ("80-100k EUR", Salary(80000, 100000, "EUR", None)),
            ("€70K – €90K", Salary(70000, 90000, "EUR", None)),
            ("£30,000 per year", Salary(30000, None, "GBP", "year")),
            ("25 €/Stunde", Salary(25, None, "EUR", "hour")),
            ("USD 1.2M annually", Salary(1_200_000, None, "USD", "year")),
            ("1,500.50 USD per day", Salary(1500.5, None, "USD", "day")),
            ("45.000,00 - 60.000,00 TL", Salary(45000, 60000, "TRY", None)),
            ("60000 - 45000 TRY", Salary(45000, 60000, "TRY", None)),
            ("Competitive", Salary()),
            ("12345", Salary()),
            ("We try hard", Salary()),
            ("", Salary()),
            (None, Salary()),
        ],
    )
    def test_parse_salary(self, text, expected):
        assert n.parse_salary(text) == expected

    def test_defaults_fill_missing_currency_and_period(self):
        assert n.parse_salary("50k", currency="EUR", period="annual") == Salary(50000, None, "EUR", "year")
        assert n.parse_salary("50k", currency="USD").currency == "USD"

    @pytest.mark.parametrize(
        ("args", "kwargs", "expected"),
        [
            (
                (60000, 80000),
                {"currency": "TRY", "period": "per-month-salary"},
                Salary(60000, 80000, "TRY", "month"),
            ),
            (
                ("90000", "120000"),
                {"currency": "try", "period": "month"},
                Salary(90000, 120000, "TRY", "month"),
            ),
            ((1, 2), {"currency": "xyz"}, Salary(1, 2, None, None)),
            ((0, 0), {"currency": "USD"}, Salary()),
            ((None, 5000), {}, Salary(None, 5000, None, None)),
            ((9000, 5000), {}, Salary(5000, 9000, None, None)),
            ((True, "çok"), {}, Salary()),
            ((-5, 10**12), {}, Salary()),
            ((15, 20), {"currency": "$", "period": "hourly"}, Salary(15, 20, "USD", "hour")),
        ],
    )
    def test_salary_from_numbers(self, args, kwargs, expected):
        assert n.salary_from_numbers(*args, **kwargs) == expected

    @pytest.mark.parametrize(
        ("value", "expected"),
        [("annual", "year"), ("1 YEAR", "year"), ("Y", "year"), ("aylık", "month"), ("M", "month"),
         ("hourly", "hour"), ("günlük", "day"), ("weekly", None), ("", None), (None, None)],
    )  # fmt: skip
    def test_salary_period(self, value, expected):
        assert n.salary_period(value) == expected
        assert expected is None or expected in {period.value for period in SalaryPeriod}

    @pytest.mark.parametrize(
        ("value", "expected"),
        [("₺", "TRY"), ("TL", "TRY"), ("tl", "TRY"), ("TRY", "TRY"), ("$", "USD"), ("CA$", "CAD"),
         ("EUR", "EUR"),
         ("eur", "EUR"), ("try", None), ("xyz", None), ("", None)],
    )  # fmt: skip
    def test_currency_code(self, value, expected):
        assert n.currency_code(value) == expected


class TestDates:
    @pytest.mark.parametrize(
        ("value", "expected"),
        [
            ("2026-12-01T08:00:00+03:00", datetime(2026, 12, 1, 5, 0, tzinfo=UTC)),
            ("2026-12-01T08:00:00Z", datetime(2026, 12, 1, 8, 0, tzinfo=UTC)),
            ("2026-12-18T17:17:18", datetime(2026, 12, 18, 17, 17, 18, tzinfo=UTC)),
            ("2026-12-20T00:00:00.0000000", datetime(2026, 12, 20, tzinfo=UTC)),
            ("2026-12-05", datetime(2026, 12, 5, tzinfo=UTC)),
            ("2026-12-11 08:00:00 UTC", datetime(2026, 12, 11, 8, 0, tzinfo=UTC)),
            ("Tue, 22 Dec 2026 18:58:07 +0000", datetime(2026, 12, 22, 18, 58, 7, tzinfo=UTC)),
            ("Mon, 21 Dec 2026 07:00:00 GMT", datetime(2026, 12, 21, 7, 0, tzinfo=UTC)),
            ("14/12/2026", datetime(2026, 12, 14, tzinfo=UTC)),
            ("14.12.2026", datetime(2026, 12, 14, tzinfo=UTC)),
            (1798304440, datetime.fromtimestamp(1798304440, tz=UTC)),
            (1796140900000, datetime(2026, 12, 1, 16, 1, 40, tzinfo=UTC)),
            ("1798304440", datetime.fromtimestamp(1798304440, tz=UTC)),
            (
                datetime(2026, 12, 1, 12, 0, tzinfo=timezone(timedelta(hours=3))),
                datetime(2026, 12, 1, 9, 0, tzinfo=UTC),
            ),
        ],
    )
    def test_parse_date(self, value, expected):
        parsed = n.parse_date(value)
        assert parsed == expected
        assert parsed.tzinfo is not None
        assert parsed.utcoffset() == timedelta(0)

    @pytest.mark.parametrize(
        "value",
        [
            None,
            "",
            "   ",
            "not a date",
            "31/02/2026",
            "1999-12-31",
            0,
            -5,
            True,
            False,
            10**18,
            "2099-01-01",
            [],
            {},
        ],
    )
    def test_unparseable_or_absurd_dates_are_none(self, value):
        assert n.parse_date(value) is None

    def test_future_limit_follows_the_clock(self, frozen_time):
        assert n.parse_date("2030-06-01") == datetime(2030, 6, 1, tzinfo=UTC)
        assert n.parse_date("2031-06-01") is None


class TestIdentity:
    def test_dedupe_hash_matches_copies_across_sources(self):
        base = n.dedupe_hash("Örnek Yazılım A.Ş.", "Senior Accountant (m/w/d)", "İstanbul")

        assert base == n.dedupe_hash("ÖRNEK YAZILIM", "senior accountant", "Istanbul")
        assert base == n.dedupe_hash("Ornek Yazilim Ltd. Şti.", "Senior  Accountant", "ISTANBUL")
        assert base != n.dedupe_hash("Örnek Yazılım", "Junior Accountant", "İstanbul")
        assert base != n.dedupe_hash("Başka Şirket", "Senior Accountant", "İstanbul")
        assert base != n.dedupe_hash("Örnek Yazılım", "Senior Accountant", "Ankara")
        assert len(base) == 40

    def test_dedupe_hash_uses_remote_when_there_is_no_city(self):
        remote = n.dedupe_hash("Acme", "Çevirmen", None, "remote")
        assert remote != n.dedupe_hash("Acme", "Çevirmen", None, "onsite")
        assert n.dedupe_hash("Acme", "Çevirmen", "İzmir", "remote") != remote

    @pytest.mark.parametrize(
        ("company", "title"), [("", "Uzman"), ("Acme", ""), (None, None), ("Acme", "(m/w/d)")]
    )
    def test_dedupe_hash_needs_company_and_title(self, company, title):
        assert n.dedupe_hash(company, title, "İstanbul") is None

    def test_normalize_title(self):
        assert n.normalize_title("Senior Accountant (m/w/d)") == "senior accountant"
        assert n.normalize_title("İK UZMANI - Bordro") == "ik uzmani bordro"
        assert n.normalize_title("C++ / C# Geliştirici") == "c++ c# gelistirici"
        assert n.normalize_title(None) == ""

    def test_stable_id(self):
        assert n.stable_id("a", " b ") == n.stable_id("a", "b")
        assert n.stable_id("a", "b") != n.stable_id("ab")
        assert len(n.stable_id("x")) == 24
        assert n.stable_id(None, "x")

    @pytest.mark.parametrize(
        ("url", "expected"),
        [
            ("https://Example.com/job/1?utm_source=x&id=5&trk=abc#frag", "https://example.com/job/1?id=5"),
            ("https://ornek.com/i?UTM_Campaign=a&gclid=b&fbclid=c&gh_src=d", "https://ornek.com/i"),
            ("https://ornek.com/ilan?jk=abc&lever-source=mail", "https://ornek.com/ilan?jk=abc"),
            ("  https://ornek.com/ilan  ", "https://ornek.com/ilan"),
            ("HTTP://ornek.com", "http://ornek.com"),
            ("javascript:alert(1)", ""),
            ("data:text/html,<b>", ""),
            ("/goreli/yol", ""),
            ("https://[bozuk", ""),
            ("", ""),
            (None, ""),
        ],
    )
    def test_strip_tracking(self, url, expected):
        assert n.strip_tracking(url) == expected

    @pytest.mark.parametrize(
        ("value", "expected"),
        [("https://ornek.com/a?b=1", "https://ornek.com/a?b=1"), (" http://ornek.com ", "http://ornek.com"),
         ("ftp://ornek.com", ""), ("javascript:alert(1)", ""), ("ornek.com", ""), (None, ""), (42, ""),
         ("https://ornek.com/" + "a" * 2000, "")],
    )  # fmt: skip
    def test_http_url(self, value, expected):
        assert n.http_url(value) == expected


class TestSkillsAndTags:
    def test_skill_names_cover_many_professions(self):
        """Beceriler `core.skills` sözlüğünden gelir; yalnız yazılım terimleri değil."""
        text = (
            "Aylık kapanış, bordro ve SAP deneyimi. CISSP sertifikası tercih sebebidir. İyi derecede Excel."
        )
        names = n.skill_names("Muhasebe Uzmanı", text)

        assert {"Muhasebe", "SAP", "CISSP", "Microsoft Excel"} <= set(names)
        assert len(names) == len(set(names))

    def test_source_tags_are_canonicalised_and_limited(self):
        names = n.skill_names("", "", tags=["excel", "bilinmeyen-etiket", "EXCEL"])
        assert names == ["Microsoft Excel"]
        assert len(n.skill_names("Python SQL Excel SAP Java", "", limit=2)) == 2
        assert n.skill_names(None, None) == []

    @pytest.mark.parametrize(
        ("values", "expected"),
        [
            (["Finans", " finans ", "FİNANS", "", None, 7, "Hukuk"], ["Finans", "Hukuk"]),
            ("analytics, sql ,reporting,", ["analytics", "sql", "reporting"]),
            (["Accounting &amp; Finance"], ["Accounting & Finance"]),
            (None, []),
            (42, []),
            (["x" * 200], ["x" * 60]),
        ],
    )
    def test_clean_tags(self, values, expected):
        assert n.clean_tags(values) == expected

    def test_clean_tags_limit(self):
        assert len(n.clean_tags([f"etiket {i}" for i in range(100)])) == 30

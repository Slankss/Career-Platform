"""Metin (`core.text`) ve zaman (`core.timeutil`) yardımcıları."""

from __future__ import annotations

import time
from datetime import UTC, date, datetime, timedelta

import pytest

from app.core import text, timeutil


class TestTurkishCase:
    def test_lower_and_upper_handle_dotted_and_dotless_i(self):
        assert text.tr_lower("IŞIK İSTANBUL") == "ışık istanbul"
        assert text.tr_upper("ışık istanbul") == "IŞIK İSTANBUL"
        # Python'un yerleşik dönüşümü Türkçe için yanlıştır; yardımcıların var olma nedeni budur.
        assert "IŞIK".lower() != text.tr_lower("IŞIK")
        assert text.tr_upper("i") == "İ"
        assert text.tr_lower("I") == "ı"

    def test_title(self):
        assert text.tr_title("işçi ıslah") == "İşçi Islah"
        assert text.tr_title("ÇAĞRI merkezi") == "Çağrı Merkezi"

    def test_fold_removes_diacritics_for_search(self):
        assert text.fold("Çağrı Şükrü IĞDIR İzmir ö") == "cagri sukru igdir izmir o"
        assert text.fold("ISPARTA") == text.fold("ısparta") == "isparta"
        assert text.fold(None) == ""

    def test_fold_contains(self):
        assert text.fold_contains("Şirket Yönetimi", "sirket yon")
        assert text.fold_contains("İNSAN KAYNAKLARI", "insan kaynakları")
        assert not text.fold_contains("Muhasebe", "hukuk")
        assert text.fold_contains("her şey", "")

    def test_slugify(self):
        assert text.slugify("Çok Güzel Şirket A.Ş.") == "cok-guzel-sirket-a-s"
        assert text.slugify("  Kıdemli   Hemşire / Yoğun Bakım ") == "kidemli-hemsire-yogun-bakim"
        assert text.slugify("***") == ""

    def test_normalize_ws_and_truncate(self):
        assert text.normalize_ws("  a \n\t b  ") == "a b"
        assert text.normalize_ws(None) == ""
        assert text.truncate("a" * 200, 20) == "a" * 19 + "…"
        assert text.truncate("kısa", 20) == "kısa"


class TestEmail:
    def test_normalize_email(self):
        assert text.normalize_email(" Ali@Example.COM ") == "ali@example.com"
        assert text.normalize_email(None) == ""

    @pytest.mark.parametrize("value", ["a@b.co", "ad.soyad+etiket@sirket.com.tr", "çağrı@örnek.com.tr"])
    def test_valid_addresses(self, value):
        assert text.is_valid_email(value)

    @pytest.mark.parametrize(
        "value",
        ["", None, "a@b", "a b@c.com", "@c.com", "a@", "a@@b.com", "a@b..com", "a@b.com\nBcc: x@y.com"],
    )
    def test_invalid_addresses(self, value):
        assert not text.is_valid_email(value)

    def test_domain_helpers(self):
        assert text.email_domain("Ad <kisi@Acme.com>") == "acme.com"
        assert text.is_free_mail("x@gmail.com")
        assert not text.is_free_mail("x@acme.com")
        assert text.is_noreply("no-reply@acme.com")
        assert not text.is_noreply("ik@acme.com")


class TestCompanyNames:
    @pytest.mark.parametrize(
        ("value", "expected"),
        [
            ("https://www.Acme.com.tr/kariyer?x=1", "acme.com.tr"),
            ("kisi@acme.com", "acme.com"),
            ("acme.com", "acme.com"),
            ("yok", ""),
            (None, ""),
        ],
    )
    def test_extract_domain(self, value, expected):
        assert text.extract_domain(value) == expected

    def test_registrable_domain(self):
        assert text.registrable_domain("jobs.eu.acme.com.tr") == "acme.com.tr"
        assert text.registrable_domain("careers.acme.io") == "acme.io"

    def test_derive_company_name(self):
        assert text.derive_company_name("acme-teknoloji.com.tr") == "Acme Teknoloji"

    def test_normalize_website_rejects_dangerous_schemes(self):
        assert text.normalize_website("acme.com/") == "https://acme.com/"
        assert text.normalize_website("javascript:alert(1)") == ""
        assert text.normalize_website("") == ""

    @pytest.mark.parametrize(
        ("value", "expected"),
        [
            ("Acme Teknoloji A.Ş.", "acme teknoloji"),
            ("ACME  Yazılım Ltd. Şti.", "acme yazilim"),
            ("Acme, Inc.", "acme"),
            ("Acme GmbH", "acme"),
            ("Şişecam", "sisecam"),
            ("  IŞIK   Hastanesi ", "isik hastanesi"),
        ],
    )
    def test_normalize_company_name(self, value, expected):
        assert text.normalize_company_name(value) == expected

    def test_same_company_written_differently_matches(self):
        variants = ["Işık Lojistik A.Ş.", "IŞIK LOJİSTİK AŞ", "ışık lojistik anonim şirketi", "Isik Lojistik"]
        assert len({text.normalize_company_name(name) for name in variants}) == 1

    def test_name_made_only_of_suffix_is_kept(self):
        assert text.normalize_company_name("A.Ş.") != ""

    @pytest.mark.parametrize(
        ("value", "expected"),
        [
            ("ACME Yazılım San. ve Tic. A.Ş.", "acme yazilim"),
            ("acme sanayi ve ticaret anonim sirketi", "acme"),
            ("AS", "as"),
            ("A.Ş.", "a s"),
            (", as", "as"),
            ("Ltd Şti", "ltd"),
            ("co co co", "co"),
            ("acme,ltd", "acme"),
            ("acme ,, ltd , sti", "acme"),
            ("acme b v", "acme"),
            ("acme n v s a", "acme"),
            ("b v", "b v"),
            # Ek sonda değilse ya da yarımsa ayıklanmaz.
            ("acme ltd,", "acme ltd"),
            ("acme a, s", "acme a s"),
            ("acme san ve", "acme san ve"),
            ("acme ve tic", "acme ve"),
            ("Acme Ltd Danışmanlık", "acme ltd danismanlik"),
        ],
    )
    def test_company_suffix_edge_cases(self, value, expected):
        assert text.normalize_company_name(value) == expected

    @pytest.mark.parametrize(
        "value",
        [", " * 20000, "AB " * 20000 + "x", "a s " * 20000, "x" + " ltd sti" * 8000, "ltd " * 20000 + "ve"],
        ids=["commas", "words", "suffix-chain", "long-suffix-tail", "no-match-tail"],
    )
    def test_company_name_normalization_is_not_quadratic(self, value):
        """Uzun bir "Kimden" adı (gelen e-posta) yanıt denetimini saniyelerce tutmamalı."""
        started = time.perf_counter()
        result = text.normalize_company_name(value)
        assert time.perf_counter() - started < 1.0
        assert len(result) <= text.COMPANY_NAME_KEY_MAX

    def test_company_name_key_uses_only_the_leading_part_of_a_very_long_name(self):
        long_name = "Acme " + "Uzun " * 200 + "A.Ş."
        assert text.normalize_company_name(long_name).startswith("acme uzun")
        assert len(text.normalize_company_name(long_name)) <= text.COMPANY_NAME_KEY_MAX

    def test_initials(self):
        assert text.initials("Ayşe Yılmaz") == "AY"
        assert text.initials("ışık") == "I"
        assert text.initials("ilker ince") == "İİ"
        assert text.initials("") == ""


class TestClock:
    def test_utcnow_is_aware_and_freezable(self):
        assert timeutil.utcnow().tzinfo is not None
        moment = datetime(2026, 1, 15, 9, 0, tzinfo=UTC)
        timeutil.freeze(moment)
        try:
            assert timeutil.utcnow() == moment
        finally:
            timeutil.unfreeze()
        assert timeutil.utcnow() != moment

    def test_frozen_time_fixture(self, frozen_time):
        assert timeutil.utcnow() == datetime(2026, 1, 15, 9, 0, tzinfo=UTC)
        frozen_time.tick(90)
        assert timeutil.utcnow() == datetime(2026, 1, 15, 9, 1, 30, tzinfo=UTC)
        frozen_time.tick(timedelta(days=1))
        assert timeutil.utcnow().day == 16
        frozen_time.move_to(datetime(2026, 6, 1, 0, 0, tzinfo=UTC))
        assert frozen_time.now == datetime(2026, 6, 1, 0, 0, tzinfo=UTC)

    def test_ensure_utc(self):
        istanbul = timeutil.to_user_tz(datetime(2026, 1, 15, 9, 0, tzinfo=UTC), "Europe/Istanbul")
        assert istanbul.hour == 12
        assert timeutil.ensure_utc(istanbul) == datetime(2026, 1, 15, 9, 0, tzinfo=UTC)
        # Saf değer UTC sayılır (SQLite'tan okunan eski veriler için).
        assert timeutil.ensure_utc(datetime(2026, 1, 1)) == datetime(2026, 1, 1, tzinfo=UTC)

    def test_timezone_validation(self):
        assert timeutil.is_valid_timezone("Europe/Istanbul")
        assert timeutil.is_valid_timezone("UTC")
        assert not timeutil.is_valid_timezone("Mars/Olympus")
        assert not timeutil.is_valid_timezone("")
        assert not timeutil.is_valid_timezone("../../etc/passwd")

    def test_unknown_timezone_falls_back_instead_of_crashing(self):
        value = timeutil.to_user_tz(datetime(2026, 1, 15, 9, 0, tzinfo=UTC), "Mars/Olympus")
        assert value.utcoffset() == timedelta(hours=3)


class TestDayBounds:
    def test_istanbul_day_is_utc_plus_three(self):
        start, end = timeutil.day_bounds(date(2026, 1, 15), "Europe/Istanbul")
        assert start == datetime(2026, 1, 14, 21, 0, tzinfo=UTC)
        assert end == datetime(2026, 1, 15, 21, 0, tzinfo=UTC)

    def test_utc_day(self):
        start, end = timeutil.day_bounds(date(2026, 1, 15), "UTC")
        assert start == datetime(2026, 1, 15, 0, 0, tzinfo=UTC)
        assert end == datetime(2026, 1, 16, 0, 0, tzinfo=UTC)

    def test_today_differs_between_timezones_late_evening(self, frozen_time):
        """22:30 UTC, İstanbul'da ertesi günün 01:30'udur: günlük sınırlar buna göre hesaplanmalı."""
        frozen_time.move_to(datetime(2026, 1, 15, 22, 30, tzinfo=UTC))
        assert timeutil.local_today("UTC") == date(2026, 1, 15)
        assert timeutil.local_today("Europe/Istanbul") == date(2026, 1, 16)
        start, end = timeutil.day_bounds(tz="Europe/Istanbul")
        assert start == datetime(2026, 1, 15, 21, 0, tzinfo=UTC)
        assert start <= timeutil.utcnow() < end
        utc_start, utc_end = timeutil.day_bounds(tz="UTC")
        assert (utc_start, utc_end) == (
            datetime(2026, 1, 15, 0, 0, tzinfo=UTC),
            datetime(2026, 1, 16, 0, 0, tzinfo=UTC),
        )

    def test_dst_change_day_is_23_hours(self):
        start, end = timeutil.day_bounds(date(2026, 3, 29), "Europe/Berlin")
        assert end - start == timedelta(hours=23)

    def test_month_bounds(self, frozen_time):
        start, end = timeutil.month_bounds(tz="Europe/Istanbul")
        assert start == datetime(2025, 12, 31, 21, 0, tzinfo=UTC)
        assert end == datetime(2026, 1, 31, 21, 0, tzinfo=UTC)
        start, end = timeutil.month_bounds(date(2026, 12, 5), "UTC")
        assert (start, end) == (datetime(2026, 12, 1, tzinfo=UTC), datetime(2027, 1, 1, tzinfo=UTC))

    def test_from_user_tz(self):
        assert timeutil.from_user_tz(datetime(2026, 1, 15, 12, 0), "Europe/Istanbul") == datetime(
            2026, 1, 15, 9, 0, tzinfo=UTC
        )


class TestFormatting:
    MOMENT = datetime(2026, 12, 24, 11, 30, tzinfo=UTC)

    @pytest.mark.parametrize(
        ("fmt", "expected"),
        [
            ("datetime", "24.12.2026 14:30"),
            ("date", "24.12.2026"),
            ("time", "14:30"),
            ("long", "24 Aralık 2026"),
            ("full", "24 Aralık 2026 Perşembe"),
            ("iso", "2026-12-24T14:30:00+03:00"),
        ],
    )
    def test_format_dt_in_istanbul(self, fmt, expected):
        assert timeutil.format_dt(self.MOMENT, "Europe/Istanbul", fmt) == expected

    def test_format_dt_in_utc_and_edge_values(self):
        assert timeutil.format_dt(self.MOMENT, "UTC") == "24.12.2026 11:30"
        assert timeutil.format_dt(None) == ""
        assert timeutil.format_dt(date(2026, 12, 24)) == "24.12.2026"

    def test_date_near_midnight_uses_user_day(self):
        late = datetime(2026, 12, 24, 22, 30, tzinfo=UTC)
        assert timeutil.format_dt(late, "Europe/Istanbul", "date") == "25.12.2026"

    @pytest.mark.parametrize(
        ("delta", "expected"),
        [
            (timedelta(seconds=10), "az önce"),
            (timedelta(minutes=5), "5 dakika önce"),
            (timedelta(hours=3), "3 saat önce"),
            (timedelta(days=1), "dün"),
            (timedelta(days=3), "3 gün önce"),
            (timedelta(days=40), "1 ay önce"),
            (timedelta(days=400), "1 yıl önce"),
            (-timedelta(minutes=5), "5 dakika sonra"),
            (-timedelta(days=2), "2 gün sonra"),
        ],
    )
    def test_reltime(self, frozen_time, delta, expected):
        assert timeutil.reltime(frozen_time.now - delta) == expected

    def test_reltime_of_none(self):
        assert timeutil.reltime(None) == ""

    def test_parse_iso(self):
        assert timeutil.parse_iso("2026-01-15T09:00:00Z") == datetime(2026, 1, 15, 9, 0, tzinfo=UTC)
        assert timeutil.parse_iso("2026-01-15T12:00:00+03:00") == datetime(2026, 1, 15, 9, 0, tzinfo=UTC)
        assert timeutil.parse_iso("2026-01-15") == datetime(2026, 1, 15, tzinfo=UTC)
        assert timeutil.parse_iso("bozuk") is None
        assert timeutil.parse_iso(None) is None

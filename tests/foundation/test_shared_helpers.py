"""Modüllerin ortak kullandığı çekirdek yardımcılar: arama, bildirim, tarih sınırları, form hataları."""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest
from flask import render_template_string
from sqlalchemy import select
from wtforms import DateField, DateTimeLocalField, StringField
from wtforms.validators import Optional

from app.core import notify as notify_module
from app.core import prefs, search, text, timeutil
from app.core.errors import DomainError, NotFoundError
from app.core.forms import BaseForm, SaneDate
from app.core.notify import notify, site_path, wants_notification
from app.extensions import db
from app.models import Company, Notification
from app.web import flashes_domain_errors, form_error
from tests import factories

# --- Arama ----------------------------------------------------------------------------------------


def _found(user, condition) -> list[str]:
    stmt = select(Company.name).where(Company.user_id == user.id, condition).order_by(Company.id)
    return list(db.session.scalars(stmt))


class TestLikePattern:
    def test_wildcards_typed_by_the_user_are_literal(self):
        assert search.like_pattern("a%b_c") == "%a\\%b\\_c%"
        assert search.like_pattern("a\\b") == "%a\\\\b%"
        assert search.like_pattern("ab", prefix=True) == "ab%"
        assert search.like_pattern("") == "%%"

    def test_percent_and_underscore_do_not_match_everything(self, user):
        factories.make_company(user, "Yüzde %50 İndirim")
        factories.make_company(user, "Alt_Çizgi Ltd")
        factories.make_company(user, "Sıradan Şirket")
        assert _found(user, search.text_match(Company.name, "%")) == ["Yüzde %50 İndirim"]
        assert _found(user, search.text_match(Company.name, "_")) == ["Alt_Çizgi Ltd"]
        assert _found(user, search.text_match(Company.name, "%50")) == ["Yüzde %50 İndirim"]


class TestTextMatch:
    @pytest.mark.parametrize(
        ("needle", "expected"),
        [
            ("şirket", ["Şirket Bir", "ŞİRKET İKİ"]),
            ("ŞİRKET", ["Şirket Bir", "ŞİRKET İKİ"]),
            ("istanbul", ["İstanbul Lojistik"]),
            ("İSTANBUL", ["İstanbul Lojistik"]),
            ("ışık", ["IŞIK Holding", "Işık Sağlık"]),
            ("IŞIK", ["IŞIK Holding", "Işık Sağlık"]),
            ("holding", ["IŞIK Holding"]),
            ("yok", []),
        ],
    )
    def test_turkish_case_insensitive(self, user, needle, expected):
        for name in ("Şirket Bir", "ŞİRKET İKİ", "İstanbul Lojistik", "IŞIK Holding", "Işık Sağlık"):
            factories.make_company(user, name)
        assert _found(user, search.text_match(Company.name, needle)) == expected

    def test_plain_ilike_misses_what_text_match_finds(self, user):
        """Yardımcının var olma nedeni: SQLite `LIKE` ASCII dışında büyük/küçük ayırır."""
        factories.make_company(user, "Şirket Bir")
        assert _found(user, Company.name.ilike("%şirket%")) == []
        assert _found(user, search.text_match(Company.name, "şirket")) == ["Şirket Bir"]

    def test_any_text_match_searches_several_columns(self, user):
        factories.make_company(user, "Alfa", city="İzmir")
        factories.make_company(user, "İzmir Tekstil", city="Bursa")
        factories.make_company(user, "Beta", city="Ankara")
        condition = search.any_text_match([Company.name, Company.city], "izmir")
        assert _found(user, condition) == ["Alfa", "İzmir Tekstil"]
        assert _found(user, search.any_text_match([], "izmir")) == []

    def test_case_variants(self):
        assert set(search.case_variants("ışık")) == {"ışık", "IŞIK", "Işık"}


class TestFoldMatch:
    def test_matches_without_diacritics_and_in_any_case(self, user):
        factories.make_company(user, "Şirket Çözüm", city="İSTANBUL")
        factories.make_company(user, "Başka", city="Iğdır")
        assert _found(user, search.fold_match(Company.name, "sirket cozum")) == ["Şirket Çözüm"]
        assert _found(user, search.fold_match(Company.city, "ISTANBUL")) == ["Şirket Çözüm"]
        assert _found(user, search.fold_match(Company.city, "istanbul")) == ["Şirket Çözüm"]
        assert _found(user, search.fold_match(Company.city, "igdir")) == ["Başka"]
        assert _found(user, search.fold_match(Company.city, "ığdır")) == ["Başka"]

    def test_wildcards_are_escaped_and_null_is_safe(self, user):
        factories.make_company(user, "Yüzde %50", city=None)
        factories.make_company(user, "Düz", city=None)
        assert _found(user, search.fold_match(Company.name, "%5")) == ["Yüzde %50"]
        assert _found(user, search.fold_match(Company.city, "x")) == []

    def test_sql_function_equals_python_fold(self, app):
        value = "İSTANBUL Şişli Çağrı IĞDIR"
        assert db.session.scalar(select(db.func.tr_fold(value))) == text.fold(value)
        assert db.session.scalar(select(db.func.tr_fold(None))) == ""


# --- Bildirim -------------------------------------------------------------------------------------


def _notifications(user) -> list[Notification]:
    return list(db.session.scalars(select(Notification).where(Notification.user_id == user.id)))


class TestNotify:
    def test_writes_a_row_without_committing(self, user):
        row = notify(
            user.id, "applications.reply", "Yanıt geldi", body="Deniz Lojistik", url="/applications/1"
        )
        assert row is not None
        assert row in db.session.new
        db.session.commit()
        (saved,) = _notifications(user)
        assert (saved.kind, saved.title, saved.body, saved.url) == (
            "applications.reply",
            "Yanıt geldi",
            "Deniz Lojistik",
            "/applications/1",
        )
        assert saved.read_at is None

    def test_commit_flag(self, user):
        notify(user.id, "reminders.due", "Zamanı geldi", commit=True)
        db.session.rollback()
        assert len(_notifications(user)) == 1

    def test_muted_group_writes_nothing(self, user, other_user):
        prefs.set_pref(user.id, notify_module.MUTED_PREF_KEY, ["jobs", "reminders"])
        assert notify(user.id, "jobs.saved_search", "Yeni ilan") is None
        assert notify(user.id, "reminders.due", "Hatırlatma") is None
        assert notify(user.id, "applications.reply", "Yanıt") is not None
        # Tercih kişiye özeldir: başka kullanıcı aynı türü almaya devam eder.
        assert notify(other_user.id, "jobs.saved_search", "Yeni ilan") is not None
        db.session.commit()
        assert [row.kind for row in _notifications(user)] == ["applications.reply"]
        assert [row.kind for row in _notifications(other_user)] == ["jobs.saved_search"]

    def test_wants_notification_matches_group_prefix_only(self, user):
        prefs.set_pref(user.id, notify_module.MUTED_PREF_KEY, ["jobs"])
        assert not wants_notification(user.id, "jobs")
        assert not wants_notification(user.id, "jobs.alerts")
        assert wants_notification(user.id, "jobsx.alerts")
        assert wants_notification(user.id, "outreach.paused")

    @pytest.mark.parametrize("stored", [None, "jobs", {"jobs": True}, [1, None]])
    def test_malformed_preference_mutes_nothing(self, user, stored):
        prefs.set_pref(user.id, notify_module.MUTED_PREF_KEY, stored)
        assert wants_notification(user.id, "jobs.alerts")

    def test_agrees_with_the_settings_screen(self, user):
        """Ayarlar ekranının yazdığı tercih ile çekirdeğin okuduğu aynı anahtar ve aynı anlamdır."""
        from app.modules.settings import service as settings_service

        assert settings_service.MUTED_NOTIFICATIONS_PREF == notify_module.MUTED_PREF_KEY
        settings_service.set_enabled_notification_groups(user.id, ["applications"])
        for group in settings_service.NOTIFICATION_GROUPS:
            kind = f"{group.key}.ornek"
            assert wants_notification(user.id, kind) == settings_service.wants_notification(user.id, kind)
        assert notify(user.id, "outreach.paused", "Kampanya durdu") is None
        assert notify(user.id, "applications.reply", "Yanıt") is not None

    @pytest.mark.parametrize(
        "url", ["https://kotu.example/x", "//kotu.example", "javascript:alert(1)", "/\\x"]
    )
    def test_only_site_paths_are_kept_as_links(self, user, url):
        row = notify(user.id, "applications.reply", "Yanıt", url=url)
        assert row is not None
        assert row.url is None

    def test_long_title_is_cut_to_the_column_size(self, user):
        row = notify(user.id, "applications.reply", "a" * 500, commit=True)
        assert row is not None
        assert len(row.title) == 200

    def test_site_path_works_outside_a_request(self, app):
        assert site_path("dashboard.index") == "/"
        assert site_path("system.task_detail", run_id=7) == "/system/tasks/7"


# --- Tarih sınırları ------------------------------------------------------------------------------

EXTREME_DAYS = [date.min, date(1, 1, 2), date(9999, 12, 30), date.max]
ZONES = ["Europe/Istanbul", "UTC", "America/Los_Angeles", "Pacific/Kiritimati"]


class TestExtremeDates:
    @pytest.mark.parametrize("day", EXTREME_DAYS)
    @pytest.mark.parametrize("zone", ZONES)
    def test_day_bounds_never_overflow(self, day, zone):
        start, end = timeutil.day_bounds(day, zone)
        assert timeutil.MIN_MOMENT <= start <= end <= timeutil.MAX_MOMENT
        assert start.tzinfo is not None
        assert end.tzinfo is not None

    @pytest.mark.parametrize("zone", ZONES)
    def test_from_user_tz_clamps_at_the_calendar_limits(self, zone):
        low = timeutil.from_user_tz(datetime(1, 1, 1, 0, 0), zone)
        high = timeutil.from_user_tz(datetime(9999, 12, 31, 23, 59), zone)
        assert timeutil.MIN_MOMENT <= low < high <= timeutil.MAX_MOMENT

    @pytest.mark.parametrize("zone", ZONES)
    def test_month_bounds_and_display_never_overflow(self, zone):
        for day in (date.min, date.max):
            start, end = timeutil.month_bounds(day, zone)
            assert timeutil.MIN_MOMENT <= start <= end <= timeutil.MAX_MOMENT
        for moment in (timeutil.MIN_MOMENT, timeutil.MAX_MOMENT):
            assert timeutil.month_bounds(moment, zone)
            assert timeutil.to_user_tz(moment, zone).tzinfo is not None
            assert timeutil.format_dt(moment, zone)
            assert timeutil.reltime(moment, tz=zone)

    def test_ordinary_days_are_unchanged(self):
        start, end = timeutil.day_bounds(date(2026, 1, 15), "Europe/Istanbul")
        assert start == datetime(2026, 1, 14, 21, 0, tzinfo=UTC)
        assert end == datetime(2026, 1, 15, 21, 0, tzinfo=UTC)
        local = datetime(2026, 1, 15, 12, 0)
        assert timeutil.from_user_tz(local, "Europe/Istanbul") == datetime(2026, 1, 15, 9, 0, tzinfo=UTC)

    def test_is_sane_day(self):
        assert timeutil.is_sane_day(date(2026, 1, 15))
        assert timeutil.is_sane_day(datetime(1970, 1, 1, tzinfo=UTC))
        assert timeutil.is_sane_day(date(2200, 12, 31))
        assert not timeutil.is_sane_day(date(1969, 12, 31))
        assert not timeutil.is_sane_day(date(2201, 1, 1))
        assert not timeutil.is_sane_day(date.min)
        assert not timeutil.is_sane_day(date.max)
        assert not timeutil.is_sane_day(None)

    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("2026-01-31", date(2026, 1, 31)),
            ("31.01.2026", date(2026, 1, 31)),
            (" 2026-01-31 ", date(2026, 1, 31)),
            ("0001-01-01", None),
            ("9999-12-31", None),
            ("2026-02-30", None),
            ("dün", None),
            ("", None),
            (None, None),
        ],
    )
    def test_parse_day(self, raw, expected):
        assert timeutil.parse_day(raw) == expected


class _DateForm(BaseForm):
    class Meta(BaseForm.Meta):
        csrf = False

    day = DateField("Tarih", validators=[Optional(), SaneDate()])
    moment = DateTimeLocalField("Zaman", validators=[Optional(), SaneDate()], format="%Y-%m-%dT%H:%M")
    title = StringField("Başlık")


class TestSaneDateValidator:
    def _form(self, app, **data: str) -> _DateForm:
        with app.test_request_context("/", method="POST", data=data):
            form = _DateForm()
            form.validate()
            return form

    def test_accepts_ordinary_and_empty_values(self, app):
        assert self._form(app, day="2026-01-15", moment="2026-01-15T10:30").errors == {}
        assert self._form(app).errors == {}

    @pytest.mark.parametrize("day", ["0001-01-01", "1969-12-31", "2201-01-01", "9999-12-31"])
    def test_rejects_dates_outside_the_sane_range(self, app, day):
        form = self._form(app, day=day, moment=f"{day}T00:00")
        assert form.day.errors == ["Tarih 1970 ile 2200 yılları arasında olmalı."]
        assert form.moment.errors == ["Tarih 1970 ile 2200 yılları arasında olmalı."]

    def test_custom_range_and_message(self, app):
        validator = SaneDate("Bu yıl içinde olmalı.", min_day=date(2026, 1, 1), max_day=date(2026, 12, 31))
        assert validator.message == "Bu yıl içinde olmalı."
        assert (validator.min_day, validator.max_day) == (date(2026, 1, 1), date(2026, 12, 31))


# --- Form gönderiminde kural hatası -----------------------------------------------------------------


@pytest.fixture
def probe(app, client, user, login):
    """Kural hatası fırlatan deneme uçları."""

    @app.post("/_probe/fail")
    def _fail():
        raise DomainError("Bu adla başka bir kayıt var.", code="duplicate", status_code=409)

    @app.post("/_probe/missing")
    def _missing():
        raise NotFoundError("Kayıt bulunamadı.")

    @app.post("/_probe/decorated")
    @flashes_domain_errors("dashboard.index")
    def _decorated():
        raise DomainError("Önce bir posta hesabı ekleyin.", code="no_account")

    @app.post("/_probe/decorated-missing")
    @flashes_domain_errors("dashboard.index")
    def _decorated_missing():
        raise NotFoundError("Kayıt bulunamadı.")

    @app.get("/_probe/page")
    def _page():
        return render_template_string(
            '{% import "components/ui.html" as ui %}{{ ui.toast_region() }}<p>Form sayfası</p>'
        )

    login(client, user)
    return client


class TestFormPostDomainError:
    def test_plain_form_post_returns_to_the_form_page_with_a_flash(self, probe):
        response = probe.post("/_probe/fail", headers={"Referer": "http://localhost/_probe/page?tab=2"})
        assert response.status_code == 303
        assert response.headers["Location"] == "/_probe/page?tab=2"
        page = probe.get("/_probe/page").get_data(as_text=True)
        assert "Bu adla başka bir kayıt var." in page
        assert "Form sayfası" in page

    def test_without_a_known_page_the_error_page_is_kept(self, probe):
        response = probe.post("/_probe/fail")
        assert response.status_code == 409
        assert "Bu adla başka bir kayıt var." in response.get_data(as_text=True)

    def test_next_field_is_used_when_there_is_no_referrer(self, probe):
        response = probe.post("/_probe/fail", data={"next": "/_probe/page"})
        assert (response.status_code, response.headers["Location"]) == (303, "/_probe/page")

    @pytest.mark.parametrize(
        "referrer",
        [
            "https://kotu.example/_probe/page",
            "http://localhost.kotu.example/x",
            "javascript:alert(1)",
            "//kotu",
        ],
    )
    def test_foreign_referrer_is_never_followed(self, probe, referrer):
        response = probe.post("/_probe/fail", headers={"Referer": referrer})
        assert response.status_code == 409
        assert "Location" not in response.headers

    def test_foreign_next_is_never_followed(self, probe):
        response = probe.post("/_probe/fail", data={"next": "https://kotu.example/"})
        assert response.status_code == 409

    def test_json_response_is_unchanged(self, probe):
        response = probe.post(
            "/_probe/fail",
            json={},
            headers={"Referer": "http://localhost/_probe/page", "Accept": "application/json"},
        )
        assert response.status_code == 409
        assert response.get_json() == {
            "ok": False,
            "error": "Bu adla başka bir kayıt var.",
            "code": "duplicate",
        }

    def test_htmx_response_is_unchanged(self, probe):
        response = probe.post(
            "/_probe/fail", headers={"Referer": "http://localhost/_probe/page", "HX-Request": "true"}
        )
        assert response.status_code == 409
        assert response.headers["HX-Retarget"] == "#toast-region"
        assert "Bu adla başka bir kayıt var." in response.get_data(as_text=True)

    def test_not_found_stays_not_found(self, probe):
        """Başkasının kaydı için 404 bildirime çevrilmez (varlık sızdırılmaz, durum kodu korunur)."""
        headers = {"Referer": "http://localhost/_probe/page"}
        assert probe.post("/_probe/missing", headers=headers).status_code == 404
        assert probe.post("/_probe/decorated-missing", headers=headers).status_code == 404

    def test_decorator_falls_back_to_its_default_page(self, probe):
        response = probe.post("/_probe/decorated")
        assert (response.status_code, response.headers["Location"]) == (303, "/")
        with probe.session_transaction() as session:
            assert ("danger", "Önce bir posta hesabı ekleyin.") in session["_flashes"]

    def test_decorator_keeps_json_errors(self, probe):
        response = probe.post("/_probe/decorated", json={}, headers={"Accept": "application/json"})
        assert response.status_code == 400
        assert response.get_json()["code"] == "no_account"


class TestFormErrorHelper:
    def test_field_error_is_attached_and_status_returned(self, app):
        with app.test_request_context("/", method="POST", data={"title": "Deneme"}):
            form = _DateForm()
            assert form.validate()
            status = form_error(form, DomainError("Bu başlık kullanılıyor.", status_code=409), "title")
            assert status == 409
            assert form.title.errors == ["Bu başlık kullanılıyor."]
            assert form.errors == {"title": ["Bu başlık kullanılıyor."]}
            assert form.title.data == "Deneme"

    def test_form_level_errors_collect_on_the_form(self, app):
        with app.test_request_context("/", method="POST", data={}):
            form = _DateForm()
            form.validate()
            assert form_error(form, DomainError("Günlük sınır doldu.")) == 400
            assert form_error(form, DomainError("Alan yok."), "olmayan_alan") == 400
            assert list(form.form_errors) == ["Günlük sınır doldu.", "Alan yok."]
            html = render_template_string(
                '{% import "components/ui.html" as ui %}'
                '{{ ui.alert(form.form_errors|join(" "), tone="danger", role="alert") }}',
                form=form,
            )
        assert "Günlük sınır doldu. Alan yok." in html
        assert 'role="alert"' in html

    def test_fresh_form_has_no_form_level_errors(self, app):
        with app.test_request_context("/"):
            assert not _DateForm().form_errors

    def test_pending_writes_are_rolled_back(self, app, user):
        with app.test_request_context("/", method="POST", data={}):
            form = _DateForm()
            company = Company(user_id=user.id, name="Yarım kalan", name_norm="yarim kalan")
            db.session.add(company)
            form_error(form, DomainError("Olmadı."))
            assert company not in db.session


# --- Şablon süzgeçleri ----------------------------------------------------------------------------


class TestTurkishCapitalize:
    def test_python_helper(self):
        assert text.tr_capitalize("ilan") == "İlan"
        assert text.tr_capitalize("ısı") == "Isı"
        assert text.tr_capitalize("uygun ilan") == "Uygun ilan"
        assert text.tr_capitalize("CV denetimi") == "CV denetimi"
        assert text.tr_capitalize("") == ""
        assert text.tr_capitalize(None) == ""

    def test_filter_and_heatmap_header(self, app):
        days = [{"date": date(2026, 1, 12), "count": 2}, {"date": date(2026, 1, 13), "count": 0}]
        with app.test_request_context("/"):
            assert render_template_string("{{ 'ilan'|tr_capitalize }}") == "İlan"
            html = render_template_string(
                '{% import "components/ui.html" as ui %}{{ ui.heatmap(days, unit="ilan") }}', days=days
            )
            custom = render_template_string(
                '{% import "components/ui.html" as ui %}'
                '{{ ui.heatmap(days, unit="ilan", header="Yeni ilan") }}',
                days=days,
            )
        assert '<th scope="col" class="num">İlan</th>' in html
        assert "Ilan" not in html
        assert '<th scope="col" class="num">Yeni ilan</th>' in custom

    def test_no_template_uses_the_builtin_capitalize_filter(self, app):
        """Jinja `capitalize` / `title` "ilan"ı "Ilan" yapar; `tr_capitalize` / `tr_title` kullanılır."""
        import re
        from pathlib import Path

        bad = re.compile(r"\|\s*(capitalize|title)\b")
        offenders = [
            f"{path.relative_to(app.root_path)}:{number}"
            for path in sorted(Path(app.root_path).rglob("templates/**/*.html"))
            for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1)
            if bad.search(line)
        ]
        assert offenders == []


class TestPublishButtonConfirm:
    def test_default_and_custom_confirm_message(self, app, client, user, login):
        company = factories.make_company(user, "Deniz Lojistik")

        @app.get("/_probe/publish")
        def _publish():
            return render_template_string(
                '{% import "components/ui.html" as ui %}'
                '<div id="a">{{ ui.publish_button("company", company) }}</div>'
                '<div id="b">{{ ui.publish_button("company", company, confirm_message=message) }}</div>',
                company=company,
                message='Şirket ve 4 e-posta adresi "herkese" görünecek.',
            )

        login(client, user)
        html = client.get("/_probe/publish").get_data(as_text=True)
        first, second = html.split('<div id="b">')
        assert "Özel notlarınız ve iletişim geçmişiniz paylaşılmaz." in first
        assert "Şirket ve 4 e-posta adresi &#34;herkese&#34; görünecek." in second
        assert "Özel notlarınız ve iletişim geçmişiniz paylaşılmaz." not in second
        assert 'name="confirm_message"' in second
        assert 'name="confirm_message"' not in first

"""Hatırlatmalar uçları: duman testleri, kiracı yalıtımı, formlar, takvim beslemesi ve durum çubuğu."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from icalendar import Calendar

from app.core.enums import ReminderKind
from app.extensions import db
from app.models.reminder import Reminder
from app.modules.reminders import service, status_item
from tests import factories


@pytest.fixture
def mine(user, frozen_time):
    return factories.make_reminder(
        user, title="Referans mektubunu iste", due_at=frozen_time.now + timedelta(hours=2)
    )


@pytest.fixture
def theirs(other_user, frozen_time):
    return factories.make_reminder(
        other_user, title="Gizli hatırlatma", due_at=frozen_time.now + timedelta(hours=2)
    )


def form_data(**overrides) -> dict[str, str]:
    data = {
        "title": "İK'yı ara",
        "due_at": "2026-01-20T14:30",
        "application_id": "",
        "company_name": "",
        "note": "",
    }
    data.update(overrides)
    return data


# --- Duman testleri -------------------------------------------------------------------------------


class TestPages:
    def test_index_empty_state(self, client, user, login):
        login(client, user)
        response = client.get("/reminders/")
        assert response.status_code == 200
        assert "Bekleyen hatırlatma yok" in response.get_data(as_text=True)

    def test_index_groups_and_hides_other_users(self, client, user, login, mine, theirs, frozen_time):
        now = frozen_time.now
        factories.make_reminder(user, title="Gecikmiş iş", due_at=now - timedelta(days=2))
        factories.make_reminder(user, title="Gelecek ay", due_at=now + timedelta(days=40))
        factories.make_reminder(user, title="Bitmiş iş", due_at=now - timedelta(days=1), done_at=now)
        login(client, user)
        html = client.get("/reminders/").get_data(as_text=True)
        for text in (
            "Gecikmiş",
            "Bugün",
            "Sonra",
            "Tamamlandı",
            "Referans mektubunu iste",
            "Gecikmiş iş",
            "Bitmiş iş",
        ):
            assert text in html
        assert "Gizli hatırlatma" not in html
        assert html.index("Gecikmiş iş") < html.index("Referans mektubunu iste") < html.index("Gelecek ay")
        # Her açık satırda tamamla ve ertele eylemleri bulunur.
        assert f"/reminders/{mine.id}/complete" in html
        assert f"/reminders/{mine.id}/snooze" in html

    def test_index_search_and_kind_filter(self, client, user, login, mine):
        factories.make_reminder(user, title="Mülakata hazırlan", kind=ReminderKind.INTERVIEW)
        login(client, user)
        html = client.get("/reminders/?q=REFERANS").get_data(as_text=True)
        assert "Referans mektubunu iste" in html
        assert "Mülakata hazırlan" not in html
        html = client.get("/reminders/?kind=interview").get_data(as_text=True)
        assert "Mülakata hazırlan" in html
        assert "Referans mektubunu iste" not in html
        assert "Aramaya uyan hatırlatma yok" in client.get("/reminders/?q=bulunmaz").get_data(as_text=True)

    def test_index_is_paginated(self, client, user, login, frozen_time):
        for number in range(55):
            factories.make_reminder(
                user,
                title=f"Hatırlatma {number:02d}",
                due_at=frozen_time.now + timedelta(days=30, minutes=number),
            )
        login(client, user)
        html = client.get("/reminders/").get_data(as_text=True)
        assert "Hatırlatma 00" in html
        assert "Hatırlatma 54" not in html
        assert "Hatırlatma 54" in client.get("/reminders/?page=2").get_data(as_text=True)

    def test_done_page(self, client, user, other_user, login, frozen_time):
        factories.make_reminder(user, title="Bitmiş iş", done_at=frozen_time.now)
        factories.make_reminder(user, title="Açık iş")
        factories.make_reminder(other_user, title="Yabancı bitmiş", done_at=frozen_time.now)
        login(client, user)
        response = client.get("/reminders/done")
        html = response.get_data(as_text=True)
        assert response.status_code == 200
        assert "Bitmiş iş" in html
        assert "Açık iş" not in html
        assert "Yabancı bitmiş" not in html

    def test_done_page_empty(self, client, user, login):
        login(client, user)
        assert "Henüz tamamlanan hatırlatma yok" in client.get("/reminders/done").get_data(as_text=True)

    def test_new_form_defaults_to_tomorrow_morning(self, client, user, login, frozen_time):
        login(client, user)
        response = client.get("/reminders/new")
        html = response.get_data(as_text=True)
        assert response.status_code == 200
        assert "Yeni hatırlatma" in html
        assert 'value="2026-01-16T09:00"' in html

    def test_new_form_prefilled_from_application(self, client, user, login):
        company = factories.make_company(user, "Kuzey Sigorta")
        application = factories.make_application(user, "Hasar uzmanı", company_id=company.id)
        login(client, user)
        html = client.get(f"/reminders/new?application_id={application.id}").get_data(as_text=True)
        assert f'<option selected value="{application.id}">' in html
        assert 'value="Kuzey Sigorta"' in html

    def test_edit_form(self, client, user, login, mine):
        login(client, user)
        response = client.get(f"/reminders/{mine.id}/edit")
        html = response.get_data(as_text=True)
        assert response.status_code == 200
        assert "Referans mektubunu iste" in html
        # 11:00 UTC, İstanbul'da 14:00 olarak düzenlenir.
        assert 'value="2026-01-15T14:00"' in html

    def test_calendar_page_shows_feed_url(self, client, user, login):
        login(client, user)
        response = client.get("/reminders/calendar")
        html = response.get_data(as_text=True)
        assert response.status_code == 200
        assert f"/reminders/feed/{user.ics_token}.ics" in html
        assert "Bağlantıyı yenile" in html

    @pytest.mark.parametrize(
        "path", ["/reminders/", "/reminders/done", "/reminders/new", "/reminders/calendar"]
    )
    def test_pages_require_login(self, client, path):
        response = client.get(path)
        assert response.status_code == 302
        assert "/login" in response.headers["Location"]


# --- Kiracı yalıtımı ------------------------------------------------------------------------------


class TestTenantIsolation:
    def test_edit_page_is_404(self, client, user, login, theirs):
        login(client, user)
        assert client.get(f"/reminders/{theirs.id}/edit").status_code == 404
        assert client.post(f"/reminders/{theirs.id}/edit", data=form_data(title="Çalındı")).status_code == 404

    @pytest.mark.parametrize(
        ("action", "data"),
        [("complete", {}), ("reopen", {}), ("snooze", {"preset": "tomorrow"}), ("delete", {})],
    )
    def test_actions_are_404_and_change_nothing(self, client, user, login, theirs, action, data):
        original_due = theirs.due_at
        login(client, user)
        assert client.post(f"/reminders/{theirs.id}/{action}", data=data).status_code == 404
        db.session.expire_all()
        reminder = db.session.get(Reminder, theirs.id)
        assert reminder is not None
        assert (reminder.title, reminder.done_at, reminder.due_at) == ("Gizli hatırlatma", None, original_due)

    def test_missing_reminder_is_404(self, client, user, login):
        login(client, user)
        assert client.get("/reminders/999999/edit").status_code == 404
        assert client.post("/reminders/999999/complete").status_code == 404

    def test_cannot_prefill_from_foreign_records(self, client, user, other_user, login):
        application = factories.make_application(other_user, "Gizli başvuru")
        company = factories.make_company(other_user, "Gizli Kurum")
        login(client, user)
        assert client.get(f"/reminders/new?application_id={application.id}").status_code == 404
        assert client.get(f"/reminders/new?company_id={company.id}").status_code == 404

    def test_cannot_link_foreign_application_or_company(self, client, user, other_user, login, mine):
        application = factories.make_application(other_user, "Gizli başvuru")
        factories.make_company(other_user, "Gizli Kurum")
        login(client, user)
        # Başkasının başvurusu seçeneklerde yoktur: form doğrulaması reddeder.
        response = client.post("/reminders/new", data=form_data(application_id=str(application.id)))
        assert response.status_code == 400
        response = client.post(
            f"/reminders/{mine.id}/edit", data=form_data(application_id=str(application.id))
        )
        assert response.status_code == 400
        # Başkasının şirket adı "kayıtlı değil" sayılır; varlığı sızdırılmaz.
        response = client.post("/reminders/new", data=form_data(company_name="Gizli Kurum"))
        assert response.status_code == 400
        assert "Bu adla kayıtlı bir şirket yok." in response.get_data(as_text=True)
        assert db.session.query(Reminder).filter_by(user_id=user.id).count() == 1
        assert "Gizli başvuru" not in client.get("/reminders/new").get_data(as_text=True)

    def test_feed_contains_only_token_owners_rows(self, client, user, mine, theirs):
        body = client.get(f"/reminders/feed/{user.ics_token}.ics").get_data(as_text=True)
        assert "Referans mektubunu iste" in body
        assert "Gizli" not in body


# --- Formlar ve eylemler --------------------------------------------------------------------------


class TestCreateAndEdit:
    def test_create_converts_local_time_to_utc(self, client, user, login):
        company = factories.make_company(user, "Kuzey Sigorta")
        application = factories.make_application(user, "Hasar uzmanı")
        login(client, user)
        data = form_data(application_id=str(application.id), company_name="kuzey sigorta", note="Dahili 42")
        response = client.post("/reminders/new", data=data)
        assert response.status_code == 302
        assert response.headers["Location"].endswith("/reminders/")
        reminder = db.session.query(Reminder).one()
        assert reminder.user_id == user.id
        assert reminder.title == "İK'yı ara"
        assert reminder.due_at == datetime(2026, 1, 20, 11, 30, tzinfo=UTC)  # İstanbul 14:30
        assert (reminder.application_id, reminder.company_id, reminder.note) == (
            application.id,
            company.id,
            "Dahili 42",
        )
        assert (reminder.kind, reminder.auto) == (ReminderKind.CUSTOM, False)

    def test_create_returns_to_safe_next_only(self, client, user, login):
        application = factories.make_application(user)
        login(client, user)
        target = f"/applications/{application.id}"
        response = client.post(f"/reminders/new?next={target}", data=form_data())
        assert response.headers["Location"].endswith(target)
        response = client.post("/reminders/new?next=https://kotu.example/", data=form_data())
        assert response.headers["Location"].endswith("/reminders/")

    @pytest.mark.parametrize(
        "overrides", [{"title": "   "}, {"due_at": ""}, {"due_at": "yarın"}, {"title": "x" * 301}]
    )
    def test_invalid_form_is_400_and_saves_nothing(self, client, user, login, overrides):
        login(client, user)
        response = client.post("/reminders/new", data=form_data(**overrides))
        assert response.status_code == 400
        assert db.session.query(Reminder).count() == 0

    def test_edit(self, client, user, login, mine):
        login(client, user)
        response = client.post(
            f"/reminders/{mine.id}/edit", data=form_data(title="Yeni başlık", note="Güncel")
        )
        assert response.status_code == 302
        db.session.expire_all()
        reminder = db.session.get(Reminder, mine.id)
        assert (reminder.title, reminder.note) == ("Yeni başlık", "Güncel")
        assert reminder.due_at == datetime(2026, 1, 20, 11, 30, tzinfo=UTC)


class TestActions:
    def test_complete_and_reopen(self, client, user, login, mine):
        login(client, user)
        response = client.post(f"/reminders/{mine.id}/complete")
        assert response.status_code == 302
        db.session.expire_all()
        assert db.session.get(Reminder, mine.id).done_at is not None
        client.post(f"/reminders/{mine.id}/reopen")
        db.session.expire_all()
        assert db.session.get(Reminder, mine.id).done_at is None

    def test_actions_return_to_safe_next(self, client, user, login, mine):
        login(client, user)
        response = client.post(f"/reminders/{mine.id}/complete", data={"next": "/applications/"})
        assert response.headers["Location"].endswith("/applications/")
        response = client.post(f"/reminders/{mine.id}/reopen", data={"next": "//kotu.example/x"})
        assert response.headers["Location"].endswith("/reminders/")

    def test_snooze(self, client, user, login, mine):
        login(client, user)
        response = client.post(f"/reminders/{mine.id}/snooze", data={"preset": "3d"}, follow_redirects=True)
        assert "Hatırlatma ertelendi" in response.get_data(as_text=True)
        db.session.expire_all()
        assert db.session.get(Reminder, mine.id).due_at == datetime(2026, 1, 18, 6, 0, tzinfo=UTC)

    def test_snooze_with_unknown_preset_changes_nothing(self, client, user, login, mine):
        original = mine.due_at
        login(client, user)
        # Düz form gönderimi: çıplak hata sayfası yerine bildirimle listeye dönülür.
        response = client.post(f"/reminders/{mine.id}/snooze", data={"preset": "sonsuz"})
        assert response.status_code == 303
        assert response.headers["Location"].endswith("/reminders/")
        assert "Bilinmeyen erteleme seçeneği." in client.get("/reminders/").get_data(as_text=True)
        # JSON isteği aynı kural hatasını durum koduyla alır.
        api = client.post(f"/reminders/{mine.id}/snooze", json={"preset": "sonsuz"})
        assert (api.status_code, api.get_json()["code"]) == (400, "snooze_preset")
        db.session.expire_all()
        assert db.session.get(Reminder, mine.id).due_at == original

    def test_delete(self, client, user, login, mine):
        login(client, user)
        assert client.post(f"/reminders/{mine.id}/delete").status_code == 302
        assert db.session.query(Reminder).count() == 0

    @pytest.mark.parametrize("action", ["complete", "reopen", "snooze", "delete", "edit"])
    def test_state_changes_reject_get_or_need_login(self, client, user, login, mine, action):
        assert client.post(f"/reminders/{mine.id}/{action}").status_code == 302  # oturum yok: girişe
        assert db.session.query(Reminder).one().done_at is None
        if action != "edit":
            login(client, user)
            assert client.get(f"/reminders/{mine.id}/{action}").status_code == 405

    def test_csrf_is_enforced(self, app, user, login, mine):
        app.config["WTF_CSRF_ENABLED"] = True
        client = app.test_client()
        login(client, user)
        assert client.post(f"/reminders/{mine.id}/delete").status_code == 400
        assert client.post("/reminders/calendar/regenerate").status_code == 400
        assert db.session.query(Reminder).count() == 1


# --- Takvim beslemesi -----------------------------------------------------------------------------


class TestFeed:
    def test_feed_is_public_with_valid_token(self, client, user, mine):
        response = client.get(f"/reminders/feed/{user.ics_token}.ics")
        assert response.status_code == 200
        assert response.mimetype == "text/calendar"
        assert "private" in response.headers["Cache-Control"]
        assert response.headers["X-Robots-Tag"] == "noindex"
        calendar = Calendar.from_ical(response.data)
        assert [str(event["summary"]) for event in calendar.walk("VEVENT")] == ["Referans mektubunu iste"]

    @pytest.mark.parametrize("token", ["yanlis", "a" * 43, "..%2f..%2fetc", ""])
    def test_bad_token_is_404(self, client, user, mine, token):
        response = client.get(f"/reminders/feed/{token}.ics")
        assert response.status_code == 404
        assert b"Referans" not in response.data

    def test_regenerate_invalidates_old_url(self, client, user, login, mine):
        old = user.ics_token
        login(client, user)
        response = client.post("/reminders/calendar/regenerate")
        assert response.status_code == 302
        db.session.refresh(user)
        assert user.ics_token != old
        anonymous = client.application.test_client()
        assert anonymous.get(f"/reminders/feed/{old}.ics").status_code == 404
        assert anonymous.get(f"/reminders/feed/{user.ics_token}.ics").status_code == 200

    def test_regenerate_only_affects_own_token(self, client, user, other_user, login):
        other_token = other_user.ics_token
        login(client, user)
        client.post("/reminders/calendar/regenerate")
        db.session.refresh(other_user)
        assert other_user.ics_token == other_token

    def test_regenerate_requires_login(self, client, user):
        old = user.ics_token
        assert client.post("/reminders/calendar/regenerate").status_code == 302
        db.session.refresh(user)
        assert user.ics_token == old


# --- Durum çubuğu ve gezinme ----------------------------------------------------------------------


class TestStatusAndNavigation:
    def test_status_item_counts(self, app, user, other_user, frozen_time):
        now = frozen_time.now
        with app.test_request_context():
            assert status_item(user.id) is None
            factories.make_reminder(user, due_at=now + timedelta(hours=1))
            factories.make_reminder(other_user, due_at=now - timedelta(days=1))
            item = status_item(user.id)
            assert (item.value, item.tone, item.url) == ("1 bugün", "syn-cyan", "/reminders/")
            factories.make_reminder(user, due_at=now - timedelta(days=1))
            factories.make_reminder(user, due_at=now - timedelta(days=2))
            item = status_item(user.id)
            assert (item.value, item.tone) == ("2 gecikmiş · 1 bugün", "syn-orange")

    def test_status_provider_is_registered(self, app):
        from app.core import nav

        assert any(
            provider.key == "reminders.due" and provider.fn is status_item
            for provider in nav.status_providers()
        )

    def test_navigation_and_commands_are_registered(self, app):
        from app.core import nav

        with app.test_request_context():
            endpoints = {command.endpoint for command in nav.commands()}
        assert {"reminders.index", "reminders.new", "reminders.calendar"} <= endpoints

    def test_upcoming_is_available_to_other_modules(self, user, frozen_time):
        factories.make_reminder(user, title="Sonraki", due_at=frozen_time.now + timedelta(days=2))
        factories.make_reminder(user, title="Önceki", due_at=frozen_time.now + timedelta(days=1))
        assert [r.title for r in service.upcoming(user.id, 1)] == ["Önceki"]

"""Pano: savunmalı çağrı, başlangıç adımları, bugün, kutular, öneriler, bildirimler, etkinlik, yalıtım."""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import select

from app.core import prefs
from app.core.errors import DomainError
from app.core.timeutil import utcnow
from app.extensions import db
from app.models.system import Notification
from app.modules import dashboard
from app.modules.dashboard import service, suggestions
from tests import factories

WIDGETS = ("pipeline", "jobs", "outreach", "interviews", "skill_gap", "activity")


@pytest.fixture
def ctx(app):
    """Servisler adres üretir (`url_for`); istek bağlamı dışında çağrılırken gerekir."""
    with app.test_request_context():
        yield


# --- Savunmalı çağrı --------------------------------------------------------------------------------


class TestGuardedCalls:
    def test_missing_module_and_function(self, app):
        assert service.call_module("yok_boyle_modul.service", "summary", 1).reason == "missing"
        assert service.call_module("applications.service", "yok_boyle_islev", 1).reason == "missing"

    def test_not_implemented_and_error(self, app, monkeypatch):
        from app.modules.applications import service as applications

        def not_ready(*_args, **_kwargs):
            raise NotImplementedError

        def broken(*_args, **_kwargs):
            raise RuntimeError("patladı")

        monkeypatch.setattr(applications, "summary", not_ready)
        outcome = service.call_module("applications.service", "summary", 1)
        assert (outcome.ok, outcome.reason) == (False, "not_implemented")
        monkeypatch.setattr(applications, "summary", broken)
        outcome = service.call_module("applications.service", "summary", 1)
        assert (outcome.ok, outcome.reason) == (False, "error")

    def test_success(self, app, user):
        outcome = service.call_module("applications.service", "summary", user.id)
        assert outcome.ok
        assert outcome.value["total"] == 0

    def test_broken_summaries_fall_back_and_page_survives(self, client, user, login, monkeypatch):
        from app.modules.applications import service as applications
        from app.modules.interviews import service as interviews
        from app.modules.jobs import service as jobs
        from app.modules.outreach import service as outreach
        from app.modules.reminders import service as reminders

        def broken(*_args, **_kwargs):
            raise RuntimeError("patladı")

        for module in (applications, interviews, jobs, outreach):
            monkeypatch.setattr(module, "summary", broken)
        monkeypatch.setattr(reminders, "upcoming", broken)
        factories.make_application(user, "Muhasebe uzmanı", stage="applied")
        factories.make_reminder(user, title="Yedek sorgudan gelen", due_at=utcnow() - timedelta(hours=1))
        login(client, user)
        response = client.get("/")
        assert response.status_code == 200
        assert "Yedek sorgudan gelen" in response.get_data(as_text=True)
        for name in WIDGETS:
            assert client.get(f"/widgets/{name}", headers={"HX-Request": "true"}).status_code == 200, name
        html = client.get("/widgets/pipeline", headers={"HX-Request": "true"}).get_data(as_text=True)
        assert "Aktif başvuru" in html

    def test_widget_that_crashes_shows_calm_state(self, client, user, login, monkeypatch):
        def broken(*_args, **_kwargs):
            raise RuntimeError("patladı")

        monkeypatch.setitem(service.WIDGETS, "outreach", ("E-posta gönderimi", broken, False))
        login(client, user)
        response = client.get("/widgets/outreach", headers={"HX-Request": "true"})
        assert response.status_code == 200
        assert "şu an gösterilemiyor" in response.get_data(as_text=True)


# --- Genel bakış ------------------------------------------------------------------------------------


class TestIndex:
    def test_new_user_sees_onboarding(self, client, user, login):
        login(client, user)
        response = client.get("/")
        html = response.get_data(as_text=True)
        assert response.status_code == 200
        assert "Başlangıç adımları" in html
        assert "4 adımdan 0 tamamlandı" in html
        assert "Kariyer profilini doldur" in html
        assert "Bugün için bekleyen iş yok" in html
        for name in WIDGETS:
            assert f'hx-get="/widgets/{name}"' in html

    def test_requires_login(self, client):
        assert client.get("/").status_code in (302, 401)
        assert client.get("/widgets/pipeline").status_code in (302, 401)
        assert client.get("/notifications").status_code in (302, 401)
        assert client.get("/activity").status_code in (302, 401)

    def test_onboarding_progress_and_hide(self, client, user, login, ctx):
        factories.make_career_profile(user)
        factories.make_resume(user)
        state = service.onboarding(user.id)
        assert [step.done for step in state.steps] == [True, True, False, False]
        assert state.done_count == 2
        assert state.visible
        login(client, user)
        assert client.post("/onboarding/hide").status_code == 302
        assert not service.onboarding(user.id).visible
        html = client.get("/").get_data(as_text=True)
        assert "4 adımdan" not in html
        assert "Başlangıç adımlarını yeniden göster" in html
        client.post("/onboarding/show")
        assert service.onboarding(user.id).visible

    def test_onboarding_completes(self, user, ctx):
        factories.make_career_profile(user)
        factories.make_resume(user)
        factories.make_mail_account(user)
        factories.make_application(user)
        state = service.onboarding(user.id)
        assert state.complete
        assert not state.visible

    def test_onboarding_is_per_user(self, user, other_user, ctx):
        factories.make_resume(other_user)
        factories.make_application(other_user)
        assert service.onboarding(user.id).done_count == 0


class TestToday:
    def test_collects_due_items(self, user, other_user, frozen_time, ctx):
        now = frozen_time.now
        factories.make_reminder(user, title="Geciken hatırlatma", due_at=now - timedelta(hours=3))
        factories.make_reminder(user, title="Gelecek ay", due_at=now + timedelta(days=30))
        factories.make_reminder(user, title="Bitmiş", due_at=now - timedelta(hours=1), done_at=now)
        factories.make_reminder(other_user, title="Başkasının", due_at=now - timedelta(hours=1))
        application = factories.make_application(
            user,
            "Satın alma uzmanı",
            next_action="Referansları gönder",
            next_action_at=now - timedelta(hours=2),
        )
        factories.make_interview(application, scheduled_at=now + timedelta(days=2))
        factories.make_interview(application, scheduled_at=now + timedelta(days=20))
        theirs = factories.make_application(
            other_user, "Gizli başvuru", next_action="Gizli adım", next_action_at=now - timedelta(hours=2)
        )
        factories.make_interview(theirs, scheduled_at=now + timedelta(days=1))
        factories.make_outreach_message(
            user, replied_at=now - timedelta(hours=5), reply_subject="Re: Başvurunuz"
        )
        factories.make_outreach_message(user, replied_at=now - timedelta(days=10), reply_subject="Eski yanıt")
        factories.make_outreach_message(
            other_user, replied_at=now - timedelta(hours=1), reply_subject="Gizli yanıt"
        )

        view = service.today(user.id, "Europe/Istanbul")

        assert [item.title for item in view.reminders] == ["Geciken hatırlatma"]
        assert view.reminders[0].overdue
        assert [item.title for item in view.interviews] == ["Satın alma uzmanı"]
        assert [item.title for item in view.replies] == ["Re: Başvurunuz"]
        assert [item.title for item in view.actions] == ["Referansları gönder"]
        assert view.total == 4
        assert view.reminders_available

    def test_closed_and_archived_applications_have_no_actions(self, user, frozen_time, ctx):
        now = frozen_time.now
        factories.make_application(
            user, stage="rejected", next_action="x", next_action_at=now - timedelta(hours=1)
        )
        factories.make_application(
            user, archived_at=now, next_action="y", next_action_at=now - timedelta(hours=1)
        )
        assert service.today(user.id).actions == []

    def test_page_lists_items(self, client, user, login, frozen_time):
        factories.make_reminder(user, title="İK'yı ara", due_at=frozen_time.now - timedelta(hours=1))
        login(client, user)
        html = client.get("/").get_data(as_text=True)
        assert "İK&#39;yı ara" in html or "İK'yı ara" in html
        assert "Gecikti" in html


# --- Kutular ----------------------------------------------------------------------------------------


class TestWidgets:
    @pytest.mark.parametrize("name", WIDGETS)
    def test_fragment_and_full_page(self, client, user, login, name):
        login(client, user)
        fragment = client.get(f"/widgets/{name}", headers={"HX-Request": "true"})
        assert fragment.status_code == 200
        assert "<html" not in fragment.get_data(as_text=True)
        assert f'id="widget-{name}"' in fragment.get_data(as_text=True)
        page = client.get(f"/widgets/{name}")
        assert page.status_code == 200
        assert "<html" in page.get_data(as_text=True)

    def test_unknown_widget_is_404(self, client, user, login):
        login(client, user)
        assert client.get("/widgets/yok").status_code == 404

    def test_pipeline_counts_only_own_applications(self, client, user, other_user, login, ctx):
        for stage in ("applied", "applied", "interview", "offer", "rejected"):
            factories.make_application(user, stage=stage)
        factories.make_application(other_user, stage="offer")
        data = service.pipeline_widget(user.id)
        assert data["total"] == 5
        assert data["active"] == 4
        assert data["counts"]["applied"] == 2
        assert [(row["stage"], row["value"]) for row in data["funnel"]] == [
            ("applied", 4),
            ("screening", 2),
            ("interview", 2),
            ("offer", 1),
        ]
        login(client, user)
        html = client.get("/widgets/pipeline", headers={"HX-Request": "true"}).get_data(as_text=True)
        assert "Aktif başvuru" in html
        assert "Dönüşüm" in html

    def test_pipeline_fallback_matches_module_summary(self, user, ctx, monkeypatch):
        from app.modules.applications import service as applications

        factories.make_application(user, stage="applied")
        factories.make_application(user, stage="accepted")
        primary = service.pipeline_widget(user.id)
        monkeypatch.setattr(applications, "summary", None)
        fallback = service.pipeline_widget(user.id)
        assert fallback["source"] == "fallback"
        assert (fallback["total"], fallback["active"]) == (primary["total"], primary["active"]) == (2, 1)
        assert fallback["counts"]["applied"] == primary["counts"]["applied"] == 1

    def test_funnel_rows(self):
        rows = service.funnel_rows({"saved": 5, "applied": 3, "interview": 1, "rejected": 7})
        assert [row["value"] for row in rows] == [4, 1, 1, 0]

    def test_jobs_widget_needs_profile(self, client, user, login):
        login(client, user)
        html = client.get("/widgets/jobs", headers={"HX-Request": "true"}).get_data(as_text=True)
        assert "Öneriler için profil gerekli" in html

    def test_jobs_widget_lists_matching_jobs(self, client, user, login):
        factories.make_career_profile(user, target_titles=["Muhasebe uzmanı"], skills=["Muhasebe"])
        factories.make_job(title="Muhasebe uzmanı", company_name="Deniz Lojistik")
        login(client, user)
        html = client.get("/widgets/jobs", headers={"HX-Request": "true"}).get_data(as_text=True)
        assert "Muhasebe uzmanı" in html
        assert "Deniz Lojistik" in html

    def test_outreach_widget_states(self, client, user, other_user, login, frozen_time):
        factories.make_outreach_message(other_user, sent_at=frozen_time.now, replied_at=frozen_time.now)
        login(client, user)
        html = client.get("/widgets/outreach", headers={"HX-Request": "true"}).get_data(as_text=True)
        assert "E-posta hesabı bağlı değil" in html
        factories.make_mail_account(user)
        html = client.get("/widgets/outreach", headers={"HX-Request": "true"}).get_data(as_text=True)
        assert "Toplam gönderim" in html

    def test_interviews_widget_counts_due_reviews(self, user, other_user, frozen_time, ctx):
        mine = factories.make_question_set(user)
        factories.make_question(mine, next_review_at=frozen_time.now - timedelta(days=1), box=2)
        theirs = factories.make_question_set(other_user)
        factories.make_question(theirs, next_review_at=frozen_time.now - timedelta(days=1), box=2)
        assert service.interviews_widget(user.id)["due_reviews"] == 1
        assert service._reviews_fallback(user.id) == {"due_reviews": 1}

    def test_skill_gap_widget_empty(self, client, user, login):
        login(client, user)
        html = client.get("/widgets/skill_gap", headers={"HX-Request": "true"}).get_data(as_text=True)
        assert "henüz hesaplanmadı" in html

    def test_skill_gap_uses_the_same_name_as_the_jobs_page(self, client, user, login, ctx, monkeypatch):
        """İlanlar bölümündeki sayfanın adı "Beceri boşluğu trendi"; pano aynı terimi kullanır."""
        from types import SimpleNamespace

        from app.modules.jobs import trends

        assert service.WIDGETS["skill_gap"][0] == "Beceri boşluğu"
        login(client, user)
        html = client.get("/widgets/skill_gap", headers={"HX-Request": "true"}).get_data(as_text=True)
        assert "Beceri boşluğu trendi" in html
        view = SimpleNamespace(missing=[SimpleNamespace(skill="Bordro", count=4)], sample_total=9, weeks=8)
        monkeypatch.setattr(trends, "load", lambda _user_id: view)
        suggestion = suggestions._missing_skills(user.id)
        assert suggestion.action_label == "Beceri boşluğu trendi"
        for old in ("Beceri açığı", "Beceri eğilim"):
            assert old not in html
            assert old not in suggestion.action_label

    def test_every_application_event_kind_has_an_activity_text(self):
        """Yeni bir olay türü pano akışında adsız "güncellendi" satırına düşmesin."""
        from app.modules.applications.service import EventKind

        assert not sorted({kind.value for kind in EventKind} - set(service._EVENT_TEXT))


# --- Öneriler ---------------------------------------------------------------------------------------


class TestSuggestions:
    def keys(self, user_id: int) -> list[str]:
        return [item.key for item in suggestions.evaluate(user_id)]

    def test_new_user_gets_profile_and_cv(self, user, ctx):
        assert self.keys(user.id) == ["profile_incomplete", "no_cv"]

    def test_rules_clear_when_condition_is_met(self, user, ctx):
        factories.make_career_profile(user)
        factories.make_resume(user)
        assert self.keys(user.id) == []

    def test_partial_profile_names_what_is_missing(self, user, ctx):
        factories.make_career_profile(user, skills=[])
        item = suggestions.evaluate(user.id)[0]
        assert item.key == "profile_incomplete"
        assert "beceri" in item.body
        assert "hedef unvan" not in item.body

    def test_saved_jobs_without_application(self, user, other_user, ctx):
        factories.make_career_profile(user)
        factories.make_resume(user)
        applied_job = factories.make_job(title="Başvurulan")
        factories.make_saved_job(user, applied_job)
        factories.make_application(user, job_id=applied_job.id)
        factories.make_saved_job(user, factories.make_job(title="Bekleyen 1"))
        factories.make_saved_job(user, factories.make_job(title="Bekleyen 2"))
        factories.make_saved_job(user, factories.make_job(title="Gizlenen"), state="hidden")
        factories.make_saved_job(other_user, factories.make_job(title="Başkasının"))
        items = {item.key: item for item in suggestions.evaluate(user.id)}
        assert "2 ilana" in items["saved_without_application"].title

    def test_applications_without_follow_up(self, user, other_user, frozen_time, ctx):
        factories.make_career_profile(user)
        factories.make_resume(user)
        old = frozen_time.now - timedelta(days=10)
        factories.make_application(user, stage="applied", stage_changed_at=old)
        factories.make_application(
            user, stage="applied", stage_changed_at=frozen_time.now - timedelta(days=2)
        )
        planned = factories.make_application(user, stage="applied", stage_changed_at=old)
        factories.make_reminder(user, application_id=planned.id, due_at=frozen_time.now + timedelta(days=1))
        factories.make_application(
            user, stage="screening", stage_changed_at=old, next_action_at=frozen_time.now + timedelta(days=1)
        )
        factories.make_application(user, stage="rejected", stage_changed_at=old)
        factories.make_application(other_user, stage="applied", stage_changed_at=old)
        items = {item.key: item for item in suggestions.evaluate(user.id)}
        assert items["applications_without_follow_up"].title.startswith("1 başvuruda")

    def test_missing_skills_rule(self, user, ctx, monkeypatch):
        from types import SimpleNamespace

        from app.modules.jobs import trends

        factories.make_career_profile(user)
        factories.make_resume(user)
        view = SimpleNamespace(
            missing=[SimpleNamespace(skill=name, count=5) for name in ("SAP", "IFRS", "Excel", "Logo")]
        )
        monkeypatch.setattr(trends, "load", lambda _user_id: view)
        item = suggestions.evaluate(user.id)[0]
        assert item.key == "missing_skills"
        assert "SAP, IFRS, Excel" in item.body
        assert "Logo" not in item.body

    def test_broken_rule_does_not_hide_others(self, user, ctx, monkeypatch):
        def broken(_user_id):
            raise RuntimeError("patladı")

        monkeypatch.setattr(suggestions, "RULES", (("profile_incomplete", broken), *suggestions.RULES[1:]))
        assert self.keys(user.id) == ["no_cv"]

    def test_dismiss_snoozes_then_returns(self, user, other_user, frozen_time, ctx):
        suggestions.dismiss(user.id, "no_cv")
        assert self.keys(user.id) == ["profile_incomplete"]
        assert self.keys(other_user.id) == ["profile_incomplete", "no_cv"]
        assert suggestions.dismissed(user.id) == {"no_cv"}
        frozen_time.tick(timedelta(days=suggestions.SNOOZE_DAYS + 1))
        assert self.keys(user.id) == ["profile_incomplete", "no_cv"]

    def test_dismiss_unknown_key(self, user):
        with pytest.raises(DomainError) as info:
            suggestions.dismiss(user.id, "uydurma")
        assert info.value.status_code == 404

    def test_corrupt_preference_is_ignored(self, user, ctx):
        prefs.set_pref(user.id, suggestions.DISMISSED_PREF, ["bozuk"])
        assert suggestions.dismissed(user.id) == set()
        prefs.set_pref(
            user.id, suggestions.DISMISSED_PREF, {"no_cv": "tarih değil", "uydurma": "2026-01-01T00:00:00"}
        )
        assert suggestions.dismissed(user.id) == set()

    def test_routes_dismiss_and_restore(self, client, user, login):
        login(client, user)
        html = client.get("/").get_data(as_text=True)
        assert "Kariyer profilinizi tamamlayın" in html
        assert client.post("/suggestions/profile_incomplete/dismiss").status_code == 302
        html = client.get("/").get_data(as_text=True)
        assert "Kariyer profilinizi tamamlayın" not in html
        assert "Gizlenen 1 öneriyi göster" in html
        assert client.post("/suggestions/restore").status_code == 302
        assert "Kariyer profilinizi tamamlayın" in client.get("/").get_data(as_text=True)
        assert client.post("/suggestions/uydurma/dismiss").status_code == 404
        assert client.get("/suggestions/no_cv/dismiss").status_code == 405


# --- Bildirimler ------------------------------------------------------------------------------------


class TestNotifications:
    def test_page_lists_own_notifications(self, client, user, other_user, login):
        factories.make_notification(user, title="Hatırlatma zamanı", body="İK'yı arayın")
        factories.make_notification(other_user, title="Başkasının bildirimi")
        login(client, user)
        html = client.get("/notifications").get_data(as_text=True)
        assert "Hatırlatma zamanı" in html
        assert "Başkasının bildirimi" not in html
        assert "Tümünü okundu yap" in html

    def test_empty_states(self, client, user, login):
        login(client, user)
        assert "Henüz bildirim yok" in client.get("/notifications").get_data(as_text=True)
        assert "Okunmamış bildirim yok" in client.get("/notifications?filter=unread").get_data(as_text=True)

    def test_unread_filter(self, client, user, login, frozen_time):
        factories.make_notification(user, title="Okunmuş olan", read_at=frozen_time.now)
        factories.make_notification(user, title="Yeni gelen")
        login(client, user)
        html = client.get("/notifications?filter=unread").get_data(as_text=True)
        assert "Yeni gelen" in html
        assert "Okunmuş olan" not in html

    def test_mark_read(self, client, user, login):
        row = factories.make_notification(user, url="/reminders/")
        login(client, user)
        response = client.post(f"/notifications/{row.id}/read")
        assert response.status_code == 302
        assert response.headers["Location"].endswith("/notifications")
        db.session.refresh(row)
        assert row.read_at is not None

    def test_open_follows_only_local_urls(self, client, user, login):
        local = factories.make_notification(user, url="/reminders/")
        external = factories.make_notification(user, url="https://kotu.example.com/tuzak")
        login(client, user)
        response = client.post(f"/notifications/{local.id}/read?open=1")
        assert response.headers["Location"].endswith("/reminders/")
        response = client.post(f"/notifications/{external.id}/read?open=1")
        assert "kotu.example.com" not in response.headers["Location"]

    def test_other_users_notification_is_404_and_untouched(self, client, user, other_user, login):
        theirs = factories.make_notification(other_user)
        login(client, user)
        assert client.post(f"/notifications/{theirs.id}/read").status_code == 404
        assert client.post("/notifications/99999/read").status_code == 404
        db.session.refresh(theirs)
        assert theirs.read_at is None

    def test_mark_all_read_touches_only_own(self, client, user, other_user, login):
        factories.make_notification(user)
        factories.make_notification(user)
        theirs = factories.make_notification(other_user)
        login(client, user)
        assert client.post("/notifications/read-all").status_code == 302
        assert service.unread_count(user.id) == 0
        db.session.refresh(theirs)
        assert theirs.read_at is None
        assert service.notification_counts(user.id) == {"all": 2, "unread": 0}

    def test_get_does_not_change_state(self, client, user, login):
        row = factories.make_notification(user)
        login(client, user)
        assert client.get(f"/notifications/{row.id}/read").status_code == 405
        assert client.get("/notifications/read-all").status_code == 405
        assert db.session.scalar(select(Notification.read_at).where(Notification.id == row.id)) is None

    def test_status_bar_item(self, app, user, other_user):
        factories.make_notification(other_user)
        with app.test_request_context():
            assert dashboard._unread_status(user.id) is None
            factories.make_notification(user)
            factories.make_notification(user)
            item = dashboard._unread_status(user.id)
        assert item.value == "2"
        assert "filter=unread" in item.url

    def test_status_bar_renders_count(self, client, user, login):
        factories.make_notification(user)
        login(client, user)
        assert "1 okunmamış bildirim" in client.get("/notifications").get_data(as_text=True)


# --- Etkinlik günlüğü -------------------------------------------------------------------------------


class TestActivity:
    def test_feed_merges_sources_newest_first(self, user, other_user, frozen_time, ctx):
        now = frozen_time.now
        application = factories.make_application(user, "Depo sorumlusu")
        factories.make_application_event(application, "stage_changed", occurred_at=now - timedelta(hours=4))
        factories.make_task_run(
            user, title="İlan taraması", status="failed", finished_at=now - timedelta(hours=3)
        )
        factories.make_task_run(user, title="Süren iş", status="running")
        factories.make_outreach_message(
            user,
            "ik@ornek.example.com",
            sent_at=now - timedelta(hours=2),
            replied_at=now - timedelta(hours=1),
        )
        theirs = factories.make_application(other_user, "Gizli başvuru")
        factories.make_application_event(theirs, "note", occurred_at=now)
        factories.make_task_run(other_user, title="Gizli görev", status="done", finished_at=now)

        lines = service.recent_activity(user.id)

        assert [line.source for line in lines] == ["reply", "sent", "task", "application"]
        assert lines[2].level == "error"
        assert "İlan taraması" in lines[2].message
        assert "aşama değişti: Depo sorumlusu" in lines[3].message
        assert not [line for line in lines if "Gizli" in line.message or "Süren" in line.message]

    def test_page_and_widget(self, client, user, other_user, login, frozen_time):
        application = factories.make_application(user, "Depo sorumlusu")
        factories.make_application_event(application, "note", occurred_at=frozen_time.now)
        theirs = factories.make_application(other_user, "Gizli başvuru")
        factories.make_application_event(theirs, "note", occurred_at=frozen_time.now)
        login(client, user)
        for path in ("/activity", "/widgets/activity"):
            html = client.get(path).get_data(as_text=True)
            assert "not eklendi: Depo sorumlusu" in html
            assert "Gizli başvuru" not in html

    def test_page_is_paginated(self, client, user, login, frozen_time):
        application = factories.make_application(user, "Depo sorumlusu")
        for index in range(60):
            factories.make_application_event(
                application, "note", occurred_at=frozen_time.now - timedelta(minutes=index)
            )
        login(client, user)
        first = client.get("/activity").get_data(as_text=True)
        assert first.count("dash-log-line") == 50
        second = client.get("/activity?page=2").get_data(as_text=True)
        assert second.count("dash-log-line") == 10

    def test_empty_state(self, client, user, login):
        login(client, user)
        assert "Henüz etkinlik yok" in client.get("/activity").get_data(as_text=True)

    def test_titles_are_escaped(self, client, user, login, frozen_time):
        application = factories.make_application(user, "<script>alert(1)</script>")
        factories.make_application_event(application, "note", occurred_at=frozen_time.now)
        login(client, user)
        html = client.get("/activity").get_data(as_text=True)
        assert "<script>alert(1)</script>" not in html
        assert "&lt;script&gt;" in html

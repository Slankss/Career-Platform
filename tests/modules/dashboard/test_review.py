"""Pano: gözden geçirmede bulunan hataların testleri (yinelenen etkinlik satırı, aşama adı, bağlı şirket
adı, sorgu sayısı, CSRF, yönlendirme)."""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import event

from app.extensions import db
from app.modules.dashboard import service
from tests import factories


@pytest.fixture
def ctx(app):
    with app.test_request_context():
        yield


class QueryCounter:
    def __init__(self) -> None:
        self.count = 0

    def __call__(self, *_args) -> None:
        self.count += 1

    def __enter__(self) -> QueryCounter:
        event.listen(db.engine, "before_cursor_execute", self)
        return self

    def __exit__(self, *_exc) -> None:
        event.remove(db.engine, "before_cursor_execute", self)


class TestActivityFeed:
    def test_outreach_mail_is_listed_once(self, user, frozen_time, ctx):
        """Gönderim ve yanıt hem iletiden hem başvuru olayından okunur; aynı olay iki satır olmamalı."""
        now = frozen_time.now
        application = factories.make_application(user, "Depo sorumlusu")
        factories.make_outreach_message(
            user,
            "ik@ornek.example.com",
            sent_at=now - timedelta(hours=2),
            replied_at=now - timedelta(hours=1),
        )
        factories.make_application_event(
            application, "email_sent", source="outreach", occurred_at=now - timedelta(hours=2)
        )
        factories.make_application_event(
            application, "reply_received", source="outreach", occurred_at=now - timedelta(hours=1)
        )
        lines = service.recent_activity(user.id)
        assert [line.source for line in lines] == ["reply", "sent"]

    def test_manually_logged_mail_is_kept(self, user, frozen_time, ctx):
        application = factories.make_application(user, "Depo sorumlusu")
        factories.make_application_event(
            application, "email_sent", source="manual", occurred_at=frozen_time.now
        )
        lines = service.recent_activity(user.id)
        assert [line.message for line in lines] == ["e-posta gönderildi: Depo sorumlusu"]

    def test_stage_change_names_the_new_stage(self, user, frozen_time, ctx):
        application = factories.make_application(user, "Depo sorumlusu")
        factories.make_application_event(
            application,
            "stage_changed",
            data={"old": "applied", "new": "interview"},
            occurred_at=frozen_time.now,
        )
        factories.make_application_event(
            application, "stage_changed", data={"new": "bilinmeyen"}, occurred_at=frozen_time.now
        )
        messages = {line.message for line in service.recent_activity(user.id)}
        assert messages == {"aşama değişti: Depo sorumlusu → Mülakat", "aşama değişti: Depo sorumlusu"}

    def test_feed_survives_mixed_sources_with_event_data(self, user, frozen_time, ctx):
        now = frozen_time.now
        application = factories.make_application(user, "Depo sorumlusu")
        factories.make_application_event(
            application, "stage_changed", data={"new": "offer"}, occurred_at=now - timedelta(hours=3)
        )
        factories.make_task_run(user, title="İlan taraması", status="done", finished_at=now)
        lines = service.recent_activity(user.id)
        assert [line.source for line in lines] == ["task", "application"]
        assert lines[1].message.endswith("→ Teklif")


class TestToday:
    def test_linked_company_name_is_shown(self, user, frozen_time, ctx):
        """Şirket kaydına bağlı başvuruda düz metin ad boştur; ad şirket kaydından gelmeli."""
        now = frozen_time.now
        company = factories.make_company(user, "Kıyı Lojistik")
        application = factories.make_application(
            user,
            "Depo sorumlusu",
            company_id=company.id,
            next_action="Referans ara",
            next_action_at=now - timedelta(hours=1),
        )
        factories.make_interview(application, scheduled_at=now + timedelta(days=1))
        view = service.today(user.id, user.timezone)
        assert view.interviews[0].detail == "Kıyı Lojistik"
        assert view.actions[0].detail == "Depo sorumlusu · Kıyı Lojistik"

    def test_query_count_does_not_grow_with_rows(self, user, frozen_time, ctx):
        now = frozen_time.now

        def seed(count: int) -> None:
            for index in range(count):
                company = factories.make_company(user)
                application = factories.make_application(
                    user,
                    f"Başvuru {index}",
                    company_id=company.id,
                    next_action="Ara",
                    next_action_at=now - timedelta(minutes=index + 1),
                )
                factories.make_interview(application, scheduled_at=now + timedelta(hours=index + 1))

        seed(1)
        db.session.expire_all()
        with QueryCounter() as few:
            service.today(user.id, user.timezone)
        seed(4)
        db.session.expire_all()
        with QueryCounter() as many:
            view = service.today(user.id, user.timezone)
        assert len(view.interviews) == 5
        assert many.count == few.count


POST_ENDPOINTS = (
    "/onboarding/hide",
    "/onboarding/show",
    "/suggestions/no_cv/dismiss",
    "/suggestions/restore",
    "/notifications/1/read",
    "/notifications/read-all",
)


class TestCsrf:
    @pytest.mark.parametrize("path", POST_ENDPOINTS)
    def test_post_without_token_is_rejected(self, app_factory, login, path):
        app = app_factory(WTF_CSRF_ENABLED=True)
        user = factories.make_user()
        note = factories.make_notification(user)
        client = login(app.test_client(), user)
        assert client.post(path.replace("/1/", f"/{note.id}/")).status_code == 400
        db.session.refresh(note)
        assert note.read_at is None

    def test_every_post_rule_is_listed(self, app):
        rules = {
            rule.rule.replace("<int:id>", "1").replace("<key>", "no_cv")
            for rule in app.url_map.iter_rules()
            if rule.endpoint.startswith("dashboard.") and "POST" in rule.methods
        }
        assert rules == set(POST_ENDPOINTS)


class TestNotificationRedirects:
    @pytest.mark.parametrize(
        "target", ["https://kotu.example.com/", "//kotu.example.com", "/\\kotu.example.com"]
    )
    def test_next_must_be_local(self, client, user, login, target):
        note = factories.make_notification(user)
        login(client, user)
        response = client.post(f"/notifications/{note.id}/read", query_string={"next": target})
        assert response.status_code == 302
        assert response.headers["Location"].endswith("/notifications")

    def test_other_users_notification_cannot_be_opened(self, client, user, other_user, login):
        theirs = factories.make_notification(other_user, url="/applications/1")
        login(client, user)
        response = client.post(f"/notifications/{theirs.id}/read", query_string={"open": "1"})
        assert response.status_code == 404
        db.session.refresh(theirs)
        assert theirs.read_at is None

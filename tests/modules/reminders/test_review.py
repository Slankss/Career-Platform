"""İnceleme turunda bulunan hataların testleri: otomatik hatırlatmalar, form seçenekleri, uç değerler."""

from __future__ import annotations

from datetime import timedelta

from app.core.enums import ApplicationStage, ReminderKind
from app.core.timeutil import to_user_tz
from app.extensions import db
from app.models.reminder import Reminder
from app.modules.applications import service as applications
from app.modules.reminders import service
from tests import factories

S = ApplicationStage


def _follow_ups(application_id: int) -> list[Reminder]:
    return (
        db.session.query(Reminder).filter_by(application_id=application_id, kind=ReminderKind.FOLLOW_UP).all()
    )


class TestFollowUpDate:
    def test_follow_up_counts_from_the_application_date(self, user, frozen_time):
        """Geçmiş tarihli başvuruda takip, bugünden değil başvuru gününden N gün sonradır."""
        applied_at = frozen_time.now - timedelta(days=3)
        application = applications.create_application(
            user.id, title="Bordro uzmanı", stage=S.APPLIED, applied_at=applied_at
        )
        (reminder,) = _follow_ups(application.id)
        expected_day = to_user_tz(applied_at, user.timezone).date() + timedelta(days=7)
        assert to_user_tz(reminder.due_at, user.timezone).date() == expected_day

    def test_follow_up_for_old_application_is_not_in_the_past(self, user, frozen_time):
        application = applications.create_application(
            user.id, title="Bordro uzmanı", stage=S.APPLIED, applied_at=frozen_time.now - timedelta(days=40)
        )
        (reminder,) = _follow_ups(application.id)
        assert reminder.due_at > frozen_time.now
        tomorrow = to_user_tz(frozen_time.now, user.timezone).date() + timedelta(days=1)
        assert to_user_tz(reminder.due_at, user.timezone).date() == tomorrow


class TestInterviewReminder:
    def test_past_interview_gets_no_reminder(self, user, frozen_time):
        """Geçmişte yapılmış bir görüşmeyi kayda geçirmek "gecikmiş" hatırlatma üretmemeli."""
        application = applications.create_application(user.id, title="Bordro uzmanı")
        interview = applications.schedule_interview(
            user.id, application.id, scheduled_at=frozen_time.now - timedelta(days=2)
        )
        assert db.session.query(Reminder).filter_by(interview_id=interview.id).count() == 0

    def test_rescheduling_a_past_interview_to_the_future_creates_reminder(self, user, frozen_time):
        application = applications.create_application(user.id, title="Bordro uzmanı")
        interview = applications.schedule_interview(
            user.id, application.id, scheduled_at=frozen_time.now - timedelta(days=2)
        )
        applications.update_interview(
            user.id,
            interview.id,
            scheduled_at=frozen_time.now + timedelta(days=4),
            duration_minutes=60,
            kind="video",
        )
        assert db.session.query(Reminder).filter_by(interview_id=interview.id).count() == 1


class TestApplicationChoices:
    def test_selected_application_is_kept_even_when_older_than_the_limit(self, user):
        old = factories.make_application(user, "Eski başvuru")
        for index in range(5):
            factories.make_application(user, f"Yeni {index}")
        choices = service.application_choices(user.id, keep_id=old.id, limit=3)
        assert old.id in {application.id for application in choices}
        assert len(choices) == 4

    def test_keep_id_of_another_user_is_not_added(self, user, other_user):
        theirs = factories.make_application(other_user, "Gizli")
        factories.make_application(user, "Benim")
        choices = service.application_choices(user.id, keep_id=theirs.id)
        assert theirs.id not in {application.id for application in choices}


class TestExtremeDates:
    def test_reminder_with_absurd_year_is_rejected(self, client, user, login):
        login(client, user)
        for value in ("0001-01-01T00:00", "9999-12-31T23:59"):
            response = client.post("/reminders/new", data={"title": "Ara", "due_at": value})
            assert response.status_code == 400
        assert db.session.query(Reminder).count() == 0


class TestFeedPrivacy:
    def test_feed_of_deactivated_user_is_404(self, client, user):
        factories.make_reminder(user)
        token = user.ics_token
        user.is_active = False
        db.session.commit()
        assert client.get(f"/reminders/feed/{token}.ics").status_code == 404

    def test_feed_sets_no_session_cookie_and_is_not_cached_publicly(self, client, user):
        response = client.get(f"/reminders/feed/{user.ics_token}.ics")
        assert response.status_code == 200
        assert "public" not in response.headers.get("Cache-Control", "")
        assert response.headers.get("Set-Cookie") is None

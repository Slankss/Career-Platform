"""Hatırlatmalar servisi: kayıt, kümeleme, erteleme, otomatik hatırlatmalar, bildirim ve takvim beslemesi."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from icalendar import Calendar
from werkzeug.exceptions import NotFound

from app.core.enums import ApplicationStage, InterviewOutcome, ReminderKind
from app.core.errors import DomainError
from app.extensions import db
from app.models.reminder import Reminder
from app.models.system import Notification
from app.modules.applications import service as applications
from app.modules.applications.service import EventKind, Rules
from app.modules.reminders import service
from app.modules.reminders.service import Bucket
from tests import factories

S = ApplicationStage
TZ = "Europe/Istanbul"


def follow_ups(user_id: int) -> list[Reminder]:
    return list(
        db.session.scalars(
            db.select(Reminder).where(Reminder.user_id == user_id, Reminder.kind == ReminderKind.FOLLOW_UP)
        )
    )


class TestCrud:
    def test_create(self, user, frozen_time):
        due = frozen_time.now + timedelta(days=2)
        reminder = service.create_reminder(
            user.id, title="  Referans   mektubunu iste ", due_at=due, note=" not "
        )
        assert reminder.title == "Referans mektubunu iste"
        assert reminder.title_norm == "referans mektubunu iste"
        assert (reminder.note, reminder.due_at, reminder.kind, reminder.auto) == (
            "not",
            due,
            ReminderKind.CUSTOM,
            False,
        )
        assert reminder.done_at is None

    def test_title_is_required(self, user, frozen_time):
        with pytest.raises(DomainError):
            service.create_reminder(user.id, title="   ", due_at=frozen_time.now)
        assert db.session.query(Reminder).count() == 0

    def test_linked_application_gets_timeline_entries(self, user, frozen_time):
        application = factories.make_application(user)
        reminder = service.create_reminder(
            user.id, title="Ara", due_at=frozen_time.now + timedelta(days=1), application_id=application.id
        )
        service.complete(user.id, reminder.id)
        service.complete(user.id, reminder.id)  # ikinci kez tamamlamak yeni satır yazmaz
        kinds = [event.kind for event in applications.timeline_events(user.id, application.id)]
        assert kinds == [EventKind.REMINDER_DONE, EventKind.REMINDER_CREATED]

    def test_foreign_links_are_404(self, user, other_user, frozen_time):
        application = factories.make_application(other_user)
        company = factories.make_company(other_user)
        for kwargs in ({"application_id": application.id}, {"company_id": company.id}):
            with pytest.raises(NotFound):
                service.create_reminder(user.id, title="X", due_at=frozen_time.now, **kwargs)
        mine = factories.make_reminder(user)
        with pytest.raises(NotFound):
            service.update_reminder(
                user.id, mine.id, title="X", due_at=frozen_time.now, application_id=application.id
            )
        assert db.session.query(Reminder).count() == 1
        assert mine.application_id is None

    def test_update_resets_notification_only_when_date_changes(self, user, frozen_time):
        reminder = factories.make_reminder(user, notified_at=frozen_time.now)
        service.update_reminder(user.id, reminder.id, title="Yeni başlık", due_at=reminder.due_at)
        assert reminder.notified_at is not None
        service.update_reminder(
            user.id, reminder.id, title="Yeni başlık", due_at=reminder.due_at + timedelta(days=1)
        )
        assert reminder.notified_at is None

    def test_complete_reopen_delete(self, user, frozen_time):
        reminder = factories.make_reminder(user)
        service.complete(user.id, reminder.id)
        assert reminder.done_at == frozen_time.now
        service.reopen(user.id, reminder.id)
        assert reminder.done_at is None
        service.delete_reminder(user.id, reminder.id)
        assert db.session.query(Reminder).count() == 0

    def test_other_users_reminder_is_404_everywhere(self, user, other_user, frozen_time):
        reminder = factories.make_reminder(other_user)
        calls = (
            lambda: service.complete(user.id, reminder.id),
            lambda: service.reopen(user.id, reminder.id),
            lambda: service.snooze(user.id, reminder.id, "tomorrow"),
            lambda: service.delete_reminder(user.id, reminder.id),
            lambda: service.update_reminder(user.id, reminder.id, title="X", due_at=frozen_time.now),
        )
        for call in calls:
            with pytest.raises(NotFound):
                call()
        db.session.refresh(reminder)
        assert reminder.done_at is None
        assert reminder.title == "Başvuruyu takip et"


class TestSnooze:
    @pytest.mark.parametrize(("preset", "days"), [("tomorrow", 1), ("3d", 3), ("1w", 7)])
    def test_presets_move_to_morning_in_user_timezone(self, user, frozen_time, preset, days):
        # Dondurulmuş an 15 Ocak 09:00 UTC = İstanbul'da 12:00.
        reminder = factories.make_reminder(
            user, due_at=frozen_time.now - timedelta(days=2), notified_at=frozen_time.now
        )
        service.snooze(user.id, reminder.id, preset, TZ)
        assert reminder.due_at == datetime(2026, 1, 15 + days, 6, 0, tzinfo=UTC)
        assert reminder.notified_at is None

    def test_day_is_taken_from_user_timezone_not_utc(self, user, frozen_time):
        frozen_time.move_to(datetime(2026, 1, 15, 22, 30, tzinfo=UTC))  # İstanbul'da 16 Ocak 01:30
        reminder = factories.make_reminder(user)
        service.snooze(user.id, reminder.id, "tomorrow", TZ)
        assert reminder.due_at == datetime(2026, 1, 17, 6, 0, tzinfo=UTC)

    def test_unknown_preset_and_done_reminder(self, user, frozen_time):
        reminder = factories.make_reminder(user)
        original = reminder.due_at
        with pytest.raises(DomainError):
            service.snooze(user.id, reminder.id, "10y", TZ)
        service.complete(user.id, reminder.id)
        with pytest.raises(DomainError):
            service.snooze(user.id, reminder.id, "tomorrow", TZ)
        assert reminder.due_at == original


class TestGrouping:
    def test_buckets(self, user, frozen_time):
        # 15 Ocak 2026 perşembe; İstanbul'da gün 21:00 UTC'de, hafta pazar gecesi biter.
        now = frozen_time.now
        rows = {
            Bucket.OVERDUE: factories.make_reminder(user, title="geçti", due_at=now - timedelta(minutes=1)),
            Bucket.TODAY: factories.make_reminder(user, title="bugün", due_at=now + timedelta(hours=11)),
            Bucket.WEEK: factories.make_reminder(user, title="cumartesi", due_at=now + timedelta(days=2)),
            Bucket.LATER: factories.make_reminder(user, title="haftaya", due_at=now + timedelta(days=5)),
            Bucket.DONE: factories.make_reminder(
                user, title="bitti", due_at=now - timedelta(days=3), done_at=now
            ),
        }
        for bucket, reminder in rows.items():
            assert service.bucket_of(reminder, tz=TZ) == bucket
        groups = service.group(list(rows.values()), TZ)
        assert [group.bucket for group in groups] == list(Bucket)
        assert [[r.title for r in group.reminders] for group in groups] == [
            ["geçti"],
            ["bugün"],
            ["cumartesi"],
            ["haftaya"],
            ["bitti"],
        ]

    def test_day_boundary_follows_user_timezone(self, user, frozen_time):
        # 21:30 UTC, İstanbul'da ertesi günün 00:30'udur: "bugün" değil.
        late = factories.make_reminder(user, due_at=frozen_time.now.replace(hour=21, minute=30))
        assert service.bucket_of(late, tz=TZ) == Bucket.WEEK
        assert service.bucket_of(late, tz="UTC") == Bucket.TODAY

    def test_empty_groups_are_skipped(self, user, frozen_time):
        reminder = factories.make_reminder(user, due_at=frozen_time.now + timedelta(days=30))
        assert [group.bucket for group in service.group([reminder], TZ)] == [Bucket.LATER]
        assert service.group([], TZ) == []

    def test_queries_search_filter_and_scope(self, user, other_user, frozen_time):
        now = frozen_time.now
        factories.make_reminder(user, title="İK'yı ara", due_at=now + timedelta(days=2))
        factories.make_reminder(
            user, title="Belge gönder", due_at=now + timedelta(days=1), kind=ReminderKind.FOLLOW_UP
        )
        factories.make_reminder(user, title="Eski iş", due_at=now, done_at=now)
        factories.make_reminder(other_user, title="Yabancı belge")

        def open_titles(q=None, kind=None):
            return [r.title for r in db.session.scalars(service.open_query(user.id, q, kind))]

        assert open_titles() == ["Belge gönder", "İK'yı ara"]
        assert open_titles("IK") == ["İK'yı ara"]
        assert open_titles("belge") == ["Belge gönder"]
        assert open_titles(kind="follow_up") == ["Belge gönder"]
        assert open_titles(kind="bilinmeyen") == ["Belge gönder", "İK'yı ara"]
        assert [r.title for r in db.session.scalars(service.done_query(user.id))] == ["Eski iş"]
        assert [r.title for r in service.recent_done(user.id)] == ["Eski iş"]

    def test_counts_and_upcoming(self, user, other_user, frozen_time):
        now = frozen_time.now
        factories.make_reminder(user, title="geçti", due_at=now - timedelta(days=1))
        factories.make_reminder(user, title="bugün", due_at=now + timedelta(hours=1))
        factories.make_reminder(user, title="sonra", due_at=now + timedelta(days=9))
        factories.make_reminder(user, title="bitti", due_at=now - timedelta(days=1), done_at=now)
        factories.make_reminder(other_user, due_at=now - timedelta(days=1))
        assert service.counts(user.id, TZ) == {"overdue": 1, "today": 1}
        assert [r.title for r in service.upcoming(user.id, limit=2)] == ["geçti", "bugün"]
        assert service.counts(factories.make_user().id, TZ) == {"overdue": 0, "today": 0}

    def test_for_application_lists_open_first(self, user, frozen_time):
        application = factories.make_application(user)
        now = frozen_time.now
        factories.make_reminder(user, title="bitti", application_id=application.id, due_at=now, done_at=now)
        factories.make_reminder(
            user, title="açık", application_id=application.id, due_at=now + timedelta(days=3)
        )
        factories.make_reminder(user, title="başka")
        assert [r.title for r in service.for_application(user.id, application.id)] == ["açık", "bitti"]


class TestFollowUp:
    def test_created_when_application_becomes_applied(self, user, frozen_time):
        application = applications.create_application(user.id, title="Analist", company_name="Kuzey Sigorta")
        assert follow_ups(user.id) == []
        applications.change_stage(user.id, application.id, "applied")
        (reminder,) = follow_ups(user.id)
        assert reminder.auto is True
        assert reminder.application_id == application.id
        assert reminder.title == "Başvuruyu takip et: Kuzey Sigorta"
        # 7 gün sonra, kullanıcının sabahı (İstanbul 09:00 = 06:00 UTC).
        assert reminder.due_at == datetime(2026, 1, 22, 6, 0, tzinfo=UTC)

    def test_created_for_application_created_as_applied(self, user):
        applications.create_application(user.id, title="Analist", stage="applied")
        assert len(follow_ups(user.id)) == 1

    def test_never_duplicated(self, user):
        application = applications.create_application(user.id, title="Analist", stage="applied")
        service.ensure_follow_up(user.id, application.id)
        service.ensure_follow_up(user.id, application.id)
        assert len(follow_ups(user.id)) == 1

    def test_cleared_when_leaving_applied_and_recreated_on_return(self, user):
        application = applications.create_application(user.id, title="Analist", stage="applied")
        applications.change_stage(user.id, application.id, "screening")
        assert follow_ups(user.id) == []
        applications.change_stage(user.id, application.id, "applied")
        assert len(follow_ups(user.id)) == 1

    def test_completed_follow_up_survives_stage_change(self, user):
        application = applications.create_application(user.id, title="Analist", stage="applied")
        (reminder,) = follow_ups(user.id)
        service.complete(user.id, reminder.id)
        applications.change_stage(user.id, application.id, "screening")
        assert [r.id for r in follow_ups(user.id)] == [reminder.id]

    def test_manual_reminders_are_never_cleared(self, user, frozen_time):
        application = applications.create_application(user.id, title="Analist", stage="applied")
        manual = service.create_reminder(
            user.id,
            title="Kendi notum",
            due_at=frozen_time.now,
            application_id=application.id,
            kind=ReminderKind.FOLLOW_UP,
        )
        applications.change_stage(user.id, application.id, "rejected")
        assert [r.id for r in follow_ups(user.id)] == [manual.id]

    def test_respects_preferences(self, user, other_user):
        applications.set_rules(user.id, Rules(follow_up_enabled=False))
        applications.set_rules(other_user.id, Rules(follow_up_days=3))
        applications.create_application(user.id, title="Kapalı", stage="applied")
        applications.create_application(other_user.id, title="Üç gün", stage="applied")
        assert follow_ups(user.id) == []
        assert len(follow_ups(other_user.id)) == 1

    def test_days_preference_sets_due_date(self, user, frozen_time):
        applications.set_rules(user.id, Rules(follow_up_days=3))
        applications.create_application(user.id, title="Üç gün", stage="applied")
        assert follow_ups(user.id)[0].due_at == datetime(2026, 1, 18, 6, 0, tzinfo=UTC)

    def test_unknown_or_foreign_application_is_ignored(self, user, other_user):
        foreign = factories.make_application(other_user, stage=S.APPLIED)
        assert service.ensure_follow_up(user.id, foreign.id) is None
        assert service.ensure_follow_up(user.id, 999_999) is None
        assert db.session.query(Reminder).count() == 0


class TestInterviewReminder:
    def test_due_one_day_before_then_one_hour_then_at_start(self, frozen_time):
        now = frozen_time.now
        assert service._interview_due(now + timedelta(days=3), now) == now + timedelta(days=2)
        assert service._interview_due(now + timedelta(hours=5), now) == now + timedelta(hours=4)
        assert service._interview_due(now + timedelta(minutes=20), now) == now + timedelta(minutes=20)

    def test_single_reminder_follows_the_interview(self, user, frozen_time):
        application = applications.create_application(user.id, title="Analist", company_name="Kuzey Sigorta")
        interview = factories.make_interview(application, scheduled_at=frozen_time.now + timedelta(days=4))
        first = service.sync_interview_reminder(user.id, interview.id)
        again = service.sync_interview_reminder(user.id, interview.id)
        assert first.id == again.id
        assert db.session.query(Reminder).count() == 1
        assert (first.kind, first.auto) == (ReminderKind.INTERVIEW, True)
        assert first.title == "Mülakat (Görüntülü): Kuzey Sigorta"
        assert first.company_id == application.company_id

        first.notified_at = frozen_time.now
        interview.scheduled_at = frozen_time.now + timedelta(days=10)
        db.session.commit()
        service.sync_interview_reminder(user.id, interview.id)
        assert first.due_at == frozen_time.now + timedelta(days=9)
        assert first.notified_at is None

    @pytest.mark.parametrize(
        "outcome", [InterviewOutcome.PASSED, InterviewOutcome.FAILED, InterviewOutcome.CANCELLED]
    )
    def test_decided_interview_drops_pending_reminder(self, user, frozen_time, outcome):
        interview = factories.make_interview(factories.make_application(user))
        service.sync_interview_reminder(user.id, interview.id)
        interview.outcome = outcome
        db.session.commit()
        assert service.sync_interview_reminder(user.id, interview.id) is None
        assert db.session.query(Reminder).count() == 0

    def test_foreign_or_missing_interview(self, user, other_user):
        interview = factories.make_interview(factories.make_application(other_user))
        assert service.sync_interview_reminder(user.id, interview.id) is None
        assert service.sync_interview_reminder(user.id, 999_999) is None
        assert db.session.query(Reminder).count() == 0


class TestNotifyDue:
    def test_notifies_each_due_reminder_once(self, user, other_user, frozen_time):
        now = frozen_time.now
        due = factories.make_reminder(
            user, title="Zamanı geldi", note="Ayrıntı", due_at=now - timedelta(minutes=1)
        )
        factories.make_reminder(other_user, title="Onun hatırlatması", due_at=now)
        future = factories.make_reminder(user, title="Henüz değil", due_at=now + timedelta(hours=1))
        factories.make_reminder(user, title="Bitti", due_at=now - timedelta(days=1), done_at=now)

        assert service.notify_due() == 2
        assert service.notify_due() == 0
        mine = db.session.query(Notification).filter_by(user_id=user.id).all()
        assert [(n.kind, n.title, n.body, n.url) for n in mine] == [
            ("reminders.due", "Zamanı geldi", "Ayrıntı", "/reminders/")
        ]
        assert (
            db.session.query(Notification).filter_by(user_id=other_user.id).one().title == "Onun hatırlatması"
        )
        db.session.refresh(due)
        db.session.refresh(future)
        assert due.notified_at == now
        assert future.notified_at is None

        frozen_time.tick(timedelta(hours=2))
        assert service.notify_due() == 1

    def test_snoozed_reminder_is_notified_again(self, user, frozen_time):
        reminder = factories.make_reminder(user, due_at=frozen_time.now)
        service.notify_due()
        service.snooze(user.id, reminder.id, "tomorrow", TZ)
        assert service.notify_due() == 0
        frozen_time.tick(timedelta(days=1))
        assert service.notify_due() == 1
        assert db.session.query(Notification).count() == 2

    def test_periodic_job_is_registered_and_runs(self, user, frozen_time):
        from app.core.tasks import periodic_jobs, run_periodic_job
        from app.modules.reminders import tasks  # noqa: F401

        factories.make_reminder(user, due_at=frozen_time.now)
        job = next(job for job in periodic_jobs() if job.name.endswith("notify_due"))
        assert run_periodic_job(job) == "ok"
        assert db.session.query(Notification).count() == 1


class TestCalendarFeed:
    def _events(self, user) -> dict[str, dict]:
        calendar = Calendar.from_ical(service.build_calendar(user, "kariyer.example"))
        return {str(event["uid"]): event for event in calendar.walk("VEVENT")}

    def test_contains_reminders_and_interviews(self, user, other_user, frozen_time):
        now = frozen_time.now
        application = applications.create_application(user.id, title="Hemşire", company_name="Şifa Hastanesi")
        reminder = factories.make_reminder(
            user, title="Diplomayı tara", note="Renkli", due_at=now + timedelta(days=1)
        )
        done = factories.make_reminder(user, title="Bitti", due_at=now - timedelta(days=2), done_at=now)
        old = factories.make_reminder(user, title="Çok eski", due_at=now - timedelta(days=90))
        interview = applications.schedule_interview(
            user.id,
            application.id,
            scheduled_at=now + timedelta(days=3),
            duration_minutes=45,
            kind="onsite",
            location="Poliklinik binası",
            notes="Kimlik getir",
        )
        cancelled = factories.make_interview(application, outcome=InterviewOutcome.CANCELLED)
        factories.make_reminder(other_user, title="Yabancı")

        events = self._events(user)
        # Mülakatın otomatik hatırlatması ayrıca yazılmaz: mülakatın kendisi takvimdedir.
        assert set(events) == {
            f"reminder-{reminder.id}@kariyer.example",
            f"reminder-{done.id}@kariyer.example",
            f"interview-{interview.id}@kariyer.example",
        }
        assert f"reminder-{old.id}@kariyer.example" not in events
        assert f"interview-{cancelled.id}@kariyer.example" not in events

        item = events[f"reminder-{reminder.id}@kariyer.example"]
        assert str(item["summary"]) == "Diplomayı tara"
        assert str(item["description"]) == "Renkli"
        assert item["dtstart"].dt == now + timedelta(days=1)
        assert str(events[f"reminder-{done.id}@kariyer.example"]["summary"]) == "✓ Bitti"

        meeting = events[f"interview-{interview.id}@kariyer.example"]
        assert str(meeting["summary"]) == "Mülakat (Yüz yüze): Şifa Hastanesi"
        assert str(meeting["location"]) == "Poliklinik binası"
        assert meeting["dtend"].dt - meeting["dtstart"].dt == timedelta(minutes=45)
        assert "Kimlik getir" in str(meeting["description"])

    def test_empty_calendar_is_valid(self, user):
        raw = service.build_calendar(user)
        assert raw.startswith(b"BEGIN:VCALENDAR")
        assert self._events(user) == {}

    def test_token_lookup_and_rotation(self, user, other_user):
        old = user.ics_token
        assert service.user_for_token(old).id == user.id
        assert service.user_for_token(other_user.ics_token).id == other_user.id
        for bad in (None, "", "yanlis", "x" * 200):
            assert service.user_for_token(bad) is None
        new = service.regenerate_token(user.id)
        assert new != old
        assert service.user_for_token(old) is None
        assert service.user_for_token(new).id == user.id

    def test_inactive_user_has_no_feed(self, user):
        user.is_active = False
        db.session.commit()
        assert service.user_for_token(user.ics_token) is None


class TestHelpers:
    def test_find_company_never_creates(self, user, other_user):
        company = factories.make_company(user, "Çınar Koleji")
        factories.make_company(other_user, "Yabancı Kurum")
        assert service.find_company(user.id, "ÇINAR koleji").id == company.id
        assert service.find_company(user.id, "Yabancı Kurum") is None
        assert service.find_company(user.id, "") is None

    def test_application_choices_skip_archived_but_keep_selected(self, user, other_user, frozen_time):
        active = factories.make_application(user, "Açık")
        archived = factories.make_application(user, "Arşivli", archived_at=frozen_time.now)
        factories.make_application(other_user, "Yabancı")
        assert [a.id for a in service.application_choices(user.id)] == [active.id]
        assert {a.id for a in service.application_choices(user.id, keep_id=archived.id)} == {
            active.id,
            archived.id,
        }

    def test_local_naive(self, frozen_time):
        assert service.local_naive(frozen_time.now, TZ) == datetime(2026, 1, 15, 12, 0)

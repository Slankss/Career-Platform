"""Başvurular servisi: oluşturma, aşama geçişleri, olaylar, outreach bağlantısı, arşiv, mülakat, kurallar."""

from __future__ import annotations

from datetime import timedelta

import pytest
from werkzeug.exceptions import NotFound

from app.core import events, files
from app.core.enums import (
    ApplicationChannel,
    ApplicationStage,
    EventSource,
    InterviewKind,
    InterviewOutcome,
    MessageStatus,
    ReminderKind,
)
from app.core.errors import DomainError
from app.core.timeutil import utcnow
from app.extensions import db
from app.models.application import Application, ApplicationEvent, ApplicationSnapshot, Interview
from app.models.company import Company
from app.models.reminder import Reminder
from app.models.system import Notification
from app.modules.applications import service
from app.modules.applications.service import EventKind, Rules
from app.modules.companies import service as companies_service
from tests import factories

S = ApplicationStage


@pytest.fixture
def emitted():
    """Test boyunca yayılan başvuru olaylarını toplar; bağladığı aboneleri sonunda söker."""
    seen: list[tuple[str, dict]] = []
    receivers = []
    for name in ("application_created", "application_stage_changed", "interview_scheduled"):
        signal = getattr(events, name)

        def receiver(sender, _name=name, **payload):
            seen.append((_name, payload))

        events.subscribe(signal, receiver)
        receivers.append((signal, receiver))
    yield seen
    for signal, receiver in receivers:
        signal.disconnect(receiver)


def kinds(user_id: int, application_id: int) -> list[str]:
    """Olay türleri, en eski başta."""
    return [event.kind for event in reversed(service.timeline_events(user_id, application_id))]


class TestCreate:
    def test_creates_with_event_and_emits(self, user, emitted, frozen_time):
        application = service.create_application(user.id, title="  Satın alma   uzmanı ")
        assert application.title == "Satın alma uzmanı"
        assert application.title_norm == "satin alma uzmani"
        assert application.stage == S.SAVED
        assert application.channel == ApplicationChannel.OTHER
        assert application.stage_changed_at == frozen_time.now
        assert application.applied_at is None
        event = db.session.query(ApplicationEvent).one()
        assert (event.kind, event.data, event.source) == (
            EventKind.CREATED,
            {"stage": "saved", "channel": "other"},
            EventSource.MANUAL,
        )
        assert emitted == [("application_created", {"user_id": user.id, "application_id": application.id})]

    def test_applied_stage_sets_applied_at_and_takes_snapshot(self, user, frozen_time):
        application = service.create_application(user.id, title="Hemşire", stage="applied")
        assert application.applied_at == frozen_time.now
        assert db.session.query(ApplicationSnapshot).filter_by(application_id=application.id).count() == 1

    def test_explicit_applied_at_is_kept(self, user, frozen_time):
        earlier = frozen_time.now - timedelta(days=10)
        application = service.create_application(
            user.id, title="Hemşire", stage="screening", applied_at=earlier
        )
        assert application.applied_at == earlier

    def test_prefills_from_job(self, user):
        company = factories.make_company(user, "Ege Nakliyat")
        job = factories.make_job(
            None,
            "Lojistik planlama uzmanı",
            company_name="Ege Nakliyat",
            company_id=company.id,
            location_raw="İzmir",
            url="https://ilan.example/1",
            apply_url=None,
        )
        application = service.create_application(
            user.id, title=job.title, job_id=job.id, channel="job_posting"
        )
        assert application.job_id == job.id
        assert application.company_id == company.id
        assert application.source_url == "https://ilan.example/1"
        assert application.location == "İzmir"

    def test_job_of_foreign_company_keeps_plain_company_name(self, user, other_user):
        foreign = factories.make_company(other_user, "Yabancı Şirket")
        job = factories.make_job(None, "Uzman", company_name="Yabancı Şirket", company_id=foreign.id)
        application = service.create_application(user.id, title="Uzman", job_id=job.id)
        assert application.company_id is None
        assert application.company_label == "Yabancı Şirket"

    @pytest.mark.parametrize(
        ("kwargs", "code"),
        [
            ({"title": "   "}, "title_empty"),
            ({"title": "X", "stage": "olmayan"}, "stage_unknown"),
            ({"title": "X", "channel": "olmayan"}, "channel_unknown"),
            ({"title": "X", "source_url": "javascript:alert(1)"}, "url"),
            ({"title": "X", "source_url": "ftp://dosya.example/x"}, "url"),
        ],
    )
    def test_invalid_input(self, user, kwargs, code):
        with pytest.raises(DomainError) as error:
            service.create_application(user.id, **kwargs)
        assert error.value.code == code
        assert db.session.query(Application).count() == 0

    def test_unknown_field_is_a_programming_error(self, user):
        with pytest.raises(TypeError):
            service.create_application(user.id, title="X", archived_at=utcnow())

    def test_foreign_links_are_404(self, user, other_user):
        company = factories.make_company(other_user)
        private_job = factories.make_job(other_user)
        version = factories.make_resume_version(factories.make_resume(other_user))
        letter = factories.make_cover_letter(other_user)
        for kwargs in (
            {"company_id": company.id},
            {"job_id": private_job.id},
            {"resume_version_id": version.id},
            {"cover_letter_id": letter.id},
        ):
            with pytest.raises(NotFound):
                service.create_application(user.id, title="X", **kwargs)
        assert db.session.query(Application).count() == 0


class TestUpdateAndDelete:
    def test_update_fields_and_document_events(self, user):
        application = service.create_application(user.id, title="Öğretmen")
        version = factories.make_resume_version(factories.make_resume(user))
        letter = factories.make_cover_letter(user)
        service.update_application(
            user.id,
            application.id,
            title="Sınıf öğretmeni",
            salary_note=" 60.000 ",
            resume_version_id=version.id,
            cover_letter_id=letter.id,
            company_name="Çınar Koleji",
        )
        assert application.title == "Sınıf öğretmeni"
        assert application.salary_note == "60.000"
        assert application.company_label == "Çınar Koleji"
        assert kinds(user.id, application.id).count(EventKind.DOCUMENT_LINKED) == 2
        service.update_application(user.id, application.id, resume_version_id=version.id)
        assert kinds(user.id, application.id).count(EventKind.DOCUMENT_LINKED) == 2

    def test_update_rejects_foreign_records(self, user, other_user):
        application = service.create_application(user.id, title="Öğretmen")
        foreign_company = factories.make_company(other_user)
        with pytest.raises(NotFound):
            service.update_application(user.id, application.id, company_id=foreign_company.id)
        with pytest.raises(NotFound):
            service.update_application(other_user.id, application.id, title="Çalındı")
        db.session.refresh(application)
        assert application.company_id is None
        assert application.title == "Öğretmen"

    def test_stage_cannot_be_updated_directly(self, user):
        application = service.create_application(user.id, title="Öğretmen")
        with pytest.raises(TypeError):
            service.update_application(user.id, application.id, stage="accepted")

    def test_delete_removes_children_and_snapshot_files(self, user):
        application = service.create_application(user.id, title="Öğretmen")
        stored = files.save_bytes(user.id, "snapshots", b"%PDF-1.4\n%%EOF\n", "cv.pdf")
        factories.make_application_snapshot(application, resume_pdf=stored.stored_name)
        factories.make_interview(application)
        factories.make_reminder(user, application_id=application.id)
        service.delete_application(user.id, application.id)
        for model in (Application, ApplicationEvent, ApplicationSnapshot, Interview, Reminder):
            assert db.session.query(model).count() == 0
        assert not files.exists(user.id, "snapshots", stored.stored_name)


class TestStages:
    def test_allowed_targets(self):
        assert service.allowed_targets(S.SAVED) == (
            S.PREPARING,
            S.APPLIED,
            S.SCREENING,
            S.INTERVIEW,
            S.OFFER,
            S.WITHDRAWN,
        )
        assert S.ACCEPTED in service.allowed_targets(S.INTERVIEW)
        assert S.ACCEPTED in service.allowed_targets(S.OFFER)
        assert S.ACCEPTED not in service.allowed_targets(S.APPLIED)
        assert S.NO_RESPONSE in service.allowed_targets(S.APPLIED)
        assert S.NO_RESPONSE not in service.allowed_targets(S.OFFER)
        assert S.REJECTED in service.allowed_targets(S.NO_RESPONSE)
        # Reddedilen ya da çekilen başvuru önce ana hatta geri alınır.
        assert set(service.allowed_targets(S.REJECTED)) == {
            S.SAVED,
            S.PREPARING,
            S.APPLIED,
            S.SCREENING,
            S.INTERVIEW,
            S.OFFER,
        }
        assert S.REJECTED not in service.allowed_targets(S.WITHDRAWN)
        for stage in S:
            assert stage not in service.allowed_targets(stage)

    def test_change_stage_records_event_times_and_emits(self, user, emitted, frozen_time):
        application = service.create_application(user.id, title="Analist")
        emitted.clear()
        moved_at = frozen_time.tick(timedelta(hours=2))
        service.change_stage(user.id, application.id, "applied", note="  Portal üzerinden  ")
        assert application.stage == S.APPLIED
        assert application.stage_changed_at == moved_at
        assert application.applied_at == moved_at
        # Aşama değişiminin ardından otomatik arşiv alınır, hatırlatmalar modülü takip hatırlatması kurar.
        assert kinds(user.id, application.id) == [
            EventKind.CREATED,
            EventKind.STAGE_CHANGED,
            EventKind.SNAPSHOT,
            EventKind.REMINDER_CREATED,
        ]
        change = next(
            e for e in service.timeline_events(user.id, application.id) if e.kind == EventKind.STAGE_CHANGED
        )
        assert change.data == {"old": "saved", "new": "applied", "note": "Portal üzerinden"}
        assert emitted == [
            (
                "application_stage_changed",
                {
                    "user_id": user.id,
                    "application_id": application.id,
                    "old": "saved",
                    "new": "applied",
                    "source": "manual",
                },
            )
        ]

    def test_applied_at_is_set_once(self, user, frozen_time):
        application = service.create_application(user.id, title="Analist", stage="applied")
        first = application.applied_at
        frozen_time.tick(timedelta(days=3))
        service.change_stage(user.id, application.id, "screening")
        service.change_stage(user.id, application.id, "applied")
        assert application.applied_at == first

    def test_skipping_ahead_marks_as_applied_but_withdrawing_does_not(self, user):
        skipped = service.create_application(user.id, title="A")
        service.change_stage(user.id, skipped.id, "interview")
        assert skipped.applied_at is not None
        withdrawn = service.create_application(user.id, title="B")
        service.change_stage(user.id, withdrawn.id, "withdrawn")
        assert withdrawn.applied_at is None

    def test_snapshot_only_when_becoming_applied(self, user):
        application = service.create_application(user.id, title="Analist")
        service.change_stage(user.id, application.id, "preparing")
        assert db.session.query(ApplicationSnapshot).count() == 0
        service.change_stage(user.id, application.id, "applied")
        service.change_stage(user.id, application.id, "screening")
        assert db.session.query(ApplicationSnapshot).count() == 1

    @pytest.mark.parametrize(
        ("start", "target", "code"),
        [
            ("saved", "saved", "stage_unchanged"),
            ("saved", "accepted", "stage_transition"),
            ("saved", "rejected", "stage_transition"),
            ("saved", "no_response", "stage_transition"),
            ("offer", "no_response", "stage_transition"),
            ("saved", "bilinmeyen", "stage_unknown"),
        ],
    )
    def test_invalid_transitions_change_nothing(self, user, emitted, start, target, code):
        application = factories.make_application(user, stage=S(start))
        with pytest.raises(DomainError) as error:
            service.change_stage(user.id, application.id, target)
        assert error.value.code == code
        db.session.refresh(application)
        assert application.stage == S(start)
        assert db.session.query(ApplicationEvent).count() == 0
        assert emitted == []

    def test_transition_message_names_both_stages(self, user):
        application = factories.make_application(user)
        with pytest.raises(DomainError, match="«Kaydedildi» aşamasındaki başvuru doğrudan «Kabul»"):
            service.change_stage(user.id, application.id, "accepted")

    def test_other_users_application_is_404(self, user, other_user):
        application = factories.make_application(other_user)
        with pytest.raises(NotFound):
            service.change_stage(user.id, application.id, "applied")
        with pytest.raises(NotFound):
            service.add_event(user.id, application.id, "note", {"text": "x"})
        with pytest.raises(NotFound):
            service.create_snapshot(user.id, application.id)
        assert db.session.query(ApplicationEvent).count() == 0


class TestEvents:
    def test_add_event_defaults_and_validation(self, user, frozen_time):
        application = factories.make_application(user)
        event = service.add_event(
            user.id, application.id, "mulakat_notu", {"title": "Hazırlık", "text": "Okundu"}
        )
        assert event.occurred_at == frozen_time.now
        assert event.source == EventSource.MANUAL
        when = frozen_time.now - timedelta(days=2)
        past = service.add_event(user.id, application.id, "note", source="outreach", occurred_at=when)
        assert (past.occurred_at, past.source, past.data) == (when, EventSource.OUTREACH, {})
        for kind, source in (("", "manual"), ("x" * 41, "manual"), ("note", "bilinmeyen")):
            with pytest.raises(DomainError):
                service.add_event(user.id, application.id, kind, source=source)

    def test_add_note(self, user):
        application = factories.make_application(user)
        service.add_note(user.id, application.id, "  Yarın arayacaklar  ")
        assert service.timeline_events(user.id, application.id)[0].data == {"text": "Yarın arayacaklar"}
        with pytest.raises(DomainError):
            service.add_note(user.id, application.id, "   ")

    def test_timeline_is_newest_first(self, user, frozen_time):
        application = service.create_application(user.id, title="Analist")
        frozen_time.tick(60)
        service.add_note(user.id, application.id, "ikinci")
        frozen_time.tick(60)
        service.change_stage(user.id, application.id, "preparing")
        assert [e.kind for e in service.timeline_events(user.id, application.id)] == [
            EventKind.STAGE_CHANGED,
            EventKind.NOTE,
            EventKind.CREATED,
        ]


class TestOutreach:
    def test_get_or_create_is_one_per_company(self, user):
        company = factories.make_company(user, "Kuzey Sigorta")
        first = service.get_or_create_for_outreach(user.id, company.id)
        again = service.get_or_create_for_outreach(user.id, company.id)
        assert first.id == again.id
        assert first.channel == ApplicationChannel.COLD_EMAIL
        assert first.company_id == company.id
        assert first.stage == S.PREPARING
        other = service.get_or_create_for_outreach(user.id, factories.make_company(user).id)
        assert other.id != first.id

    def test_job_posting_application_of_same_company_is_not_reused(self, user):
        company = factories.make_company(user)
        posting = service.create_application(
            user.id, title="İlan", company_id=company.id, channel="job_posting"
        )
        assert service.get_or_create_for_outreach(user.id, company.id).id != posting.id

    def test_foreign_company_is_404(self, user, other_user):
        company = factories.make_company(other_user)
        with pytest.raises(NotFound):
            service.get_or_create_for_outreach(user.id, company.id)
        assert db.session.query(Application).count() == 0

    def test_sent_event_creates_application_and_marks_applied(self, user, frozen_time):
        company = factories.make_company(user, "Kuzey Sigorta")
        sent_at = frozen_time.now - timedelta(minutes=5)
        message = factories.make_outreach_message(
            user,
            "ik@kuzey.example",
            company_id=company.id,
            status=MessageStatus.SENT,
            sent_at=sent_at,
            subject="Başvuru: hasar uzmanı",
            body="Merhaba, özgeçmişim ektedir.",
        )
        payload = {"user_id": user.id, "message_id": message.id, "company_id": company.id, "contact_id": None}
        events.emit(events.outreach_message_sent, **payload)
        application = db.session.query(Application).one()
        assert application.channel == ApplicationChannel.COLD_EMAIL
        assert application.stage == S.APPLIED
        sent = next(
            e for e in service.timeline_events(user.id, application.id) if e.kind == EventKind.EMAIL_SENT
        )
        assert sent.source == EventSource.OUTREACH
        assert sent.occurred_at == sent_at
        assert sent.data == {
            "message_id": message.id,
            "to_email": "ik@kuzey.example",
            "subject": "Başvuru: hasar uzmanı",
        }
        # Gönderilen iletinin metni ön yazı yerine arşivlenir.
        assert db.session.query(ApplicationSnapshot).one().cover_letter_text == "Merhaba, özgeçmişim ektedir."

        # Aynı olay yeniden yayılırsa satır çoğalmaz; ikinci ileti ayrı satırdır ama aşama geri alınmaz.
        events.emit(events.outreach_message_sent, **payload)
        second = factories.make_outreach_message(user, company_id=company.id, status=MessageStatus.SENT)
        service.change_stage(user.id, application.id, "screening")
        events.emit(events.outreach_message_sent, **{**payload, "message_id": second.id})
        assert db.session.query(Application).count() == 1
        assert kinds(user.id, application.id).count(EventKind.EMAIL_SENT) == 2
        assert application.stage == S.SCREENING

    def test_event_without_company_is_ignored(self, user):
        events.emit(
            events.outreach_message_sent, user_id=user.id, message_id=1, company_id=None, contact_id=None
        )
        assert db.session.query(Application).count() == 0

    def _reply(self, user, company, message_id=11):
        events.emit(
            events.outreach_reply_received,
            user_id=user.id,
            message_id=message_id,
            company_id=company.id,
            reply_at=utcnow(),
            from_email="ik@kuzey.example",
            subject="Ynt: Başvuru",
        )

    def test_reply_suggests_screening_by_default(self, user):
        company = factories.make_company(user, "Kuzey Sigorta")
        application = service.get_or_create_for_outreach(user.id, company.id)
        service.change_stage(user.id, application.id, "applied")
        self._reply(user, company)
        self._reply(user, company)  # yinelenen olay
        assert application.stage == S.APPLIED
        replies = [
            e for e in service.timeline_events(user.id, application.id) if e.kind == EventKind.REPLY_RECEIVED
        ]
        assert len(replies) == 1
        assert replies[0].data["from_email"] == "ik@kuzey.example"
        notification = db.session.query(Notification).filter_by(kind="applications.reply").one()
        assert notification.user_id == user.id
        assert "Kuzey Sigorta" in notification.title
        assert notification.url == f"/applications/{application.id}"

    def test_reply_moves_to_screening_when_enabled(self, user):
        service.set_rules(user.id, Rules(reply_moves_to_screening=True))
        company = factories.make_company(user)
        application = service.get_or_create_for_outreach(user.id, company.id)
        service.change_stage(user.id, application.id, "applied")
        self._reply(user, company)
        assert application.stage == S.SCREENING
        assert db.session.query(Notification).filter_by(kind="applications.reply").count() == 0
        change = service.timeline_events(user.id, application.id)[0]
        assert (change.kind, change.source) == (EventKind.STAGE_CHANGED, EventSource.OUTREACH)

    def test_reply_never_moves_later_stages(self, user):
        service.set_rules(user.id, Rules(reply_moves_to_screening=True))
        company = factories.make_company(user)
        application = service.get_or_create_for_outreach(user.id, company.id)
        service.change_stage(user.id, application.id, "interview")
        self._reply(user, company)
        assert application.stage == S.INTERVIEW
        assert db.session.query(Notification).count() == 0

    def test_resume_version_created_is_ignored(self, user):
        version = factories.make_resume_version(factories.make_resume(user))
        events.emit(events.resume_version_created, user_id=user.id, resume_version_id=version.id)
        assert db.session.query(Application).count() == 0
        assert db.session.query(ApplicationEvent).count() == 0


class TestSnapshot:
    def test_freezes_job_resume_and_cover_letter(self, user):
        job = factories.make_job(
            None,
            "Siber güvenlik uzmanı",
            company_name="Kale Bilişim",
            url="https://ilan.example/42",
            description_text="SIEM izleme, olay müdahalesi, ISO 27001.",
        )
        resume = factories.make_resume(user)
        pdf = files.save_bytes(user.id, "resume_pdf", b"%PDF-1.4\n%%EOF\n", "cv.pdf")
        version = factories.make_resume_version(resume, pdf_file=pdf.stored_name)
        letter = factories.make_cover_letter(user, body="Sayın yetkili, başvurumu sunarım.")
        application = service.create_application(
            user.id,
            title="Siber güvenlik uzmanı",
            job_id=job.id,
            resume_version_id=version.id,
            cover_letter_id=letter.id,
        )
        snapshot = service.create_snapshot(user.id, application.id)
        assert snapshot.job_title == "Siber güvenlik uzmanı"
        assert snapshot.company_name == "Kale Bilişim"
        assert snapshot.job_url == "https://ilan.example/42"
        assert snapshot.job_description_text == "SIEM izleme, olay müdahalesi, ISO 27001."
        assert snapshot.resume_version_id == version.id
        assert snapshot.resume_data == version.data
        assert snapshot.cover_letter_text == "Sayın yetkili, başvurumu sunarım."
        assert snapshot.resume_pdf
        assert snapshot.resume_pdf != pdf.stored_name
        assert files.read_bytes(user.id, "snapshots", snapshot.resume_pdf).startswith(b"%PDF")

        # Kaynaklar sonradan değişse ya da silinse de arşiv aynı kalır.
        job.description_text = "İlan kaldırıldı"
        letter.body = "Değişti"
        files.delete(user.id, "resume_pdf", pdf.stored_name)
        db.session.delete(version)
        db.session.commit()
        db.session.refresh(snapshot)
        assert snapshot.job_description_text.startswith("SIEM")
        assert snapshot.cover_letter_text.startswith("Sayın yetkili")
        assert snapshot.resume_data["basics"]
        assert files.exists(user.id, "snapshots", snapshot.resume_pdf)

    def test_without_job_or_documents(self, user):
        application = service.create_application(user.id, title="Aşçı", company_name="Liman Lokantası")
        snapshot = service.create_snapshot(user.id, application.id)
        assert (snapshot.job_title, snapshot.company_name) == ("Aşçı", "Liman Lokantası")
        assert snapshot.job_description_text == ""
        assert snapshot.resume_data == {}
        assert snapshot.resume_pdf is None
        assert service.timeline_events(user.id, application.id)[0].data == {"snapshot_id": snapshot.id}

    def test_search_and_scope(self, user, other_user):
        mine = service.create_snapshot(user.id, service.create_application(user.id, title="İç denetçi").id)
        service.create_snapshot(
            other_user.id, service.create_application(other_user.id, title="İç denetçi").id
        )
        assert [s.id for s in db.session.scalars(service.snapshots_query(user.id, "IC DENET"))] == [mine.id]
        assert list(db.session.scalars(service.snapshots_query(user.id, "muhasebe"))) == []
        with pytest.raises(NotFound):
            service.get_snapshot(other_user.id, mine.id)

    def test_failed_auto_snapshot_does_not_block_stage_change(self, user, monkeypatch):
        application = service.create_application(user.id, title="Aşçı")

        def broken(*_args, **_kwargs):
            raise RuntimeError("disk dolu")

        monkeypatch.setattr(service, "create_snapshot", broken)
        service.change_stage(user.id, application.id, "applied")
        assert application.stage == S.APPLIED


class TestArchive:
    def test_archive_and_unarchive_are_idempotent(self, user):
        application = service.create_application(user.id, title="Aşçı")
        service.archive_application(user.id, application.id)
        service.archive_application(user.id, application.id)
        assert application.is_archived
        service.unarchive_application(user.id, application.id)
        service.unarchive_application(user.id, application.id)
        assert not application.is_archived
        assert kinds(user.id, application.id)[1:] == [EventKind.ARCHIVED, EventKind.UNARCHIVED]

    def test_archive_finished(self, user, other_user):
        finished = [factories.make_application(user, stage=stage) for stage in service.FINISHED_STAGES]
        active = factories.make_application(user, stage=S.INTERVIEW)
        foreign = factories.make_application(other_user, stage=S.REJECTED)
        assert service.count_finished_on_board(user.id) == 4
        assert service.archive_finished(user.id) == 4
        assert all(application.is_archived for application in finished)
        assert not active.is_archived
        assert not foreign.is_archived
        assert service.count_finished_on_board(user.id) == 0
        assert service.archive_finished(user.id) == 0


class TestInterviews:
    def test_schedule_emits_and_creates_reminder(self, user, emitted, frozen_time):
        application = service.create_application(user.id, title="Analist", company_name="Kuzey Sigorta")
        emitted.clear()
        when = frozen_time.now + timedelta(days=5)
        interview = service.schedule_interview(
            user.id,
            application.id,
            scheduled_at=when,
            duration_minutes=45,
            kind="case",
            location="  Maslak  ofis ",
        )
        assert (interview.kind, interview.duration_minutes, interview.location) == (
            InterviewKind.CASE,
            45,
            "Maslak ofis",
        )
        assert emitted == [
            (
                "interview_scheduled",
                {"user_id": user.id, "interview_id": interview.id, "application_id": application.id},
            )
        ]
        assert service.timeline_events(user.id, application.id)[0].kind == EventKind.REMINDER_CREATED
        reminder = db.session.query(Reminder).one()
        assert (reminder.kind, reminder.auto, reminder.interview_id) == (
            ReminderKind.INTERVIEW,
            True,
            interview.id,
        )
        assert reminder.due_at == when - timedelta(days=1)

    @pytest.mark.parametrize(
        "kwargs",
        [{"duration_minutes": 2}, {"duration_minutes": 5000}, {"kind": "olmayan"}, {"outcome": "olmayan"}],
    )
    def test_schedule_validation(self, user, kwargs):
        application = factories.make_application(user)
        with pytest.raises(DomainError):
            service.schedule_interview(user.id, application.id, scheduled_at=utcnow(), **kwargs)
        assert db.session.query(Interview).count() == 0

    def test_update_outcome_logs_and_drops_reminder(self, user, emitted, frozen_time):
        application = service.create_application(user.id, title="Analist")
        when = frozen_time.now + timedelta(days=5)
        interview = service.schedule_interview(user.id, application.id, scheduled_at=when)
        emitted.clear()
        service.update_interview(
            user.id, interview.id, scheduled_at=when, duration_minutes=60, kind="video", outcome="passed"
        )
        assert interview.outcome == InterviewOutcome.PASSED
        assert db.session.query(Reminder).count() == 0
        assert emitted == []  # tarih değişmedi: yeniden planlama olayı yayılmaz
        updated = service.timeline_events(user.id, application.id)[0]
        assert updated.kind == EventKind.INTERVIEW_UPDATED
        assert updated.data["outcome"] == "passed"

    def test_reschedule_moves_the_single_reminder(self, user, emitted, frozen_time):
        application = service.create_application(user.id, title="Analist")
        interview = service.schedule_interview(
            user.id, application.id, scheduled_at=frozen_time.now + timedelta(days=5)
        )
        emitted.clear()
        later = frozen_time.now + timedelta(days=9)
        service.update_interview(user.id, interview.id, scheduled_at=later, duration_minutes=30, kind="phone")
        reminder = db.session.query(Reminder).one()
        assert reminder.due_at == later - timedelta(days=1)
        assert "Telefon" in reminder.title
        assert [name for name, _payload in emitted] == ["interview_scheduled"]

    def test_delete_removes_reminder_and_logs(self, user):
        application = service.create_application(user.id, title="Analist")
        interview = service.schedule_interview(
            user.id, application.id, scheduled_at=utcnow() + timedelta(days=5)
        )
        assert service.delete_interview(user.id, interview.id) == application.id
        assert db.session.query(Interview).count() == 0
        assert db.session.query(Reminder).count() == 0
        assert service.timeline_events(user.id, application.id)[0].kind == EventKind.INTERVIEW_REMOVED

    def test_foreign_interview_is_404(self, user, other_user):
        interview = factories.make_interview(factories.make_application(other_user))
        with pytest.raises(NotFound):
            service.delete_interview(user.id, interview.id)
        with pytest.raises(NotFound):
            service.schedule_interview(user.id, interview.application_id, scheduled_at=utcnow())
        assert db.session.query(Interview).count() == 1


class TestRules:
    def test_defaults(self, user):
        assert service.get_rules(user.id) == Rules(
            follow_up_enabled=True,
            follow_up_days=7,
            no_response_days=21,
            no_response_auto=False,
            reply_moves_to_screening=False,
        )

    def test_roundtrip_and_validation(self, user, other_user):
        service.set_rules(user.id, Rules(follow_up_enabled=False, follow_up_days=3, no_response_days=10))
        assert service.get_rules(user.id).follow_up_days == 3
        assert service.get_rules(other_user.id).follow_up_days == 7
        with pytest.raises(DomainError):
            service.set_rules(user.id, Rules(no_response_days=0))
        assert service.get_rules(user.id).no_response_days == 10

    def test_corrupt_preference_falls_back_to_defaults(self, user):
        from app.core import prefs

        prefs.set_pref(user.id, service.RULES_PREF_KEY, {"follow_up_days": "çok", "no_response_days": 9999})
        assert service.get_rules(user.id) == Rules()
        prefs.set_pref(user.id, service.RULES_PREF_KEY, "bozuk")
        assert service.get_rules(user.id) == Rules()


class TestNoResponseRule:
    def _stale(self, user, frozen_time, days=22, **fields):
        application = service.create_application(user.id, title="Analist", stage="applied", **fields)
        frozen_time.tick(timedelta(days=days))
        return application

    def test_suggests_once_by_default(self, user, frozen_time):
        application = self._stale(user, frozen_time)
        fresh = service.create_application(user.id, title="Yeni", stage="applied")
        assert service.apply_no_response_rule(user.id) == service.NoResponseResult(suggested=1)
        assert service.apply_no_response_rule(user.id) == service.NoResponseResult()
        assert application.stage == S.APPLIED
        assert service.has_pending_no_response_suggestion(user.id, application)
        assert not service.has_pending_no_response_suggestion(user.id, fresh)
        notification = db.session.query(Notification).filter_by(kind="applications.no_response").one()
        assert notification.title == "1 başvuru 21 gündür yanıtsız"
        assert "stage=applied" in notification.url

    def test_suggestion_is_renewed_after_stage_changes(self, user, frozen_time):
        application = self._stale(user, frozen_time)
        service.apply_no_response_rule(user.id)
        service.change_stage(user.id, application.id, "screening")
        assert not service.has_pending_no_response_suggestion(user.id, application)
        service.change_stage(user.id, application.id, "applied")
        frozen_time.tick(timedelta(days=30))
        assert service.apply_no_response_rule(user.id).suggested == 1

    def test_marks_automatically_when_enabled(self, user, frozen_time):
        service.set_rules(user.id, Rules(no_response_days=10, no_response_auto=True))
        application = self._stale(user, frozen_time, days=11)
        assert service.apply_no_response_rule(user.id) == service.NoResponseResult(marked=1)
        assert application.stage == S.NO_RESPONSE
        change = service.timeline_events(user.id, application.id)[0]
        assert (change.kind, change.source) == (EventKind.STAGE_CHANGED, EventSource.SYSTEM)
        assert service.apply_no_response_rule(user.id) == service.NoResponseResult()

    def test_ignores_archived_and_other_stages(self, user, frozen_time):
        archived = self._stale(user, frozen_time)
        service.archive_application(user.id, archived.id)
        factories.make_application(
            user, stage=S.INTERVIEW, stage_changed_at=frozen_time.now - timedelta(days=90)
        )
        assert service.apply_no_response_rule(user.id) == service.NoResponseResult()

    def test_periodic_run_covers_every_user_with_their_own_rules(self, user, other_user, frozen_time):
        service.set_rules(other_user.id, Rules(no_response_auto=True))
        mine = service.create_application(user.id, title="Benim", stage="applied")
        theirs = service.create_application(other_user.id, title="Onların", stage="applied")
        frozen_time.tick(timedelta(days=25))
        assert service.run_no_response_rule() == service.NoResponseResult(marked=1, suggested=1)
        assert mine.stage == S.APPLIED
        assert theirs.stage == S.NO_RESPONSE
        assert db.session.query(Notification).filter_by(user_id=user.id).count() == 1
        assert (
            db.session.query(Notification)
            .filter_by(user_id=other_user.id, kind="applications.no_response")
            .count()
            == 0
        )

    def test_periodic_job_is_registered(self):
        from app.core.tasks import periodic_jobs
        from app.modules.applications import tasks  # noqa: F401

        assert any(job.name.endswith("no_response_rule") for job in periodic_jobs())


class TestSummary:
    def test_summary_counts(self, user, other_user, frozen_time):
        service.create_application(user.id, title="A")
        applied = service.create_application(user.id, title="B", stage="applied")
        service.create_application(
            user.id,
            title="C",
            stage="interview",
            next_action="Ara",
            next_action_at=frozen_time.now - timedelta(days=1),
        )
        rejected = factories.make_application(user, stage=S.REJECTED)
        archived = service.create_application(user.id, title="D")
        service.archive_application(user.id, archived.id)
        service.schedule_interview(user.id, applied.id, scheduled_at=frozen_time.now + timedelta(days=2))
        service.create_application(other_user.id, title="Yabancı", stage="applied")

        summary = service.summary(user.id, "Europe/Istanbul")
        assert summary["total"] == 4
        assert summary["active"] == 3
        assert summary["by_stage"]["applied"] == 1
        assert summary["by_stage"]["rejected"] == 1
        assert summary["pipeline"][0] == ("saved", 1)
        assert [stage for stage, _count in summary["pipeline"]] == [
            "saved",
            "preparing",
            "applied",
            "screening",
            "interview",
            "offer",
            "accepted",
        ]
        assert summary["applied_last_7_days"] == 2
        assert summary["upcoming_interviews"] == 1
        assert summary["actions_due"] == 1
        assert rejected.stage == S.REJECTED

    def test_summary_of_new_user_is_all_zero(self, user):
        summary = service.summary(user.id)
        assert summary["total"] == summary["active"] == summary["actions_due"] == 0
        assert set(summary["by_stage"]) == {stage.value for stage in S}


class TestCompanyResolution:
    def test_finds_existing_company_case_insensitively(self, user, other_user):
        company = factories.make_company(user, "Çınar Koleji")
        factories.make_company(other_user, "Çınar Koleji")
        assert service.resolve_company(user.id, "çınar  koleji").id == company.id
        assert service.resolve_company(user.id, "   ") is None

    def test_unknown_name_is_created_through_the_real_companies_service(self, user, other_user):
        """Yama yok: şirket kaydını gerçek `companies.service.find_or_create_company` oluşturur."""
        factories.make_company(other_user, "Yepyeni Kurum")
        company = service.resolve_company(user.id, "  Yepyeni   Kurum ")
        assert (company.user_id, company.name) == (user.id, "Yepyeni Kurum")
        assert company.name_norm == companies_service.find_company(user.id, "yepyeni kurum").name_norm
        # İkinci çağrı aynı kaydı bulur; başka kullanıcının aynı adlı şirketine dokunulmaz.
        assert service.resolve_company(user.id, "YEPYENİ KURUM").id == company.id
        assert db.session.query(Company).filter_by(user_id=user.id).count() == 1
        assert db.session.query(Company).filter_by(user_id=other_user.id).count() == 1

    def test_company_is_not_left_behind_when_the_application_is_refused(
        self, client, user, other_user, login
    ):
        """Şirket başvuruyla aynı işlemde saklanır: başvuru oluşmazsa yarım şirket kaydı da kalmaz."""
        foreign_job = factories.make_job(other_user, "Başkasının özel ilanı")
        login(client, user)
        response = client.post(
            "/applications/new",
            data={
                "title": "Bordro uzmanı",
                "company_name": "Yarım Kalan Kurum",
                "channel": "other",
                "stage": "saved",
                "job_id": str(foreign_job.id),
            },
        )
        assert response.status_code == 404
        db.session.rollback()  # isteğin sonunda oturum kapanırken olan şey; commit edilmiş kayıt geri gelmez
        assert db.session.query(Company).filter_by(user_id=user.id).count() == 0
        assert db.session.query(Application).count() == 0

    def test_rule_error_is_shown_in_the_form_and_input_is_kept(self, client, user, login, monkeypatch):
        """Servisin kural hatası çıplak hata sayfası değil, alanın altında ileti olur (`form_error`)."""

        def refuse(*_args, **_kwargs):
            raise DomainError("Bağlantı kabul edilmedi.", code="url")

        # Form doğrulayıcıları servisle aynı kuralları uyguladığı için hata burada yapay üretilir.
        monkeypatch.setattr(service, "create_application", refuse)
        login(client, user)
        response = client.post(
            "/applications/new",
            data={
                "title": "Bordro uzmanı",
                "company_name": "Kuzey Kurumu",
                "channel": "other",
                "stage": "saved",
            },
        )
        assert response.status_code == 400
        html = response.get_data(as_text=True)
        assert "Bağlantı kabul edilmedi." in html
        assert 'value="Bordro uzmanı"' in html
        db.session.rollback()
        assert db.session.query(Company).count() == 0

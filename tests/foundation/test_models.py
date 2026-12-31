"""Model tabanı: UTC zaman sütunu, SQLite ayarları, kısıtlar, silme zinciri ve fabrikalar."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone

import pytest
from sqlalchemy import func, inspect, select, text
from sqlalchemy.exc import IntegrityError, StatementError

from app import models
from app.core.enums import ApplicationStage, TaskStatus, Visibility
from app.extensions import db
from app.models import (
    Application,
    ApplicationEvent,
    Company,
    Contact,
    Credential,
    JobPosting,
    Preference,
    Reminder,
    SavedJob,
    TaskRun,
    User,
)
from tests import factories

CONTRACT_TABLES = {
    "users",
    "invites",
    "login_attempts",
    "audit_logs",
    "credentials",
    "system_settings",
    "preferences",
    "task_runs",
    "notifications",
    "llm_calls",
    "companies",
    "contacts",
    "tags",
    "company_tags",
    "company_notes",
    "mail_accounts",
    "mail_templates",
    "attachments",
    "template_attachments",
    "campaigns",
    "outreach_messages",
    "suppressions",
    "job_postings",
    "ats_boards",
    "saved_jobs",
    "saved_searches",
    "page_watches",
    "page_watch_items",
    "job_source_states",
    "skill_trend_snapshots",
    "applications",
    "application_events",
    "application_snapshots",
    "interviews",
    "reminders",
    "resumes",
    "resume_versions",
    "resume_uploads",
    "ats_reports",
    "cover_letters",
    "question_sets",
    "questions",
    "star_stories",
}


class TestSchema:
    def test_all_contract_tables_exist(self, app):
        assert set(inspect(db.engine).get_table_names()) == CONTRACT_TABLES

    def test_every_exported_model_is_mapped(self):
        for name in models.__all__:
            assert getattr(models, name) is not None

    def test_sqlite_pragmas(self, app):
        with db.engine.connect() as connection:
            assert connection.execute(text("PRAGMA journal_mode")).scalar() == "wal"
            assert connection.execute(text("PRAGMA foreign_keys")).scalar() == 1
            assert connection.execute(text("PRAGMA busy_timeout")).scalar() == 15000

    def test_database_lives_in_data_dir(self, app):
        assert str(db.engine.url.database).startswith(str(app.config["DATA_DIR"]))

    def test_owned_tables_have_user_id_index(self, app):
        """Kiracı süzgeci her sorguda kullanılır; sahiplik sütunu dizinsiz kalmamalı."""
        inspector = inspect(db.engine)
        for table in (
            "companies",
            "contacts",
            "applications",
            "outreach_messages",
            "resumes",
            "reminders",
            "task_runs",
        ):
            indexed = {index["column_names"][0] for index in inspector.get_indexes(table)}
            assert "user_id" in indexed, table


class TestUtcDateTime:
    def test_naive_datetime_is_rejected(self, user):
        db.session.add(Reminder(user_id=user.id, title="Geri dönüş", due_at=datetime(2026, 1, 20, 10, 0)))
        with pytest.raises(StatementError):
            db.session.flush()
        db.session.rollback()

    def test_values_come_back_aware_and_in_utc(self, user):
        istanbul = timezone(timedelta(hours=3))
        reminder = Reminder(
            user_id=user.id, title="Geri dönüş", due_at=datetime(2026, 1, 20, 13, 0, tzinfo=istanbul)
        )
        db.session.add(reminder)
        db.session.commit()
        db.session.expire_all()
        loaded = db.session.get(Reminder, reminder.id)
        assert loaded.due_at == datetime(2026, 1, 20, 10, 0, tzinfo=UTC)
        assert loaded.due_at.utcoffset() == timedelta(0)

    def test_timestamps_follow_the_clock(self, user, frozen_time):
        company = factories.make_company(user)
        assert company.created_at == frozen_time.now
        frozen_time.tick(120)
        company.notes = "Güncellendi"
        db.session.commit()
        assert company.updated_at == frozen_time.now
        assert company.created_at < company.updated_at

    def test_range_queries_compare_correctly(self, user, frozen_time):
        factories.make_reminder(user, due_at=frozen_time.now + timedelta(hours=1))
        factories.make_reminder(user, due_at=frozen_time.now + timedelta(days=2))
        soon = db.session.scalars(
            select(Reminder).where(Reminder.due_at < frozen_time.now + timedelta(days=1))
        ).all()
        assert len(soon) == 1


class TestEnumsAndJson:
    def test_enum_columns_round_trip_as_enum_members(self, user):
        application = factories.make_application(user)
        db.session.expire_all()
        loaded = db.session.get(Application, application.id)
        assert isinstance(loaded.stage, ApplicationStage)
        assert loaded.stage == "saved" or loaded.stage in set(ApplicationStage)
        raw = db.session.execute(
            text("SELECT stage FROM applications WHERE id = :id"), {"id": application.id}
        ).scalar()
        assert raw == loaded.stage.value

    def test_string_values_are_accepted_for_enum_columns(self, user):
        run = factories.make_task_run(user, status="running")
        db.session.expire_all()
        assert db.session.get(TaskRun, run.id).status is TaskStatus.RUNNING

    def test_json_mutations_need_reassignment(self, user):
        """JSON sütunları yerinde değişikliği izlemez; yeni değer atanmalıdır (DEVELOPING.md)."""
        run = factories.make_task_run(user, log=[{"t": "t", "level": "info", "msg": "bir"}])
        run.log = [*run.log, {"t": "t", "level": "info", "msg": "iki"}]
        db.session.commit()
        db.session.expire_all()
        assert [line["msg"] for line in db.session.get(TaskRun, run.id).log] == ["bir", "iki"]

    def test_preference_stores_json(self, user):
        db.session.add(Preference(user_id=user.id, key="liste", value={"a": [1, 2], "ş": "ğ"}))
        db.session.commit()
        db.session.expire_all()
        assert db.session.scalars(select(Preference.value)).one() == {"a": [1, 2], "ş": "ğ"}


class TestConstraints:
    def test_user_email_is_unique(self, user):
        with pytest.raises(IntegrityError):
            factories.make_user(user.email)
        db.session.rollback()

    def test_contact_email_is_unique_per_user_not_globally(self, user, other_user):
        mine = factories.make_company(user)
        factories.make_contact(mine, "ik@acme.example")
        theirs = factories.make_company(other_user)
        factories.make_contact(theirs, "ik@acme.example")
        with pytest.raises(IntegrityError):
            factories.make_contact(mine, "IK@acme.example")
        db.session.rollback()

    def test_job_identity_is_source_plus_source_id(self, app):
        factories.make_job(None, source="greenhouse", source_job_id="1")
        factories.make_job(None, source="lever", source_job_id="1")
        with pytest.raises(IntegrityError):
            factories.make_job(None, source="greenhouse", source_job_id="1")
        db.session.rollback()

    def test_job_can_be_saved_once_per_user(self, user, other_user):
        job = factories.make_job(None)
        factories.make_saved_job(user, job)
        factories.make_saved_job(other_user, job)
        with pytest.raises(IntegrityError):
            factories.make_saved_job(user, job)
        db.session.rollback()

    def test_one_credential_per_service(self, user):
        db.session.add_all(
            [
                Credential(user_id=user.id, service="llm", payload_enc="v1:a"),
                Credential(user_id=user.id, service="llm", payload_enc="v1:b"),
            ]
        )
        with pytest.raises(IntegrityError):
            db.session.commit()
        db.session.rollback()

    def test_foreign_keys_are_enforced(self, user):
        db.session.add(
            Contact(user_id=user.id, company_id=999_999, email="a@b.example", email_norm="a@b.example")
        )
        with pytest.raises(IntegrityError):
            db.session.commit()
        db.session.rollback()


class TestCascades:
    def test_deleting_a_company_removes_its_contacts_but_keeps_applications(self, user):
        company = factories.make_company(user)
        factories.make_contact(company, "ik@acme.example")
        factories.make_company_note(company)
        application = factories.make_application(user, company=company)
        db.session.delete(company)
        db.session.commit()
        db.session.expire_all()
        assert db.session.scalar(select(func.count()).select_from(Contact)) == 0
        kept = db.session.get(Application, application.id)
        assert kept is not None
        assert kept.company_id is None

    def test_deleting_an_application_removes_its_history(self, user):
        application = factories.make_application(user)
        factories.make_application_event(application)
        factories.make_interview(application)
        db.session.delete(application)
        db.session.commit()
        assert db.session.scalar(select(func.count()).select_from(ApplicationEvent)) == 0

    def test_deleting_a_user_removes_everything_they_own(self, user, other_user):
        company = factories.make_company(user)
        factories.make_contact(company, "ik@acme.example")
        factories.make_application(user, company=company)
        factories.make_task_run(user)
        factories.make_resume(user)
        factories.make_job(user, "Özel ilan")
        shared = factories.make_job(None, "Ortak ilan")
        factories.make_saved_job(user, shared)
        keep = factories.make_company(other_user, "Kalacak")

        db.session.delete(db.session.get(User, user.id))
        db.session.commit()
        db.session.expire_all()

        for model in (Contact, Application, TaskRun, SavedJob):
            assert db.session.scalar(select(func.count()).select_from(model)) == 0, model.__name__
        assert [c.id for c in db.session.scalars(select(Company))] == [keep.id]
        assert [j.id for j in db.session.scalars(select(JobPosting))] == [shared.id]

    def test_clone_origin_survives_source_owner_deletion(self, user, other_user):
        source = factories.publish(factories.make_company(user))
        source_id = source.id
        copy = factories.make_company(other_user, origin_id=source_id, origin_user_id=user.id)
        db.session.delete(db.session.get(User, user.id))
        db.session.commit()
        db.session.expire_all()
        loaded = db.session.get(Company, copy.id)
        assert loaded is not None
        assert loaded.origin_user_id is None
        assert loaded.origin_id == source_id
        assert db.session.get(Company, source_id) is None


class TestModelHelpers:
    def test_publishable_defaults(self, user):
        company = factories.make_company(user)
        assert company.visibility == Visibility.PRIVATE
        assert company.is_published is False
        assert company.published_at is None
        assert factories.publish(company).is_published is True

    def test_user_identity_and_roles(self, user, admin_user):
        assert user.is_admin is False
        assert admin_user.is_admin is True
        assert user.get_id() == f"{user.id}:{user.session_nonce}"
        assert user.timezone == "Europe/Istanbul"
        assert "password" not in repr(user).lower()

    def test_task_run_percent(self, user):
        assert factories.make_task_run(user).percent is None
        assert factories.make_task_run(user, progress_current=3, progress_total=10).percent == 30
        assert factories.make_task_run(user, progress_current=30, progress_total=10).percent == 100

    def test_factories_cover_every_feature_area(self, user):
        """Sonraki modül testleri bu fabrikalara dayanır; hepsi geçerli kayıt üretmelidir."""
        company = factories.make_company(user)
        contact = factories.make_contact(company)
        factories.make_tag(user)
        account = factories.make_mail_account(user)
        template = factories.make_mail_template(user)
        factories.make_attachment(user)
        campaign = factories.make_campaign(user, mail_account=account, template=template)
        factories.make_outreach_message(user, contact=contact, campaign=campaign)
        factories.make_suppression(user)
        job = factories.make_job(None)
        factories.make_ats_board()
        factories.make_saved_search(user)
        application = factories.make_application(user, company=company, job=job)
        factories.make_application_snapshot(application)
        factories.make_reminder(user)
        resume = factories.make_resume(user)
        version = factories.make_resume_version(resume)
        factories.make_resume_upload(user)
        factories.make_ats_report(user, resume_id=resume.id, resume_version_id=version.id)
        factories.make_cover_letter(user)
        question_set = factories.make_question_set(user)
        factories.make_question(question_set)
        factories.make_star_story(user)
        factories.make_notification(user)
        assert db.session.scalar(select(func.count()).select_from(Company)) == 1

    def test_sample_data_is_not_tied_to_one_profession(self, user):
        resume = factories.make_resume(user)
        assert resume.data["basics"]["name"]
        blob = str(factories.SAMPLE_RESUME_DATA).lower()
        assert "developer" not in blob
        assert "yazılım" not in blob

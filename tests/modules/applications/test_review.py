"""İnceleme turunda bulunan hataların testleri: kurallar, süzgeç, uç değerler, arşiv ve silme."""

from __future__ import annotations

from datetime import timedelta

import pytest

from app.core.enums import ApplicationStage, EventSource
from app.core.timeutil import to_user_tz
from app.extensions import db
from app.models.application import Application, ApplicationEvent, ApplicationSnapshot
from app.models.system import Notification
from app.modules.applications import listing, service
from tests import factories

S = ApplicationStage


def _applied(user, title="Bordro uzmanı", **fields):
    return service.create_application(user.id, title=title, stage=S.APPLIED, **fields)


class TestNoResponseRuleAndReplies:
    def test_auto_rule_skips_application_that_got_a_reply(self, user, frozen_time):
        """Yanıt gelmiş ama kullanıcı aşamayı henüz taşımamış başvuru "Yanıt yok" yapılmaz."""
        company = factories.make_company(user, "Kuzey Sigorta")
        service.set_rules(user.id, service.Rules(no_response_auto=True))
        service.record_outreach_sent(user.id, company.id, None)
        application = service.get_or_create_for_outreach(user.id, company.id)
        assert application.stage == S.APPLIED
        frozen_time.tick(timedelta(days=3))
        service.record_outreach_reply(user.id, company.id, None, from_email="ik@kuzey.example")
        frozen_time.tick(timedelta(days=30))

        result = service.apply_no_response_rule(user.id)

        db.session.refresh(application)
        assert application.stage == S.APPLIED
        assert result.marked == 0

    def test_suggestion_skips_application_that_got_a_reply(self, user, frozen_time):
        application = _applied(user)
        frozen_time.tick(timedelta(days=2))
        service.add_event(user.id, application.id, service.EventKind.REPLY_RECEIVED, {}, EventSource.OUTREACH)
        frozen_time.tick(timedelta(days=30))

        result = service.apply_no_response_rule(user.id)

        assert result.suggested == 0
        assert not service.has_pending_no_response_suggestion(user.id, application)

    def test_reply_before_the_current_wait_does_not_block_the_rule(self, user, frozen_time):
        """Önceki bekleyişte gelen yanıt, başvuru yeniden "Başvuruldu" olduktan sonraki süreyi durdurmaz."""
        application = _applied(user)
        service.add_event(user.id, application.id, service.EventKind.REPLY_RECEIVED, {}, EventSource.OUTREACH)
        frozen_time.tick(timedelta(days=1))
        service.change_stage(user.id, application.id, S.SCREENING)
        frozen_time.tick(timedelta(days=1))
        service.change_stage(user.id, application.id, S.APPLIED)
        frozen_time.tick(timedelta(days=30))
        service.set_rules(user.id, service.Rules(no_response_auto=True))

        assert service.apply_no_response_rule(user.id).marked == 1

    def test_suggestions_use_one_notification_and_are_not_repeated(self, user, frozen_time):
        for index in range(3):
            _applied(user, f"Başvuru {index}")
        frozen_time.tick(timedelta(days=30))

        assert service.apply_no_response_rule(user.id).suggested == 3
        assert service.apply_no_response_rule(user.id).suggested == 0
        assert db.session.query(Notification).filter_by(user_id=user.id).count() == 1


class TestExcludeFilter:
    def test_negative_term_keeps_rows_without_a_linked_company(self, user):
        """`-staj`, adı eşleşen bir şirket varken şirketsiz başvuruları da düşürmemeli (SQL NULL tuzağı)."""
        company = factories.make_company(user, "Staj Bürosu")
        service.create_application(user.id, title="Stajyer", company_id=company.id)
        plain = service.create_application(user.id, title="Uzman", company_name="Kuzey")
        nameless = service.create_application(user.id, title="Denetçi")

        rows = db.session.scalars(listing.list_query(user.id, listing.parse_filters("-staj"))).all()

        assert {row.id for row in rows} == {plain.id, nameless.id}


class TestExtremeDates:
    @pytest.mark.parametrize(
        "path",
        [
            "/applications/analytics?date_from=0001-01-01&date_to=9999-12-31",
            "/applications/analytics?date_from=9999-12-31",
            "/applications/list?date_from=0001-01-01&date_to=9999-12-31",
            "/applications/list?q=sonra:0001-01-01+önce:9999-12-31",
            "/applications/?q=önce:9999-12-31",
            "/applications/export.csv?date_to=9999-12-31",
        ],
    )
    def test_out_of_range_dates_do_not_crash(self, client, user, login, path):
        service.create_application(user.id, title="Bordro uzmanı")
        login(client, user)
        assert client.get(path).status_code == 200

    def test_interview_with_absurd_year_is_rejected(self, client, user, login):
        application = service.create_application(user.id, title="Bordro uzmanı")
        login(client, user)
        response = client.post(
            f"/applications/{application.id}/interviews/new",
            data={
                "scheduled_at": "0001-01-01T00:00",
                "duration_minutes": "60",
                "kind": "video",
                "outcome": "pending",
            },
        )
        assert response.status_code == 400
        assert not application.interviews

    def test_application_with_absurd_dates_is_rejected(self, client, user, login):
        login(client, user)
        response = client.post(
            "/applications/new",
            data={"title": "Bordro uzmanı", "channel": "other", "stage": "saved", "applied_on": "0001-01-01"},
        )
        assert response.status_code == 400
        assert db.session.query(Application).count() == 0


class TestEditKeepsTimestamps:
    def test_saving_the_form_unchanged_keeps_applied_time(self, client, user, login, frozen_time):
        """Formda yalnız gün görünür; gün değişmediyse başvuru saati sabah 09:00'a çekilmemeli."""
        frozen_time.tick(timedelta(hours=6, minutes=42))
        application = _applied(user)
        applied_at = application.applied_at
        login(client, user)
        local_day = to_user_tz(applied_at, user.timezone).date()

        response = client.post(
            f"/applications/{application.id}/edit",
            data={"title": "Bordro uzmanı", "channel": "other", "applied_on": local_day.isoformat()},
        )

        assert response.status_code == 302
        db.session.refresh(application)
        assert application.applied_at == applied_at

    def test_changing_the_day_updates_applied_at(self, client, user, login, frozen_time):
        application = _applied(user)
        login(client, user)
        client.post(
            f"/applications/{application.id}/edit",
            data={"title": "Bordro uzmanı", "channel": "other", "applied_on": "2026-01-02"},
        )
        db.session.refresh(application)
        assert to_user_tz(application.applied_at, user.timezone).date().isoformat() == "2026-01-02"


class TestSnapshots:
    def test_returning_to_applied_does_not_duplicate_identical_snapshot(self, user, frozen_time):
        application = _applied(user)
        frozen_time.tick(60)
        service.change_stage(user.id, application.id, S.PREPARING)
        frozen_time.tick(60)
        service.change_stage(user.id, application.id, S.APPLIED)

        assert db.session.query(ApplicationSnapshot).filter_by(application_id=application.id).count() == 1

    def test_returning_to_applied_with_new_content_takes_a_new_snapshot(self, user, frozen_time):
        application = _applied(user)
        service.change_stage(user.id, application.id, S.PREPARING)
        letter = factories.make_cover_letter(user, body="Yeni ön yazı metni")
        service.update_application(user.id, application.id, cover_letter_id=letter.id)
        service.change_stage(user.id, application.id, S.APPLIED)

        rows = db.session.query(ApplicationSnapshot).filter_by(application_id=application.id).all()
        assert len(rows) == 2

    def test_on_demand_snapshot_is_always_taken(self, user):
        application = _applied(user)
        service.create_snapshot(user.id, application.id)
        assert db.session.query(ApplicationSnapshot).filter_by(application_id=application.id).count() == 2


class TestUnsafeJobUrl:
    def test_job_url_with_script_scheme_is_not_copied(self, user):
        job = factories.make_job(user, "Denetçi", url="javascript:alert(1)", apply_url=None)
        application = service.create_application(user.id, title="Denetçi", job_id=job.id)
        assert application.source_url is None

    def test_snapshot_does_not_keep_unsafe_job_url(self, user):
        job = factories.make_job(user, "Denetçi", url="javascript:alert(1)", apply_url=None)
        application = service.create_application(user.id, title="Denetçi", job_id=job.id)
        assert service.create_snapshot(user.id, application.id).job_url is None


class TestDeleteCounts:
    def test_counts_are_real_totals_not_page_limits(self, user):
        application = service.create_application(user.id, title="Bordro uzmanı")
        for index in range(service.TIMELINE_LIMIT + 5):
            db.session.add(
                ApplicationEvent(
                    application_id=application.id, user_id=user.id, kind="note", data={"text": str(index)}
                )
            )
        for _ in range(25):
            factories.make_reminder(user, application_id=application.id)
        db.session.commit()

        counts = service.delete_counts(user.id, application.id)

        assert counts["events"] == service.TIMELINE_LIMIT + 6
        assert counts["reminders"] == 25
        assert counts["interviews"] == 0
        assert counts["snapshots"] == 0

    def test_detail_confirm_shows_real_counts(self, client, user, login):
        application = service.create_application(user.id, title="Bordro uzmanı")
        for _ in range(25):
            factories.make_reminder(user, application_id=application.id)
        login(client, user)
        html = client.get(f"/applications/{application.id}").get_data(as_text=True)
        assert "25 hatırlatmasıyla" in html

    def test_counts_of_foreign_application_are_404(self, user, other_user):
        from werkzeug.exceptions import NotFound

        theirs = service.create_application(other_user.id, title="Gizli")
        with pytest.raises(NotFound):
            service.delete_counts(user.id, theirs.id)


class TestIsolationExtras:
    def test_edit_cannot_attach_other_users_documents(self, client, user, other_user, login):
        mine = service.create_application(user.id, title="Bordro uzmanı")
        version = factories.make_resume_version(factories.make_resume(other_user))
        letter = factories.make_cover_letter(other_user)
        login(client, user)
        for field, value in (("resume_version_id", version.id), ("cover_letter_id", letter.id)):
            response = client.post(
                f"/applications/{mine.id}/edit",
                data={"title": "Bordro uzmanı", "channel": "other", field: str(value)},
            )
            assert response.status_code in (400, 404)
        db.session.refresh(mine)
        assert mine.resume_version_id is None
        assert mine.cover_letter_id is None

    def test_export_bundle_of_other_user_is_404(self, client, user, other_user, login):
        theirs = service.create_application(other_user.id, title="Gizli", stage=S.APPLIED)
        login(client, user)
        assert client.get(f"/applications/{theirs.id}/export.zip").status_code == 404

    def test_snapshot_pdf_of_other_user_is_404(self, client, user, other_user, login):
        theirs = service.create_application(other_user.id, title="Gizli", stage=S.APPLIED)
        snapshot = db.session.query(ApplicationSnapshot).filter_by(application_id=theirs.id).one()
        login(client, user)
        assert client.get(f"/applications/archive/{snapshot.id}/cv.pdf").status_code == 404

    def test_outreach_events_for_foreign_company_create_nothing(self, user, other_user):
        from werkzeug.exceptions import NotFound

        company = factories.make_company(other_user, "Başka Kurum")
        with pytest.raises(NotFound):
            service.record_outreach_sent(user.id, company.id, None)
        assert db.session.query(Application).count() == 0

    def test_no_response_rule_only_touches_each_users_own_rows(self, user, other_user, frozen_time):
        mine = _applied(user)
        theirs = _applied(other_user, "Gizli")
        service.set_rules(user.id, service.Rules(no_response_auto=True))
        frozen_time.tick(timedelta(days=30))

        service.run_no_response_rule()

        db.session.refresh(mine)
        db.session.refresh(theirs)
        assert mine.stage == S.NO_RESPONSE
        assert theirs.stage == S.APPLIED
        assert db.session.query(Notification).filter_by(user_id=user.id).count() == 0
        assert db.session.query(Notification).filter_by(user_id=other_user.id).count() == 1


class TestOutreachResurfacing:
    def _cold(self, user):
        company = factories.make_company(user, "Kuzey Sigorta")
        service.record_outreach_sent(user.id, company.id, None)
        return company, service.get_or_create_for_outreach(user.id, company.id)

    def test_new_mail_unarchives_and_restarts_the_wait(self, user):
        """Arşivlenmiş "yanıt yok" kaydına yeni e-posta gidince kayıt panoya döner, yeniden bekler."""
        company, application = self._cold(user)
        service.change_stage(user.id, application.id, S.NO_RESPONSE)
        service.archive_application(user.id, application.id)

        service.record_outreach_sent(user.id, company.id, None)

        db.session.refresh(application)
        assert application.archived_at is None
        assert application.stage == S.APPLIED

    def test_new_mail_does_not_reopen_a_rejected_application(self, user):
        company, application = self._cold(user)
        service.change_stage(user.id, application.id, S.REJECTED)

        service.record_outreach_sent(user.id, company.id, None)

        db.session.refresh(application)
        assert application.stage == S.REJECTED


class TestCompanyNameIsKept:
    def test_label_survives_company_deletion(self, user):
        company = factories.make_company(user, "Kuzey Sigorta")
        application = service.create_application(user.id, title="Bordro uzmanı", company_id=company.id)
        db.session.delete(company)
        db.session.commit()
        db.session.refresh(application)
        assert application.company_id is None
        assert application.company_label == "Kuzey Sigorta"

    def test_relinking_updates_the_stored_name(self, user):
        first = factories.make_company(user, "Kuzey Sigorta")
        second = factories.make_company(user, "Güney Lojistik")
        application = service.create_application(user.id, title="Bordro uzmanı", company_id=first.id)
        service.update_application(user.id, application.id, company_id=second.id)
        assert application.company_name == "Güney Lojistik"

    def test_edit_without_touching_the_company_does_not_recreate_a_deleted_one(self, client, user, login):
        from app.models.company import Company

        company = factories.make_company(user, "Kuzey Sigorta")
        application = service.create_application(user.id, title="Bordro uzmanı", company_id=company.id)
        db.session.delete(company)
        db.session.commit()
        login(client, user)

        response = client.post(
            f"/applications/{application.id}/edit",
            data={"title": "Kıdemli bordro uzmanı", "channel": "other", "company_name": "Kuzey Sigorta"},
        )

        assert response.status_code == 302
        assert db.session.query(Company).count() == 0
        db.session.refresh(application)
        assert application.title == "Kıdemli bordro uzmanı"
        assert application.company_label == "Kuzey Sigorta"


class TestFormChoices:
    def test_edit_keeps_linked_documents_outside_the_choice_limit(self, client, user, login, monkeypatch):
        resume = factories.make_resume(user)
        old = factories.make_resume_version(resume, label="eski")
        for index in range(3):
            factories.make_resume_version(resume, label=f"yeni-{index}")
        application = service.create_application(user.id, title="Bordro uzmanı", resume_version_id=old.id)
        monkeypatch.setattr(service, "DOCUMENT_CHOICE_LIMIT", 2)
        login(client, user)

        html = client.get(f"/applications/{application.id}/edit").get_data(as_text=True)
        assert "eski" in html
        response = client.post(
            f"/applications/{application.id}/edit",
            data={"title": "Bordro uzmanı", "channel": "other", "resume_version_id": str(old.id)},
        )
        assert response.status_code == 302
        db.session.refresh(application)
        assert application.resume_version_id == old.id

    def test_company_suggestions_list_only_own_companies(self, client, user, other_user, login):
        factories.make_company(user, "Kuzey Sigorta")
        factories.make_company(other_user, "Gizli Holding")
        login(client, user)
        for path in ("/applications/", "/applications/new", "/applications/list", "/reminders/new"):
            html = client.get(path).get_data(as_text=True)
            assert '<datalist id="sirket-adlari">' in html, path
            assert '<option value="Kuzey Sigorta">' in html, path
            assert "Gizli Holding" not in html, path

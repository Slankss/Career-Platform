"""Başvurular uçları: duman testleri, kiracı yalıtımı, formlar ve dışa aktarım."""

from __future__ import annotations

import io
import zipfile
from datetime import timedelta

import pytest

from app.core import prefs
from app.core.enums import ApplicationChannel, ApplicationStage, InterviewOutcome
from app.core.timeutil import utcnow
from app.extensions import db
from app.models.application import Application, ApplicationEvent, ApplicationSnapshot, Interview
from app.models.company import Company
from app.modules.applications import listing, service
from tests import factories

S = ApplicationStage


@pytest.fixture
def mine(user):
    return service.create_application(user.id, title="Bordro uzmanı", company_name="Kuzey Sigorta")


@pytest.fixture
def theirs(other_user):
    return service.create_application(other_user.id, title="Gizli başvuru", company_name="Başka Kurum")


# --- Duman testleri -------------------------------------------------------------------------------


class TestPages:
    def test_board_empty_state(self, client, user, login):
        login(client, user)
        html = client.get("/applications/").get_data(as_text=True)
        assert "Henüz başvuru yok" in html
        assert "Hızlı ekle" in html

    def test_board_lists_only_own_cards(self, client, user, login, mine, theirs):
        login(client, user)
        response = client.get("/applications/")
        html = response.get_data(as_text=True)
        assert response.status_code == 200
        assert "Bordro uzmanı" in html
        assert "Kuzey Sigorta" in html
        assert "Gizli başvuru" not in html
        assert "data-board" in html
        # Sürüklemenin klavye/dokunmatik karşılığı her kartta bulunur.
        assert "data-move-form" in html
        assert "Sortable.min.js" in html

    def test_board_hides_archived(self, client, user, login, mine):
        service.archive_application(user.id, mine.id)
        login(client, user)
        html = client.get("/applications/").get_data(as_text=True)
        assert 'id="card-' not in html

    def test_board_mobile_segment_selects_column(self, client, user, login, mine):
        login(client, user)
        html = client.get("/applications/?column=applied").get_data(as_text=True)
        assert 'data-column="applied"' in html
        assert 'class="board-column is-selected" aria-labelledby="col-applied"' in html

    def test_board_search(self, client, user, login, mine):
        service.create_application(user.id, title="Depo sorumlusu")
        login(client, user)
        html = client.get("/applications/?q=bordro").get_data(as_text=True)
        assert "Bordro uzmanı" in html
        assert "Depo sorumlusu" not in html

    def test_list_view(self, client, user, login, mine, theirs):
        login(client, user)
        response = client.get("/applications/list")
        html = response.get_data(as_text=True)
        assert response.status_code == 200
        assert "Bordro uzmanı" in html
        assert "Gizli başvuru" not in html

    def test_list_filters_and_reports_bad_syntax(self, client, user, login, mine):
        service.create_application(user.id, title="Depo sorumlusu", stage="applied")
        login(client, user)
        html = client.get("/applications/list?q=aşama:başvuruldu").get_data(as_text=True)
        assert "Depo sorumlusu" in html
        assert "Bordro uzmanı" not in html
        html = client.get("/applications/list?q=aşama:olmayan").get_data(as_text=True)
        assert "Anlaşılamayan süzgeç" in html

    def test_list_company_field_filters_and_stays_in_export_link(self, client, user, login, mine):
        service.create_application(user.id, title="Depo sorumlusu", company_name="Güney Depo")
        login(client, user)
        html = client.get("/applications/list?company=kuzey").get_data(as_text=True)
        assert "Bordro uzmanı" in html
        assert "Depo sorumlusu" not in html
        assert 'name="company"' in html
        assert 'value="kuzey"' in html
        assert "export.csv?company=kuzey" in html

    def test_list_empty_states(self, client, user, login):
        login(client, user)
        assert "Henüz başvuru yok" in client.get("/applications/list").get_data(as_text=True)
        assert "Süzgece uyan başvuru yok" in client.get("/applications/list?q=yok").get_data(as_text=True)

    def test_list_is_paginated(self, client, user, login):
        for number in range(30):
            factories.make_application(user, f"Başvuru {number:02d}")
        login(client, user)
        html = client.get("/applications/list?sort=title").get_data(as_text=True)
        assert "Başvuru 00" in html
        assert "Başvuru 29" not in html
        assert "Başvuru 29" in client.get("/applications/list?sort=title&page=2").get_data(as_text=True)

    def test_new_form(self, client, user, login):
        login(client, user)
        response = client.get("/applications/new")
        assert response.status_code == 200
        assert "Yeni başvuru" in response.get_data(as_text=True)

    def test_detail(self, client, user, login, mine):
        service.add_note(user.id, mine.id, "İK ile telefonda konuşuldu")
        factories.make_interview(mine)
        factories.make_reminder(user, application_id=mine.id, title="Belgeleri gönder")
        login(client, user)
        response = client.get(f"/applications/{mine.id}")
        html = response.get_data(as_text=True)
        assert response.status_code == 200
        assert "İK ile telefonda konuşuldu" in html
        assert "Başvuru kaydı oluşturuldu" in html
        assert "Belgeleri gönder" in html
        assert 'class="pipeline' in html
        assert "Taşı" in html

    def test_detail_of_side_stage_shows_outcome_on_pipeline(self, client, user, login, mine):
        service.change_stage(user.id, mine.id, "applied")
        service.change_stage(user.id, mine.id, "rejected")
        login(client, user)
        html = client.get(f"/applications/{mine.id}").get_data(as_text=True)
        assert "is-failed" in html

    def test_edit_form(self, client, user, login, mine):
        login(client, user)
        html = client.get(f"/applications/{mine.id}/edit").get_data(as_text=True)
        assert 'value="Bordro uzmanı"' in html
        assert 'value="Kuzey Sigorta"' in html

    def test_interview_forms(self, client, user, login, mine):
        interview = factories.make_interview(mine)
        login(client, user)
        assert client.get(f"/applications/{mine.id}/interviews/new").status_code == 200
        assert client.get(f"/applications/interviews/{interview.id}/edit").status_code == 200

    def test_archive_pages(self, client, user, login, mine):
        snapshot = service.create_snapshot(user.id, mine.id)
        login(client, user)
        html = client.get("/applications/archive").get_data(as_text=True)
        assert "Bordro uzmanı" in html
        assert "Aramaya uyan arşiv kaydı yok" in client.get("/applications/archive?q=zzz").get_data(
            as_text=True
        )
        response = client.get(f"/applications/archive/{snapshot.id}")
        assert response.status_code == 200
        assert "salt okunurdur" in response.get_data(as_text=True)

    def test_archive_empty(self, client, user, login):
        login(client, user)
        assert "Arşiv boş" in client.get("/applications/archive").get_data(as_text=True)

    def test_analytics(self, client, user, login, mine):
        service.change_stage(user.id, mine.id, "applied")
        login(client, user)
        response = client.get("/applications/analytics")
        html = response.get_data(as_text=True)
        assert response.status_code == 200
        assert "Küçük örneklem" in html
        assert "Aşamalar arası dönüşüm" in html
        assert client.get("/applications/analytics?channel=referral&date_from=bozuk").status_code == 200

    def test_analytics_empty(self, client, user, login):
        login(client, user)
        assert "Bu aralıkta başvuru yok" in client.get("/applications/analytics").get_data(as_text=True)

    def test_settings(self, client, user, login):
        login(client, user)
        response = client.get("/applications/settings")
        assert response.status_code == 200
        assert 'value="21"' in response.get_data(as_text=True)

    @pytest.mark.parametrize(
        "path",
        [
            "/applications/list",
            "/applications/new",
            "/applications/archive",
            "/applications/analytics",
            "/applications/settings",
            "/applications/export.csv",
        ],
    )
    def test_pages_require_login(self, client, path):
        response = client.get(path)
        assert response.status_code == 302
        assert response.headers["Location"].startswith("/auth/login")


# --- Kiracı yalıtımı ------------------------------------------------------------------------------


class TestTenantIsolation:
    @pytest.mark.parametrize(
        "path",
        [
            "/applications/{id}",
            "/applications/{id}/edit",
            "/applications/{id}/card",
            "/applications/{id}/export.zip",
            "/applications/{id}/interviews/new",
        ],
    )
    def test_get_other_users_application_is_404(self, client, user, login, theirs, path):
        login(client, user)
        assert client.get(path.format(id=theirs.id)).status_code == 404

    @pytest.mark.parametrize(
        ("path", "data"),
        [
            ("/applications/{id}/edit", {"title": "Ele geçirildi", "channel": "other"}),
            ("/applications/{id}/move", {"stage": "applied"}),
            ("/applications/{id}/note", {"text": "sızma"}),
            ("/applications/{id}/archive", {}),
            ("/applications/{id}/unarchive", {}),
            ("/applications/{id}/delete", {}),
            ("/applications/{id}/snapshot", {}),
            (
                "/applications/{id}/interviews/new",
                {
                    "scheduled_at": "2026-03-01T10:00",
                    "duration_minutes": "60",
                    "kind": "video",
                    "outcome": "pending",
                },
            ),
        ],
    )
    def test_post_to_other_users_application_is_404_and_changes_nothing(
        self, client, user, login, theirs, path, data
    ):
        events_before = db.session.query(ApplicationEvent).count()
        login(client, user)
        assert client.post(path.format(id=theirs.id), data=data).status_code == 404
        db.session.refresh(theirs)
        assert theirs.title == "Gizli başvuru"
        assert theirs.stage == S.SAVED
        assert theirs.archived_at is None
        assert db.session.query(ApplicationEvent).count() == events_before
        assert db.session.query(ApplicationSnapshot).count() == 0
        assert db.session.query(Interview).count() == 0

    def test_move_json_on_other_users_application_is_404(self, client, user, login, theirs):
        login(client, user)
        assert client.post(f"/applications/{theirs.id}/move", json={"stage": "applied"}).status_code == 404
        db.session.refresh(theirs)
        assert theirs.stage == S.SAVED

    def test_other_users_interview_is_404_and_untouched(self, client, user, login, theirs):
        interview = factories.make_interview(theirs)
        login(client, user)
        assert client.get(f"/applications/interviews/{interview.id}/edit").status_code == 404
        data = {
            "scheduled_at": "2026-03-01T10:00",
            "duration_minutes": "30",
            "kind": "phone",
            "outcome": "passed",
        }
        assert client.post(f"/applications/interviews/{interview.id}/edit", data=data).status_code == 404
        assert client.post(f"/applications/interviews/{interview.id}/delete").status_code == 404
        db.session.refresh(interview)
        assert interview.outcome == InterviewOutcome.PENDING
        assert interview.duration_minutes == 60

    def test_other_users_snapshot_is_404(self, client, user, other_user, login, theirs):
        snapshot = service.create_snapshot(other_user.id, theirs.id)
        login(client, user)
        assert client.get(f"/applications/archive/{snapshot.id}").status_code == 404
        assert client.get(f"/applications/archive/{snapshot.id}/cv.pdf").status_code == 404
        assert "Gizli başvuru" not in client.get("/applications/archive").get_data(as_text=True)

    def test_new_with_other_users_company_or_private_job_is_404(self, client, user, other_user, login):
        company = factories.make_company(other_user, "Yabancı Şirket")
        job = factories.make_job(other_user, "Özel ilan")
        login(client, user)
        assert client.get(f"/applications/new?company_id={company.id}").status_code == 404
        assert client.get(f"/applications/new?job_id={job.id}").status_code == 404

    def test_post_new_with_other_users_job_or_documents_is_404(self, client, user, other_user, login):
        job = factories.make_job(other_user, "Özel ilan")
        login(client, user)
        data = {"title": "Deneme", "channel": "other", "stage": "saved", "job_id": str(job.id)}
        assert client.post("/applications/new", data=data).status_code == 404
        assert db.session.query(Application).filter_by(user_id=user.id).count() == 0

    def test_list_filter_by_other_users_company_shows_nothing(self, client, user, other_user, login, theirs):
        company = factories.make_company(other_user, "Yabancı Şirket")
        theirs.company_id = company.id
        db.session.commit()
        login(client, user)
        html = client.get(f"/applications/list?company_id={company.id}").get_data(as_text=True)
        assert "Gizli başvuru" not in html

    def test_csv_export_is_scoped(self, client, user, login, mine, theirs):
        login(client, user)
        text = client.get("/applications/export.csv").data.decode("utf-8-sig")
        assert "Bordro uzmanı" in text
        assert "Gizli başvuru" not in text

    def test_saved_filters_are_per_user(self, client, user, other_user, login):
        listing.save_filter(other_user.id, "Onların süzgeci", "stage=applied")
        login(client, user)
        assert "Onların süzgeci" not in client.get("/applications/list").get_data(as_text=True)
        assert client.post("/applications/filters/0/delete").status_code == 404
        assert len(listing.saved_filters(other_user.id)) == 1

    def test_archive_finished_touches_only_own(self, client, user, other_user, login):
        own = factories.make_application(user, stage=S.REJECTED)
        foreign = factories.make_application(other_user, stage=S.REJECTED)
        login(client, user)
        client.post("/applications/archive-finished")
        db.session.refresh(own)
        db.session.refresh(foreign)
        assert own.archived_at is not None
        assert foreign.archived_at is None


# --- Formlar ve eylemler --------------------------------------------------------------------------


class TestCreateAndEdit:
    def test_create_links_existing_company(self, client, user, login):
        company = factories.make_company(user, "Kuzey Sigorta")
        login(client, user)
        data = {
            "title": "  Hasar   uzmanı ",
            "company_name": "kuzey sigorta",
            "channel": "referral",
            "stage": "saved",
            "referrer": "Elif Hanım",
            "source_url": "https://kariyer.example/ilan/7",
            "next_action": "CV gönder",
            "next_action_on": "2026-02-01",
        }
        response = client.post("/applications/new", data=data)
        application = db.session.query(Application).filter_by(user_id=user.id).one()
        assert response.status_code == 302
        assert response.headers["Location"].endswith(f"/applications/{application.id}")
        assert application.title == "Hasar uzmanı"
        assert application.company_id == company.id
        assert application.channel == ApplicationChannel.REFERRAL
        assert application.referrer == "Elif Hanım"
        assert application.next_action_at is not None

    def test_create_requires_title_and_valid_url(self, client, user, login):
        login(client, user)
        response = client.post("/applications/new", data={"title": "", "channel": "other", "stage": "saved"})
        assert response.status_code == 400
        assert "Bu alan zorunludur." in response.get_data(as_text=True)
        data = {"title": "Deneme", "channel": "other", "stage": "saved", "source_url": "javascript:alert(1)"}
        assert client.post("/applications/new", data=data).status_code == 400
        assert db.session.query(Application).count() == 0

    def test_new_is_prefilled_from_job_and_company(self, client, user, login):
        job = factories.make_job(
            None, "Lojistik planlama uzmanı", company_name="Ege Nakliyat", location_raw="İzmir"
        )
        company = factories.make_company(user, "Çınar Koleji")
        login(client, user)
        html = client.get(f"/applications/new?job_id={job.id}").get_data(as_text=True)
        assert 'value="Lojistik planlama uzmanı"' in html
        assert 'value="Ege Nakliyat"' in html
        assert f'name="job_id" type="hidden" value="{job.id}"' in html
        assert 'value="Çınar Koleji"' in client.get(f"/applications/new?company_id={company.id}").get_data(
            as_text=True
        )

    def test_create_from_job_keeps_job_link(self, client, user, login):
        job = factories.make_job(None, "Lojistik planlama uzmanı", company_name="Ege Nakliyat")
        login(client, user)
        data = {
            "title": job.title,
            "company_name": "Ege Nakliyat",
            "channel": "job_posting",
            "stage": "applied",
            "job_id": str(job.id),
        }
        client.post("/applications/new", data=data)
        application = db.session.query(Application).filter_by(user_id=user.id).one()
        assert application.job_id == job.id
        assert application.stage == S.APPLIED
        assert application.applied_at is not None
        # "Başvuruldu" ile oluşturulan kayıt için başvuru anı arşivi kendiliğinden alınır.
        assert db.session.query(ApplicationSnapshot).filter_by(application_id=application.id).count() == 1

    def test_quick_add_finds_or_creates_company(self, client, user, login):
        login(client, user)
        response = client.post(
            "/applications/quick-add", data={"title": "Hemşire", "company_name": "Şifa Hastanesi"}
        )
        assert response.status_code == 302
        application = db.session.query(Application).filter_by(user_id=user.id).one()
        assert application.title == "Hemşire"
        assert application.stage == S.SAVED
        assert application.company_label == "Şifa Hastanesi"
        company = db.session.query(Company).filter_by(user_id=user.id).one_or_none()
        if company is not None:
            assert application.company_id == company.id
        else:
            assert application.company_name == "Şifa Hastanesi"

    def test_quick_add_without_title_adds_nothing(self, client, user, login):
        login(client, user)
        response = client.post("/applications/quick-add", data={"title": "  "}, follow_redirects=True)
        assert "Bu alan zorunludur." in response.get_data(as_text=True)
        assert db.session.query(Application).count() == 0

    def test_edit_updates_fields_but_not_stage(self, client, user, login, mine):
        login(client, user)
        data = {
            "title": "Kıdemli bordro uzmanı",
            "company_name": "",
            "channel": "job_posting",
            "stage": "accepted",
            "salary_note": "Görüşülecek",
            "notes": "Yan haklar soruldu",
        }
        response = client.post(f"/applications/{mine.id}/edit", data=data)
        db.session.refresh(mine)
        assert response.status_code == 302
        assert mine.title == "Kıdemli bordro uzmanı"
        assert mine.company_label == ""
        assert mine.channel == ApplicationChannel.JOB_POSTING
        assert mine.salary_note == "Görüşülecek"
        assert mine.stage == S.SAVED

    def test_settings_save_and_validate(self, client, user, login):
        login(client, user)
        data = {"follow_up_days": "3", "no_response_days": "14", "no_response_auto": "y"}
        assert client.post("/applications/settings", data=data).status_code == 302
        rules = service.get_rules(user.id)
        assert (rules.follow_up_enabled, rules.follow_up_days) == (False, 3)
        assert (rules.no_response_days, rules.no_response_auto) == (14, True)
        assert rules.reply_moves_to_screening is False
        bad = client.post("/applications/settings", data={"follow_up_days": "0", "no_response_days": "14"})
        assert bad.status_code == 400
        assert service.get_rules(user.id).follow_up_days == 3


class TestActions:
    def test_move_with_form_redirects_back(self, client, user, login, mine):
        login(client, user)
        response = client.post(
            f"/applications/{mine.id}/move", data={"stage": "applied", "next": "/applications/?q=bordro"}
        )
        db.session.refresh(mine)
        assert response.headers["Location"] == "/applications/?q=bordro"
        assert mine.stage == S.APPLIED

    def test_move_ignores_external_next(self, client, user, login, mine):
        login(client, user)
        response = client.post(
            f"/applications/{mine.id}/move", data={"stage": "applied", "next": "https://kotu.example/"}
        )
        assert response.headers["Location"].endswith(f"/applications/{mine.id}")

    def test_move_json(self, client, user, login, mine):
        login(client, user)
        response = client.post(f"/applications/{mine.id}/move", json={"stage": "preparing"})
        assert response.get_json() == {
            "ok": True,
            "stage": "preparing",
            "label": "Hazırlanıyor",
            "counts": {**{stage.value: 0 for stage in S}, "preparing": 1},
        }

    def test_invalid_move_json_reports_error_and_keeps_stage(self, client, user, login, mine):
        login(client, user)
        response = client.post(f"/applications/{mine.id}/move", json={"stage": "accepted"})
        body = response.get_json()
        db.session.refresh(mine)
        assert response.status_code == 400
        assert body["ok"] is False
        assert body["code"] == "stage_transition"
        assert mine.stage == S.SAVED

    def test_move_requires_post(self, client, user, login, mine):
        login(client, user)
        assert client.get(f"/applications/{mine.id}/move").status_code == 405

    def test_card_fragment_lists_allowed_targets(self, client, user, login, mine):
        login(client, user)
        html = client.get(f"/applications/{mine.id}/card").get_data(as_text=True)
        assert html.lstrip().startswith("<li")
        assert 'data-allowed="preparing,applied,screening,interview,offer,withdrawn"' in html

    def test_note(self, client, user, login, mine):
        login(client, user)
        client.post(f"/applications/{mine.id}/note", data={"text": "Geri dönüş bekleniyor"})
        notes = [e for e in service.timeline_events(user.id, mine.id) if e.kind == "note"]
        assert [e.data["text"] for e in notes] == ["Geri dönüş bekleniyor"]
        response = client.post(f"/applications/{mine.id}/note", data={"text": ""}, follow_redirects=True)
        assert "Bu alan zorunludur." in response.get_data(as_text=True)

    def test_archive_unarchive_and_delete(self, client, user, login, mine):
        login(client, user)
        client.post(f"/applications/{mine.id}/archive", data={"next": "/applications/list"})
        db.session.refresh(mine)
        assert mine.archived_at is not None
        client.post(f"/applications/{mine.id}/unarchive")
        db.session.refresh(mine)
        assert mine.archived_at is None
        application_id = mine.id
        assert client.post(f"/applications/{application_id}/delete").status_code == 302
        assert db.session.get(Application, application_id) is None
        assert db.session.query(ApplicationEvent).filter_by(application_id=application_id).count() == 0

    def test_snapshot_on_demand(self, client, user, login, mine):
        login(client, user)
        response = client.post(f"/applications/{mine.id}/snapshot")
        snapshot = db.session.query(ApplicationSnapshot).one()
        assert response.headers["Location"].endswith(f"/applications/archive/{snapshot.id}")

    def test_snapshot_pdf_download(self, client, user, login, mine):
        from app.core import files

        stored = files.save_bytes(user.id, "snapshots", b"%PDF-1.4\n%%EOF\n", "cv.pdf")
        with_pdf = factories.make_application_snapshot(mine, resume_pdf=stored.stored_name)
        without_pdf = factories.make_application_snapshot(mine)
        login(client, user)
        response = client.get(f"/applications/archive/{with_pdf.id}/cv.pdf")
        assert response.status_code == 200
        assert response.data.startswith(b"%PDF")
        assert client.get(f"/applications/archive/{without_pdf.id}/cv.pdf").status_code == 404

    def test_interview_create_edit_delete(self, client, user, login, mine):
        service.change_stage(user.id, mine.id, "applied")
        login(client, user)
        data = {
            "scheduled_at": "2026-03-01T10:00",
            "duration_minutes": "45",
            "kind": "hr",
            "outcome": "pending",
            "location": "https://gorusme.example/oda",
            "move_stage": "y",
        }
        response = client.post(f"/applications/{mine.id}/interviews/new", data=data)
        interview = db.session.query(Interview).one()
        db.session.refresh(mine)
        assert response.status_code == 302
        assert interview.duration_minutes == 45
        # Form saati kullanıcının diliminde (Europe/Istanbul, UTC+3) yorumlanır.
        assert interview.scheduled_at.hour == 7
        assert mine.stage == S.INTERVIEW

        edit = {**data, "outcome": "passed", "duration_minutes": "50"}
        client.post(f"/applications/interviews/{interview.id}/edit", data=edit)
        db.session.refresh(interview)
        assert interview.outcome == InterviewOutcome.PASSED

        assert client.post(f"/applications/interviews/{interview.id}/delete").status_code == 302
        assert db.session.query(Interview).count() == 0

    def test_interview_form_validation(self, client, user, login, mine):
        login(client, user)
        data = {"scheduled_at": "", "duration_minutes": "2", "kind": "video", "outcome": "pending"}
        response = client.post(f"/applications/{mine.id}/interviews/new", data=data)
        assert response.status_code == 400
        assert db.session.query(Interview).count() == 0


class TestFiltersAndExport:
    def test_save_open_and_delete_filter(self, client, user, login, mine):
        login(client, user)
        response = client.post(
            "/applications/filters", data={"name": "Bekleyenler", "query": "stage=applied&page=3&kotu=1"}
        )
        assert response.headers["Location"].endswith("/applications/list?stage=applied")
        assert prefs.get_pref(user.id, listing.SAVED_FILTERS_KEY) == [
            {"name": "Bekleyenler", "query": "stage=applied"}
        ]
        html = client.get("/applications/list").get_data(as_text=True)
        assert "Bekleyenler" in html
        assert "/applications/list?stage=applied" in html
        client.post("/applications/filters/0/delete")
        assert listing.saved_filters(user.id) == []

    def test_save_filter_needs_name_and_query(self, client, user, login):
        login(client, user)
        response = client.post(
            "/applications/filters", data={"name": "Boş", "query": ""}, follow_redirects=True
        )
        assert "önce listeyi süzün" in response.get_data(as_text=True)
        assert listing.saved_filters(user.id) == []

    def test_csv_export_respects_filters(self, client, user, login, mine):
        service.create_application(user.id, title="=TOPLA(A1)", stage="applied")
        login(client, user)
        response = client.get("/applications/export.csv?stage=applied")
        text = response.data.decode("utf-8-sig")
        assert response.mimetype == "text/csv"
        assert "attachment" in response.headers["Content-Disposition"]
        assert text.splitlines()[0].startswith("Unvan;Şirket;Aşama")
        assert "'=TOPLA(A1)" in text
        assert "Bordro uzmanı" not in text

    def test_zip_bundle(self, client, user, login, mine):
        job = factories.make_job(
            None, "Bordro uzmanı", description_text="Aranan nitelikler: bordro, SGK mevzuatı"
        )
        service.update_application(user.id, mine.id, job_id=job.id)
        service.change_stage(user.id, mine.id, "applied")
        service.schedule_interview(user.id, mine.id, scheduled_at=utcnow() + timedelta(days=2))
        login(client, user)
        response = client.get(f"/applications/{mine.id}/export.zip")
        assert response.mimetype == "application/zip"
        archive = zipfile.ZipFile(io.BytesIO(response.data))
        names = set(archive.namelist())
        assert {"basvuru.html", "basvuru.json", "arsiv-01/ilan.txt"} <= names
        html = archive.read("basvuru.html").decode("utf-8")
        assert "Bordro uzmanı" in html
        assert "SGK mevzuatı" in html
        assert "<script" not in html
        assert "SGK mevzuatı" in archive.read("arsiv-01/ilan.txt").decode("utf-8")


class TestNavigation:
    def test_palette_search_finds_own_applications(self, app, client, user, login, mine, theirs):
        from app.core import nav

        providers = {provider.key: provider for provider in nav.search_providers()}
        with app.test_request_context():
            results = providers["applications"].fn(user.id, "bordro", 5)
            assert [result.label for result in results] == ["Bordro uzmanı"]
            assert results[0].url == f"/applications/{mine.id}"
            assert providers["applications"].fn(user.id, "gizli", 5) == []
            assert providers["applications"].fn(user.id, "  ", 5) == []

    def test_nav_and_command_endpoints_exist(self, app):
        from app.modules import applications

        endpoints = [link.endpoint for link in applications.NAV.links]
        endpoints += [command.endpoint for command in applications.COMMANDS]
        assert all(endpoint in app.view_functions for endpoint in endpoints)

"""İlanlar uçları: duman testleri, oturum kapısı, kiracı yalıtımı ve temel akışlar."""

from __future__ import annotations

import pytest
from sqlalchemy import func, select

from app.core.enums import JobStatus, SavedJobState, TaskStatus
from app.core.errors import DomainError
from app.core.timeutil import utcnow
from app.extensions import db
from app.integrations.job_sources import url_import
from app.models import Company, TaskRun
from app.models.job import AtsBoard, JobPosting, JobSourceState, SavedJob, SavedSearch
from app.modules.jobs import live, service, trends
from tests import factories
from tests.modules.jobs.conftest import make_normalized


def _count(model) -> int:
    return db.session.scalar(select(func.count()).select_from(model))


@pytest.fixture
def world(user, other_user):
    """Ortak bir ilan, kullanıcının özel ilanı ve başka kullanıcının özel kayıtları."""
    shared = factories.make_job(
        title="Muhasebe Uzmanı",
        company_name="Örnek Mali Müşavirlik",
        skills=["Muhasebe", "Bordro"],
        description_html="<p>Bordro ve <strong>e-fatura</strong> deneyimi aranıyor.</p>",
        description_text="Bordro ve e-fatura deneyimi aranıyor.",
        location_raw="İzmir",
        city="İzmir",
    )
    own = factories.make_job(user, title="Hemşire", company_name="Örnek Hastanesi")
    foreign = factories.make_job(other_user, title="Gizli Depo Sorumlusu", company_name="Başka Lojistik")
    return {
        "shared": shared,
        "own": own,
        "foreign": foreign,
        "own_search": factories.make_saved_search(user, name="İzmir muhasebe", query="konum:izmir muhasebe"),
        "foreign_search": factories.make_saved_search(other_user, name="Gizli arama", query="depo"),
        "foreign_run": factories.make_task_run(other_user, kind="jobs.fetch", title="Başkasının çekimi"),
        "foreign_live": factories.make_task_run(
            other_user,
            kind=live.TASK_KIND,
            title="Başkasının araması",
            status=TaskStatus.DONE,
            result={"jobs": [live.serialize(make_normalized("jooble", 1))], "errors": []},
        ),
        "foreign_company": factories.make_company(other_user, "Başka Lojistik"),
    }


PAGES = (
    "/jobs/",
    "/jobs/?q=muhasebe+konum:izmir&sort=match&workplace=remote",
    "/jobs/recommended",
    "/jobs/saved",
    "/jobs/saved?state=hidden",
    "/jobs/mine",
    "/jobs/new",
    "/jobs/searches",
    "/jobs/live",
    "/jobs/sources",
    "/jobs/boards",
    "/jobs/alerts",
    "/jobs/trends",
    "/jobs/trends?period=month",
    "/jobs/trends/skill?skill=Bordro",
)


class TestSmoke:
    @pytest.mark.parametrize("path", PAGES)
    def test_page_renders_empty(self, client, user, login, path):
        login(client, user)
        response = client.get(path)
        assert response.status_code == 200, path
        assert "<script>" not in response.text

    @pytest.mark.parametrize("path", PAGES)
    def test_page_renders_with_data(self, client, user, login, world, resume, path):
        factories.make_career_profile(user, skills=["Muhasebe", "Bordro"], target_titles=["Muhasebe uzmanı"])
        factories.make_saved_job(user, world["shared"], note="Pazartesi ara")
        factories.make_ats_board(company_name="Örnek Kurum", added_by_user_id=user.id, job_count=3)
        trends.compute(user.id)
        login(client, user)
        response = client.get(path)
        assert response.status_code == 200, path

    @pytest.mark.parametrize("path", PAGES)
    def test_page_requires_login(self, client, path):
        response = client.get(path)
        assert response.status_code == 302
        assert "/auth/login" in response.headers["Location"]

    def test_detail_shows_sanitised_description_match_and_actions(self, client, user, login, world, resume):
        factories.make_career_profile(user, skills=["Muhasebe"], target_titles=["Muhasebe uzmanı"])
        world[
            "shared"
        ].description_html = "<p>Bordro</p><img src=x onerror=alert(1)><script>alert(1)</script>"
        world["shared"].skills = ["Muhasebe", "Bordro", "E-fatura", "Excel"]
        db.session.commit()
        login(client, user)
        html = client.get(f"/jobs/{world['shared'].id}").text
        assert "<p>Bordro</p>" in html
        assert "onerror" not in html
        assert "alert(1)" not in html
        assert "4 becerinin 1&#39;i eşleşiyor" in html
        assert f"/jobs/{world['shared'].id}/save" in html

    def test_own_job_detail_edit_and_task_pages_render(self, client, user, login, world):
        run = factories.make_task_run(user, kind="jobs.fetch", title="İlan çekimi")
        login(client, user)
        assert "Sil" in client.get(f"/jobs/{world['own'].id}").text
        assert client.get(f"/jobs/{world['own'].id}/edit").status_code == 200
        assert client.get(f"/jobs/searches/{world['own_search'].id}/edit").status_code == 200
        assert client.get(f"/jobs/tasks/{run.id}").status_code == 200

    def test_index_lists_shared_and_own_but_not_foreign(self, client, user, login, world):
        login(client, user)
        html = client.get("/jobs/").text
        assert "Muhasebe Uzmanı" in html
        assert "Hemşire" in html
        assert "Gizli Depo Sorumlusu" not in html

    def test_invalid_filter_is_reported(self, client, user, login):
        login(client, user)
        html = client.get("/jobs/?q=kıdem:bilinmeyen").text
        assert "Geçersiz süzgeç" in html

    def test_nav_and_commands_point_to_real_endpoints(self, app):
        from app.modules import jobs

        endpoints = {rule.endpoint for rule in app.url_map.iter_rules()}
        for link in jobs.NAV.links:
            assert link.endpoint in endpoints, link.endpoint
        for command in jobs.COMMANDS:
            assert command.endpoint in endpoints, command.endpoint


class TestTenantIsolation:
    """Kimlik alan her uç: başkasının özel kaydı 404 döner ve değişmez."""

    @pytest.mark.parametrize(
        "path",
        [
            "/jobs/{foreign}",
            "/jobs/{foreign}/edit",
            "/jobs/searches/{foreign_search}",
            "/jobs/tasks/{foreign_run}",
            "/jobs/searches/{foreign_search}/edit",
            "/jobs/live?run={foreign_live}",
            "/jobs/?company_id={foreign_company}",
            "/jobs/?search_id={foreign_search}",
        ],
    )
    def test_get_foreign_record_is_404(self, client, user, login, world, path):
        login(client, user)
        url = path.format(**{key: value.id for key, value in world.items()})
        assert client.get(url).status_code == 404

    @pytest.mark.parametrize(
        "path",
        [
            "/jobs/{foreign}/save",
            "/jobs/{foreign}/hide",
            "/jobs/{foreign}/clear",
            "/jobs/{foreign}/note",
            "/jobs/{foreign}/edit",
            "/jobs/{foreign}/delete",
            "/jobs/searches/{foreign_search}/edit",
            "/jobs/searches/{foreign_search}/notify",
            "/jobs/searches/{foreign_search}/delete",
            "/jobs/live/{foreign_live}/save",
        ],
    )
    def test_post_foreign_record_is_404(self, client, user, login, world, path):
        login(client, user)
        url = path.format(**{key: value.id for key, value in world.items()})
        data = {"note": "x", "index": "0", "title": "Ele geçirildi", "name": "Ele geçirildi", "notify": "1"}
        assert client.post(url, data=data).status_code == 404
        assert db.session.get(JobPosting, world["foreign"].id).title == "Gizli Depo Sorumlusu"
        assert db.session.get(SavedSearch, world["foreign_search"].id).name == "Gizli arama"
        assert _count(SavedJob) == 0
        assert (
            db.session.scalar(
                select(func.count()).select_from(JobPosting).where(JobPosting.owner_user_id == user.id)
            )
            == 1
        )

    def test_shared_job_cannot_be_edited_or_deleted(self, client, user, login, world):
        login(client, user)
        assert client.get(f"/jobs/{world['shared'].id}/edit").status_code == 404
        assert client.post(f"/jobs/{world['shared'].id}/delete").status_code == 404
        assert db.session.get(JobPosting, world["shared"].id) is not None

    def test_detect_ats_rejects_foreign_company(self, client, user, login, world):
        login(client, user)
        response = client.post("/jobs/detect-ats", data={"company_id": world["foreign_company"].id})
        assert response.status_code == 404
        assert client.post("/jobs/detect-ats", data={"company_id": "abc"}).status_code == 404

    def test_board_added_by_someone_else_cannot_be_managed(self, client, user, other_user, login):
        board = factories.make_ats_board(added_by_user_id=other_user.id)
        login(client, user)
        for action in ("toggle", "delete", "fetch"):
            assert client.post(f"/jobs/boards/{board.id}/{action}", data={"enabled": "0"}).status_code == 404
        assert db.session.get(AtsBoard, board.id).enabled is True

    def test_source_toggle_is_admin_only(self, client, user, admin_user, login, sources):
        sources("fake_feed")
        login(client, user)
        assert client.post("/jobs/sources/fake_feed/toggle", data={"enabled": "0"}).status_code == 403
        assert _count(JobSourceState) == 0
        login(client, admin_user)
        assert client.post("/jobs/sources/fake_feed/toggle", data={"enabled": "0"}).status_code == 302
        assert db.session.scalar(select(JobSourceState)).enabled is False
        assert client.post("/jobs/sources/yok/toggle", data={"enabled": "0"}).status_code == 404

    def test_published_job_and_search_are_readable_but_not_writable(self, client, user, login, world):
        factories.publish(world["foreign"])
        factories.publish(world["foreign_search"])
        login(client, user)
        assert client.get(f"/jobs/{world['foreign'].id}").status_code == 200
        assert client.get(f"/jobs/searches/{world['foreign_search'].id}").status_code == 302
        assert client.get(f"/jobs/{world['foreign'].id}/edit").status_code == 404
        assert client.post(f"/jobs/searches/{world['foreign_search'].id}/delete").status_code == 404

    def test_oversized_id_is_404(self, client, user, login):
        login(client, user)
        assert client.get(f"/jobs/{2**70}").status_code == 404
        assert client.get(f"/jobs/?company_id={2**70}").status_code == 200


class TestJobActions:
    def test_save_note_hide_and_clear(self, client, user, login, world):
        login(client, user)
        job_id = world["shared"].id
        assert client.post(f"/jobs/{job_id}/save").status_code == 302
        saved = db.session.scalar(select(SavedJob).where(SavedJob.user_id == user.id))
        assert saved.state == SavedJobState.SAVED
        client.post(f"/jobs/{job_id}/note", data={"note": "Pazartesi ara"})
        db.session.refresh(saved)
        assert saved.note == "Pazartesi ara"
        client.post(f"/jobs/{job_id}/hide")
        db.session.refresh(saved)
        assert saved.state == SavedJobState.HIDDEN
        assert "Muhasebe Uzmanı" not in client.get("/jobs/").text
        assert "Muhasebe Uzmanı" in client.get("/jobs/saved?state=hidden").text
        client.post(f"/jobs/{job_id}/clear")
        assert _count(SavedJob) == 0

    def test_state_changes_need_post(self, client, user, login, world):
        login(client, user)
        for action in ("save", "hide", "clear", "note", "delete"):
            assert client.get(f"/jobs/{world['shared'].id}/{action}").status_code == 405

    def test_open_redirect_is_refused(self, client, user, login, world):
        login(client, user)
        response = client.post(f"/jobs/{world['shared'].id}/save?next=https://kotu.example.com/")
        assert "kotu.example.com" not in response.headers["Location"]


class TestPrivateJobs:
    def test_paste_text_creates_private_job(self, client, user, login):
        login(client, user)
        response = client.post(
            "/jobs/new",
            data={
                "text-text": "Sevkiyat Planlama Uzmanı\nDepo yönetimi ve SAP deneyimi aranıyor. " * 3,
                "text-company": "Örnek Lojistik",
            },
        )
        assert response.status_code == 302
        job = db.session.scalar(select(JobPosting).where(JobPosting.owner_user_id == user.id))
        assert job.company_name == "Örnek Lojistik"
        assert job.is_published is False
        assert response.headers["Location"].endswith(f"/jobs/{job.id}")

    def test_empty_text_is_rejected_with_message(self, client, user, login):
        login(client, user)
        response = client.post("/jobs/new", data={"text-text": ""})
        assert response.status_code == 400
        assert _count(JobPosting) == 0

    def test_url_import_creates_job(self, client, user, login, monkeypatch):
        monkeypatch.setattr(
            url_import,
            "import_from_url",
            lambda url, **_: make_normalized(url_import.SOURCE, 7, url=url, title="Diş Hekimi"),
        )
        login(client, user)
        response = client.post("/jobs/new/url", data={"url-url": "https://kariyer.example.org/ilan/7"})
        job = db.session.scalar(select(JobPosting).where(JobPosting.owner_user_id == user.id))
        assert job.title == "Diş Hekimi"
        assert response.headers["Location"].endswith(f"/jobs/{job.id}")

    def test_blocked_site_asks_to_paste_without_fetching(self, client, user, login, monkeypatch):
        def _never(*_args, **_kwargs):
            raise AssertionError("Engelli site için ağ isteği yapılmamalı")

        monkeypatch.setattr(url_import, "import_from_url", _never)
        login(client, user)
        response = client.post(
            "/jobs/new/url", data={"url-url": "https://www.linkedin.com/jobs/view/1"}, follow_redirects=True
        )
        assert "yapıştırın" in response.text
        assert _count(TaskRun) == 0

    def test_failed_import_suggests_pasting(self, client, user, login, monkeypatch):
        def _fail(*_args, **_kwargs):
            raise DomainError("Sayfada ilan bilgisi bulunamadı. Metni yapıştırın.", code="paste_required")

        monkeypatch.setattr(url_import, "import_from_url", _fail)
        login(client, user)
        response = client.post(
            "/jobs/new/url", data={"url-url": "https://kariyer.example.org/ilan/8"}, follow_redirects=True
        )
        assert "Metni yapıştırın" in response.text
        assert _count(JobPosting) == 0

    def test_edit_and_delete_own_job(self, client, user, login, world):
        login(client, user)
        job_id = world["own"].id
        response = client.post(
            f"/jobs/{job_id}/edit",
            data={
                "title": "Yoğun Bakım Hemşiresi",
                "company_name": "Örnek Hastanesi",
                "description": "Gece vardiyası.",
            },
        )
        assert response.status_code == 302
        assert db.session.get(JobPosting, job_id).title == "Yoğun Bakım Hemşiresi"
        assert client.post(f"/jobs/{job_id}/delete").status_code == 302
        assert db.session.get(JobPosting, job_id) is None


class TestSavedSearches:
    def test_create_open_toggle_and_delete(self, client, user, login):
        login(client, user)
        response = client.post(
            "/jobs/searches",
            data={"name": "Uzaktan muhasebe", "q": "muhasebe", "workplace": "remote", "notify": "y"},
        )
        assert response.status_code == 302
        row = db.session.scalar(select(SavedSearch).where(SavedSearch.user_id == user.id))
        assert row.notify is True
        opened = client.get(f"/jobs/searches/{row.id}")
        assert "workplace=remote" in opened.headers["Location"]
        assert f"search_id={row.id}" in opened.headers["Location"]
        assert client.get(opened.headers["Location"]).status_code == 200
        client.post(f"/jobs/searches/{row.id}/notify", data={"notify": "0"})
        db.session.refresh(row)
        assert row.notify is False
        client.post(f"/jobs/searches/{row.id}/edit", data={"name": "Yeni ad", "query": "bordro"})
        db.session.refresh(row)
        assert (row.name, row.query) == ("Yeni ad", "bordro")
        client.post(f"/jobs/searches/{row.id}/delete")
        assert _count(SavedSearch) == 0

    def test_missing_name_shows_message(self, client, user, login):
        login(client, user)
        response = client.post("/jobs/searches", data={"name": "", "q": "x"}, follow_redirects=True)
        assert _count(SavedSearch) == 0
        assert response.status_code == 200


class TestSourcesAndBoards:
    def test_fetch_now_runs_task_with_log(self, client, user, login, sources):
        sources(
            "fake_feed", [make_normalized("fake_feed", 1), make_normalized("fake_feed", 2, title="Avukat")]
        )
        login(client, user)
        response = client.post("/jobs/sources/fetch")
        run = db.session.scalar(select(TaskRun).where(TaskRun.kind == "jobs.fetch"))
        assert run.status == TaskStatus.DONE
        assert response.headers["Location"].startswith(f"/jobs/tasks/{run.id}")
        assert _count(JobPosting) == 2
        page = client.get(response.headers["Location"])
        assert page.status_code == 200
        assert "Fake Feed" in page.text

    def test_fetch_unknown_source_is_404(self, client, user, login, sources):
        login(client, user)
        assert client.post("/jobs/sources/fetch", data={"source": "yok"}).status_code == 404

    def test_add_board_by_url_toggle_and_delete(self, client, user, login):
        login(client, user)
        response = client.post("/jobs/boards", data={"target": "https://boards.greenhouse.io/ornekkurum"})
        assert response.status_code == 302
        board = db.session.scalar(select(AtsBoard))
        assert (board.ats_type, board.slug, board.added_by_user_id) == ("greenhouse", "ornekkurum", user.id)
        client.post("/jobs/boards", data={"target": "https://boards.greenhouse.io/ornekkurum"})
        assert _count(AtsBoard) == 1
        job = factories.make_job(source="greenhouse", board_id=board.id)
        client.post(f"/jobs/boards/{board.id}/toggle", data={"enabled": "0"})
        db.session.refresh(board)
        assert board.enabled is False
        client.post(f"/jobs/boards/{board.id}/delete")
        assert _count(AtsBoard) == 0
        assert db.session.get(JobPosting, job.id).status == JobStatus.CLOSED

    def test_unrecognised_board_input_shows_message(self, client, user, login):
        login(client, user)
        response = client.post("/jobs/boards", data={"target": "bir şey"}, follow_redirects=True)
        assert "Pano bulunamadı" in response.text
        assert _count(AtsBoard) == 0

    def test_detect_ats_uses_known_careers_url(self, client, user, login):
        """Şirket sayfasındaki düğmenin gönderdiği istek: pano eklenir, sonuç şirket kaydına yazılır ve
        şirketin gerçek sayfasında görünür (şirketler modülüne karşı, sahteleme yok)."""
        company = factories.make_company(user, "Örnek Kurum", careers_url="https://jobs.lever.co/ornekkurum")
        login(client, user)
        response = client.post("/jobs/detect-ats", data={"company_id": company.id})
        assert response.status_code == 302
        assert response.headers["Location"].endswith(f"/companies/{company.id}")
        board = db.session.scalar(select(AtsBoard))
        assert (board.ats_type, board.slug) == ("lever", "ornekkurum")
        db.session.expire_all()
        stored = db.session.get(Company, company.id)
        assert (stored.ats_type, stored.ats_slug) == ("lever", "ornekkurum")
        assert stored.ats_checked_at is not None
        page = client.get(response.headers["Location"])
        assert page.status_code == 200
        assert "ornekkurum" in page.get_data(as_text=True)

    def test_detect_ats_rejects_bad_and_foreign_company_ids(self, client, user, other_user, login):
        foreign = factories.make_company(other_user, "Başka Kurum", careers_url="https://jobs.lever.co/baska")
        login(client, user)
        for value in ("", "abc", "0", "-1", str(2**70), str(foreign.id)):
            assert client.post("/jobs/detect-ats", data={"company_id": value}).status_code == 404, value
        assert _count(AtsBoard) == 0
        db.session.expire_all()
        assert db.session.get(Company, foreign.id).ats_type is None

    def test_detect_ats_without_any_url_explains(self, client, user, login):
        company = factories.make_company(user, "Adressiz Kurum", website=None, domain=None)
        login(client, user)
        response = client.post("/jobs/detect-ats", data={"company_id": company.id}, follow_redirects=True)
        assert "web sitesini" in response.text


class TestLiveSearch:
    def test_search_shows_results_and_saves_one(self, client, user, login, sources):
        sources(
            "fake_live",
            [make_normalized("fake_live", 1, title="Eczacı", attribution="Örnek Arama")],
            mode="live_search",
            attribution="Örnek Arama",
        )
        login(client, user)
        response = client.post("/jobs/live", data={"keywords": "eczacı"})
        run = db.session.scalar(select(TaskRun).where(TaskRun.kind == live.TASK_KIND))
        assert response.headers["Location"].endswith(f"run={run.id}")
        assert _count(JobPosting) == 0
        html = client.get(f"/jobs/live?run={run.id}").text
        assert "Eczacı" in html
        assert "Örnek Arama" in html
        assert client.post(f"/jobs/live/{run.id}/save", data={"index": "0"}).status_code == 302
        job = db.session.scalar(select(JobPosting))
        assert (job.owner_user_id, job.title, job.attribution) == (user.id, "Eczacı", "Örnek Arama")
        assert client.post(f"/jobs/live/{run.id}/save", data={"index": "9"}).status_code == 404

    def test_second_search_inside_cooldown_is_refused(self, client, user, login, sources):
        sources("fake_live", [], mode="live_search")
        login(client, user)
        client.post("/jobs/live", data={"keywords": "eczacı"})
        response = client.post("/jobs/live", data={"keywords": "eczacı"}, follow_redirects=True)
        assert _count(TaskRun) == 1
        assert response.status_code == 200


class TestAlertsAndTrends:
    def test_alert_settings_are_off_by_default_and_saved(self, client, user, login):
        from app.modules.jobs import alerts

        account = factories.make_mail_account(user)
        login(client, user)
        assert alerts.get_settings(user.id).enabled is False
        # Kural hatası bildirim olur ve forma dönülür (çekirdek yardımcı POST sonrası 303 kullanır).
        refused = client.post("/jobs/alerts/scan")
        assert refused.status_code == 303
        assert refused.headers["Location"].endswith("/jobs/alerts")
        assert _count(TaskRun) == 0
        response = client.post(
            "/jobs/alerts",
            data={"enabled": "y", "mail_account_id": account.id, "senders": "uyari@ilan.example.com"},
        )
        assert response.status_code == 302
        settings = alerts.get_settings(user.id)
        assert (settings.enabled, settings.mail_account_id) == (True, account.id)
        assert settings.senders == ["uyari@ilan.example.com"]

    def test_alert_settings_reject_foreign_mail_account(self, client, user, other_user, login):
        from app.modules.jobs import alerts

        factories.make_mail_account(user)
        foreign = factories.make_mail_account(other_user)
        login(client, user)
        response = client.post("/jobs/alerts", data={"enabled": "y", "mail_account_id": foreign.id})
        assert response.status_code == 400
        assert alerts.get_settings(user.id).enabled is False

    def test_trend_refresh_computes_snapshot(self, client, user, login, world, resume):
        factories.make_career_profile(user, skills=["Muhasebe"], target_titles=["Muhasebe uzmanı"])
        login(client, user)
        assert client.post("/jobs/trends/refresh").status_code == 302
        view = trends.load(user.id)
        assert view.sample_total == 1
        html = client.get("/jobs/trends").text
        assert "Bordro" in html
        assert "Örnek küçük" in html
        assert "Muhasebe Uzmanı" in client.get("/jobs/trends/skill?skill=Bordro").text

    def test_trend_skill_needs_a_skill(self, client, user, login):
        login(client, user)
        assert client.get("/jobs/trends/skill").status_code == 404


class TestAppliedJobLinksToItsApplication:
    """ "Başvuruldu" ilanın sayfasından başvuruya gidilebilmeli; başvuru yoksa yenisi açılabilmeli."""

    def _applied(self, user, job):
        from app.modules.applications import service as applications_service

        application = applications_service.create_application(user.id, title=job.title, job_id=job.id)
        assert service.saved_states(user.id, [job.id])[job.id].state == SavedJobState.APPLIED
        return application

    def test_single_application_is_linked(self, client, user, other_user, login, world):
        job = world["shared"]
        application = self._applied(user, job)
        foreign = factories.make_application(other_user, "Başkasının başvurusu", job_id=job.id)
        login(client, user)
        html = client.get(f"/jobs/{job.id}").text
        assert "Başvuruldu" in html
        assert f'href="/applications/{application.id}"' in html
        assert "Başvuruyu aç" in html
        assert f"/applications/{foreign.id}" not in html
        assert "Başkasının başvurusu" not in html
        assert "Başvuruya dönüştür" not in html

    def test_several_applications_are_listed(self, client, user, login, world):
        job = world["shared"]
        first = self._applied(user, job)
        second = factories.make_application(user, "İkinci başvuru", job_id=job.id)
        login(client, user)
        html = client.get(f"/jobs/{job.id}").text
        assert f'href="/applications/{first.id}"' in html
        assert f'href="/applications/{second.id}"' in html
        assert "İkinci başvuru" in html

    def test_applied_state_without_an_application_offers_a_new_one(self, client, user, login, world):
        """Başvuru silinince ilan "Başvuruldu" kalır; boş bir köşe yerine yeniden başvuru açılabilmeli."""
        from app.modules.applications import service as applications_service

        job = world["shared"]
        application = self._applied(user, job)
        applications_service.delete_application(user.id, application.id)
        assert service.applications_for(user.id, job.id) == []
        login(client, user)
        html = client.get(f"/jobs/{job.id}").text
        assert "Başvuruldu" in html
        assert "Başvuruya dönüştür" in html
        assert f"/applications/new?job_id={job.id}" in html

    def test_applications_for_is_scoped_to_the_user(self, user, other_user, world):
        job = world["shared"]
        mine = factories.make_application(user, "Benim", job_id=job.id)
        factories.make_application(other_user, "Onun", job_id=job.id)
        factories.make_application(user, "Başka ilan", job_id=world["own"].id)
        assert [row.id for row in service.applications_for(user.id, job.id)] == [mine.id]
        assert service.applications_for(other_user.id, world["own"].id) == []


class TestMatchCardWording:
    COOK_TEXT = (
        "Aşçı arıyoruz. Sıcak mutfak deneyimi olan, menü planlama, ekip içi iletişim ve vardiyalı "
        "çalışma düzenine uyum sağlayabilecek bir çalışma arkadaşı. Hijyen kurallarına hakimiyet "
        "tercih sebebi."
    )
    NONE_FOUND = "İlanda sözlükteki becerilerden bulunamadı"

    def test_posting_with_one_or_two_dictionary_skills_does_not_claim_none_were_found(
        self, client, user, login
    ):
        factories.make_career_profile(user, skills=["Hasta bakımı"], target_titles=["Hemşire"])
        job = factories.make_job(
            title="Aşçı", skills=["Aşçılık", "Vardiyalı çalışma"], description_text=self.COOK_TEXT
        )
        login(client, user)
        html = client.get(f"/jobs/{job.id}").text
        assert "İlanda geçen beceriler" in html
        assert self.NONE_FOUND not in html
        assert "ilan metnindeki sözcüklerle genişletildi" in html
        assert "İlanda geçen sözcük" in html
        assert "beceri ve anahtar sözcüğün" in html

    def test_list_names_only_dictionary_skills_as_missing(self, client, user, login):
        factories.make_career_profile(user, skills=["Servis"], target_titles=["Aşçı"])
        factories.make_job(
            title="Aşçı", skills=["Aşçılık", "Vardiyalı çalışma"], description_text=self.COOK_TEXT
        )
        login(client, user)
        html = client.get("/jobs/recommended").text
        assert "Eksik: Aşçılık, Vardiyalı çalışma" in html
        assert "beceri daha" not in html
        assert "sıcak" not in html

    def test_posting_without_dictionary_skills_keeps_the_none_found_note(self, client, user, login):
        factories.make_career_profile(user, skills=["Hasta bakımı"], target_titles=["Hemşire"])
        job = factories.make_job(title="Peyzaj Mimarı", skills=[], description_text=self.COOK_TEXT)
        login(client, user)
        html = client.get(f"/jobs/{job.id}").text
        assert self.NONE_FOUND in html
        assert "İlanda geçen beceriler" not in html


class TestIntegrationPoints:
    def test_publish_registry_knows_job_kinds(self, app):
        from app.modules.community import registry

        assert registry.get_kind("job").clone_fn is service.clone_job
        assert registry.get_kind("saved_search").clone_fn is service.clone_search

    def test_palette_search_and_status_bar(self, app, user, world):
        from app.modules import jobs

        with app.test_request_context("/"):
            results = jobs.search_entities(user.id, "muhasebe", 5)
            assert [item.label for item in results] == ["Muhasebe Uzmanı"]
            assert jobs.saved_status(user.id) is None
            factories.make_saved_job(user, world["shared"])
            assert jobs.saved_status(user.id).value == "1"

    def test_first_seen_is_recent(self, world):
        assert world["shared"].first_seen_at <= utcnow()

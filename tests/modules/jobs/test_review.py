"""İnceleme turunda bulunan hataların testleri: süzgeç olumsuzlaması, görünürlük, pano sınırı, yalıtım."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select

from app.core.enums import JobStatus, SavedJobState, Seniority, TaskStatus
from app.core.errors import DomainError
from app.core.tasks import start_task
from app.extensions import db
from app.integrations.job_sources import _common as common
from app.models import Notification
from app.models.job import AtsBoard, JobPosting, SavedJob, SavedSearch
from app.modules.community import service as community
from app.modules.jobs import alerts, live, matching, polling, search, service, tasks, trends
from tests import factories
from tests.modules.jobs.conftest import make_normalized


def _titles(user_id: int, query: str, **args: str) -> set[str]:
    params = search.parse_params({"q": query, **args})
    return {job.title for job in db.session.scalars(search.browse_query(user_id, params))}


class TestNegatedFilters:
    """`-anahtar:değer` değeri bilinmeyen ilanları da dışarıda bırakmamalı (SQL'de NOT NULL = NULL)."""

    def test_negated_seniority_keeps_jobs_without_seniority(self, user):
        factories.make_job(title="Kıdemi belirsiz", seniority=None)
        factories.make_job(title="Stajyer ilanı", seniority=Seniority.INTERN)
        factories.make_job(title="Kıdemli ilan", seniority=Seniority.SENIOR)
        assert _titles(user.id, "-kıdem:stajyer") == {"Kıdemi belirsiz", "Kıdemli ilan"}

    def test_negated_country_and_employment_keep_unknown_values(self, user):
        factories.make_job(title="Ülkesi belirsiz", country=None)
        factories.make_job(title="Almanya ilanı", country="DE")
        factories.make_job(title="Türkiye ilanı", country="TR")
        assert _titles(user.id, "-ülke:DE") == {"Ülkesi belirsiz", "Türkiye ilanı"}
        assert _titles(user.id, "-tür:staj") == {"Ülkesi belirsiz", "Almanya ilanı", "Türkiye ilanı"}

    def test_negated_text_still_excludes_matches(self, user):
        factories.make_job(title="Stajyer muhasebeci")
        factories.make_job(title="Muhasebe uzmanı")
        assert _titles(user.id, "muhasebe -stajyer") == {"Muhasebe uzmanı"}


class TestSourceFilterAndDuplicates:
    def test_source_filter_shows_the_twin_from_that_source(self, user):
        """Kopya gizleme, kaynağa göre süzerken o kaynağın kaydını yok etmemeli."""
        factories.make_job(title="Depo sorumlusu", source="kaynak_a", dedupe_hash="h1")
        factories.make_job(title="Depo sorumlusu", source="kaynak_b", dedupe_hash="h1")
        everything = list(db.session.scalars(search.browse_query(user.id, search.parse_params({}))))
        assert len(everything) == 1
        only_b = list(
            db.session.scalars(search.browse_query(user.id, search.parse_params({"source": "kaynak_b"})))
        )
        assert [job.source for job in only_b] == ["kaynak_b"]


class TestSavedVisibility:
    def test_counts_ignore_jobs_that_are_no_longer_visible(self, user, other_user):
        """Yayından kaldırılan ilan listede görünmez; sayaç da onu saymamalı."""
        job = factories.make_job(other_user, title="Yayınlanan ilan")
        factories.publish(job)
        service.save_job(user.id, job.id)
        assert service.saved_counts(user.id)["saved"] == 1
        community.unpublish(other_user.id, "job", job.id)
        assert service.saved_counts(user.id)["saved"] == 0
        params = search.parse_params({})
        assert list(db.session.scalars(search.saved_query(user.id, params))) == []

    def test_unpublished_job_is_not_counted_in_trend_scope(self, user, other_user, resume, frozen_time):
        job = factories.make_job(other_user, title="Yayınlanan ilan", skills=["Bordro"])
        factories.publish(job)
        service.save_job(user.id, job.id)
        community.unpublish(other_user.id, "job", job.id)
        assert trends.compute(user.id) == 0


class TestSavedSearchSafety:
    def test_search_args_ignore_unknown_filter_keys(self, user):
        """Süzgeç sözlüğü `url_for` parametresi olur: yalnız bilinen anahtarlar geçmeli."""
        row = factories.make_saved_search(
            user, query="muhasebe", filters={"workplace": "remote", "_external": "1", "search_id": "999"}
        )
        assert service.search_args(row) == {"workplace": "remote", "q": "muhasebe"}

    def test_clone_drops_unknown_filter_keys(self, user, other_user):
        row = factories.make_saved_search(
            other_user, query="depo", filters={"workplace": "remote", "_anchor": "x"}, notify=True
        )
        factories.publish(row)
        copy = community.clone(user.id, "saved_search", row.id)
        assert copy.filters == {"workplace": "remote"}
        assert copy.notify is False
        assert copy.user_id == user.id

    def test_open_foreign_published_search_redirects_only_with_known_args(
        self, client, user, other_user, login
    ):
        row = factories.make_saved_search(other_user, query="depo", filters={"_external": "1", "days": "7"})
        factories.publish(row)
        login(client, user)
        location = client.get(f"/jobs/searches/{row.id}").headers["Location"]
        assert location.startswith("/jobs/?")
        assert "_external" not in location
        assert "days=7" in location

    def test_own_new_private_job_does_not_trigger_its_own_notification(self, user, frozen_time):
        factories.make_saved_search(user, name="Muhasebe", query="muhasebe", notify=True)
        frozen_time.tick(60)
        factories.make_job(user, title="Muhasebe uzmanı", source="manual")
        frozen_time.tick(60)
        assert service.notify_saved_searches() == 0
        assert db.session.scalar(select(func.count()).select_from(Notification)) == 0


class TestBoardLimit:
    def test_user_cannot_add_unlimited_shared_boards(self, user, other_user, sources, monkeypatch):
        sources("greenhouse", requires_target=True)
        monkeypatch.setattr(polling, "MAX_BOARDS_PER_USER", 2)
        polling.add_board(user.id, "greenhouse", "bir")
        polling.add_board(user.id, "greenhouse", "iki")
        with pytest.raises(DomainError) as error:
            polling.add_board(user.id, "greenhouse", "uc")
        assert error.value.code == "board_limit"
        # Var olan pano yeniden istenirse sınır hata vermez; başka kullanıcı kendi sınırını kullanır.
        assert polling.add_board(user.id, "greenhouse", "bir")[1] is False
        assert polling.add_board(other_user.id, "greenhouse", "uc")[1] is True

    def test_admin_is_not_limited(self, admin_user, sources, monkeypatch):
        sources("greenhouse", requires_target=True)
        monkeypatch.setattr(polling, "MAX_BOARDS_PER_USER", 1)
        polling.add_board(admin_user.id, "greenhouse", "bir")
        assert polling.add_board(admin_user.id, "greenhouse", "iki")[1] is True


class TestTenantIsolationExtras:
    def test_private_job_cannot_be_published_or_cloned_by_others(self, user, other_user):
        job = factories.make_job(other_user, title="Gizli ilan")
        with pytest.raises(Exception) as error:
            community.publish(user.id, "job", job.id)
        assert getattr(error.value, "code", 404) == 404
        with pytest.raises(Exception) as error:
            community.clone(user.id, "job", job.id)
        assert getattr(error.value, "code", 404) == 404
        db.session.refresh(job)
        assert job.visibility.value == "private"
        assert (
            db.session.scalar(
                select(func.count()).select_from(JobPosting).where(JobPosting.owner_user_id == user.id)
            )
            == 0
        )

    def test_clone_does_not_carry_private_links(self, user, other_user):
        company = factories.make_company(other_user, "Sahibin şirketi")
        board = factories.make_ats_board()
        job = factories.make_job(
            other_user,
            title="Yayınlanan ilan",
            company_id=company.id,
            board_id=board.id,
            raw={"gizli": "ham veri"},
        )
        factories.make_saved_job(other_user, job, note="Sahibin özel notu")
        factories.publish(job)
        copy = community.clone(user.id, "job", job.id)
        assert copy.owner_user_id == user.id
        assert copy.company_id is None
        assert copy.board_id is None
        assert copy.raw == {}
        assert copy.visibility.value == "private"
        assert (
            db.session.scalar(select(func.count()).select_from(SavedJob).where(SavedJob.user_id == user.id))
            == 0
        )

    def test_published_job_page_hides_owner_note_and_company(self, client, user, other_user, login):
        company = factories.make_company(other_user, "Sahibin gizli şirket kaydı")
        job = factories.make_job(other_user, title="Yayınlanan ilan", company_id=company.id)
        factories.make_saved_job(other_user, job, note="Sahibin özel notu")
        factories.publish(job)
        login(client, user)
        html = client.get(f"/jobs/{job.id}").text
        assert "Yayınlanan ilan" in html
        assert "Sahibin özel notu" not in html
        assert "Sahibin gizli şirket kaydı" not in html
        assert f"/jobs/{job.id}/edit" not in html
        assert f"/jobs/{job.id}/delete" not in html

    def test_board_fetch_task_with_foreign_board_is_refused(self, user, other_user, sources):
        """Görev doğrudan yabancı pano kimliğiyle başlatılsa da pano çekilmez."""
        source = sources("greenhouse", requires_target=True)
        board = factories.make_ats_board(added_by_user_id=other_user.id)
        run = start_task(user.id, "jobs.fetch", "Pano çekimi", tasks.fetch_now, board_id=board.id)
        assert run.status == TaskStatus.FAILED
        assert source.calls == []
        assert db.session.get(AtsBoard, board.id).last_polled_at is None

    def test_saved_search_of_other_user_never_notifies_me(self, user, other_user, frozen_time):
        factories.make_saved_search(other_user, name="Depo", query="depo", notify=True)
        frozen_time.tick(60)
        factories.make_job(title="Depo sorumlusu")
        frozen_time.tick(60)
        assert service.notify_saved_searches() == 1
        rows = list(db.session.scalars(select(Notification)))
        assert [row.user_id for row in rows] == [other_user.id]

    def test_hide_and_note_do_not_change_other_users_rows(self, client, user, other_user, login):
        job = factories.make_job(title="Ortak ilan")
        theirs = factories.make_saved_job(other_user, job, note="Onların notu")
        login(client, user)
        assert client.post(f"/jobs/{job.id}/hide").status_code == 302
        assert client.post(f"/jobs/{job.id}/note", data={"note": "Benim notum"}).status_code == 302
        assert client.post(f"/jobs/{job.id}/clear").status_code == 302
        db.session.refresh(theirs)
        assert theirs.note == "Onların notu"
        assert theirs.state == SavedJobState.SAVED


class TestCsrf:
    POSTS = (
        "/jobs/{job}/save",
        "/jobs/{job}/hide",
        "/jobs/{job}/clear",
        "/jobs/{job}/note",
        "/jobs/{own}/delete",
        "/jobs/{own}/edit",
        "/jobs/new",
        "/jobs/new/url",
        "/jobs/searches",
        "/jobs/searches/{search}/edit",
        "/jobs/searches/{search}/notify",
        "/jobs/searches/{search}/delete",
        "/jobs/live",
        "/jobs/live/1/save",
        "/jobs/sources/fetch",
        "/jobs/sources/x/toggle",
        "/jobs/boards",
        "/jobs/boards/{board}/toggle",
        "/jobs/boards/{board}/delete",
        "/jobs/boards/{board}/fetch",
        "/jobs/detect-ats",
        "/jobs/alerts",
        "/jobs/alerts/scan",
        "/jobs/trends/refresh",
    )

    def test_every_post_needs_a_csrf_token(self, app_factory):
        app = app_factory(WTF_CSRF_ENABLED=True)
        with app.app_context():
            user = factories.make_user()
            ids = {
                "job": factories.make_job(title="Ortak ilan").id,
                "own": factories.make_job(user, title="Benim ilanım").id,
                "search": factories.make_saved_search(user).id,
                "board": factories.make_ats_board(added_by_user_id=user.id).id,
            }
            client = app.test_client()
            with client.session_transaction() as session:
                session["_user_id"] = user.get_id()
                session["_fresh"] = True
            for path in self.POSTS:
                response = client.post(path.format(**ids), data={"enabled": "0", "name": "x"})
                assert response.status_code == 400, path
            assert db.session.get(JobPosting, ids["own"]) is not None
            assert db.session.get(SavedSearch, ids["search"]) is not None
            assert db.session.get(AtsBoard, ids["board"]).enabled is True
            assert db.session.scalar(select(func.count()).select_from(SavedJob)) == 0


class TestBoardScopedIds:
    @pytest.fixture
    def ats(self, sources):
        return sources("fake_ats", kind="ats", requires_target=True, label="Sahte ATS")

    def test_two_boards_with_the_same_job_id_do_not_overwrite_each_other(self, user, ats):
        """İki pano aynı kimliği verirse ikisi de ayrı ilan olarak kalmalı; biri diğerini kapatmamalı."""
        first, _ = polling.add_board(user.id, "fake_ats", "birinci")
        second, _ = polling.add_board(user.id, "fake_ats", "ikinci")

        def fetch(*, query=None, credentials=None, target=None):
            title = "Avukat" if target["slug"] == "birinci" else "Eczacı"
            return [make_normalized("fake_ats", 1, title=title, company_name=target["slug"])]

        ats.fetch = fetch
        for _ in range(2):
            assert polling.fetch_board(first.id, force=True).closed == 0
            assert polling.fetch_board(second.id, force=True).closed == 0
        rows = {
            job.board_id: (job.title, job.status)
            for job in db.session.scalars(select(JobPosting).order_by(JobPosting.id))
        }
        assert rows == {first.id: ("Avukat", JobStatus.OPEN), second.id: ("Eczacı", JobStatus.OPEN)}

    def test_repeated_fetch_of_the_same_objects_keeps_one_row(self, user, ats):
        board, _ = polling.add_board(user.id, "fake_ats", "birinci")
        ats.jobs = [make_normalized("fake_ats", 1)]
        polling.fetch_board(board.id, force=True)
        polling.fetch_board(board.id, force=True)
        assert [job.source_job_id for job in db.session.scalars(select(JobPosting))] == ["birinci:n-1"]

    def test_overlong_job_id_is_shortened_consistently(self, user, ats):
        board, _ = polling.add_board(user.id, "fake_ats", "birinci")
        ats.jobs = [make_normalized("fake_ats", 1, source_job_id="x" * 300)]
        polling.fetch_board(board.id, force=True)
        assert polling.fetch_board(board.id, force=True).closed == 0
        job = db.session.scalar(select(JobPosting))
        assert job.status == JobStatus.OPEN
        assert len(job.source_job_id) <= 200


class TestAlertSenders:
    def test_domains_are_accepted_and_match_subdomains(self, user, fake_mail):
        account = factories.make_mail_account(user)
        saved = alerts.save_settings(
            user.id,
            enabled=True,
            mail_account_id=account.id,
            senders=["Kurum.Example.com", "@baska.example.org", "uyari@ilan.example.com", "bozuk", "a b.com"],
        )
        assert saved.senders == ["kurum.example.com", "baska.example.org", "uyari@ilan.example.com"]
        body = "Diş Hekimi\nÖrnek Klinik\nhttps://kariyer.kurum.example.com/jobs/1234567"
        fake_mail.add_reply("bildirim@posta.kurum.example.com", "Yeni ilan", body_text=body)
        fake_mail.add_reply("biri@sahtekurum.example.com", "Yeni ilan", body_text=body)
        result = alerts.scan(user.id)
        # Benzer adlı başka alan adının iletisi kutudan hiç istenmez (gönderen süzgeci okuyucuya verilir).
        assert (result.mails, result.alerts) == (1, 1)


class TestMatchingDetails:
    def test_excluded_word_matches_from_word_start_only(self, user, resume):
        factories.make_career_profile(user, target_titles=["Editör"], exclude_keywords=["it", "staj"])
        ctx = matching.build_context(user.id)
        editor = factories.make_job(title="Editör", description_text="Kredi ve limit raporları hazırlanır.")
        intern = factories.make_job(title="Stajyer editör", description_text="Metin düzeltme.")
        assert matching.match_job(editor, ctx).excluded == []
        assert matching.match_job(intern, ctx).excluded == ["staj"]

    def test_ranking_uses_short_scan_but_page_shows_full_match(self, client, user, login, resume):
        """Sıralama metnin başıyla yapılır; sayfadaki karşılaştırma tam metinle hesaplanır."""
        resume["text"] = "narkoz"
        factories.make_career_profile(user, target_titles=["Anestezi teknikeri"])
        filler = "Vardiya düzeni ve ekip çalışması. " * 60
        factories.make_job(title="Anestezi teknikeri", description_text=filler + " narkoz narkoz narkoz")
        login(client, user)
        job = db.session.scalar(select(JobPosting))
        ctx = matching.build_context(user.id)
        quick = matching.rank_jobs([job], ctx)[0][1]
        full = matching.match_job(job, ctx)
        assert "narkoz" not in " ".join(quick.matched + quick.missing)
        assert "narkoz" in " ".join(full.matched + full.missing)
        assert "narkoz" in client.get("/jobs/recommended").text

    def test_ranking_many_long_postings_stays_fast(self, user, resume):
        import time

        factories.make_career_profile(user, target_titles=["Hemşire"])
        ctx = matching.build_context(user.id)
        text = "Hasta bakımı, vardiya planlama ve ilaç takibi konusunda deneyim aranıyor. " * 80
        jobs = [
            JobPosting(
                source="t", source_job_id=str(n), title=f"Hemşire {n}", description_text=text, skills=[]
            )
            for n in range(matching.CANDIDATE_LIMIT)
        ]
        started = time.perf_counter()
        matching.rank_jobs(jobs, ctx)
        assert time.perf_counter() - started < 1.5


class TestLiveResults:
    def test_serialized_result_keeps_only_http_links(self, app):
        job = make_normalized("jooble", 1, url="javascript:alert(1)", apply_url="data:text/html,x")
        data = live.serialize(job)
        assert data["url"] == ""
        assert data["apply_url"] is None
        assert live.serialize(make_normalized("jooble", 2))["url"].startswith("https://")


class TestSourcesPage:
    def test_interval_label_reads_naturally(self, app):
        assert polling.interval_label(1440) == "günde bir"
        assert polling.interval_label(360) == "6 saatte bir"
        assert polling.interval_label(60) == "saatte bir"
        assert polling.interval_label(45) == "45 dakikada bir"

    def test_page_shows_attribution_and_missing_key(self, client, user, login, sources):
        sources("fake_feed", label="Örnek akış", attribution="Örnek Akış A.Ş.", min_interval_minutes=360)
        sources("fake_keyed", label="Anahtarlı kaynak", needs_key=True)
        login(client, user)
        html = client.get("/jobs/sources").text
        assert "Atıf: Örnek Akış A.Ş." in html
        assert "6 saatte bir" in html
        assert "Anahtar girilmemiş" in html
        assert "/jobs/sources/fake_feed/toggle" not in html  # yönetici değil


class TestClosedJobs:
    def test_palette_and_browse_skip_closed_jobs(self, user):
        factories.make_job(title="Kapalı muhasebe ilanı", status=JobStatus.CLOSED)
        assert service.search_jobs(user.id, "muhasebe", 10) == []
        assert _titles(user.id, "muhasebe") == set()
        assert _titles(user.id, "muhasebe durum:hepsi") == {"Kapalı muhasebe ilanı"}


class TestBoardDetailBudget:
    """Kaynak her turda sınırlı ayrıntı çeker: kayıtlı açıklama özetle ezilmez."""

    @pytest.fixture
    def ats(self, sources):
        return sources("fake_ats", kind="ats", requires_target=True, label="Sahte ATS")

    def test_snippet_does_not_overwrite_a_stored_description(self, user, ats):
        board, _ = polling.add_board(user.id, "fake_ats", "birinci")
        full = "Uzun ve ayrıntılı bir görev tanımı; nitelikler ve sorumluluklar burada yazar."
        ats.jobs = [make_normalized("fake_ats", 1, description_text=full, is_snippet=False)]
        polling.fetch_board(board.id, force=True)
        ats.jobs = [make_normalized("fake_ats", 1, description_text="", is_snippet=True, title="Yeni unvan")]
        polling.fetch_board(board.id, force=True)
        job = db.session.scalar(select(JobPosting))
        assert job.description_text == full
        assert job.is_snippet is False
        assert job.title == "Yeni unvan"

    def test_full_record_still_replaces_a_snippet(self, user, ats):
        board, _ = polling.add_board(user.id, "fake_ats", "birinci")
        ats.jobs = [make_normalized("fake_ats", 1, description_text="", is_snippet=True)]
        polling.fetch_board(board.id, force=True)
        ats.jobs = [make_normalized("fake_ats", 1, description_text="Tam metin geldi.", is_snippet=False)]
        polling.fetch_board(board.id, force=True)
        job = db.session.scalar(select(JobPosting))
        assert (job.description_text, job.is_snippet) == ("Tam metin geldi.", False)

    def test_known_ids_are_the_detailed_open_jobs_without_prefix(self, user, ats):
        board, _ = polling.add_board(user.id, "fake_ats", "birinci")
        seen: list[list[str]] = []

        def fetch(*, query=None, credentials=None, target=None):
            seen.append(sorted(target["known_ids"]))
            return [
                make_normalized("fake_ats", 1, description_text="Tam metin.", is_snippet=False),
                make_normalized("fake_ats", 2, description_text="", is_snippet=True),
            ]

        ats.fetch = fetch
        polling.fetch_board(board.id, force=True)
        polling.fetch_board(board.id, force=True)
        assert seen == [[], ["n-1"]]

    def test_list_cut_at_the_cap_does_not_close_the_rest(self, user, ats):
        board, _ = polling.add_board(user.id, "fake_ats", "birinci")
        ats.jobs = [make_normalized("fake_ats", number) for number in range(1, 13)]
        polling.fetch_board(board.id, force=True)
        rows = [make_normalized("fake_ats", number) for number in range(1, 11)]
        ats.fetch = lambda **_: common.job_list(rows, truncated=True)
        assert polling.fetch_board(board.id, force=True).closed == 0
        ats.fetch = lambda **_: common.job_list(rows, truncated=False)
        assert polling.fetch_board(board.id, force=True).closed == 2

    def test_cut_list_closes_only_jobs_unseen_for_a_long_time(self, user, ats, frozen_time):
        board, _ = polling.add_board(user.id, "fake_ats", "birinci")
        ats.jobs = [make_normalized("fake_ats", number) for number in range(1, 4)]
        polling.fetch_board(board.id, force=True)
        rows = [make_normalized("fake_ats", 1)]
        ats.fetch = lambda **_: common.job_list(rows, truncated=True)
        frozen_time.tick(timedelta(days=polling.TRUNCATED_STALE_DAYS + 1))
        assert polling.fetch_board(board.id, force=True).closed == 2

    def test_snippet_keeps_detail_only_fields(self, user, ats):
        board, _ = polling.add_board(user.id, "fake_ats", "birinci")
        expires = datetime(2030, 1, 1, tzinfo=UTC)
        ats.jobs = [
            make_normalized(
                "fake_ats", 1, is_snippet=False, country="TR", city="İstanbul", expires_at=expires,
                employment_type="full_time", tags=["Satış"], location_raw="İstanbul",
            )
        ]  # fmt: skip
        polling.fetch_board(board.id, force=True)
        ats.jobs = [make_normalized("fake_ats", 1, description_text="", is_snippet=True)]
        polling.fetch_board(board.id, force=True)
        job = db.session.scalar(select(JobPosting))
        assert (job.country, job.city, job.location_raw, job.tags) == (
            "TR",
            "İstanbul",
            "İstanbul",
            ["Satış"],
        )
        assert job.expires_at == expires
        assert job.employment_type is not None

    def test_case_sensitive_board_names_are_separate_boards(self, user, ats):
        ats.slug_case_sensitive = True
        wrong, _ = polling.add_board(user.id, "fake_ats", "acme.wd3.careers")
        right, created = polling.add_board(user.id, "fake_ats", "acme.wd3.Careers")
        assert created is True
        assert right.id != wrong.id

    def test_detail_is_refreshed_periodically(self, user, ats, frozen_time):
        board, _ = polling.add_board(user.id, "fake_ats", "birinci")
        seen: list[list[str]] = []

        def fetch(*, query=None, credentials=None, target=None):
            seen.append(list(target["known_ids"]))
            return [make_normalized("fake_ats", 1, description_text="Tam metin.", is_snippet=False)]

        ats.fetch = fetch
        for _ in range(polling.DETAIL_REFRESH_DAYS + 1):
            polling.fetch_board(board.id, force=True)
            frozen_time.tick(timedelta(days=1))
        assert seen[1:].count([]) == 1

"""Canlı arama, e-posta uyarıları, beceri trendi ve periyodik işler."""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import func, select

from app.core.enums import TaskStatus
from app.core.errors import DomainError, NotFoundError
from app.core.tasks import periodic_jobs, start_task
from app.core.timeutil import utcnow
from app.extensions import db
from app.integrations.job_sources._common import SourceError
from app.integrations.mail.base import MailTemporaryError
from app.models import Notification, TaskRun
from app.models.job import JobPosting, SavedJob, SkillTrendSnapshot
from app.modules.jobs import alerts, live, service, tasks, trends
from tests import factories
from tests.modules.jobs.conftest import make_normalized


def _count(model) -> int:
    return db.session.scalar(select(func.count()).select_from(model))


class TestLiveSearch:
    def test_results_are_returned_but_not_stored(self, user, sources):
        source = sources(
            "fake_live",
            [
                make_normalized(
                    "fake_live", 1, title="Eczacı", description_html="<p>Uzun metin</p>", raw={"a": 1}
                )
            ],
            mode="live_search",
        )
        result = live.run_search(
            user.id, keywords="  eczacı ", location="İzmir", country="tr", remote_only=True
        )
        assert _count(JobPosting) == 0
        assert result["query"] == {"keywords": "eczacı", "location": "İzmir", "remote_only": True}
        assert result["errors"] == []
        item = result["jobs"][0]
        assert (item["title"], item["description_html"], item["raw"]) == ("Eczacı", "", {})
        query = source.calls[0]["query"]
        assert (query.keywords, query.location, query.country, query.remote_only) == (
            ("eczacı",),
            "İzmir",
            "TR",
            True,
        )

    def test_failing_source_is_reported_and_others_still_answer(self, user, sources):
        broken = sources("a_live", mode="live_search", label="Bozuk Arama")
        broken.error = SourceError("Servis yanıt vermedi.")
        sources("b_live", [make_normalized("b_live", 1)], mode="live_search")
        result = live.run_search(user.id, keywords="eczacı")
        assert result["errors"] == ["Bozuk Arama: Servis yanıt vermedi."]
        assert len(result["jobs"]) == 1

    def test_source_selection_and_availability(self, user, sources):
        first = sources("a_live", [make_normalized("a_live", 1)], mode="live_search")
        second = sources("b_live", [make_normalized("b_live", 1)], mode="live_search")
        keyed = sources("c_live", mode="live_search", needs_key=True)
        live.run_search(user.id, keywords="eczacı", sources=["b_live", "c_live"])
        assert (len(first.calls), len(second.calls), keyed.calls) == (0, 1, [])
        ready = {item.provider.name: item.ready for item in live.live_sources()}
        assert ready == {"a_live": True, "b_live": True, "c_live": False}

    def test_empty_query_and_no_source_are_refused(self, user, sources):
        with pytest.raises(DomainError):
            live.run_search(user.id, keywords="eczacı")
        sources("fake_live", mode="live_search")
        with pytest.raises(DomainError):
            live.run_search(user.id, keywords="   ")

    def test_cooldown_is_per_user(self, user, other_user, sources, frozen_time):
        sources("fake_live", mode="live_search")
        live.check_cooldown(user.id)
        live.run_search(user.id, keywords="eczacı")
        with pytest.raises(DomainError) as excinfo:
            live.check_cooldown(user.id)
        assert excinfo.value.status_code == 429
        live.check_cooldown(other_user.id)
        frozen_time.tick(timedelta(seconds=live.COOLDOWN_SECONDS))
        live.check_cooldown(user.id)

    def test_task_keeps_results_and_single_posting_is_saved_with_attribution(self, user, other_user, sources):
        sources(
            "fake_live",
            [make_normalized("fake_live", 1, title="Eczacı", attribution="Örnek Arama")],
            mode="live_search",
        )
        run = start_task(user.id, live.TASK_KIND, "Canlı arama", tasks.live_search, keywords="eczacı")
        assert run.status == TaskStatus.DONE
        results = live.run_results(run)
        assert [item["title"] for item in results] == ["Eczacı"]
        assert live.stored_keys(user.id, results) == {}
        job = live.save_result(user.id, run.id, 0)
        assert (job.owner_user_id, job.attribution, job.is_published) == (user.id, "Örnek Arama", False)
        assert live.stored_keys(user.id, results) == {("fake_live", "n-1"): job.id}
        assert live.save_result(user.id, run.id, 0).id == job.id
        assert _count(JobPosting) == 1
        assert _count(SavedJob) == 1
        with pytest.raises(NotFoundError):
            live.save_result(other_user.id, run.id, 0)
        with pytest.raises(NotFoundError):
            live.save_result(user.id, run.id, 5)

    def test_other_task_kinds_are_not_live_runs(self, user):
        run = factories.make_task_run(user, kind="jobs.fetch")
        with pytest.raises(NotFoundError):
            live.get_run(user.id, run.id)


ALERT_TEXT = (
    "Sizin için yeni ilanlar\n\n"
    "Muhasebe Uzmanı\nÖrnek Mali Müşavirlik\nİzmir, Türkiye\n"
    "https://www.linkedin.com/comm/jobs/view/3912345678/?trackingId=abc\n"
)


class TestEmailAlerts:
    @pytest.fixture
    def account(self, user):
        return factories.make_mail_account(user)

    def test_off_by_default(self, user, account, fake_mail):
        assert alerts.get_settings(user.id).enabled is False
        with pytest.raises(DomainError):
            alerts.scan(user.id)
        assert alerts.scan_all() == 0

    def test_enabling_needs_an_own_mail_account(self, user, other_user, account):
        foreign = factories.make_mail_account(other_user)
        with pytest.raises(DomainError):
            alerts.save_settings(user.id, enabled=True, mail_account_id=None, senders=[])
        with pytest.raises(DomainError):
            alerts.save_settings(user.id, enabled=True, mail_account_id=foreign.id, senders=[])
        saved = alerts.save_settings(
            user.id,
            enabled=True,
            mail_account_id=account.id,
            senders=[" Uyari@Ilan.Example.com ", "bozuk", ""],
        )
        assert (saved.enabled, saved.senders) == (True, ["uyari@ilan.example.com"])

    def test_scan_reads_only_alert_mails_and_creates_private_jobs(self, user, other_user, account, fake_mail):
        alerts.save_settings(user.id, enabled=True, mail_account_id=account.id, senders=[])
        fake_mail.add_reply("jobalerts-noreply@linkedin.com", "Sizin için 1 yeni ilan", body_text=ALERT_TEXT)
        fake_mail.add_reply(
            "arkadas@example.com",
            "Bu ilana bak",
            body_text="Kişisel yazışma https://www.linkedin.com/jobs/view/3999999999/",
        )
        before = len(fake_mail.inbox)
        result = alerts.scan(user.id)
        # Kişisel yazışma posta kutusundan hiç istenmez: yalnız uyarı gönderenin iletisi okunur.
        assert (result.mails, result.alerts) == (1, 1)
        assert result.created == 1
        job = db.session.scalar(select(JobPosting))
        assert (job.owner_user_id, job.source, job.is_published) == (user.id, "linkedin_alert", False)
        assert "3912345678" in job.url
        assert "trackingId" not in job.url
        assert len(fake_mail.inbox) == before
        assert service.get_job(user.id, job.id).id == job.id
        assert (
            db.session.scalars(select(JobPosting).where(JobPosting.owner_user_id == other_user.id)).first()
            is None
        )
        settings = alerts.get_settings(user.id)
        assert (settings.last_status, settings.last_created) == ("ok", 1)
        assert alerts.scan(user.id).created == 0
        assert _count(JobPosting) == 1

    def test_user_listed_sender_is_read(self, user, account, fake_mail):
        alerts.save_settings(
            user.id, enabled=True, mail_account_id=account.id, senders=["uyari@kurum.example.com"]
        )
        fake_mail.add_reply(
            "uyari@kurum.example.com",
            "Yeni ilan",
            body_text="Diş Hekimi\nÖrnek Klinik\nhttps://kariyer.kurum.example.com/jobs/1234567",
        )
        assert alerts.scan(user.id).alerts == 1

    def test_mailbox_failure_is_recorded_with_safe_message(self, user, account, fake_mail):
        alerts.save_settings(user.id, enabled=True, mail_account_id=account.id, senders=[])
        fake_mail.connection_error = MailTemporaryError("imap.example.com: parola=gizli")
        with pytest.raises(DomainError) as excinfo:
            alerts.scan(user.id)
        assert "gizli" not in excinfo.value.message
        settings = alerts.get_settings(user.id)
        assert (settings.last_status, settings.last_error) == ("error", "Posta kutusu okunamadı.")

    def test_periodic_scan_notifies_only_users_with_new_jobs(self, user, other_user, account, fake_mail):
        alerts.save_settings(user.id, enabled=True, mail_account_id=account.id, senders=[])
        fake_mail.add_reply("jobalerts-noreply@linkedin.com", "Yeni ilan", body_text=ALERT_TEXT)
        assert alerts.scan_all() == 1
        note = db.session.scalar(select(Notification))
        assert (note.user_id, note.url) == (user.id, "/jobs/mine")
        assert alerts.scan_all() == 0
        assert _count(Notification) == 1

    def test_changing_account_restarts_the_scan_window(self, user, account, fake_mail):
        alerts.save_settings(user.id, enabled=True, mail_account_id=account.id, senders=[])
        alerts.scan(user.id)
        assert alerts.get_settings(user.id).last_checked_at is not None
        other_account = factories.make_mail_account(user)
        changed = alerts.save_settings(user.id, enabled=True, mail_account_id=other_account.id, senders=[])
        assert changed.last_checked_at is None


class TestTrends:
    @pytest.fixture
    def profile(self, user, resume):
        factories.make_career_profile(user, skills=["Bordro"], target_titles=["Muhasebe uzmanı"])
        resume["skills"] = ["Excel"]

    def test_empty_before_first_computation(self, user):
        view = trends.load(user.id)
        assert (view.is_empty, view.sample_total, view.skills) == (True, 0, [])

    def test_counts_skills_in_scope_and_marks_cv_gaps(self, user, other_user, profile, frozen_time):
        now = utcnow()
        for index in range(3):
            factories.make_job(
                title=f"Muhasebe Uzmanı {index}",
                skills=["Bordro", "E-fatura"],
                first_seen_at=now - timedelta(days=index),
            )
        factories.make_job(
            title="Muhasebe Uzmanı", skills=["Microsoft Excel"], first_seen_at=now - timedelta(days=8)
        )
        factories.make_job(title="Aşçı", skills=["Mutfak"], first_seen_at=now)
        factories.make_job(
            title="Muhasebe Uzmanı", skills=["Bordro"], first_seen_at=now - timedelta(weeks=20)
        )
        factories.make_job(other_user, title="Muhasebe Uzmanı", skills=["Gizli beceri"], first_seen_at=now)
        assert trends.compute(user.id) == 4
        view = trends.load(user.id)
        assert view.sample_total == 4
        assert view.is_small is True
        counts = {row.skill: (row.count, row.in_cv) for row in view.skills}
        assert counts == {"Bordro": (3, True), "E-fatura": (3, False), "Microsoft Excel": (1, True)}
        assert [row.skill for row in view.missing] == ["E-fatura"]
        assert len(view.periods) == trends.WEEKS
        assert sum(view.samples.values()) == 4
        assert sum(day["count"] for day in view.days) == 4
        assert all(row.trend == "unknown" for row in view.skills)

    def test_month_view_merges_weeks(self, user, profile, frozen_time):
        factories.make_job(title="Muhasebe Uzmanı", skills=["Bordro"], first_seen_at=utcnow())
        trends.compute(user.id)
        month = trends.load(user.id, "month")
        assert len(month.periods) < trends.WEEKS
        assert month.sample_total == 1

    def test_recompute_replaces_snapshot_and_keeps_other_users(self, user, other_user, profile, frozen_time):
        factories.make_career_profile(other_user, target_titles=["Aşçı"])
        factories.make_job(title="Muhasebe Uzmanı", skills=["Bordro"], first_seen_at=utcnow())
        factories.make_job(title="Aşçı", skills=["Mutfak"], first_seen_at=utcnow())
        trends.compute(user.id)
        trends.compute(other_user.id)
        first = _count(SkillTrendSnapshot)
        trends.compute(user.id)
        assert _count(SkillTrendSnapshot) == first
        assert [row.skill for row in trends.load(other_user.id).skills] == ["Mutfak"]
        assert [row.skill for row in trends.load(user.id).skills] == ["Bordro"]

    def test_trend_direction_needs_enough_samples(self, user, profile, frozen_time):
        now = utcnow()
        for index in range(12):
            factories.make_job(
                title=f"Muhasebe Uzmanı eski {index}",
                skills=["Microsoft Excel"],
                first_seen_at=now - timedelta(weeks=9),
            )
        for index in range(12):
            factories.make_job(
                title=f"Muhasebe Uzmanı yeni {index}",
                skills=["E-fatura"],
                first_seen_at=now - timedelta(days=1),
            )
        trends.compute(user.id)
        view = trends.load(user.id)
        directions = {row.skill: row.trend for row in view.skills}
        assert directions == {"E-fatura": "up", "Microsoft Excel": "down"}
        assert view.is_small is False

    def test_drill_down_matches_the_counted_jobs(self, user, other_user, profile, frozen_time):
        wanted = factories.make_job(title="Muhasebe Uzmanı", skills=["E-fatura"], first_seen_at=utcnow())
        factories.make_job(title="Muhasebe Uzmanı", skills=["Bordro"], first_seen_at=utcnow())
        factories.make_job(title="Aşçı", skills=["E-fatura"], first_seen_at=utcnow())
        factories.make_job(other_user, title="Muhasebe Uzmanı", skills=["E-fatura"], first_seen_at=utcnow())
        page = trends.skill_jobs(user.id, "E-fatura", 1, 25)
        assert ([job.id for job in page.items], page.total) == ([wanted.id], 1)

    def test_refresh_all_skips_users_without_targets(self, user, other_user, profile, frozen_time):
        factories.make_job(title="Muhasebe Uzmanı", skills=["Bordro"], first_seen_at=utcnow())
        assert trends.refresh_all() == 1
        assert trends.load(other_user.id).is_empty is True
        assert trends.load(user.id).sample_total == 1


class TestTasks:
    def test_periodic_jobs_are_registered_with_valid_intervals(self, app):
        registered = {
            job.name.split(".", 1)[1]: job.minutes for job in periodic_jobs() if job.name.startswith("jobs.")
        }
        assert registered == {
            "poll_sources": 30,
            "check_page_watches": 10,
            "notify_saved_searches": 60,
            "scan_email_alerts": 60,
            "refresh_skill_trends": 1440,
        }
        assert all(1440 % minutes == 0 for minutes in registered.values())

    def test_fetch_now_writes_log_and_result(self, user, sources):
        sources("good_feed", [make_normalized("good_feed", 1)])
        broken = sources("bad_feed")
        broken.error = SourceError("Kaynak yanıt vermedi.")
        run = start_task(user.id, "jobs.fetch", "İlan çekimi", tasks.fetch_now)
        assert run.status == TaskStatus.DONE
        assert run.result == {"fetched": 1, "created": 1, "failed": 1}
        messages = [line["msg"] for line in run.log]
        assert "Bad Feed: Kaynak yanıt vermedi." in messages
        assert any(message.startswith("Good Feed: 1 ilan okundu") for message in messages)

    def test_import_url_failure_is_shown_on_the_task(self, user, monkeypatch):
        from app.integrations.job_sources import url_import

        def _fail(*_args, **_kwargs):
            raise DomainError("Sayfada ilan bilgisi bulunamadı.", code="paste_required")

        monkeypatch.setattr(url_import, "import_from_url", _fail)
        run = start_task(
            user.id, "jobs.import_url", "İlanı adresten ekle", tasks.import_url, url="https://x.example.org/1"
        )
        assert run.status == TaskStatus.FAILED
        assert run.error == "Sayfada ilan bilgisi bulunamadı."
        assert _count(JobPosting) == 0

    def test_detect_board_task_adds_board(self, user, monkeypatch):
        from app.integrations.job_sources import detect
        from app.modules.jobs import polling

        monkeypatch.setattr(
            polling, "detect_board_url", lambda url: detect.detect_in_text("https://jobs.lever.co/ornekkurum")
        )
        run = start_task(
            user.id,
            "jobs.detect_board",
            "Pano bul",
            tasks.detect_board,
            url="https://ornek.example.org/kariyer",
        )
        assert run.status == TaskStatus.DONE
        assert db.session.get(polling.AtsBoard, run.result["board_id"]).slug == "ornekkurum"

    def test_detect_company_task_is_tenant_scoped(self, user, other_user, monkeypatch):
        from app.modules.jobs import polling

        monkeypatch.setattr(polling, "discover_company_match", lambda company: None)
        foreign = factories.make_company(other_user, "Başka Kurum")
        run = start_task(
            user.id, "jobs.detect_ats", "ATS bul", tasks.detect_company_ats, company_id=foreign.id
        )
        assert run.status == TaskStatus.FAILED
        own = factories.make_company(user, "Kendi Kurumum")
        done = start_task(user.id, "jobs.detect_ats", "ATS bul", tasks.detect_company_ats, company_id=own.id)
        assert (done.status, done.result) == (TaskStatus.DONE, {"found": False})

    def test_tasks_need_a_user(self, app):
        run = start_task(None, "jobs.refresh_trend", "Trend", tasks.refresh_trend)
        assert run.status == TaskStatus.FAILED
        assert _count(TaskRun) == 1

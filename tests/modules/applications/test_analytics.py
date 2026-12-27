"""Huni analitiği: olay geçmişinden dönüşüm, yanıt oranı, kırılımlar, bekleme süreleri."""

from __future__ import annotations

from datetime import timedelta

import pytest

from app.core.enums import ApplicationChannel, ApplicationStage
from app.modules.applications import analytics, service
from app.modules.applications.timeline import present
from tests import factories

S = ApplicationStage
TZ = "Europe/Istanbul"


def report(user, frozen_time, channel=None, days=120):
    today = frozen_time.now.date()
    return analytics.build_report(user.id, today - timedelta(days=days), today, channel, TZ)


def walk(user, frozen_time, title, stages, *, step_days=2, **fields):
    """Başvuruyu oluşturur ve aşamaları sırayla, aralarında `step_days` gün bırakarak gezer."""
    application = service.create_application(user.id, title=title, **fields)
    for stage in stages:
        frozen_time.tick(timedelta(days=step_days))
        service.change_stage(user.id, application.id, stage)
    return application


def funnel(result) -> dict[str, int]:
    return {row["label"]: row["value"] for row in result.funnel}


class TestFunnel:
    def test_uses_history_not_only_current_stage(self, user, frozen_time):
        walk(user, frozen_time, "Reddedilen", ["applied", "screening", "interview", "rejected"])
        walk(user, frozen_time, "Bekleyen", ["applied"])
        walk(user, frozen_time, "Teklif", ["applied", "interview", "offer", "accepted"])
        service.create_application(user.id, title="Yalnız kayıt")
        result = report(user, frozen_time)
        assert funnel(result) == {
            "Kaydedildi": 4,
            "Başvuruldu": 3,
            "Ön görüşme": 2,
            "Mülakat": 2,
            "Teklif": 1,
            "Kabul": 1,
        }
        assert (result.total, result.applied, result.interviewed, result.offers) == (4, 3, 2, 1)

    def test_later_stage_implies_earlier_ones(self, user, frozen_time):
        # Ön görüşme atlanıp doğrudan mülakata geçildi: huni basamakları yine iç içe kalır.
        walk(user, frozen_time, "Atlayan", ["interview"])
        values = list(funnel(report(user, frozen_time)).values())
        assert values == sorted(values, reverse=True)
        assert funnel(report(user, frozen_time))["Ön görüşme"] == 1

    def test_withdrawn_before_applying_is_not_counted_as_applied(self, user, frozen_time):
        walk(user, frozen_time, "Vazgeçilen", ["withdrawn"])
        result = report(user, frozen_time)
        assert (result.total, result.applied) == (1, 0)
        assert result.is_small_sample is False

    def test_record_without_history_counts_by_current_stage(self, user, frozen_time):
        factories.make_application(
            user, "Eski kayıt", stage=S.INTERVIEW, applied_at=frozen_time.now - timedelta(days=5)
        )
        result = report(user, frozen_time)
        assert funnel(result)["Mülakat"] == 1
        assert result.applied == 1

    def test_empty_and_other_users(self, user, other_user, frozen_time):
        walk(other_user, frozen_time, "Yabancı", ["applied", "interview"])
        result = report(user, frozen_time)
        assert result.is_empty
        assert result.applied == result.responded == 0
        assert result.median_response_days is None
        assert all(row["value"] == 0 for row in result.funnel)


class TestResponse:
    def test_rate_and_median_days_to_first_response(self, user, frozen_time):
        walk(user, frozen_time, "İki günde yanıt", ["applied", "screening"], step_days=2)
        walk(user, frozen_time, "Altı günde ret", ["applied", "rejected"], step_days=6)
        walk(user, frozen_time, "Yanıtsız", ["applied", "no_response"], step_days=30)
        walk(user, frozen_time, "Bekleyen", ["applied"])
        result = report(user, frozen_time, days=200)
        assert (result.applied, result.responded) == (4, 2)
        assert result.median_response_days == 4.0
        assert result.is_small_sample

    def test_reply_email_counts_as_first_response(self, user, frozen_time):
        company = factories.make_company(user)
        application = service.get_or_create_for_outreach(user.id, company.id)
        service.change_stage(user.id, application.id, "applied")
        frozen_time.tick(timedelta(days=3))
        service.record_outreach_reply(
            user.id, company.id, 5, reply_at=frozen_time.now, from_email="a@b.example"
        )
        result = report(user, frozen_time)
        assert (result.applied, result.responded, result.median_response_days) == (1, 1, 3.0)

    def test_small_sample_flag(self, user, frozen_time):
        for number in range(analytics.SMALL_SAMPLE):
            service.create_application(user.id, title=f"B{number}", stage="applied")
        assert report(user, frozen_time).is_small_sample is False


class TestBreakdowns:
    def test_by_channel_and_channel_filter(self, user, frozen_time):
        walk(user, frozen_time, "İlan 1", ["applied", "interview"], channel="job_posting")
        walk(user, frozen_time, "İlan 2", ["applied"], channel="job_posting")
        walk(user, frozen_time, "Tavsiye", ["applied", "rejected"], channel="referral")
        service.create_application(user.id, title="Başvurulmadı", channel="other")
        result = report(user, frozen_time)
        rows = {row.label: (row.applied, row.responded, row.interviewed) for row in result.by_channel}
        assert rows == {"İlan": (2, 1, 1), "Tavsiye": (1, 1, 0)}
        assert result.by_channel[0].label == "İlan"
        only = report(user, frozen_time, ApplicationChannel.REFERRAL)
        assert (only.total, only.applied) == (1, 1)

    def test_by_source(self, user, frozen_time):
        job = factories.make_job(None, "Uzman", source="ornek_pano")
        walk(user, frozen_time, "İlandan", ["applied"], job_id=job.id)
        walk(user, frozen_time, "Bağlantıdan", ["applied"], source_url="https://kariyer.kurum.example/ilan/1")
        walk(user, frozen_time, "Kaynaksız", ["applied"])
        labels = {row.label for row in report(user, frozen_time).by_source}
        assert "ornek_pano" in labels
        assert "Kaynak belirtilmemiş" in labels
        assert any("kurum.example" in label for label in labels)

    def test_source_uses_readable_names(self, user, frozen_time):
        from app.integrations import job_sources

        provider = job_sources.list_providers()[0]
        walk(
            user,
            frozen_time,
            "Panodan",
            ["applied"],
            job_id=factories.make_job(None, "A", source=provider.name).id,
        )
        walk(user, frozen_time, "Elle", ["applied"], job_id=factories.make_job(user, "B").id)
        labels = {row.label for row in report(user, frozen_time).by_source}
        assert labels == {provider.label, "Elle eklenen ilan"}

    def test_by_resume_version(self, user, frozen_time):
        resume = factories.make_resume(user, name="Genel CV")
        first = factories.make_resume_version(resume, label="kısa")
        second = factories.make_resume_version(resume, label="ayrıntılı")
        walk(user, frozen_time, "A", ["applied", "screening"], resume_version_id=first.id)
        walk(user, frozen_time, "B", ["applied"], resume_version_id=first.id)
        walk(user, frozen_time, "C", ["applied"], resume_version_id=second.id)
        walk(user, frozen_time, "CV'siz", ["applied"])
        rows = {row.label: (row.applied, row.responded) for row in report(user, frozen_time).by_resume}
        assert rows == {"Genel CV · kısa": (2, 1), "Genel CV · ayrıntılı": (1, 0)}

    def test_by_week_starts_on_monday(self, user, frozen_time):
        # 2026-01-15 perşembedir; haftanın pazartesisi 12 Ocak.
        service.create_application(user.id, title="A", stage="applied")
        service.create_application(user.id, title="B", stage="applied")
        frozen_time.tick(timedelta(days=7))
        walk(user, frozen_time, "C", ["applied", "screening"], step_days=0)
        weeks = report(user, frozen_time).by_week
        assert [(row["week"].isoformat(), row["applied"], row["responded"]) for row in weeks] == [
            ("2026-01-12", 2, 0),
            ("2026-01-19", 1, 1),
        ]

    def test_heatmap_covers_whole_weeks_with_empty_days(self, user, frozen_time):
        service.create_application(user.id, title="A", stage="applied")
        days = report(user, frozen_time).heatmap
        assert days[0]["date"].weekday() == 0
        assert days[-1]["date"] == frozen_time.now.date()
        assert sum(day["count"] for day in days) == 1
        assert len(days) >= analytics.HEATMAP_DAYS


class TestTimes:
    def test_time_in_stage_median_and_waiting(self, user, frozen_time):
        walk(user, frozen_time, "A", ["applied", "screening"], step_days=4)
        walk(user, frozen_time, "B", ["applied", "interview"], step_days=10)
        walk(user, frozen_time, "C", ["applied"], step_days=1)
        rows = {row.stage: row for row in report(user, frozen_time).stage_times}
        assert (rows[S.APPLIED].samples, rows[S.APPLIED].median_days) == (2, 7.0)
        assert rows[S.APPLIED].waiting_now == 1
        assert rows[S.SCREENING].waiting_now == 1
        assert rows[S.OFFER].median_days is None
        assert S.ACCEPTED not in rows

    def test_ageing_buckets_ignore_date_range_and_archived(self, user, frozen_time):
        for days in (1, 10, 16, 25, 45):
            factories.make_application(
                user,
                f"{days} gün",
                stage=S.APPLIED,
                stage_changed_at=frozen_time.now - timedelta(days=days),
                applied_at=frozen_time.now - timedelta(days=days),
            )
        factories.make_application(
            user,
            "Arşiv",
            stage=S.APPLIED,
            stage_changed_at=frozen_time.now - timedelta(days=45),
            archived_at=frozen_time.now,
        )
        result = report(user, frozen_time, days=7)
        assert [row["value"] for row in result.ageing] == [1, 1, 1, 1, 1]
        assert result.waiting == 5

    def test_swapped_range_is_normalised(self, user, frozen_time):
        service.create_application(user.id, title="A", stage="applied")
        today = frozen_time.now.date()
        result = analytics.build_report(user.id, today, today - timedelta(days=5), None, TZ)
        assert (result.date_from, result.date_to) == (today - timedelta(days=5), today)
        assert result.applied == 1


class TestTimelinePresenter:
    def test_every_event_kind_has_turkish_title(self, app, user, frozen_time):
        application = service.create_application(user.id, title="Analist", stage="applied")
        interview = service.schedule_interview(
            user.id, application.id, scheduled_at=frozen_time.now + timedelta(days=3), kind="hr"
        )
        service.update_interview(
            user.id,
            interview.id,
            scheduled_at=interview.scheduled_at,
            duration_minutes=60,
            kind="hr",
            outcome="passed",
        )
        service.add_note(user.id, application.id, "Not metni")
        service.add_event(user.id, application.id, "ozel_tur", {"title": "Özel kayıt", "text": "Ayrıntı"})
        service.archive_application(user.id, application.id)
        with app.test_request_context():
            items = present(service.timeline_events(user.id, application.id), TZ)
        titles = [item["title"] for item in items]
        assert "Kaydedildi → Başvuruldu" not in titles  # "Başvuruldu" ile oluşturuldu: geçiş olayı yok
        for expected in (
            "Başvuru kaydı oluşturuldu",
            "Başvuru anı arşivlendi",
            "Mülakat planlandı",
            "Mülakat sonucu: Olumlu",
            "Hatırlatma eklendi",
            "Not",
            "Özel kayıt",
            "Arşive taşındı",
        ):
            assert expected in titles
        assert all(item["at"] is not None and item["icon"] for item in items)
        snapshot_item = next(item for item in items if item["title"] == "Başvuru anı arşivlendi")
        assert snapshot_item["url"].startswith("/applications/archive/")
        assert {item["source"] for item in items} <= {"Elle", "Otomatik", "Outreach", "Gelen kutusu"}

    @pytest.mark.parametrize("data", [{}, {"stage": None}, {"old": "saved"}])
    def test_presenters_tolerate_missing_data(self, app, user, data):
        application = factories.make_application(user)
        for kind in service.EventKind:
            if kind == service.EventKind.STAGE_CHANGED and "old" not in data:
                continue
            factories.make_application_event(
                application,
                kind.value,
                data={**data, "new": "applied", "old": "saved"}
                if kind == service.EventKind.STAGE_CHANGED
                else dict(data),
            )
        with app.test_request_context():
            items = present(service.timeline_events(user.id, application.id), TZ)
        assert all(item["title"] for item in items)

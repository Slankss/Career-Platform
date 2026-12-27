"""Panonun diğer modüllerle bütünleşmesi. Bu dosyada monkeypatch yoktur: başvuru, ilan, outreach,
mülakat ve hatırlatma modüllerinin GERÇEK servisleri çalışır.

Pano karşı modülü savunmalı çağırır ve çağrı başarısız olursa kendi yedek sorgusuna döner; bu yüzden
"kutu doldu" demek yetmez. Buradaki sınamalar çağrının gerçekten karşı modülden yanıtlandığını
(`source == "module"`) ve tek bir hatanın bile günlüğe düşmediğini doğrular: imza uyuşmazlığı yedek
sorguyla örtülemez.
"""

from __future__ import annotations

import logging
import re
from datetime import timedelta

import pytest

from app.core.enums import ApplicationStage
from app.modules.applications import service as applications_service
from app.modules.dashboard import service, suggestions
from app.modules.interviews import service as interviews_service
from app.modules.jobs import service as jobs_service
from app.modules.jobs import trends
from app.modules.outreach import service as outreach_service
from app.modules.reminders import service as reminders_service
from tests import factories

TZ = "Europe/Istanbul"


@pytest.fixture
def ctx(app):
    with app.test_request_context():
        yield


@pytest.fixture
def no_dashboard_errors(caplog):
    """Savunmalı çağrıların hiçbiri hata ya da "bulunamadı" kaydı düşmemeli."""
    with caplog.at_level(logging.INFO, logger=service.log.name):
        yield
    noisy = [record.getMessage() for record in caplog.records if record.name == service.log.name]
    assert noisy == []


@pytest.mark.usefixtures("ctx", "no_dashboard_errors")
class TestRealModules:
    def test_every_guarded_call_resolves_to_a_real_function(self, user):
        """Panonun adıyla çağırdığı her işlev karşı modülde vardır ve panonun verdiği imzayla çalışır."""
        calls = [
            ("applications.service", "summary", (user.id,), {"tz": TZ}),
            ("reminders.service", "upcoming", (user.id, service.TODAY_LIMIT * 2), {}),
            ("jobs.service", "summary", (user.id,), {}),
            ("outreach.service", "summary", (user.id,), {}),
            ("interviews.service", "summary", (user.id,), {"tz": TZ}),
            ("jobs.trends", "load", (user.id,), {}),
        ]
        for path, name, args, kwargs in calls:
            outcome = service.call_module(path, name, *args, **kwargs)
            assert outcome.ok, f"{path}.{name}: {outcome.reason}"

    def test_pipeline_widget_reads_the_applications_summary(self, user, other_user, frozen_time):
        factories.make_application(user, stage=ApplicationStage.APPLIED, applied_at=frozen_time.now)
        factories.make_application(user, stage=ApplicationStage.APPLIED, applied_at=frozen_time.now)
        factories.make_application(user, stage=ApplicationStage.INTERVIEW)
        factories.make_application(other_user, stage=ApplicationStage.APPLIED)
        real = applications_service.summary(user.id, tz=TZ)
        widget = service.pipeline_widget(user.id, TZ)
        assert widget["source"] == "module"
        assert (widget["total"], widget["active"]) == (real["total"], real["active"]) == (3, 3)
        assert widget["counts"]["applied"] == 2
        assert widget["counts"]["interview"] == 1
        assert widget["applied_last_7_days"] == real["applied_last_7_days"]
        assert widget["actions_due"] == real["actions_due"]
        # Yedek sorgu ile gerçek özet aynı sayıları verir (biri bozulursa fark edilir).
        fallback = service._pipeline_fallback(user.id)
        assert (fallback["total"], fallback["active"]) == (real["total"], real["active"])

    def test_today_reads_reminders_from_the_reminders_module(self, user, other_user, frozen_time):
        now = frozen_time.now
        due = factories.make_reminder(user, title="Geciken hatırlatma", due_at=now - timedelta(hours=3))
        factories.make_reminder(user, title="Bitmiş", due_at=now - timedelta(hours=1), done_at=now)
        factories.make_reminder(other_user, title="Başkasının", due_at=now - timedelta(hours=1))
        assert [row.id for row in reminders_service.upcoming(user.id, 10)] == [due.id]
        view = service.today(user.id, TZ)
        assert view.reminders_available
        assert [item.title for item in view.reminders] == ["Geciken hatırlatma"]

    def test_jobs_widget_uses_the_jobs_ranking(self, user, other_user):
        factories.make_career_profile(user, target_titles=["Muhasebe uzmanı"], skills=["Muhasebe"])
        best = factories.make_job(
            title="Muhasebe Uzmanı", company_name="Deniz Lojistik", city="İzmir", skills=["Muhasebe"]
        )
        factories.make_job(title="Muhasebe Uzmanı Yardımcısı", location_raw="Ankara / Hibrit")
        factories.make_job(title="Aşçı")
        factories.make_job(other_user, title="Muhasebe Uzmanı (özel)", skills=["Muhasebe"])
        widget = service.jobs_widget(user.id)
        assert (widget["available"], widget["list_available"], widget["profile_ready"]) == (True, True, True)
        assert widget["stats"] == jobs_service.summary(user.id)
        ranked = jobs_service.recommended(user.id, service.RECOMMENDED_LIMIT)
        assert [item["id"] for item in widget["items"]] == [job.id for job, _ in ranked]
        assert widget["items"][0]["id"] == best.id
        assert widget["items"][0]["url"] == f"/jobs/{best.id}"
        # Konum ilanın gerçek alanlarından okunur (şehir yoksa ham konum metni).
        assert [item["location"] for item in widget["items"]] == ["İzmir", "Ankara / Hibrit"]
        assert all("özel" not in item["title"] for item in widget["items"])

    def test_outreach_widget_reads_the_outreach_summary(self, user, other_user, frozen_time):
        assert service.outreach_widget(user.id)["has_account"] is False
        factories.make_mail_account(user)
        factories.make_outreach_message(user, sent_at=frozen_time.now)
        factories.make_outreach_message(other_user, sent_at=frozen_time.now, replied_at=frozen_time.now)
        widget = service.outreach_widget(user.id)
        assert widget["source"] == "module"
        assert widget["has_account"] is True
        assert widget["data"] == outreach_service.summary(user.id)
        assert widget["account_url"]
        assert widget["url"]

    def test_interviews_widget_reads_the_interviews_summary(self, user, other_user, frozen_time):
        mine = factories.make_question_set(user)
        factories.make_question(mine, next_review_at=frozen_time.now - timedelta(days=1), box=2)
        theirs = factories.make_question_set(other_user)
        factories.make_question(theirs, next_review_at=frozen_time.now - timedelta(days=1), box=2)
        real = interviews_service.summary(user.id, tz=TZ)
        widget = service.interviews_widget(user.id, TZ)
        assert widget["source"] == "module"
        assert widget["due_reviews"] == real["due_reviews"] == 1
        assert widget["due_reviews"] == service._reviews_fallback(user.id)["due_reviews"]

    def test_skill_gap_widget_and_suggestion_read_computed_trends(self, user, other_user):
        factories.make_career_profile(user, target_titles=["Muhasebe uzmanı"], skills=["Muhasebe"])
        for number in range(3):
            factories.make_job(
                title=f"Muhasebe Uzmanı {number}",
                skills=["Muhasebe", "SAP"],
                description_text="Muhasebe ve SAP deneyimi aranıyor.",
            )
        assert service.skill_gap_widget(user.id)["empty"] is True
        trends.compute(user.id)
        trends.compute(other_user.id)
        view = trends.load(user.id)
        widget = service.skill_gap_widget(user.id)
        assert (widget["available"], widget["empty"]) == (True, False)
        assert widget["sample_total"] == view.sample_total > 0
        assert [row["skill"] for row in widget["rows"]] == [row.skill for row in view.missing][
            : service.SKILL_GAP_LIMIT
        ]
        assert "SAP" in [row["skill"] for row in widget["rows"]]
        factories.make_resume(user)
        keys = {item.key: item for item in suggestions.evaluate(user.id)}
        assert "SAP" in keys["missing_skills"].body


class TestPages:
    def test_dashboard_and_widgets_render_from_real_modules(self, client, user, login, frozen_time, caplog):
        factories.make_career_profile(user, target_titles=["Muhasebe uzmanı"], skills=["Muhasebe"])
        job = factories.make_job(title="Muhasebe Uzmanı", company_name="Deniz Lojistik", city="İzmir")
        factories.make_application(user, "Satın alma uzmanı", stage=ApplicationStage.APPLIED)
        factories.make_reminder(user, title="Geciken hatırlatma", due_at=frozen_time.now - timedelta(hours=3))
        factories.make_mail_account(user)
        login(client, user)
        with caplog.at_level(logging.INFO, logger=service.log.name):
            page = client.get("/")
            assert page.status_code == 200
            assert "Geciken hatırlatma" in page.get_data(as_text=True)
            jobs = client.get("/widgets/jobs", headers={"HX-Request": "true"}).get_data(as_text=True)
            hrefs = set(re.findall(r'href="(/[^"#]*)"', jobs))
            for name in ("pipeline", "outreach", "interviews", "skill_gap", "activity"):
                response = client.get(f"/widgets/{name}", headers={"HX-Request": "true"})
                assert response.status_code == 200
                hrefs |= set(re.findall(r'href="(/[^"#]*)"', response.get_data(as_text=True)))
        assert f'href="/jobs/{job.id}"' in jobs
        assert "Deniz Lojistik" in jobs
        assert "İzmir" in jobs
        assert [record.getMessage() for record in caplog.records if record.name == service.log.name] == []
        # Kutulardaki her bağlantı karşı modülün gerçek sayfasını açar.
        other_modules = {href for href in hrefs if not href.startswith(("/widgets/", "/static/"))}
        assert len({href.split("/")[1] for href in other_modules}) >= 4, sorted(other_modules)
        for href in sorted(other_modules):
            assert client.get(href).status_code == 200, href

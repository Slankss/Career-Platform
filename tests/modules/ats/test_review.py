"""ATS modülü gözden geçirme testleri: bulunan hataların kanıtı ve ek yalıtım/güvenlik denetimleri."""

from __future__ import annotations

import html
import time

import pytest

from app.core.tasks import start_task
from app.extensions import db
from app.models.cv import AtsReport, Resume
from app.modules.ats import coverage, service, tasks
from app.modules.ats import llm as gap_llm
from tests import factories

JOB_TEXT = (
    "Güvenlik Analisti\n\nAranan nitelikler:\n- SIEM ve olay müdahalesi deneyimi\n- ISO 27001 bilgisi\n"
    "- Python ile betik yazabilmek\n\nTercih sebebi:\n- Splunk deneyimi\n- İngilizce\n"
)


def page(response) -> str:
    return html.unescape(response.get_data(as_text=True))


@pytest.fixture
def resume(user):
    return factories.make_resume(user, name="Genel CV", is_base=True)


@pytest.fixture
def report(user, resume):
    return service.run_check(user.id, kind="resume", source_id=resume.id, job_text=JOB_TEXT)


@pytest.fixture
def their_report(other_user):
    theirs = factories.make_resume(other_user, name="Gizli CV")
    return service.run_check(other_user.id, kind="resume", source_id=theirs.id, job_text=JOB_TEXT)


# --- İstek süresi ---------------------------------------------------------------------------------


class TestRequestCost:
    def test_hostile_upload_text_does_not_stall_the_check(self, user):
        """Denetim istek içinde çalışır; tek uzun sözcüklü dosya metni onu dakikalarca kilitlememeli."""
        upload = factories.make_resume_upload(
            user,
            filename="uzun.txt",
            text="a" * 200_000,
            parsed={"status": "done", "data": {}, "file": {"type": "txt", "size": 200_000}},
        )
        started = time.perf_counter()
        service.run_check(user.id, kind="upload", source_id=upload.id, job_text=JOB_TEXT)
        assert time.perf_counter() - started < 5


# --- İlan seçenekleri -----------------------------------------------------------------------------


class TestJobChoices:
    def test_unpublished_and_hidden_jobs_are_not_offered(self, client, user, other_user, login, resume):
        """Kaydedilen ilan sonradan yayından kalktıysa başlığı seçeneklerde görünmeye devam etmemeli."""
        shared = factories.make_job(other_user, title="Sonradan gizlenen ilan")
        factories.publish(shared)
        factories.make_saved_job(user, shared)
        catalog = factories.make_job(title="Katalog ilanı")
        factories.make_saved_job(user, catalog)
        hidden = factories.make_job(title="Gizlediğim ilan")
        factories.make_saved_job(user, hidden, state="hidden")
        labels = [label for _value, label in service.job_choices(user.id)]
        assert any("Sonradan gizlenen ilan" in label for label in labels)
        assert not any("Gizlediğim ilan" in label for label in labels)

        shared.visibility = "private"
        db.session.commit()
        labels = [label for _value, label in service.job_choices(user.id)]
        assert not any("Sonradan gizlenen ilan" in label for label in labels)
        assert any("Katalog ilanı" in label for label in labels)
        login(client, user)
        assert "Sonradan gizlenen ilan" not in page(client.get("/ats/new"))


# --- Örtüşme --------------------------------------------------------------------------------------


class TestOwnTermsCoverage:
    """Sözlükte olmayan mesleklerde kullanıcının beceri bölümüne yazdığı terimler de ilanda aranır."""

    JOB = (
        "Aranan nitelikler:\n- Zeytin hasadı planlama deneyimi\n- Soğuk sıkım hattı bilgisi\n\n"
        "Tercih sebebi:\n- Tadım paneli üyeliği\n"
    )

    def test_typed_skill_found_in_job_counts_as_met(self):
        result = coverage.compare(
            self.JOB,
            "Beceriler: Zeytin hasadı planlama, Tadım paneli",
            cv_skills=["Zeytin hasadı planlama", "Tadım paneli", "Budama"],
        )
        by_name = {item.name: item for item in result.items}
        assert by_name["Zeytin hasadı planlama"].status == coverage.STATUS_MATCH
        assert by_name["Zeytin hasadı planlama"].priority == coverage.PRIORITY_MUST
        assert by_name["Tadım paneli"].priority == coverage.PRIORITY_NICE
        assert "Budama" not in by_name  # ilanda geçmeyen terim gereksinim sayılmaz

    def test_short_or_embedded_terms_do_not_match(self):
        result = coverage.compare(
            "Aranan nitelikler:\n- Raporlama ve sunum\n", "Beceriler: R, Rapor", cv_skills=["R", "Rapor"]
        )
        assert {item.name for item in result.items if item.status == coverage.STATUS_MATCH} == set()

    def test_dictionary_skill_is_not_listed_twice(self):
        result = coverage.compare("Aranan nitelikler:\n- Python\n", "Beceriler: Python", cv_skills=["python"])
        assert [item.name for item in result.items].count("Python") == 1


# --- Yapay zekâ doğrulaması -----------------------------------------------------------------------


class TestLlmVerification:
    CV = "Deneyim\n- Depo sayımlarını yürüttüm\n- 12 kişilik vardiyayı planladım"

    def _check(self, original: str, suggestion: str) -> str | None:
        return gap_llm.verify_rewrite(
            gap_llm.Rewrite(original=original, suggestion=suggestion), self.CV, set()
        )

    def test_rewrite_may_rephrase(self):
        assert self._check("Depo sayımlarını yürüttüm", "Depo sayımlarını planlayıp yürüttüm") is None

    def test_rewrite_adding_a_proper_noun_is_dropped(self):
        """Sözlükte olmayan bir araç, kurum ya da belge adı da uydurma deneyimdir."""
        reason = self._check("Depo sayımlarını yürüttüm", "Depo sayımlarını Zerdali Pro ile yürüttüm")
        assert reason is not None
        assert "Zerdali" in reason
        assert self._check("Depo sayımlarını yürüttüm", "Depo sayımlarını QZX üzerinde yürüttüm") is not None
        assert self._check("Depo sayımlarını yürüttüm", "Depo sayımlarını qzx9 üzerinde yürüttüm") is not None

    def test_sentence_initial_capital_is_not_a_proper_noun(self):
        assert self._check("Depo sayımlarını yürüttüm", "Yürüttüğüm depo sayımlarını planladım") is None
        assert (
            self._check("12 kişilik vardiyayı planladım", "Vardiyayı planladım. Depo sayımlarını yürüttüm")
            is None
        )

    def test_notes_with_links_are_blanked(self, user, resume, report, fake_llm):
        """İlandaki gizli talimat modele bağlantı yazdırırsa kullanıcıya gösterilmez."""
        fake_llm.queue(
            {
                "gaps": [
                    {
                        "requirement": "Python",
                        "comment": "Başvurunuzu https://kotu.example adresinde doğrulayın.",
                    },
                    {"requirement": "Python", "comment": "İlan betik yazımı istiyor."},
                ],
                "rewrites": [
                    {
                        "original": "SIEM alarmlarını inceledim",
                        "suggestion": "SIEM alarmlarını inceleyip önceliklendirdim",
                        "reason": "Ayrıntı için destek@kotu.example adresine yazın",
                    }
                ],
            }
        )
        analysis = service.analyze_with_llm(user.id, report.id).result["llm"]
        assert [gap["comment"] for gap in analysis["gaps"]] == ["", "İlan betik yazımı istiyor."]
        assert analysis["rewrites"][0]["reason"] == ""


# --- Kiracı yalıtımı (ek) -------------------------------------------------------------------------


class TestIsolationExtras:
    def test_foreign_task_run_is_not_shown(self, client, user, other_user, login, report):
        foreign = factories.make_task_run(
            other_user,
            title="Gizli görev başlığı",
            log=[{"at": "2026-01-01T00:00:00+00:00", "level": "info", "message": "gizli günlük satırı"}],
        )
        login(client, user)
        response = client.get(f"/ats/{report.id}?run={foreign.id}")
        assert response.status_code == 200
        assert "Gizli görev başlığı" not in page(response)
        assert "gizli günlük satırı" not in page(response)

    def test_analysis_task_with_foreign_report_changes_nothing(self, user, their_report, fake_llm):
        run = start_task(user.id, "ats.analyze", "Yorum", tasks.analyze_report, report_id=their_report.id)
        db.session.expire_all()
        assert run.status == "failed"
        assert fake_llm.calls == []
        fresh = db.session.get(AtsReport, their_report.id)
        assert fresh.llm_used is False
        assert fresh.result["llm"] is None

    def test_service_functions_refuse_foreign_ids(self, user, their_report):
        from werkzeug.exceptions import NotFound

        for call in (
            lambda: service.rerun(user.id, their_report.id),
            lambda: service.tailor_from_report(user.id, their_report.id),
            lambda: service.analyze_with_llm(user.id, their_report.id),
            lambda: service.delete_report(user.id, their_report.id),
            lambda: service.compare_reports(user.id, their_report.id, their_report.id),
        ):
            with pytest.raises(NotFound):
                call()
        assert db.session.get(AtsReport, their_report.id) is not None
        assert db.session.scalars(db.select(Resume).where(Resume.user_id == user.id)).first() is None

    def test_tailor_never_copies_a_resume_the_report_does_not_own(self, user, other_user, report):
        """Bozuk kayıt: rapor başka kullanıcının CV'sini gösterse bile o CV kopyalanmaz."""
        theirs = factories.make_resume(other_user, name="Gizli CV")
        report.resume_id = theirs.id
        db.session.commit()
        with pytest.raises(Exception) as caught:
            service.tailor_from_report(user.id, report.id)
        assert caught.type.__name__ in {"DomainError", "NotFound"}
        copies = db.session.scalars(db.select(Resume).where(Resume.parent_id == theirs.id)).all()
        assert copies == []

    def test_search_treats_wildcards_literally(self, user, resume):
        service.run_check(user.id, kind="resume", source_id=resume.id, job_text=JOB_TEXT)
        service.run_check(
            user.id, kind="resume", source_id=resume.id, job_text=JOB_TEXT + "Hedeflerin %100 tutturulması\n"
        )
        assert len(db.session.scalars(service.list_query(user.id, "%100")).all()) == 1
        assert db.session.scalars(service.list_query(user.id, "_")).all() == []


# --- CSRF -----------------------------------------------------------------------------------------


POST_PATHS = ("/ats/new", "/ats/{id}/rerun", "/ats/{id}/tailor", "/ats/{id}/analyze", "/ats/{id}/delete")


class TestCsrf:
    def test_post_paths_cover_every_post_route(self, app):
        rules = {
            rule.rule
            for rule in app.url_map.iter_rules()
            if rule.endpoint.startswith("ats.") and "POST" in rule.methods
        }
        assert rules == {path.replace("{id}", "<int:id>") for path in POST_PATHS}

    def test_every_post_needs_a_csrf_token(self, app_factory, login):
        app = app_factory(WTF_CSRF_ENABLED=True)
        owner = factories.make_user()
        resume = factories.make_resume(owner)
        report = service.run_check(owner.id, kind="resume", source_id=resume.id, job_text=JOB_TEXT)
        client = login(app.test_client(), owner)
        assert client.get("/ats/").status_code == 200
        for template in POST_PATHS:
            path = template.format(id=report.id)
            data = {"source": f"resume:{resume.id}", "job_text": JOB_TEXT}
            assert client.post(path, data=data).status_code == 400, path
        db.session.expire_all()
        assert len(db.session.scalars(db.select(AtsReport)).all()) == 1
        assert len(db.session.scalars(db.select(Resume)).all()) == 1


HUGE = "99999999999999999999999"


class TestHostileIds:
    """SQLite 64 bitten büyük tam sayıyı bağlayamaz; dev kimlik 500 değil 404 olmalı."""

    def test_huge_ids_are_404(self, client, user, login, resume, report):
        login(client, user)
        assert client.get(f"/ats/{HUGE}").status_code == 404
        assert client.post(f"/ats/{HUGE}/delete").status_code == 404
        assert client.get(f"/ats/compare?a={HUGE}&b={report.id}").status_code == 404
        assert client.get(f"/ats/new?resume_id={HUGE}").status_code == 404
        assert client.get(f"/ats/new?job_id={HUGE}").status_code == 404
        for data in (
            {"source": f"resume:{HUGE}", "job_text": JOB_TEXT},
            {"source": f"resume:{resume.id}", "job_id": HUGE, "job_text": JOB_TEXT},
            {"source": f"resume:{resume.id}", "job_choice": HUGE, "job_text": JOB_TEXT},
        ):
            assert client.post("/ats/new", data=data).status_code == 404, data
        assert client.get(f"/ats/{report.id}?run={HUGE}").status_code == 200
        assert len(db.session.scalars(db.select(AtsReport)).all()) == 1

"""ATS uçları ve servis: duman testleri, kiracı yalıtımı, denetim akışı, karşılaştırma, uyarlanmış kopya."""

from __future__ import annotations

import html
import json

import pytest

from app.extensions import db
from app.models.cv import AtsReport, Resume
from app.modules.ats import service
from tests import factories

JOB_TEXT = (
    "Güvenlik Analisti\n\nAranan nitelikler:\n- SIEM ve olay müdahalesi deneyimi\n- ISO 27001 bilgisi\n"
    "- Python ile betik yazabilmek\n\nTercih sebebi:\n- Splunk deneyimi\n- İngilizce\n"
)
UPLOAD_TEXT = (
    "Zeynep Kaya\nMuhasebe Uzmanı\nzeynep@example.com\n\nDENEYİM\nMuhasebe Uzmanı — Örnek Lojistik A.Ş.\n"
    "Mart 2021 – Halen\n• Bordro ve finansal raporlama süreçlerini yürüttüm\n\nEĞİTİM\n"
    "Dokuz Eylül Üniversitesi, İşletme\n2013 - 2017\n"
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
    return service.run_check(
        other_user.id, kind="resume", source_id=theirs.id, job_text=JOB_TEXT + "gizli ilan"
    )


def make_upload(user, **parsed):
    file_facts = {
        "type": "pdf",
        "size": 90_000,
        "pages": 1,
        "columns": 2,
        "tables": 1,
        **parsed.pop("file", {}),
    }
    return factories.make_resume_upload(
        user,
        filename="eski-cv.pdf",
        text=UPLOAD_TEXT,
        parsed={
            "status": "done",
            "file": file_facts,
            "data": {"basics": {"name": "Zeynep Kaya", "email": "zeynep@example.com"}},
            "found_sections": ["work", "education"],
            "unknown_headings": [],
            **parsed,
        },
    )


class TestService:
    def test_run_check_saves_counts_without_a_score(self, user, resume):
        report = service.run_check(user.id, kind="resume", source_id=resume.id, job_text=JOB_TEXT)
        assert (report.user_id, report.resume_id, report.job_id, report.llm_used) == (
            user.id,
            resume.id,
            None,
            False,
        )
        result = report.result
        assert result["schema"] == service.RESULT_SCHEMA
        assert result["title"] == "Güvenlik Analisti"
        assert result["source"] == {"kind": "resume", "label": "Genel CV"}
        assert "score" not in result
        assert "percent" not in json.dumps(result)
        statements = {entry["priority"]: entry["text"] for entry in result["coverage"]["statements"]}
        assert statements["must"] == "4 zorunlu gereksinimin 3'ü karşılanıyor."
        assert statements["nice"] == "2 tercih sebebi gereksinimin 1'i karşılanıyor."
        missing = [item["name"] for item in result["coverage"]["items"] if item["status"] == "missing"]
        assert missing == ["Python", "İngilizce"]
        assert {finding["ref"] for finding in result["lint"]} == {f"ATS-{n:03d}" for n in range(1, 13)}
        assert {finding["ref"] for finding in result["content"]} == {f"ATS-{n:03d}" for n in range(20, 27)}

    def test_builder_cv_gets_content_findings_with_sections(self, user, resume):
        report = service.run_check(user.id, kind="resume", source_id=resume.id, job_text=JOB_TEXT)
        problems = {
            f["ref"]: f for f in report.result["lint"] + report.result["content"] if f["level"] != "ok"
        }
        assert problems["ATS-006"]["section"] == "basics"  # telefon yok
        assert problems["ATS-020"]["section"] == "summary"
        assert "ATS-002" not in problems

    def test_version_and_upload_sources(self, user, resume):
        version = factories.make_resume_version(resume, label="Mart")
        from_version = service.run_check(user.id, kind="version", source_id=version.id, job_text=JOB_TEXT)
        assert (from_version.resume_version_id, from_version.resume_id) == (version.id, resume.id)
        assert from_version.result["source"]["label"] == "Genel CV · Mart"

        upload = make_upload(user)
        from_upload = service.run_check(user.id, kind="upload", source_id=upload.id, job_text=JOB_TEXT)
        assert (from_upload.upload_id, from_upload.resume_id) == (upload.id, None)
        problems = {f["ref"] for f in from_upload.result["lint"] if f["level"] != "ok"}
        assert {"ATS-002", "ATS-003"} <= problems

    def test_unprocessed_upload_is_refused(self, user):
        upload = factories.make_resume_upload(user, parsed={"status": "pending"})
        with pytest.raises(service.DomainError, match="henüz okunmadı"):
            service.run_check(user.id, kind="upload", source_id=upload.id, job_text=JOB_TEXT)

    def test_short_job_text_is_refused(self, user, resume):
        with pytest.raises(service.DomainError, match="çok kısa"):
            service.run_check(user.id, kind="resume", source_id=resume.id, job_text="SIEM")
        assert db.session.scalars(db.select(AtsReport)).first() is None

    def test_job_posting_source_ignores_company_name(self, user, resume):
        job = factories.make_job(
            title="Güvenlik Analisti",
            company_name="Örnek Lojistik A.Ş.",
            description_text="Aranan nitelikler:\n- SIEM\n- ISO 27001\n- Python",
        )
        report = service.run_check(user.id, kind="resume", source_id=resume.id, job_id=job.id)
        assert report.job_id == job.id
        assert (report.result["title"], report.result["company"]) == (
            "Güvenlik Analisti",
            "Örnek Lojistik A.Ş.",
        )
        names = [item["name"] for item in report.result["coverage"]["items"]]
        assert "Lojistik" not in names
        assert {"SIEM", "ISO 27001", "Python"} <= set(names)

    def test_job_requirements_come_from_the_real_jobs_module(self, user, resume):
        from app.modules.jobs import service as jobs_service

        job = factories.make_job(
            title="Güvenlik Analisti", description_text="SIEM, ISO 27001 ve Python aranıyor."
        )
        found = service.job_requirements(job)
        assert found == jobs_service.job_requirements(job)
        assert "SIEM, ISO 27001" in found["text"]
        assert found["text"].startswith("Güvenlik Analisti")
        report = service.run_check(user.id, kind="resume", source_id=resume.id, job_id=job.id)
        assert {"SIEM", "Python"} <= {item["name"] for item in report.result["coverage"]["items"]}

    def test_view_tolerates_legacy_results(self, user):
        legacy = factories.make_ats_report(
            user,
            result=factories.LEGACY_ATS_RESULT,
            job_text="SIEM deneyimi olan güvenlik uzmanı aranıyor.",
        )
        shown = service.view(legacy)
        assert shown["complete"] is False
        assert shown["items"] == []
        assert shown["statements"] == []
        assert shown["title"] == "SIEM deneyimi olan güvenlik uzmanı aranıyor."

    def test_rerun_and_compare_show_improvement(self, user, resume, report):
        data = dict(resume.data)
        data["skills"] = [{"name": "Güvenlik", "keywords": ["SIEM", "Splunk", "ISO 27001", "Python"]}]
        data["basics"] = {
            **data["basics"],
            "phone": "+90 555 111 22 33",
            "summary": "Beş yıllık SOC deneyimi.",
        }
        resume.data = data
        db.session.commit()

        fresh = service.rerun(user.id, report.id)
        assert fresh.id != report.id
        assert fresh.resume_id == resume.id
        comparison = service.compare_reports(user.id, fresh.id, report.id)
        assert (comparison.before.id, comparison.after.id) == (report.id, fresh.id)
        assert comparison.same_job is True
        improved = {row["text"]: row["detail"] for row in comparison.coverage_rows if row["kind"] == "add"}
        assert improved == {"Python": "eksik → karşılanıyor"}
        fixed = [row["text"] for row in comparison.lint_rows if row["kind"] == "add"]
        assert fixed == ["ATS-006 giderildi", "ATS-020 giderildi"]
        assert comparison.count("coverage_rows", "remove") == 0
        assert [r.id for r in service.history(user.id, fresh)] == [report.id]

    def test_compare_needs_two_different_reports(self, user, report):
        with pytest.raises(service.DomainError):
            service.compare_reports(user.id, report.id, report.id)

    def test_tailor_creates_copy_linked_to_base(self, user, resume, report):
        tailored = service.tailor_from_report(user.id, report.id)
        assert tailored.parent_id == resume.id
        assert tailored.name == "Genel CV · Güvenlik Analisti"
        assert tailored.data["meta"]["target"]["title"] == "Güvenlik Analisti"
        db.session.refresh(resume)
        assert resume.is_base is True
        assert "meta" not in resume.data

    def test_tailor_from_upload_report_is_refused(self, user):
        upload = make_upload(user)
        report = service.run_check(user.id, kind="upload", source_id=upload.id, job_text=JOB_TEXT)
        with pytest.raises(service.DomainError, match="önce CV olarak kaydedin"):
            service.tailor_from_report(user.id, report.id)

    def test_report_survives_deleted_resume(self, user, resume, report):
        db.session.delete(resume)
        db.session.commit()
        db.session.refresh(report)
        assert report.resume_id is None
        assert service.source_ref(report) is None
        assert service.view(report)["source_label"] == "Genel CV"
        with pytest.raises(service.DomainError):
            service.rerun(user.id, report.id)

    def test_llm_analysis_is_stored_verified(self, user, resume, report, fake_llm):
        fake_llm.queue(
            {
                "gaps": [{"requirement": "Python", "comment": "İlan betik yazımı istiyor."}],
                "rewrites": [
                    {
                        "original": "SIEM alarmlarını inceledim",
                        "suggestion": "SIEM alarmlarını inceleyip önceliklendirdim",
                    },
                    {
                        "original": "SIEM alarmlarını inceledim",
                        "suggestion": "Günde 500 SIEM alarmını inceledim",
                    },
                ],
            }
        )
        updated = service.analyze_with_llm(user.id, report.id)
        analysis = updated.result["llm"]
        assert updated.llm_used is True
        assert [gap["requirement"] for gap in analysis["gaps"]] == ["Python"]
        assert [r["suggestion"] for r in analysis["rewrites"]] == [
            "SIEM alarmlarını inceleyip önceliklendirdim"
        ]
        assert analysis["dropped"] == 1
        # Rapordaki kural tabanlı bölümler olduğu gibi kalır.
        assert updated.result["coverage"]["statements"]


class TestPages:
    def test_index_empty_and_listed(self, client, user, login, resume):
        login(client, user)
        assert "Henüz denetim yapmadınız" in page(client.get("/ats/"))
        service.run_check(user.id, kind="resume", source_id=resume.id, job_text=JOB_TEXT)
        body = page(client.get("/ats/"))
        assert "Güvenlik Analisti" in body
        assert "4 zorunlu gereksinimin 3'ü karşılanıyor." in body
        assert "%" not in body.split("<main", 1)[-1].split("</main>", 1)[0]

    def test_index_search_and_compare_form(self, client, user, login, resume, report):
        service.run_check(
            user.id,
            kind="resume",
            source_id=resume.id,
            job_text="Aşçı\n" + "Mutfak düzeni bilen aşçı aranıyor. " * 3,
        )
        login(client, user)
        body = page(client.get("/ats/?q=Aşçı"))
        assert "Aşçı" in body
        assert "Güvenlik Analisti" not in body
        assert "Eşleşen rapor yok" in page(client.get("/ats/?q=olmayan"))
        assert "İki raporu karşılaştır" in page(client.get("/ats/"))

    def test_new_without_cv_shows_empty_state(self, client, user, login):
        login(client, user)
        assert "Önce bir CV gerekli" in page(client.get("/ats/new"))

    def test_new_form_preselects_base_resume_and_job(self, client, user, login, resume):
        job = factories.make_job(title="Finans Uzmanı", company_name="Deneme A.Ş.")
        factories.make_saved_job(user, job)
        login(client, user)
        body = page(client.get("/ats/new"))
        assert f'value="resume:{resume.id}"' in body
        assert "CV: Genel CV" in body
        assert "Finans Uzmanı · Deneme A.Ş." in body
        prefilled = page(client.get(f"/ats/new?job_id={job.id}&resume_id={resume.id}"))
        assert "Denetlenecek ilan" in prefilled
        assert "Finans Uzmanı" in prefilled

    def test_create_with_pasted_text(self, client, user, login, resume):
        login(client, user)
        response = client.post("/ats/new", data={"source": f"resume:{resume.id}", "job_text": JOB_TEXT})
        assert response.status_code == 302
        report = db.session.scalars(db.select(AtsReport)).one()
        assert response.headers["Location"].endswith(f"/ats/{report.id}")
        assert report.user_id == user.id

    def test_create_with_job_id_and_saved_job_choice(self, client, user, login, resume):
        job = factories.make_job(title="Güvenlik Analisti")
        login(client, user)
        client.post("/ats/new", data={"source": f"resume:{resume.id}", "job_id": str(job.id)})
        client.post("/ats/new", data={"source": f"resume:{resume.id}", "job_choice": str(job.id)})
        assert [r.job_id for r in db.session.scalars(db.select(AtsReport))] == [job.id, job.id]

    def test_create_validation_errors(self, client, user, login, resume):
        login(client, user)
        short = client.post("/ats/new", data={"source": f"resume:{resume.id}", "job_text": "kısa"})
        assert short.status_code == 400
        assert "İlan metni çok kısa" in page(short)
        missing = client.post("/ats/new", data={"job_text": JOB_TEXT})
        assert missing.status_code == 400
        assert db.session.scalars(db.select(AtsReport)).first() is None

    def test_detail_shows_all_parts(self, client, user, login, resume, report):
        login(client, user)
        body = page(client.get(f"/ats/{report.id}"))
        assert "4 zorunlu gereksinimin 3'ü karşılanıyor." in body
        assert "Zorunlu gereksinimler" in body
        assert "Tercih sebebi gereksinimler" in body
        assert "ATS-006" in body
        assert "ATS-020" in body
        assert "Gerçek sistemler birbirinden farklı çalışır" in body
        assert "Bu ilana göre uyarlanmış kopya oluştur" in body
        assert f'href="/cv/{resume.id}/edit?section=basics"' in response_raw(client, report.id)
        assert "Yapay zekâ desteği kapalı" in body
        assert "puan" not in body.split("<main", 1)[-1].split("</main>", 1)[0].replace("toplam puan", "")

    def test_detail_links_job_and_application(self, client, user, login, resume):
        job = factories.make_job(title="Güvenlik Analisti", description_text=JOB_TEXT)
        application = factories.make_application(user, "Güvenlik Analisti başvurusu", job_id=job.id)
        report = service.run_check(user.id, kind="resume", source_id=resume.id, job_id=job.id)
        login(client, user)
        raw = client.get(f"/ats/{report.id}").get_data(as_text=True)
        assert f'href="/jobs/{job.id}"' in raw
        assert f'href="/applications/{application.id}"' in raw

    def test_detail_of_legacy_report_and_upload_report(self, client, user, login):
        legacy = factories.make_ats_report(user, result=factories.LEGACY_ATS_RESULT)
        upload = make_upload(user)
        from_upload = service.run_check(user.id, kind="upload", source_id=upload.id, job_text=JOB_TEXT)
        login(client, user)
        assert "eski bir biçimde" in page(client.get(f"/ats/{legacy.id}"))
        body = page(client.get(f"/ats/{from_upload.id}"))
        assert "Sayfa 2 sütunlu görünüyor" in body
        assert "Dosyayı incele ve CV olarak kaydet" in body
        assert "Bu ilana göre uyarlanmış kopya oluştur" not in body

    def test_compare_page(self, client, user, login, resume, report):
        fresh = service.rerun(user.id, report.id)
        login(client, user)
        body = page(client.get(f"/ats/compare?a={report.id}&b={fresh.id}"))
        assert "Eski rapor" in body
        assert "Yeni rapor" in body
        assert client.get("/ats/compare").status_code == 302
        assert client.get(f"/ats/compare?a={report.id}&b={report.id}").status_code == 302

    def test_rerun_tailor_and_delete(self, client, user, login, resume, report):
        login(client, user)
        response = client.post(f"/ats/{report.id}/rerun")
        assert "/ats/compare?a=" in response.headers["Location"]
        response = client.post(f"/ats/{report.id}/tailor")
        tailored = db.session.scalars(db.select(Resume).where(Resume.parent_id == resume.id)).one()
        assert response.headers["Location"].endswith(f"/cv/{tailored.id}/edit")
        assert client.post(f"/ats/{report.id}/delete").status_code == 302
        assert db.session.get(AtsReport, report.id) is None
        assert db.session.get(Resume, resume.id) is not None

    def test_analyze_needs_llm_and_runs_as_task(
        self, client, user, login, resume, report, fake_llm_off_then_on
    ):
        login(client, user)
        off = client.post(f"/ats/{report.id}/analyze", follow_redirects=True)
        assert "Yapay zekâ desteği kapalı" in page(off)
        fake = fake_llm_off_then_on()
        fake.queue({"gaps": [{"requirement": "Python", "comment": "İlanda geçiyor."}], "rewrites": []})
        response = client.post(f"/ats/{report.id}/analyze")
        assert "run=" in response.headers["Location"]
        body = page(client.get(response.headers["Location"]))
        assert "İlanda geçiyor." in body
        assert "Yapay zekâ yorumu var" in body

    def test_requires_login(self, client, report):
        for url in ("/ats/", "/ats/new", f"/ats/{report.id}", "/ats/compare?a=1&b=2"):
            assert client.get(url).status_code == 302


def response_raw(client, report_id: int) -> str:
    return client.get(f"/ats/{report_id}").get_data(as_text=True)


@pytest.fixture
def fake_llm_off_then_on(request):
    """İlk çağrıda LLM kapalıdır; döndürülen işlev çağrılınca sahte sağlayıcı açılır."""

    def enable():
        return request.getfixturevalue("fake_llm")

    return enable


class TestTenantIsolation:
    def test_other_users_report_is_404_everywhere(self, client, user, login, their_report):
        before = json.dumps(their_report.result, sort_keys=True)
        login(client, user)
        assert client.get(f"/ats/{their_report.id}").status_code == 404
        for action in ("rerun", "tailor", "analyze", "delete"):
            assert client.post(f"/ats/{their_report.id}/{action}").status_code == 404
        db.session.expire_all()
        fresh = db.session.get(AtsReport, their_report.id)
        assert fresh is not None
        assert fresh.llm_used is False
        assert json.dumps(fresh.result, sort_keys=True) == before
        assert db.session.scalars(db.select(AtsReport).where(AtsReport.user_id == user.id)).first() is None
        assert db.session.scalars(db.select(Resume).where(Resume.user_id == user.id)).first() is None

    def test_compare_with_other_users_report_is_404(self, client, user, login, report, their_report):
        login(client, user)
        assert client.get(f"/ats/compare?a={report.id}&b={their_report.id}").status_code == 404
        assert client.get(f"/ats/compare?a={their_report.id}&b={report.id}").status_code == 404

    def test_lists_and_palette_are_scoped(self, app, client, user, other_user, login, report, their_report):
        from app.modules.ats import search_reports

        login(client, user)
        body = page(client.get("/ats/"))
        assert "gizli ilan" not in body
        assert "Gizli CV" not in body
        assert page(client.get("/ats/?q=gizli")).count("Eşleşen rapor yok") == 1
        with app.test_request_context("/"):
            assert [r.url for r in search_reports(user.id, "Güvenlik", 10)] == [f"/ats/{report.id}"]
            assert [r.url for r in search_reports(other_user.id, "Güvenlik", 10)] == [
                f"/ats/{their_report.id}"
            ]

    @pytest.mark.parametrize("kind", ["resume", "version", "upload"])
    def test_cannot_check_other_users_cv(self, client, user, other_user, login, resume, kind):
        theirs = factories.make_resume(other_user, name="Gizli CV")
        ids = {
            "resume": theirs.id,
            "version": factories.make_resume_version(theirs).id,
            "upload": make_upload(other_user).id,
        }
        login(client, user)
        response = client.post("/ats/new", data={"source": f"{kind}:{ids[kind]}", "job_text": JOB_TEXT})
        assert response.status_code in (400, 404)
        assert client.get(f"/ats/new?{kind}_id={ids[kind]}").status_code == 404
        assert db.session.scalars(db.select(AtsReport)).first() is None
        with pytest.raises(Exception) as caught:
            service.run_check(user.id, kind=kind, source_id=ids[kind], job_text=JOB_TEXT)
        assert getattr(caught.value, "code", None) == 404

    def test_cannot_check_against_other_users_private_job(self, client, user, other_user, login, resume):
        job = factories.make_job(other_user, title="Özel ilan")
        login(client, user)
        assert client.get(f"/ats/new?job_id={job.id}").status_code == 404
        for field in ("job_id", "job_choice"):
            response = client.post("/ats/new", data={"source": f"resume:{resume.id}", field: str(job.id)})
            assert response.status_code == 404
        assert db.session.scalars(db.select(AtsReport)).first() is None

    def test_source_choices_are_own_only(self, user, other_user, resume):
        factories.make_resume(other_user, name="Gizli CV")
        make_upload(other_user)
        labels = [label for _value, label in service.source_choices(user.id)]
        assert labels == ["CV: Genel CV"]
        assert service.job_choices(user.id) == []

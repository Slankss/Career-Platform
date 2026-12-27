"""Akış 3: CV oluştur -> PDF üret (görev) -> ilana karşı ATS denetimi -> uyarlanmış kopya ->
ön yazı (sahte LLM) -> ikisini de başvuruya ekle -> başvuru anı arşivi.

Meslek bilerek teknik değildir (muhasebe). Hiçbir modül yamalanmaz; yalnız LLM sağlayıcısı sahtedir.
"""

from __future__ import annotations

from app.core.enums import ApplicationStage
from app.extensions import db
from app.models import Application, ApplicationEvent, ApplicationSnapshot, AtsReport, CoverLetter
from app.models.cv import Resume, ResumeVersion
from app.models.system import LLMCall, TaskRun
from tests import factories

JOB_TEXT = (
    "Muhasebe Uzmanı\n\n"
    "Aranan nitelikler:\n"
    "- Bordro ve e-fatura süreçlerinde deneyim\n"
    "- Genel muhasebe ve KDV beyannamesi bilgisi\n"
    "- Excel ve Logo Tiger kullanımı\n\n"
    "Tercih sebebi:\n"
    "- SAP deneyimi\n"
)

LETTER_TEXT = (
    "Sayın yetkili,\n\n"
    "Çınar Holding bünyesindeki Muhasebe Uzmanı ilanınıza başvurmak istiyorum. "
    "Bordro ve e-fatura süreçlerinde çalıştım.\n\n"
    "Saygılarımla,\nAyşe Yılmaz"
)


def _build_resume(client) -> Resume:
    created = client.post(
        "/cv/new", data={"name": "Muhasebe CV", "language": "tr", "template_key": "classic", "source_id": ""}
    )
    assert created.status_code == 302, created.get_data(as_text=True)[:600]
    resume = db.session.query(Resume).one()
    base = f"/cv/{resume.id}/section"
    assert (
        client.post(
            f"{base}/basics",
            data={
                "name": "Ayşe Yılmaz",
                "label": "Muhasebe Uzmanı",
                "email": "ayse@example.com",
                "city": "İstanbul",
            },
        ).status_code
        == 302
    )
    assert (
        client.post(
            f"{base}/summary", data={"summary": "Beş yıldır ön muhasebe ve bordro alanında çalışıyorum."}
        ).status_code
        == 302
    )
    assert (
        client.post(
            f"{base}/work",
            data={
                "items-0-position": "Muhasebe Uzmanı",
                "items-0-name": "Işık Mali Müşavirlik",
                "items-0-startDate": "2021-03",
                "items-0-highlights": "Aylık bordro sürecini 120 çalışan için yürüttüm\n"
                "E-fatura geçişini tamamladım",
            },
        ).status_code
        == 302
    )
    assert (
        client.post(
            f"{base}/skills",
            data={"items-0-name": "Araçlar", "items-0-keywords": "Bordro, E-fatura, Excel, Muhasebe"},
        ).status_code
        == 302
    )
    db.session.expire_all()
    return resume


def test_cv_pdf_ats_tailor_letter_attach_snapshot(client, user, other_user, login, fake_llm):
    login(client, user)
    resume = _build_resume(client)
    assert resume.is_base is True
    assert resume.data["work"][0]["highlights"] == [
        "Aylık bordro sürecini 120 çalışan için yürüttüm",
        "E-fatura geçişini tamamladım",
    ]
    assert client.get(f"/cv/{resume.id}/edit").status_code == 200
    assert "Işık Mali Müşavirlik" in client.get(f"/cv/{resume.id}/preview").get_data(as_text=True)

    # --- Sürüm + PDF görevi --------------------------------------------------------------------------
    frozen = client.post(f"/cv/{resume.id}/versions", data={"label": "Çınar başvurusu"})
    assert frozen.status_code == 302
    version = db.session.query(ResumeVersion).one()
    run = db.session.query(TaskRun).filter_by(kind="cv.render_pdf").one()
    assert (run.user_id, run.status, run.error) == (user.id, "done", None)
    db.session.expire_all()
    assert version.pdf_file
    assert client.get(frozen.headers["Location"]).status_code == 200
    pdf = client.get(f"/cv/versions/{version.id}/pdf")
    assert pdf.status_code == 200
    assert pdf.mimetype == "application/pdf"
    assert pdf.data.startswith(b"%PDF")

    # --- ATS denetimi -----------------------------------------------------------------------------------
    job = factories.make_job(None, "Muhasebe Uzmanı", company_name="Çınar Holding", description_text=JOB_TEXT)
    checked = client.post("/ats/new", data={"source": f"resume:{resume.id}", "job_id": str(job.id)})
    assert checked.status_code == 302, checked.get_data(as_text=True)[:800]
    report = db.session.query(AtsReport).one()
    assert (report.user_id, report.resume_id, report.job_id) == (user.id, resume.id, job.id)
    items = {item["name"]: item["status"] for item in report.result["coverage"]["items"]}
    assert items["Bordro"] == "match"
    assert items["E-fatura"] == "match"
    assert items["Logo Tiger"] == "missing"
    report_html = client.get(f"/ats/{report.id}").get_data(as_text=True)
    assert "Logo Tiger" in report_html
    assert "Çınar Holding" in report_html

    # --- Uyarlanmış kopya ---------------------------------------------------------------------------------
    tailored = client.post(f"/ats/{report.id}/tailor")
    assert tailored.status_code == 302
    db.session.expire_all()
    copy = db.session.query(Resume).filter(Resume.id != resume.id).one()
    assert (copy.user_id, copy.parent_id, copy.is_base) == (user.id, resume.id, False)
    assert copy.data["work"] == resume.data["work"]
    assert client.get(tailored.headers["Location"]).status_code == 200
    # Kopyaya eksik beceri eklenir; temel CV değişmez.
    assert (
        client.post(
            f"/cv/{copy.id}/section/skills",
            data={
                "items-0-name": "Araçlar",
                "items-0-keywords": "Bordro, E-fatura, Excel, Muhasebe, Logo Tiger",
            },
        ).status_code
        == 302
    )
    db.session.expire_all()
    assert "Logo Tiger" not in str(resume.data)
    assert client.get(f"/cv/{copy.id}/diff").status_code == 200
    copy_version_response = client.post(f"/cv/{copy.id}/versions", data={"label": "Çınar için"})
    assert copy_version_response.status_code == 302
    copy_version = db.session.query(ResumeVersion).filter_by(resume_id=copy.id).one()
    assert copy_version.pdf_file
    rechecked = client.post("/ats/new", data={"source": f"version:{copy_version.id}", "job_id": str(job.id)})
    assert rechecked.status_code == 302
    second = db.session.query(AtsReport).order_by(AtsReport.id.desc()).first()
    second_items = {item["name"]: item["status"] for item in second.result["coverage"]["items"]}
    assert second_items["Logo Tiger"] == "match"
    assert client.get(f"/ats/compare?a={report.id}&b={second.id}").status_code == 200

    # --- Başvuru + ön yazı (sahte LLM) -------------------------------------------------------------------
    started = client.post(
        "/applications/new",
        data={
            "title": "Muhasebe Uzmanı",
            "company_name": "Çınar Holding",
            "channel": "job_posting",
            "stage": "preparing",
            "job_id": str(job.id),
        },
    )
    assert started.status_code == 302
    application = db.session.query(Application).one()
    app_page = client.get(f"/applications/{application.id}").get_data(as_text=True)
    assert f"/cover-letters/new?application_id={application.id}" in app_page.replace("&amp;", "&") or (
        "/cover-letters/new?" in app_page and f"application_id={application.id}" in app_page
    )

    fake_llm.queue(LETTER_TEXT)
    new_letter = client.post(
        "/cover-letters/new",
        data={
            "title": "Çınar Holding ön yazısı",
            "mode": "draft",
            "language": "tr",
            "tone": "formal",
            "length": "medium",
            "job_id": str(job.id),
            "application_id": str(application.id),
            "assist": "1",
        },
    )
    assert new_letter.status_code == 302, new_letter.get_data(as_text=True)[:800]
    letter = db.session.query(CoverLetter).one()
    assert (letter.user_id, letter.job_id, letter.application_id) == (user.id, job.id, application.id)
    db.session.expire_all()
    # LLM önerisi onay bekler; metne kendiliğinden yazılmaz.
    assert letter.proposal["body"] == LETTER_TEXT
    assert LETTER_TEXT not in letter.body
    draft = letter.body
    assert "Muhasebe Uzmanı" in draft  # CV'den kurulan taslak
    assert len(fake_llm.calls) == 1
    prompt = str(fake_llm.calls[0])
    assert "Logo Tiger" in prompt  # ilan metni
    assert "Işık Mali Müşavirlik" in prompt  # CV gerçekleri
    assert db.session.query(LLMCall).filter_by(user_id=user.id).count() == 1
    assert client.get(new_letter.headers["Location"]).status_code == 200
    assert client.post(f"/cover-letters/{letter.id}/proposal/apply").status_code == 302
    db.session.expire_all()
    assert letter.body == LETTER_TEXT
    assert letter.generated_by == "llm"
    assert [entry["body"] for entry in letter.history][-1] == draft

    # Ön yazı başvurunun sayfasından açıldığı için başvurunun belgesi olmuştur.
    assert application.cover_letter_id == letter.id

    # --- CV sürümünü başvuruya ekle -------------------------------------------------------------------------
    edit_page = client.get(f"/applications/{application.id}/edit").get_data(as_text=True)
    assert "Çınar için" in edit_page
    edited = client.post(
        f"/applications/{application.id}/edit",
        data={
            "title": "Muhasebe Uzmanı",
            "company_name": "Çınar Holding",
            "channel": "job_posting",
            "stage": "preparing",
            "resume_version_id": str(copy_version.id),
            "cover_letter_id": str(letter.id),
        },
    )
    assert edited.status_code == 302, edited.get_data(as_text=True)[:800]
    db.session.expire_all()
    assert (application.resume_version_id, application.cover_letter_id) == (copy_version.id, letter.id)
    kinds = [row.kind for row in db.session.query(ApplicationEvent).filter_by(application_id=application.id)]
    assert kinds.count("document_linked") >= 1
    detail = client.get(f"/applications/{application.id}").get_data(as_text=True)
    assert f"/cv/versions/{copy_version.id}" in detail
    assert f"/cover-letters/{letter.id}" in detail

    # --- Başvur: arşiv ikisini de dondurur ---
    moved = client.post(f"/applications/{application.id}/move", data={"stage": "applied"})
    assert moved.status_code == 302
    db.session.expire_all()
    assert application.stage == ApplicationStage.APPLIED
    snapshot = db.session.query(ApplicationSnapshot).one()
    assert snapshot.resume_version_id == copy_version.id
    assert "Logo Tiger" in str(snapshot.resume_data)
    assert snapshot.cover_letter_text == LETTER_TEXT
    assert "KDV beyannamesi" in snapshot.job_description_text
    assert snapshot.resume_pdf
    archived_pdf = client.get(f"/applications/archive/{snapshot.id}/cv.pdf")
    assert archived_pdf.status_code == 200
    assert archived_pdf.data.startswith(b"%PDF")
    # Ön yazı ve CV sürümü sonradan değişse/silinse de arşiv aynı kalır.
    client.post(
        f"/cover-letters/{letter.id}",
        data={
            "title": letter.title,
            "body": "Bambaşka bir metin.",
            "language": "tr",
            "tone": "formal",
            "length": "medium",
        },
    )
    db.session.expire_all()
    assert letter.body == "Bambaşka bir metin."
    assert db.session.get(ApplicationSnapshot, snapshot.id).cover_letter_text == LETTER_TEXT
    snapshot_page = client.get(f"/applications/archive/{snapshot.id}").get_data(as_text=True)
    assert "Bordro ve e-fatura süreçlerinde çalıştım" in snapshot_page
    bundle = client.get(f"/applications/{application.id}/export.zip")
    assert bundle.status_code == 200
    assert bundle.data[:2] == b"PK"

    # --- Yalıtım: Mehmet hiçbirine ulaşamaz ---
    login(client, other_user)
    for path in (
        f"/cv/{resume.id}/edit",
        f"/cv/versions/{version.id}",
        f"/cv/versions/{version.id}/pdf",
        f"/ats/{report.id}",
        f"/cover-letters/{letter.id}",
        f"/applications/{application.id}",
        f"/applications/archive/{snapshot.id}",
        f"/applications/archive/{snapshot.id}/cv.pdf",
        f"/applications/{application.id}/export.zip",
    ):
        assert client.get(path).status_code == 404, path
    assert (
        client.post(f"/cover-letters/{letter.id}/attach", data={"application_id": application.id}).status_code
        == 404
    )
    assert client.post(
        "/ats/new", data={"source": f"resume:{resume.id}", "job_id": str(job.id)}
    ).status_code in (400, 404)
    assert db.session.query(AtsReport).filter_by(user_id=other_user.id).count() == 0


def test_letter_without_llm_is_a_usable_draft_and_attaches_from_the_letter_page(client, user, login):
    """LLM kapalıyken de akış tamamlanır: CV'den taslak, "Başvuruya ekle" ile bağlama."""
    login(client, user)
    _build_resume(client)
    job = factories.make_job(None, "Muhasebe Uzmanı", company_name="Çınar Holding", description_text=JOB_TEXT)
    application = factories.make_application(
        user, "Muhasebe Uzmanı", job_id=job.id, company_name="Çınar Holding"
    )
    created = client.post(
        "/cover-letters/new",
        data={"mode": "draft", "language": "tr", "tone": "formal", "length": "medium", "job_id": str(job.id)},
    )
    assert created.status_code == 302
    letter = db.session.query(CoverLetter).one()
    assert "Çınar Holding" in letter.body
    assert "Muhasebe Uzmanı" in letter.body
    assert "{{" not in letter.body
    assert letter.generated_by == "template"
    assert db.session.query(LLMCall).count() == 0
    page = client.get(f"/cover-letters/{letter.id}")
    assert page.status_code == 200
    attached = client.post(f"/cover-letters/{letter.id}/attach", data={"application_id": str(application.id)})
    assert attached.status_code == 302
    db.session.expire_all()
    assert application.cover_letter_id == letter.id
    for fmt in ("txt", "docx", "pdf"):
        exported = client.get(f"/cover-letters/{letter.id}/export/{fmt}")
        assert exported.status_code == 200, fmt
        assert exported.data

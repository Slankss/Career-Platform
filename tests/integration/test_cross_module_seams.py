"""Modüller arası ek yerleri: bir modüldeki kayıt silinince, birleştirilince ya da yayından kalkınca
ona bağlı diğer modüllerin sayfaları ve verisi ne olur?

Akış testlerinin (test_flow_*) dokunmadığı kenarlar burada sınanır. Hiçbir modül yamalanmaz.
"""

from __future__ import annotations

from datetime import timedelta

import pytest

from app.core.enums import ApplicationStage, MessageStatus
from app.core.timeutil import utcnow
from app.extensions import db
from app.models import (
    Application,
    ApplicationSnapshot,
    AtsReport,
    CoverLetter,
    QuestionSet,
    Reminder,
    SavedJob,
)
from app.models.outreach import OutreachMessage
from app.modules.applications import service as applications_service
from app.modules.dashboard import service as dashboard_service
from app.modules.interviews import day as interview_day
from tests import factories

SECRET = "YAYINDAN-SONRA-GIZLI-3M"


# --- Yayından kaldırılan ilan: daha önce bağlanan kullanıcıya sonradan yazılanlar sızmamalı -------------


@pytest.fixture
def unpublished_job(client, user, other_user, login):
    """A özel ilanını yayınlar; B ilanı kaydeder, başvuru / ön yazı / ATS raporu / soru seti bağlar;
    sonra A ilanı yayından kaldırır ve metnini değiştirir."""
    job = factories.make_job(
        user,
        "Depo Sorumlusu",
        company_name="Güneş Dağıtım",
        description_text="Aranan nitelikler:\n- Depo yönetimi\n- Sevkiyat planlama",
    )
    login(client, user)
    assert client.post(f"/community/job/{job.id}/publish").status_code == 302

    login(client, other_user)
    resume = factories.make_resume(other_user, is_base=True)
    assert client.post(f"/jobs/{job.id}/save").status_code in (200, 302)
    created = client.post(
        "/applications/new",
        data={
            "title": "Depo Sorumlusu",
            "channel": "job_posting",
            "stage": "preparing",
            "job_id": str(job.id),
        },
    )
    assert created.status_code == 302
    application = db.session.query(Application).filter_by(user_id=other_user.id).one()
    assert application.job_id == job.id
    assert (
        client.post(
            "/cover-letters/new",
            data={
                "mode": "draft",
                "language": "tr",
                "tone": "formal",
                "length": "medium",
                "job_id": str(job.id),
            },
        ).status_code
        == 302
    )
    assert (
        client.post("/ats/new", data={"source": f"resume:{resume.id}", "job_id": str(job.id)}).status_code
        == 302
    )
    assert (
        client.post(
            "/interviews/sets/new",
            data={
                "title": "Depo seti",
                "language": "tr",
                "job_id": str(job.id),
                "fill": "empty",
                "size": "short",
            },
        ).status_code
        == 302
    )

    login(client, user)
    assert client.post(f"/community/job/{job.id}/unpublish").status_code == 302
    job.title = f"{SECRET} unvan"
    job.company_name = f"{SECRET} kurum"
    job.description_text = f"{SECRET} yeni iç not"
    job.description_html = f"<p>{SECRET} yeni iç not</p>"
    db.session.commit()
    login(client, other_user)
    return job, application


def test_unpublished_job_is_gone_from_the_other_users_job_pages(client, other_user, unpublished_job):
    job, _application = unpublished_job
    assert client.get(f"/jobs/{job.id}").status_code == 404
    for path in ("/jobs/", "/jobs/saved", "/jobs/recommended", "/jobs/mine", "/"):
        page = client.get(path)
        assert page.status_code == 200, path
        assert SECRET not in page.get_data(as_text=True), path


def test_unpublished_job_does_not_leak_through_application_lists(client, other_user, unpublished_job):
    _job, application = unpublished_job
    leaks = []
    for path in (
        f"/applications/{application.id}/edit",
        f"/applications/{application.id}/card",
        "/applications/",
        "/applications/list",
        "/applications/export.csv",
        "/applications/analytics",
        f"/reminders/new?application_id={application.id}",
        f"/ats/new?application_id={application.id}",
    ):
        page = client.get(path)
        assert page.status_code == 200, path
        if SECRET in page.get_data(as_text=True):
            leaks.append(path)
    assert leaks == []


# flows-05: Application.job ilişkisi görünürlük süzgeci uygulamaz; ilan yayından kalkınca sahibinin
# sonradan yazdığı özel metin, ilana daha önce başvuru bağlamış kullanıcıya sızmamalı
# (ilan `applications.service.visible_job` ile okunur).


def test_unpublished_job_does_not_leak_on_the_application_page(client, other_user, unpublished_job):
    _job, application = unpublished_job
    page = client.get(f"/applications/{application.id}")
    assert page.status_code == 200
    assert SECRET not in page.get_data(as_text=True)


def test_unpublished_job_does_not_leak_on_the_new_question_set_page(client, other_user, unpublished_job):
    _job, application = unpublished_job
    page = client.get(f"/interviews/sets/new?application_id={application.id}")
    assert page.status_code == 200
    assert SECRET not in page.get_data(as_text=True)


# flows-06: başvurunun bağlı olduğu ilan artık görünmüyorsa kullanıcı yine de KENDİ başvurusu için ön
# yazı açabilmeli; ilan sessizce boş kalır, ilanın sonradan yazılan özel metni taslağa girmez.
def test_cover_letter_can_still_be_started_for_the_application(client, other_user, unpublished_job):
    _job, application = unpublished_job
    page = client.get(f"/cover-letters/new?application_id={application.id}")
    assert page.status_code == 200
    assert SECRET not in page.get_data(as_text=True)

    before = {row.id for row in db.session.query(CoverLetter).filter_by(user_id=other_user.id)}
    created = client.post(
        "/cover-letters/new",
        data={
            "mode": "draft",
            "language": "tr",
            "tone": "formal",
            "length": "medium",
            "application_id": str(application.id),
        },
    )
    assert created.status_code == 302
    letter = (
        db.session.query(CoverLetter)
        .filter(CoverLetter.user_id == other_user.id, CoverLetter.id.notin_(before))
        .one()
    )
    assert letter.application_id == application.id
    assert letter.job_id is None
    assert SECRET not in f"{letter.title} {letter.body}"


def test_cover_letter_for_the_unpublished_job_itself_stays_404(client, other_user, unpublished_job):
    """İstekte açıkça verilen ilan kimliği için kural değişmez: görünmeyen ilan 404'tür."""
    job, application = unpublished_job
    assert client.get(f"/cover-letters/new?job_id={job.id}").status_code == 404
    both = client.get(f"/cover-letters/new?application_id={application.id}&job_id={job.id}")
    assert both.status_code == 404


def test_unpublished_job_text_is_not_archived_into_a_later_snapshot(client, other_user, unpublished_job):
    """B, ilan yayından kalktıktan SONRA "Başvuruldu"ya geçerse arşive A'nın yeni özel metni yazılmamalı."""
    _job, application = unpublished_job
    assert client.post(f"/applications/{application.id}/move", data={"stage": "applied"}).status_code == 302
    snapshots = db.session.query(ApplicationSnapshot).filter_by(user_id=other_user.id).all()
    blob = " ".join(f"{row.job_title} {row.company_name} {row.job_description_text}" for row in snapshots)
    assert SECRET not in blob
    bundle = client.get(f"/applications/{application.id}/export.zip")
    assert bundle.status_code == 200
    assert SECRET.encode() not in bundle.data


def test_unpublished_job_does_not_leak_through_documents(client, other_user, unpublished_job):
    letter = db.session.query(CoverLetter).filter_by(user_id=other_user.id).one()
    report = db.session.query(AtsReport).filter_by(user_id=other_user.id).one()
    question_set = db.session.query(QuestionSet).filter_by(user_id=other_user.id).one()
    pages = [
        f"/cover-letters/{letter.id}",
        f"/cover-letters/{letter.id}/coverage",
        "/cover-letters/",
        f"/ats/{report.id}",
        "/ats/",
        f"/interviews/sets/{question_set.id}",
        f"/interviews/sets/{question_set.id}/brief",
        "/interviews/",
    ]
    leaks = {}
    for path in pages:
        page = client.get(path)
        assert page.status_code == 200, path
        if SECRET in page.get_data(as_text=True):
            leaks[path] = True
    assert leaks == {}


def test_unpublished_job_is_not_reread_by_document_actions(client, other_user, unpublished_job):
    """Yeniden taslak / yeniden denetim A'nın artık özel olan ilan metnini okumamalı."""
    letter = db.session.query(CoverLetter).filter_by(user_id=other_user.id).one()
    report = db.session.query(AtsReport).filter_by(user_id=other_user.id).one()
    client.post(
        f"/cover-letters/{letter.id}/regenerate",
        data={"language": "tr", "tone": "formal", "length": "medium"},
    )
    client.post(f"/ats/{report.id}/rerun")
    db.session.expire_all()
    letters = " ".join(
        row.body or "" for row in db.session.query(CoverLetter).filter_by(user_id=other_user.id)
    )
    reports = " ".join(
        f"{row.job_text} {row.result}" for row in db.session.query(AtsReport).filter_by(user_id=other_user.id)
    )
    assert SECRET not in letters
    assert SECRET not in reports


# --- Silme: bağlı kayıtların sayfaları açılmaya devam eder -------------------------------------------


@pytest.fixture
def linked(client, user, login, frozen_time):
    """Şirkete, ilana, CV sürümüne ve ön yazıya bağlı; mülakatı, hatırlatması, soru seti olan başvuru."""
    company = factories.make_company(user, "Çınar Holding")
    contact = factories.make_contact(company, "ik@cinar.example")
    job = factories.make_job(user, "Muhasebe Uzmanı", company_name="Çınar Holding", company_id=company.id)
    resume = factories.make_resume(user, is_base=True)
    version = factories.make_resume_version(resume)
    letter = factories.make_cover_letter(user, job_id=job.id, company_id=company.id)
    application = applications_service.create_application(
        user.id,
        title="Muhasebe Uzmanı",
        company_id=company.id,
        job_id=job.id,
        resume_version_id=version.id,
        cover_letter_id=letter.id,
        stage=ApplicationStage.APPLIED,
    )
    letter.application_id = application.id
    interview = applications_service.schedule_interview(
        user.id, application.id, scheduled_at=utcnow() + timedelta(days=3)
    )
    question_set = factories.make_question_set(
        user, application_id=application.id, job_id=job.id, company_id=company.id
    )
    factories.make_question(question_set)
    reminder = factories.make_reminder(user, application_id=application.id, company_id=company.id)
    message = factories.make_outreach_message(
        user,
        contact.email,
        company_id=company.id,
        contact_id=contact.id,
        status=MessageStatus.SENT,
        sent_at=utcnow(),
    )
    db.session.commit()
    login(client, user)
    return {
        "company": company.id,
        "job": job.id,
        "version": version.id,
        "resume": resume.id,
        "letter": letter.id,
        "application": application.id,
        "interview": interview.id,
        "set": question_set.id,
        "reminder": reminder.id,
        "message": message.id,
    }


def _pages(ids: dict[str, int], *skip: str) -> list[str]:
    pages = {
        "company": f"/companies/{ids['company']}",
        "job": f"/jobs/{ids['job']}",
        "version": f"/cv/versions/{ids['version']}",
        "letter": f"/cover-letters/{ids['letter']}",
        "application": f"/applications/{ids['application']}",
        "application_edit": f"/applications/{ids['application']}/edit",
        "interview": f"/interviews/day/{ids['interview']}",
        "set": f"/interviews/sets/{ids['set']}",
        "brief": f"/interviews/sets/{ids['set']}/brief",
        "reminder": f"/reminders/{ids['reminder']}/edit",
    }
    common = [
        "/",
        "/activity",
        "/applications/",
        "/applications/list",
        "/applications/archive",
        "/applications/analytics",
        "/reminders/",
        "/interviews/",
        "/cover-letters/",
        "/companies/",
        "/jobs/mine",
        "/outreach/recipients",
        "/outreach/replies",
        "/cv/versions",
        "/ats/",
    ]
    return [path for key, path in pages.items() if key not in skip] + common


def _broken(client, paths: list[str]) -> dict[str, int]:
    return {path: code for path in paths if (code := client.get(path).status_code) != 200}


def test_deleting_the_company_keeps_every_linked_page_working(client, user, linked):
    assert _broken(client, _pages(linked)) == {}
    assert client.post(f"/companies/{linked['company']}/delete").status_code == 302
    db.session.expire_all()
    assert _broken(client, _pages(linked, "company")) == {}
    application = db.session.get(Application, linked["application"])
    assert (application.company_id, application.company_name) == (None, "Çınar Holding")
    assert "Çınar Holding" in client.get(f"/applications/{application.id}").get_data(as_text=True)
    # Gönderim geçmişi silinmez.
    assert db.session.get(OutreachMessage, linked["message"]) is not None


def test_deleting_the_job_keeps_every_linked_page_working(client, user, linked):
    assert client.post(f"/jobs/{linked['job']}/delete").status_code == 302
    db.session.expire_all()
    assert _broken(client, _pages(linked, "job")) == {}
    application = db.session.get(Application, linked["application"])
    assert application.job_id is None
    # Arşivdeki ilan metni kalır.
    snapshot = db.session.query(ApplicationSnapshot).filter_by(application_id=application.id).one()
    assert snapshot.job_title == "Muhasebe Uzmanı"
    assert client.get(f"/applications/archive/{snapshot.id}").status_code == 200


def test_deleting_the_cover_letter_keeps_the_application_and_snapshot(client, user, linked):
    snapshot = db.session.query(ApplicationSnapshot).filter_by(application_id=linked["application"]).one()
    archived_text = snapshot.cover_letter_text
    assert archived_text
    assert client.post(f"/cover-letters/{linked['letter']}/delete").status_code == 302
    db.session.expire_all()
    assert _broken(client, _pages(linked, "letter")) == {}
    assert db.session.get(Application, linked["application"]).cover_letter_id is None
    assert db.session.get(ApplicationSnapshot, snapshot.id).cover_letter_text == archived_text


def test_used_resume_version_cannot_be_deleted_and_says_why(client, user, linked):
    refused = client.post(f"/cv/versions/{linked['version']}/delete", follow_redirects=True)
    assert refused.status_code in (200, 409)
    assert "1 başvuruda kullanılıyor" in refused.get_data(as_text=True)
    assert db.session.get(Application, linked["application"]).resume_version_id == linked["version"]
    # CV'nin kendisi silinirse de başvuru ve arşiv bozulmaz.
    client.post(f"/cv/{linked['resume']}/delete")
    db.session.expire_all()
    assert _broken(client, _pages(linked, "version")) == {}


def test_deleting_the_application_cleans_up_its_children_only(client, user, linked):
    assert client.post(f"/applications/{linked['application']}/delete").status_code == 302
    db.session.expire_all()
    assert db.session.get(Application, linked["application"]) is None
    assert db.session.get(Reminder, linked["reminder"]) is None
    assert db.session.query(Reminder).filter_by(user_id=user.id).count() == 0
    assert db.session.query(ApplicationSnapshot).filter_by(user_id=user.id).count() == 0
    assert client.get(f"/interviews/day/{linked['interview']}").status_code == 404
    # Bağımsız kayıtlar kalır ve açılır: şirket, ilan, CV sürümü, ön yazı, soru seti.
    assert _broken(client, _pages(linked, "application", "application_edit", "interview", "reminder")) == {}
    assert db.session.get(QuestionSet, linked["set"]).application_id is None
    assert db.session.get(CoverLetter, linked["letter"]).application_id is None
    assert db.session.query(SavedJob).filter_by(user_id=user.id).count() <= 1


def test_merging_companies_moves_every_other_modules_link(client, user, linked):
    target = factories.make_company(user, "Çınar Holding A.Ş.", domain="cinarholding.example")
    merged = client.post(
        "/companies/merge", data={"target_id": str(target.id), "ids": [str(linked["company"])]}
    )
    assert merged.status_code == 302, merged.get_data(as_text=True)[:600]
    db.session.expire_all()
    assert db.session.get(Application, linked["application"]).company_id == target.id
    assert db.session.get(Reminder, linked["reminder"]).company_id == target.id
    assert db.session.get(QuestionSet, linked["set"]).company_id == target.id
    assert db.session.get(CoverLetter, linked["letter"]).company_id == target.id
    assert db.session.get(OutreachMessage, linked["message"]).company_id == target.id
    assert _broken(client, _pages({**linked, "company": target.id})) == {}
    page = client.get(f"/companies/{target.id}?tab=contacts").get_data(as_text=True)
    assert "ik@cinar.example" in page


# --- Outreach iletisi <-> başvuru bağlantısı --------------------------------------------------------------


def test_sent_message_is_linked_to_the_application_it_opened(client, user, login, fake_mail):
    from app.modules.outreach import campaigns, sender

    company = factories.make_company(user, "Deniz Sigorta", domain="deniz.example")
    factories.make_contact(company, "ik@deniz.example")
    account = factories.make_mail_account(user)
    template = factories.make_mail_template(user, is_default=True)
    campaign = campaigns.create_campaign(
        user.id,
        campaigns.CampaignInput(
            name="Bağ", mail_account_id=account.id, template_id=template.id, interval_minutes=5, batch_size=5
        ),
        campaigns.Selection(),
    )
    campaigns.start_campaign(user.id, campaign.id)
    sender.run_due()
    db.session.expire_all()
    message = db.session.query(OutreachMessage).one()
    application = db.session.query(Application).one()
    assert message.status == MessageStatus.SENT
    assert message.application_id == application.id


# --- Pano etkinlik akışı: mülakat değerlendirmesi ----------------------------------------------------------


def test_dashboard_activity_names_the_interview_debrief(app, client, user, login, frozen_time):
    application = factories.make_application(user, "Muhasebe Uzmanı", stage=ApplicationStage.INTERVIEW)
    interview = applications_service.schedule_interview(
        user.id, application.id, scheduled_at=utcnow() - timedelta(hours=2)
    )
    frozen_time.tick(60)
    interview_day.save_debrief(user.id, interview.id, went_well="Sorulara hazırlıklıydım.")
    with app.test_request_context():
        lines = dashboard_service.recent_activity(user.id)
    newest = lines[0].message
    assert "Muhasebe Uzmanı" in newest
    assert "değerlendirme" in newest.lower()

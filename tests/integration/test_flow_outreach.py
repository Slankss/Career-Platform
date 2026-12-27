"""Akış 1: şirket içe aktarma -> kampanya -> sahte SMTP ile gönderim -> başvuru kendiliğinden oluşur ->
yanıt taranır -> başvurunun aşaması, zaman çizelgesi, bildirimi ve hatırlatması güncellenir.

Her adım kullanıcının bastığı uçtan geçer; hiçbir modül yamalanmaz.
"""

from __future__ import annotations

import io

from app.core.enums import ApplicationChannel, ApplicationStage, CampaignStatus, MessageStatus, ReminderKind
from app.extensions import db
from app.models import Application, ApplicationEvent, Company, Contact, Reminder
from app.models.outreach import Campaign, OutreachMessage
from app.models.system import Notification, TaskRun
from app.modules.applications import service as applications_service
from app.modules.outreach import sender
from tests import factories

CSV = (
    "Şirket,E-posta,Web sitesi,Şehir\n"
    "Çınar Lojistik A.Ş.,ik@cinarlojistik.example,https://cinarlojistik.example,İzmir\n"
    "Işık Muhasebe Ltd. Şti.,kariyer@isikmuhasebe.example,isikmuhasebe.example,Ankara\n"
    "Güneş Sağlık,insan.kaynaklari@gunessaglik.example,gunessaglik.example,İstanbul\n"
)


def _import_companies(client) -> None:
    upload = client.post(
        "/companies/import",
        data={"file": (io.BytesIO(CSV.encode("utf-8")), "sirketler.csv")},
        content_type="multipart/form-data",
    )
    assert upload.status_code == 302, upload.get_data(as_text=True)[:600]
    map_url = upload.headers["Location"]
    page = client.get(map_url)
    assert page.status_code == 200
    assert "Çınar Lojistik" in page.get_data(as_text=True)
    started = client.post(f"{map_url}/start")
    assert started.status_code == 302
    assert "/system/tasks/" in started.headers["Location"]
    assert client.get(started.headers["Location"]).status_code == 200


def _events(application_id: int) -> list[str]:
    return [
        row.kind
        for row in db.session.query(ApplicationEvent)
        .filter_by(application_id=application_id)
        .order_by(ApplicationEvent.id)
    ]


def test_import_campaign_send_reply_reaches_the_application(client, user, other_user, login, fake_mail):
    login(client, user)
    _import_companies(client)

    companies = db.session.query(Company).filter_by(user_id=user.id).order_by(Company.id).all()
    assert [company.name for company in companies] == [
        "Çınar Lojistik A.Ş.",
        "Işık Muhasebe Ltd. Şti.",
        "Güneş Sağlık",
    ]
    assert db.session.query(Contact).filter_by(user_id=user.id).count() == 3
    assert db.session.query(Company).filter_by(user_id=other_user.id).count() == 0
    run = db.session.query(TaskRun).filter_by(user_id=user.id).one()
    assert run.status == "done"

    account = factories.make_mail_account(user, imap_host="imap.example.com", daily_limit=50)
    template = factories.make_mail_template(
        user,
        subject="{{sirket}} için başvuru",
        body="Merhaba,\n\n{{sirket}} ile çalışmak isterim.",
        is_default=True,
    )

    wizard = client.get("/outreach/campaigns/new")
    assert wizard.status_code == 200
    created = client.post(
        "/outreach/campaigns/new",
        data={
            "name": "İlk tanışma",
            "mail_account_id": str(account.id),
            "template_id": str(template.id),
            "interval_minutes": "5",
            "batch_size": "10",
        },
    )
    assert created.status_code == 302, created.get_data(as_text=True)[:800]
    campaign = db.session.query(Campaign).filter_by(user_id=user.id).one()
    assert db.session.query(OutreachMessage).filter_by(campaign_id=campaign.id).count() == 3
    # Taslak kampanya henüz kimseye yazmadı; başvuru da açılmadı.
    assert fake_mail.sent == []
    assert db.session.query(Application).count() == 0

    assert client.post(f"/outreach/campaigns/{campaign.id}/start").status_code == 302
    sender.run_due()

    db.session.expire_all()
    assert sorted(item.to_email for item in fake_mail.sent) == [
        "ik@cinarlojistik.example",
        "insan.kaynaklari@gunessaglik.example",
        "kariyer@isikmuhasebe.example",
    ]
    assert {item.subject for item in fake_mail.sent} == {
        "Çınar Lojistik A.Ş. için başvuru",
        "Işık Muhasebe Ltd. Şti. için başvuru",
        "Güneş Sağlık için başvuru",
    }
    messages = db.session.query(OutreachMessage).filter_by(campaign_id=campaign.id).all()
    assert {str(message.status) for message in messages} == {MessageStatus.SENT}
    assert db.session.get(Campaign, campaign.id).status == CampaignStatus.DONE

    applications = db.session.query(Application).filter_by(user_id=user.id).order_by(Application.id).all()
    assert len(applications) == 3
    assert {application.company_id for application in applications} == {company.id for company in companies}
    for application in applications:
        assert application.channel == ApplicationChannel.COLD_EMAIL
        assert application.stage == ApplicationStage.APPLIED
        assert application.applied_at is not None
        assert "email_sent" in _events(application.id)
        (follow_up,) = db.session.query(Reminder).filter_by(
            application_id=application.id, kind=ReminderKind.FOLLOW_UP
        )
        assert (follow_up.auto, follow_up.done_at) == (True, None)
    assert db.session.query(Application).filter_by(user_id=other_user.id).count() == 0

    by_company = {application.company_id: application.id for application in applications}

    # --- Yanıt gelir ------------------------------------------------------------------------------
    cinar = next(company for company in companies if company.name.startswith("Çınar"))
    fake_mail.add_reply("ik@cinarlojistik.example", "Ynt: Çınar Lojistik A.Ş. için başvuru")
    checked = client.post("/outreach/replies/check")
    assert checked.status_code == 302
    assert client.get(checked.headers["Location"]).status_code == 200

    db.session.expire_all()
    replied = db.session.query(OutreachMessage).filter(OutreachMessage.replied_at.is_not(None)).all()
    assert [message.company_id for message in replied] == [cinar.id]
    application = db.session.get(Application, by_company[cinar.id])
    assert "reply_received" in _events(application.id)
    assert application.stage == ApplicationStage.APPLIED  # varsayılan kural: aşama kullanıcıya bırakılır
    (follow_up,) = db.session.query(Reminder).filter_by(
        application_id=application.id, kind=ReminderKind.FOLLOW_UP
    )
    assert follow_up.done_at is not None
    notes = db.session.query(Notification).filter_by(user_id=user.id, kind="applications.reply").all()
    assert [note.title for note in notes] == ["Yanıt geldi: Çınar Lojistik A.Ş."]
    assert db.session.query(Notification).filter_by(user_id=other_user.id).count() == 0
    # Diğer iki başvurunun hatırlatması açık kalır.
    open_follow_ups = (
        db.session.query(Reminder)
        .filter_by(user_id=user.id, kind=ReminderKind.FOLLOW_UP, done_at=None)
        .count()
    )
    assert open_follow_ups == 2

    detail = client.get(f"/applications/{application.id}").get_data(as_text=True)
    assert "Yanıt geldi" in detail
    assert "E-posta gönderildi" in detail or "ik@cinarlojistik.example" in detail
    assert client.get(notes[0].url).status_code == 200
    assert client.get(f"/companies/{cinar.id}").status_code == 200
    assert client.get("/outreach/replies").status_code == 200
    assert client.get("/reminders/").status_code == 200

    # Aynı kutu yeniden taranınca hiçbir şey ikinci kez yazılmaz.
    client.post("/outreach/replies/check")
    assert _events(application.id).count("reply_received") == 1
    assert db.session.query(Notification).filter_by(user_id=user.id, kind="applications.reply").count() == 1

    # Başka kullanıcı bu başvuruyu göremez.
    login(client, other_user)
    assert client.get(f"/applications/{application.id}").status_code == 404
    assert client.get(f"/outreach/campaigns/{campaign.id}").status_code == 404


def test_reply_moves_stage_when_the_rule_is_on(client, user, login, fake_mail):
    applications_service.set_rules(user.id, applications_service.Rules(reply_moves_to_screening=True))
    company = factories.make_company(user, "Deniz Sigorta", domain="denizsigorta.example")
    factories.make_contact(company, "ik@denizsigorta.example")
    account = factories.make_mail_account(user, imap_host="imap.example.com")
    template = factories.make_mail_template(user, is_default=True)
    login(client, user)
    created = client.post(
        "/outreach/campaigns/new",
        data={
            "name": "Sigorta",
            "mail_account_id": str(account.id),
            "template_id": str(template.id),
            "interval_minutes": "5",
            "batch_size": "10",
            "company_ids": str(company.id),
        },
    )
    assert created.status_code == 302
    campaign = db.session.query(Campaign).one()
    client.post(f"/outreach/campaigns/{campaign.id}/start")
    sent = client.post(f"/outreach/campaigns/{campaign.id}/send-now")
    assert sent.status_code == 302
    assert [item.to_email for item in fake_mail.sent] == ["ik@denizsigorta.example"]

    fake_mail.add_reply("ik@denizsigorta.example", "Ynt: başvuru")
    client.post("/outreach/replies/check")

    db.session.expire_all()
    application = db.session.query(Application).one()
    assert application.stage == ApplicationStage.SCREENING
    assert _events(application.id).count("stage_changed") >= 2
    assert db.session.query(Reminder).filter_by(kind=ReminderKind.FOLLOW_UP, done_at=None).count() == 0
    board = client.get("/applications/").get_data(as_text=True)
    assert "Deniz Sigorta" in board

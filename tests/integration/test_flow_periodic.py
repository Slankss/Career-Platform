"""Akış 8: periyodik işler (`flask tick`) gerçek veriyle temiz çalışır.

Her modülün periyodik işi aynı turda koşar: kampanya gönderimi, yanıt taraması, ilan kaynağı çekimi,
kayıtlı arama bildirimi, beceri trendi, yanıtsız başvuru kuralı, hatırlatma bildirimi, bakım işleri.
İkinci tur aynı veriyi ikinci kez işlememelidir.
"""

from __future__ import annotations

import re
from datetime import timedelta

import responses

from app.core.enums import ApplicationStage, CampaignStatus, MessageStatus, ReminderKind
from app.core.tasks import periodic_jobs
from app.extensions import db
from app.models import Application, ApplicationEvent, Reminder
from app.models.job import JobPosting, SkillTrendSnapshot
from app.models.outreach import Campaign, OutreachMessage
from app.models.system import Notification, TaskRun
from app.models.user import Invite
from app.modules.applications import service as applications_service
from app.modules.jobs import polling
from app.modules.outreach import campaigns
from tests import factories
from tests.integration.test_flow_jobs import BOARD_JSON, BOARD_URL

EXPECTED_JOBS = {
    "send_due",
    "check_replies",
    "poll_sources",
    "notify_saved_searches",
    "refresh_skill_trends",
    "no_response_rule",
    "notify_due",
    "purge_login_attempts",
    "purge_expired_invites",
    "fail_stale_task_runs",
    "purge_deleted_user_files",
}


def _tick(app, *jobs: str) -> dict[str, str]:
    args = ["tick"]
    for job in jobs:
        args += ["--job", job]
    result = app.test_cli_runner().invoke(args=args)
    assert result.exit_code == 0, result.output
    lines = [line.split("\t") for line in result.output.strip().splitlines() if "\t" in line]
    return {name.rsplit(".", 1)[-1]: outcome for name, outcome in lines}


def _notifications(user, kind: str) -> list[Notification]:
    return (
        db.session.query(Notification).filter_by(user_id=user.id, kind=kind).order_by(Notification.id).all()
    )


def test_registered_periodic_jobs(app):
    names = {job.name.rsplit(".", 1)[-1] for job in periodic_jobs()}
    assert names >= EXPECTED_JOBS


@responses.activate
def test_tick_runs_every_job_with_real_data_and_is_idempotent(
    app, user, other_user, admin_user, fake_mail, frozen_time
):
    responses.get(BOARD_URL, json=BOARD_JSON)
    # Diğer tüm ilan kaynakları erişilemez durumda: tur yine de temiz bitmeli.
    responses.add(responses.GET, re.compile(r"https?://.*"), status=503)
    start = frozen_time.now

    # --- Veri: bir ay önce yapılmış, yanıtsız bir başvuru -------------------------------------------
    frozen_time.move_to(start - timedelta(days=30))
    stale = applications_service.create_application(
        user.id, title="Muhasebe Uzmanı", company_name="Eski Başvuru A.Ş.", stage=ApplicationStage.APPLIED
    )
    frozen_time.move_to(start)

    # --- Veri: çalışan bir kampanya -----------------------------------------------------------------
    factories.make_career_profile(
        user, domains=["finance"], target_titles=["Muhasebe Uzmanı"], skills=["Muhasebe", "Bordro"]
    )
    account = factories.make_mail_account(user, imap_host="imap.example.com", daily_limit=50)
    template = factories.make_mail_template(user, is_default=True)
    for number in (1, 2):
        company = factories.make_company(user, f"Tur Şirketi {number}", domain=f"tur{number}.example")
        factories.make_contact(company, f"ik@tur{number}.example")
    campaign = campaigns.create_campaign(
        user.id,
        campaigns.CampaignInput(
            name="Tur kampanyası",
            mail_account_id=account.id,
            template_id=template.id,
            interval_minutes=5,
            batch_size=10,
        ),
        campaigns.Selection(),
    )
    campaigns.start_campaign(user.id, campaign.id)

    # --- Veri: pano, kayıtlı arama, hatırlatma, bakım ------------------------------------------------
    polling.add_board(admin_user.id, "greenhouse", "cinarholding", "Çınar Holding")
    factories.make_saved_search(
        user,
        name="Muhasebe ilanları",
        query="muhasebe",
        notify=True,
        last_checked_at=start - timedelta(hours=1),
    )
    factories.make_saved_search(
        other_user,
        name="Avukat ilanları",
        query="avukat",
        notify=True,
        last_checked_at=start - timedelta(hours=1),
    )
    due = factories.make_reminder(user, title="Referansı ara", due_at=start - timedelta(hours=1))
    later = factories.make_reminder(user, title="Sonraki hafta", due_at=start + timedelta(days=7))
    expired = factories.make_invite(admin_user, expires_at=start - timedelta(days=1))
    valid = factories.make_invite(admin_user)
    stuck = factories.make_task_run(
        user,
        status="running",
        started_at=start - timedelta(hours=10),
        created_at=start - timedelta(hours=10),
        updated_at=start - timedelta(hours=10),
    )
    fresh = factories.make_task_run(user, status="running", started_at=start - timedelta(minutes=5))
    expired_id, valid_id, stuck_id, fresh_id = expired.id, valid.id, stuck.id, fresh.id

    # --- Önce yalnız ilan çekimi (işler ada göre sıralı koşar; arama bildirimi çekimden önce gelir) ----
    frozen_time.tick(timedelta(minutes=1))
    assert _tick(app, "jobs.poll_sources") == {"poll_sources": "ok"}
    assert fake_mail.sent == []

    # --- 1. tam tur -----------------------------------------------------------------------------------
    frozen_time.tick(timedelta(minutes=1))
    outcome = _tick(app)
    assert set(outcome) >= EXPECTED_JOBS
    assert {name: value for name, value in outcome.items() if value != "ok"} == {}
    db.session.expire_all()

    # Outreach: iki ileti gitti, kampanya bitti, şirket başına başvuru açıldı.
    assert sorted(item.to_email for item in fake_mail.sent) == ["ik@tur1.example", "ik@tur2.example"]
    assert {str(m.status) for m in db.session.query(OutreachMessage)} == {MessageStatus.SENT}
    assert db.session.get(Campaign, campaign.id).status == CampaignStatus.DONE
    cold = db.session.query(Application).filter_by(user_id=user.id, channel="cold_email").all()
    assert len(cold) == 2
    assert {application.stage for application in cold} == {ApplicationStage.APPLIED}

    # İlanlar: pano çekildi; erişilemeyen kaynaklar turu bozmadı.
    titles = {job.title for job in db.session.query(JobPosting)}
    assert titles == {"Muhasebe Uzmanı", "SOC Analisti", "Depo Sorumlusu", "Yazılım Geliştirici"}
    (search_note,) = _notifications(user, "jobs.saved_search")
    assert search_note.title == "“Muhasebe ilanları” aramasına uyan 1 yeni ilan var"
    assert _notifications(other_user, "jobs.saved_search") == []
    trend = (
        db.session.query(SkillTrendSnapshot)
        .filter_by(user_id=user.id, period="week", skill="Logo Tiger")
        .one()
    )
    assert (trend.count, trend.in_cv) == (1, False)
    assert db.session.query(SkillTrendSnapshot).filter_by(user_id=other_user.id).count() == 0

    # Başvurular: bir aydır yanıtsız başvuru bir kez önerilir (aşama kendiliğinden değişmez).
    (suggestion,) = _notifications(user, "applications.no_response")
    assert suggestion.title == "1 başvuru 21 gündür yanıtsız"
    assert db.session.get(Application, stale.id).stage == ApplicationStage.APPLIED
    assert (
        db.session.query(ApplicationEvent)
        .filter_by(application_id=stale.id, kind="no_response_suggested")
        .count()
        == 1
    )

    # Hatırlatmalar: zamanı gelenler bildirildi (eski başvurunun takibi dahil), gelecek olan değil.
    due_titles = [note.title for note in _notifications(user, "reminders.due")]
    assert "Referansı ara" in due_titles
    assert "Sonraki hafta" not in due_titles
    assert db.session.get(Reminder, due.id).notified_at is not None
    assert db.session.get(Reminder, later.id).notified_at is None

    # Bakım: süresi dolan davet silindi, takılı iş başarısız sayıldı.
    assert db.session.get(Invite, expired_id) is None
    assert db.session.get(Invite, valid_id) is not None
    assert db.session.get(TaskRun, stuck_id).status == "failed"
    assert db.session.get(TaskRun, fresh_id).status == "running"
    assert db.session.query(Notification).filter_by(user_id=other_user.id).count() == 0

    counts_after_first = {
        kind: len(_notifications(user, kind))
        for kind in ("jobs.saved_search", "applications.no_response", "reminders.due")
    }

    # --- 2. tur: bir yanıt geldi; başka hiçbir şey yinelenmez ---------------------------------------------
    frozen_time.tick(timedelta(minutes=31))
    fake_mail.add_reply("ik@tur1.example", "Ynt: başvuru")
    outcome = _tick(app)
    assert {name: value for name, value in outcome.items() if value != "ok"} == {}
    db.session.expire_all()

    assert len(fake_mail.sent) == 2
    replied = db.session.query(OutreachMessage).filter(OutreachMessage.replied_at.is_not(None)).one()
    assert replied.to_email == "ik@tur1.example"
    (reply_note,) = _notifications(user, "applications.reply")
    assert reply_note.title == "Yanıt geldi: Tur Şirketi 1"
    replied_application = db.session.query(Application).filter_by(company_id=replied.company_id).one()
    follow_ups = (
        db.session.query(Reminder)
        .filter_by(application_id=replied_application.id, kind=ReminderKind.FOLLOW_UP)
        .all()
    )
    assert [row.done_at is not None for row in follow_ups] == [True]
    assert db.session.query(JobPosting).count() == 4
    assert {
        kind: len(_notifications(user, kind))
        for kind in ("jobs.saved_search", "applications.no_response", "reminders.due")
    } == counts_after_first

    # --- 3. tur: değişen bir şey yok ------------------------------------------------------------------------
    frozen_time.tick(timedelta(minutes=31))
    before = db.session.query(Notification).count()
    outcome = _tick(app)
    assert {name: value for name, value in outcome.items() if value != "ok"} == {}
    assert db.session.query(Notification).count() == before
    assert len(fake_mail.sent) == 2


def test_tick_on_an_empty_database_is_clean(app):
    outcome = _tick(app)
    assert set(outcome) >= EXPECTED_JOBS
    assert {name: value for name, value in outcome.items() if value != "ok"} == {}

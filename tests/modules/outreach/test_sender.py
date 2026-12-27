"""Gönderici: atomik sahiplenme, günlük limit, yeniden deneme, duraklatma, kurtarma."""

from __future__ import annotations

from datetime import timedelta

import pytest

from app.core import events, files
from app.core.enums import CampaignStatus, MessageStatus
from app.core.errors import DomainError
from app.core.timeutil import day_bounds, utcnow
from app.extensions import db
from app.integrations import mail
from app.models.outreach import Campaign, OutreachMessage
from app.models.system import Notification
from app.modules.outreach import campaigns, sender, service, template_service
from tests import factories
from tests.modules.outreach.helpers import make_campaign, make_world, messages, reload, statuses


def _claim(message: OutreachMessage, account_id: int, limit: int = 50, **extra: object) -> bool:
    start, end = day_bounds(tz="Europe/Istanbul")
    return sender.claim_message(
        message.id,
        user_id=message.user_id,
        account_id=account_id,
        daily_limit=limit,
        day_start=start,
        day_end=end,
        **extra,  # type: ignore[arg-type]
    )


class TestClaim:
    def test_second_claim_of_same_row_fails(self, user):
        world = make_world(user, 1)
        campaign = make_campaign(world)
        message = messages(campaign)[0]
        assert _claim(message, world.account.id) is True
        assert _claim(message, world.account.id) is False
        assert statuses(campaign) == ["sending"]
        assert messages(campaign)[0].claimed_at is not None

    def test_daily_limit_is_enforced_inside_the_claim(self, user):
        world = make_world(user, 2)
        campaign = make_campaign(world)
        first, second = messages(campaign)
        assert _claim(first, world.account.id, limit=1) is True
        # İlk ileti hâlâ "gönderiliyor": kota onu da sayar, ikinci alınamaz.
        assert _claim(second, world.account.id, limit=1) is False
        assert statuses(campaign) == ["sending", "queued"]

    def test_claim_requires_running_campaign_when_asked(self, user):
        world = make_world(user, 1)
        campaign = make_campaign(world)
        campaigns.pause_campaign(user.id, campaign.id)
        message = messages(campaign)[0]
        assert _claim(message, world.account.id, require_running_campaign=campaign.id) is False
        assert _claim(message, world.account.id) is True

    def test_claim_is_scoped_to_the_owner(self, user, other_user):
        world = make_world(user, 1)
        campaign = make_campaign(world)
        message = messages(campaign)[0]
        start, end = day_bounds()
        assert (
            sender.claim_message(
                message.id,
                user_id=other_user.id,
                account_id=world.account.id,
                daily_limit=50,
                day_start=start,
                day_end=end,
            )
            is False
        )


class TestRunDue:
    def test_sends_batch_and_marks_rows(self, user, fake_mail, frozen_time):
        world = make_world(user, 3)
        campaign = make_campaign(world, batch_size=2)
        seen = []

        def on_sent(sender_name, **payload):
            seen.append(payload)

        events.subscribe(events.outreach_message_sent, on_sent)
        try:
            totals = sender.run_due()
        finally:
            events.outreach_message_sent.disconnect(on_sent)

        assert totals["sent"] == 2
        assert statuses(campaign) == ["sent", "sent", "queued"]
        first = messages(campaign)[0]
        assert first.subject == "Şirket 1 için başvuru"
        assert "Merhaba İnsan Kaynakları" in first.body
        assert first.sent_at == frozen_time.now
        assert first.attempts == 1
        assert first.smtp_message_id == fake_mail.sent[0].message_id
        assert [mail_.to_email for mail_ in fake_mail.sent] == ["ik@sirket1.example", "ik@sirket2.example"]
        assert {payload["message_id"] for payload in seen} == {m.id for m in messages(campaign)[:2]}
        assert seen[0]["company_id"] == world.companies[0].id
        assert reload(campaign).next_run_at == frozen_time.now + timedelta(minutes=5)

    def test_not_due_campaign_is_left_alone(self, user, fake_mail, frozen_time):
        world = make_world(user, 2)
        campaign = make_campaign(world, batch_size=1)
        sender.run_due()
        sender.run_due()  # aralık dolmadı
        assert len(fake_mail.sent) == 1
        frozen_time.tick(timedelta(minutes=5))
        sender.run_due()
        assert len(fake_mail.sent) == 2
        assert reload(campaign).status == CampaignStatus.DONE

    def test_queue_follows_company_priority(self, user, fake_mail):
        world = make_world(user, 3)
        world.companies[2].priority = 9
        db.session.commit()
        make_campaign(world, batch_size=1)
        sender.run_due()
        assert fake_mail.last.to_email == "ik@sirket3.example"

    def test_scheduled_campaign_starts_at_its_time(self, user, fake_mail, frozen_time):
        world = make_world(user, 1)
        campaign = make_campaign(world, start=False)
        campaign.start_at = frozen_time.now + timedelta(hours=2)
        db.session.commit()
        campaigns.start_campaign(user.id, campaign.id)
        assert reload(campaign).status == CampaignStatus.SCHEDULED
        sender.run_due()
        assert fake_mail.sent == []
        frozen_time.tick(timedelta(hours=2))
        sender.run_due()
        assert len(fake_mail.sent) == 1

    def test_daily_limit_stops_batch_and_resumes_next_local_day(self, user, fake_mail, frozen_time):
        world = make_world(user, 3, daily_limit=2)
        campaign = make_campaign(world, batch_size=10)
        sender.run_due()
        assert statuses(campaign) == ["sent", "sent", "queued"]
        fresh = reload(campaign)
        assert fresh.status == CampaignStatus.RUNNING
        # Kullanıcının saat diliminde (Europe/Istanbul, UTC+3) ertesi günün başı.
        _, day_end = day_bounds(tz="Europe/Istanbul")
        assert fresh.next_run_at == day_end
        assert any("Günlük limit doldu" in line["msg"] for line in fresh.activity)
        assert service.sent_today(user.id, world.account.id) == 2

        frozen_time.move_to(day_end + timedelta(minutes=1))
        sender.run_due()
        assert statuses(campaign) == ["sent", "sent", "sent"]

    def test_limit_counts_calendar_day_in_user_timezone(self, user, frozen_time):
        world = make_world(user, 1, daily_limit=5)
        # 20:30 UTC = İstanbul'da 23:30 (dün); 21:30 UTC = İstanbul'da 00:30 (bugün).
        frozen_time.move_to(frozen_time.now.replace(hour=21, minute=45))
        yesterday_local = frozen_time.now.replace(hour=20, minute=30)
        today_local = frozen_time.now.replace(hour=21, minute=30)
        for moment in (yesterday_local, today_local):
            factories.make_outreach_message(
                user, status=MessageStatus.SENT, sent_at=moment, mail_account_id=world.account.id
            )
        assert service.sent_today(user.id, world.account.id) == 1

    def test_two_runners_never_send_the_same_message(self, user, fake_mail, frozen_time):
        world = make_world(user, 2)
        campaign = make_campaign(world, batch_size=10)
        first = sender.run_tick(campaign.id)
        second = sender.run_tick(campaign.id)  # turu ilk çağrı aldı
        assert first is not None
        assert first.sent == 2
        assert second is None
        assert len(fake_mail.sent) == 2

    def test_manual_send_cannot_duplicate_running_batch(self, user, fake_mail):
        world = make_world(user, 2)
        campaign = make_campaign(world, batch_size=10)
        ids = [message.id for message in messages(campaign)]
        sender.run_due()
        result = sender.send_selected(user.id, ids)
        assert result.sent == 0
        assert len(fake_mail.sent) == 2

    def test_stop_takes_effect_between_two_messages(self, user, fake_mail, monkeypatch):
        world = make_world(user, 3)
        campaign = make_campaign(world, batch_size=10)
        real_send = mail.FakeTransport.send

        def send_then_stop(self, outbound):
            result = real_send(self, outbound)
            campaigns.stop_campaign(user.id, campaign.id)
            return result

        monkeypatch.setattr(mail.FakeTransport, "send", send_then_stop)
        sender.run_due()
        assert len(fake_mail.sent) == 1
        assert statuses(campaign) == ["sent", "cancelled", "cancelled"]
        assert reload(campaign).status == CampaignStatus.STOPPED

    def test_state_survives_restart(self, user, fake_mail):
        campaign_id = make_campaign(make_world(user, 1)).id
        # Süreç yeniden başlamış gibi: oturum ve bağlantılar atılır; durum yalnız veritabanındadır.
        db.session.remove()
        db.engine.dispose()
        assert db.session.get(Campaign, campaign_id).status == CampaignStatus.RUNNING
        totals = sender.run_due()
        assert totals["sent"] == 1
        assert len(fake_mail.sent) == 1


class TestFailures:
    def test_permanent_error_is_final(self, user, fake_mail):
        world = make_world(user, 2)
        campaign = make_campaign(world)
        fake_mail.fail_for("ik@sirket1.example", mail.MailPermanentError("Alıcı adresi reddedildi (550)"))
        sender.run_due()
        failed, sent = messages(campaign)
        assert failed.status == MessageStatus.FAILED
        assert failed.error_kind == sender.ERROR_PERMANENT
        assert "550" in failed.last_error
        assert failed.next_attempt_at is None
        assert sent.status == MessageStatus.SENT
        assert reload(campaign).status == CampaignStatus.DONE

    def test_temporary_error_is_retried_with_backoff_up_to_cap(self, user, fake_mail, frozen_time):
        world = make_world(user, 1)
        campaign = make_campaign(world)
        fake_mail.fail_for("ik@sirket1.example", mail.MailTemporaryError("Sunucu meşgul (451)"))

        sender.run_due()
        message = messages(campaign)[0]
        assert message.status == MessageStatus.QUEUED
        assert message.attempts == 1
        assert message.next_attempt_at == frozen_time.now + timedelta(minutes=15)
        assert "451" in message.last_error
        # Kampanya bitmedi; bir sonraki tur yeniden deneme zamanına ertelendi.
        assert reload(campaign).status == CampaignStatus.RUNNING
        assert reload(campaign).next_run_at == message.next_attempt_at

        for _ in range(sender.MAX_ATTEMPTS):
            frozen_time.tick(timedelta(hours=5))
            sender.run_due()
        message = messages(campaign)[0]
        assert message.status == MessageStatus.FAILED
        assert message.attempts == sender.MAX_ATTEMPTS
        assert message.error_kind == sender.ERROR_TEMPORARY
        assert reload(campaign).status == CampaignStatus.DONE

    def test_failed_rows_do_not_jump_ahead_of_fresh_ones(self, user, fake_mail, frozen_time):
        world = make_world(user, 3)
        make_campaign(world, batch_size=1)
        fake_mail.fail_next(mail.MailTemporaryError("geçici"))
        sender.run_due()  # 1. şirket geçici hata aldı
        fake_mail.recipient_errors.clear()
        frozen_time.tick(timedelta(hours=1))  # yeniden deneme zamanı da geldi
        sender.run_due()
        # Hiç denenmemiş ileti, yeniden denenecek olandan önce gider.
        assert fake_mail.last.to_email == "ik@sirket2.example"
        frozen_time.tick(timedelta(minutes=5))
        sender.run_due()
        assert fake_mail.last.to_email == "ik@sirket3.example"
        frozen_time.tick(timedelta(minutes=5))
        sender.run_due()
        assert fake_mail.last.to_email == "ik@sirket1.example"

    def test_auth_error_pauses_campaign_and_notifies(self, user, fake_mail):
        world = make_world(user, 2)
        campaign = make_campaign(world)
        fake_mail.fail_next(mail.MailAuthError("Sunucu kullanıcı adını ya da parolayı kabul etmedi."))
        sender.run_due()
        fresh = reload(campaign)
        assert fresh.status == CampaignStatus.PAUSED
        assert "girişi reddetti" in fresh.stop_reason
        # İletinin kusuru yok: denenmemiş gibi sırada kalır, ikinci ileti hiç denenmez.
        assert statuses(campaign) == ["queued", "queued"]
        assert messages(campaign)[0].attempts == 0
        assert fake_mail.sent == []
        notification = db.session.scalar(db.select(Notification).where(Notification.user_id == user.id))
        assert notification is not None
        assert notification.kind == "outreach.paused"
        assert f"/outreach/campaigns/{campaign.id}" in notification.url

    def test_unreadable_password_pauses_instead_of_sending_garbage(self, user, fake_mail, monkeypatch):
        from app.security import crypto

        world = make_world(user, 1)
        campaign = make_campaign(world)

        def broken(_account):
            raise crypto.CryptoError("çözülemedi")

        monkeypatch.setattr(mail, "get_transport", broken)
        sender.run_due()
        assert reload(campaign).status == CampaignStatus.PAUSED
        assert "parolası okunamıyor" in reload(campaign).stop_reason
        assert statuses(campaign) == ["queued"]

    def test_unknown_outcome_is_not_retried(self, user, fake_mail, frozen_time):
        from app.integrations.mail.smtp import MailDeliveryUnknownError

        world = make_world(user, 1)
        campaign = make_campaign(world)
        fake_mail.fail_next(MailDeliveryUnknownError("yanıt alınamadı"))
        sender.run_due()
        message = messages(campaign)[0]
        assert message.status == MessageStatus.FAILED
        assert message.error_kind == service.ERROR_UNKNOWN
        assert message.smtp_message_id  # Gönderilenler'de aranabilsin
        frozen_time.tick(timedelta(days=1))
        sender.run_due()
        assert fake_mail.sent == []
        assert service.needs_review_count(user.id) == 1
        # Gitmiş olabilir: sahiplenildiği günün kotasına sayılır.
        frozen_time.move_to(message.claimed_at)
        assert service.sent_today(user.id, world.account.id) == 1

    def test_unexpected_exception_is_treated_as_unknown(self, user, fake_mail):
        world = make_world(user, 1)
        campaign = make_campaign(world)
        fake_mail.fail_next(RuntimeError("beklenmeyen"))
        sender.run_due()
        assert messages(campaign)[0].error_kind == service.ERROR_UNKNOWN

    def test_missing_attachment_fails_message_and_pauses(self, user, fake_mail):
        world = make_world(user, 2)
        attachment = factories.make_attachment(user)  # dosyası diskte yok
        world.template.attachments = [attachment]
        db.session.commit()
        campaign = make_campaign(world, start=False)
        with pytest.raises(DomainError) as error:
            campaigns.start_campaign(user.id, campaign.id)
        assert "eki bulunamıyor" in error.value.message

        # Dosya kampanya çalışırken kaybolursa: ileti eksiz gitmez.
        stored = files.save_bytes(user.id, "attachments", b"%PDF-1.4 deneme", "ozgecmis.pdf")
        attachment.stored_name = stored.stored_name
        db.session.commit()
        campaigns.start_campaign(user.id, campaign.id)
        files.delete(user.id, "attachments", stored.stored_name)
        sender.run_due()
        first, second = messages(campaign)
        assert first.status == MessageStatus.FAILED
        assert first.error_kind == sender.ERROR_ATTACHMENT
        assert "eki bulunamadı" in first.last_error
        assert second.status == MessageStatus.QUEUED
        assert fake_mail.sent == []
        assert reload(campaign).status == CampaignStatus.PAUSED

    def test_attachment_is_sent_with_original_name(self, user, fake_mail):
        world = make_world(user, 1)
        stored = files.save_bytes(user.id, "attachments", b"%PDF-1.4 deneme", "Özgeçmiş Ayşe.pdf")
        world.template.attachments = [
            factories.make_attachment(user, filename="Özgeçmiş Ayşe.pdf", stored_name=stored.stored_name)
        ]
        db.session.commit()
        make_campaign(world)
        sender.run_due()
        sent = fake_mail.last
        assert [item.filename for item in sent.attachments] == ["Özgeçmiş Ayşe.pdf"]
        assert sent.attachments[0].content.startswith(b"%PDF")

    def test_unknown_variable_fails_only_that_message(self, user, fake_mail):
        world = make_world(user, 1)
        campaign = make_campaign(world)
        world.template.body = "Merhaba {{sehir}}"  # şirketin şehri kayıtlı değil
        db.session.commit()
        sender.run_due()
        message = messages(campaign)[0]
        assert message.status == MessageStatus.FAILED
        assert message.error_kind == sender.ERROR_TEMPLATE
        assert "{{sehir}}" in message.last_error
        assert fake_mail.sent == []


class TestLastMomentChecks:
    def test_suppressed_address_is_skipped(self, user, fake_mail):
        world = make_world(user, 2)
        campaign = make_campaign(world)
        service.add_suppression(user.id, "ik@sirket1.example", "İstemedi")
        assert statuses(campaign) == ["skipped", "queued"]
        sender.run_due()
        assert [m.to_email for m in fake_mail.sent] == ["ik@sirket2.example"]

    def test_disabled_company_is_skipped_at_send_time(self, user, fake_mail):
        world = make_world(user, 1)
        campaign = make_campaign(world)
        world.companies[0].is_enabled = False
        db.session.commit()
        sender.run_due()
        assert statuses(campaign) == ["skipped"]
        assert messages(campaign)[0].last_error == "Şirket pasif."

    def test_company_contacted_elsewhere_is_skipped(self, user, fake_mail):
        world = make_world(user, 1)
        campaign = make_campaign(world)
        factories.make_outreach_message(
            user, "baska@sirket1.example", company_id=world.companies[0].id, status=MessageStatus.SENT,
            sent_at=utcnow(),
        )  # fmt: skip
        sender.run_due()
        assert statuses(campaign) == ["skipped"]
        assert fake_mail.sent == []

    def test_remaining_addresses_of_replied_company_are_skipped(self, user, fake_mail):
        world = make_world(user, 1)
        factories.make_contact(world.companies[0], "kariyer@sirket1.example")
        campaign = make_campaign(world, batch_size=1)
        sender.run_due()
        first = messages(campaign)[0]
        first.replied_at = utcnow()
        db.session.commit()
        sender.send_now(user.id, campaign.id)
        assert statuses(campaign) == ["sent", "skipped"]
        assert len(fake_mail.sent) == 1


class TestRecovery:
    def test_stuck_sending_rows_go_to_manual_review(self, user, fake_mail, frozen_time):
        world = make_world(user, 1)
        campaign = make_campaign(world)
        message = messages(campaign)[0]
        assert _claim(message, world.account.id)
        frozen_time.tick(timedelta(minutes=5))
        assert sender.recover_stuck() == 0  # henüz erken: gönderim sürüyor olabilir
        frozen_time.tick(timedelta(minutes=20))
        assert sender.recover_stuck() == 1
        message = messages(campaign)[0]
        assert message.status == MessageStatus.FAILED
        assert message.error_kind == service.ERROR_UNKNOWN
        sender.run_due()
        assert fake_mail.sent == []  # körlemesine yeniden gönderilmez
        notification = db.session.scalar(
            db.select(Notification).where(Notification.kind == "outreach.review")
        )
        assert notification is not None
        assert notification.user_id == user.id

    def test_user_decides_unknown_rows(self, user, fake_mail):
        world = make_world(user, 2)
        campaign = make_campaign(world)
        fake_mail.fail_next(RuntimeError("x"))
        fake_mail.fail_next(RuntimeError("y"))
        sender.run_due()
        first, second = messages(campaign)
        assert campaigns.mark_messages_sent(user.id, [first.id]) == 1
        assert campaigns.requeue_messages(user.id, [second.id]) == 1
        assert statuses(campaign) == ["sent", "queued"]
        # Bitmiş kampanya kendiliğinden göndermez; kullanıcı sürdürür.
        assert reload(campaign).status == CampaignStatus.PAUSED
        campaigns.resume_campaign(user.id, campaign.id)
        sender.run_due()
        assert statuses(campaign) == ["sent", "sent"]


class TestManualSend:
    def test_send_now_works_on_paused_campaign(self, user, fake_mail):
        world = make_world(user, 3)
        campaign = make_campaign(world, batch_size=2)
        campaigns.pause_campaign(user.id, campaign.id)
        result = sender.send_now(user.id, campaign.id)
        assert result.sent == 2
        assert reload(campaign).status == CampaignStatus.PAUSED

    def test_send_selected_respects_daily_limit(self, user, fake_mail):
        world = make_world(user, 3, daily_limit=1)
        campaign = make_campaign(world, start=False)
        result = sender.send_selected(user.id, [m.id for m in messages(campaign)])
        assert result.sent == 1
        assert result.reason == "limit"
        assert statuses(campaign) == ["sent", "queued", "queued"]

    def test_send_selected_ignores_foreign_rows(self, user, other_user, fake_mail):
        theirs = make_campaign(make_world(other_user, 1))
        result = sender.send_selected(user.id, [m.id for m in messages(theirs)])
        assert result.sent == 0
        assert fake_mail.sent == []
        assert statuses(theirs) == ["queued"]

    def test_send_now_refuses_finished_campaign(self, user):
        world = make_world(user, 1)
        campaign = make_campaign(world)
        campaigns.stop_campaign(user.id, campaign.id)
        with pytest.raises(DomainError):
            sender.send_now(user.id, campaign.id)

    def test_should_stop_cancels_between_messages(self, user, fake_mail):
        world = make_world(user, 3)
        campaign = make_campaign(world, start=False)
        calls = {"n": 0}

        def stop_after_first() -> bool:
            calls["n"] += 1
            return calls["n"] > 1

        result = sender.send_selected(
            user.id, [m.id for m in messages(campaign)], should_stop=stop_after_first
        )
        assert result.sent == 1
        assert result.reason == "cancelled"


def test_periodic_jobs_are_registered(app):
    from app.core.tasks import periodic_jobs

    jobs = {job.name: job.minutes for job in periodic_jobs()}
    assert jobs["outreach.send_due"] == 1
    assert jobs["outreach.check_replies"] == 30


def test_summary_and_status_items(user, fake_mail, client, login):
    world = make_world(user, 3, daily_limit=40)
    campaign = make_campaign(world, batch_size=2)
    sender.run_due()
    summary = service.summary(user.id)
    assert summary["sent_today"] == 2
    assert summary["daily_limit"] == 40
    assert summary["queued"] == 1
    assert summary["running_campaigns"] == [{"id": campaign.id, "name": campaign.name, "status": "running"}]
    with client.application.test_request_context():
        items = {item.key: item for item in service.status_items(user.id)}
    assert items["outreach.quota"].value == "2/40"
    assert items["outreach.state"].value == "çalışıyor"
    assert template_service.default_template(user.id) is not None

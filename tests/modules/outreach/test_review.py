"""İnceleme turunda bulunan hataların ve eksik yalıtım denetimlerinin testleri."""

from __future__ import annotations

import re
from datetime import timedelta
from urllib.parse import parse_qs, urlsplit

import pytest

from app.core import events
from app.core.enums import CampaignStatus, MessageStatus, TaskStatus
from app.core.errors import DomainError
from app.core.tasks import start_task
from app.extensions import db
from app.integrations import mail
from app.models.outreach import Campaign, MailTemplate, OutreachMessage
from app.models.system import TaskRun
from app.modules.outreach import campaigns, replies, sender, service, tasks, template_service
from tests import factories
from tests.modules.outreach.helpers import World, make_campaign, make_world, messages, reload


@pytest.fixture
def world(user, fake_mail) -> World:
    return make_world(user, 3)


@pytest.fixture
def theirs(other_user, fake_mail) -> World:
    return make_world(other_user, 2)


class _SentBox:
    """Gönderilenler klasörünü okuyabilen posta kutusu taklidi."""

    supports_from_terms = True
    truncated = False

    def __init__(self, sent=(), inbox=()):
        self.sent = list(sent)
        self.inbox = list(inbox)

    def search(self, *, since=None, from_addresses=None, query=None, limit=500):
        return [item for item in self.inbox if since is None or item.date is None or item.date >= since]

    def search_sent(self, *, since=None, limit=2000):
        return list(self.sent)

    def close(self):
        return None


class TestSelectionFailsClosed:
    """Elle seçilen şirket ya da etiket bulunamazsa seçim "herkes" olmamalı."""

    def test_unknown_company_ids_select_nobody(self, world, theirs):
        foreign = tuple(company.id for company in theirs.companies)
        plan = campaigns.plan_recipients(world.user.id, campaigns.Selection(company_ids=foreign))
        assert plan.recipients == []
        assert plan.companies_total == 0

    def test_unknown_tag_ids_select_nobody(self, world, theirs):
        tag = factories.make_tag(theirs.user, "Yabancı etiket")
        plan = campaigns.plan_recipients(world.user.id, campaigns.Selection(tag_ids=(tag.id,)))
        assert plan.recipients == []

    def test_campaign_is_not_created_for_everyone(self, world, theirs):
        with pytest.raises(DomainError):
            campaigns.create_campaign(
                world.user.id,
                campaigns.CampaignInput(
                    name="Yanlış seçim",
                    mail_account_id=world.account.id,
                    template_id=None,
                    interval_minutes=5,
                    batch_size=3,
                ),
                campaigns.Selection(company_ids=(theirs.companies[0].id,)),
            )
        assert db.session.scalar(db.select(Campaign).where(Campaign.user_id == world.user.id)) is None

    def test_wizard_keeps_the_empty_selection_across_the_post(self, client, world, theirs, login):
        login(client, world.user)
        foreign = theirs.companies[0].id
        html = client.get(f"/outreach/campaigns/new?company_ids={foreign}").get_data(as_text=True)
        assert "sirket1.example" not in html
        assert "bulunamadı" in html
        response = client.post(
            "/outreach/campaigns/new",
            data={
                "company_ids": str(foreign),
                "name": "Yanlış seçim",
                "mail_account_id": world.account.id,
                "template_id": "",
                "interval_minutes": 5,
                "batch_size": 3,
            },
        )
        assert response.status_code == 400
        assert (
            db.session.scalar(db.select(OutreachMessage).where(OutreachMessage.user_id == world.user.id))
            is None
        )

    def test_partly_known_selection_keeps_the_known_part(self, world, theirs):
        selection = campaigns.Selection(company_ids=(world.companies[0].id, theirs.companies[0].id))
        plan = campaigns.plan_recipients(world.user.id, selection)
        assert [item.company.id for item in plan.recipients] == [world.companies[0].id]


class TestPreflightFollowsTheCurrentTemplate:
    def test_replaced_template_no_longer_blocks_the_campaign(self, world):
        broken = factories.make_mail_template(
            world.user, name="Bozuk", subject="Merhaba", body="{{boyle_bir_sey_yok}}", is_default=False
        )
        campaign = campaigns.create_campaign(
            world.user.id,
            campaigns.CampaignInput(
                name="Şablonu değişecek",
                mail_account_id=world.account.id,
                template_id=broken.id,
                interval_minutes=5,
                batch_size=3,
            ),
            campaigns.Selection(),
        )
        assert campaigns.preflight_problems(world.user.id, campaign)
        campaigns.update_campaign(
            world.user.id,
            campaign.id,
            campaigns.CampaignInput(
                name="Şablonu değişecek",
                mail_account_id=world.account.id,
                template_id=world.template.id,
                interval_minutes=5,
                batch_size=3,
            ),
        )
        assert campaigns.preflight_problems(world.user.id, reload(campaign)) == []
        assert campaigns.start_campaign(world.user.id, campaign.id).status == CampaignStatus.RUNNING

    def test_tag_template_problems_are_still_reported(self, world):
        broken = factories.make_mail_template(
            world.user, name="Etiket şablonu", subject="Merhaba", body="{{yok}}", is_default=False
        )
        tag = factories.make_tag(world.user, "Özel")
        tag.template_id = broken.id
        world.companies[0].tags.append(tag)
        db.session.commit()
        campaign = make_campaign(world, start=False)
        problems = campaigns.preflight_problems(world.user.id, campaign)
        assert any("Etiket şablonu" in problem for problem in problems)


class TestManualConfirmationEmitsEvent:
    def test_mark_sent_notifies_subscribers(self, world, fake_mail):
        campaign = make_campaign(world)
        fake_mail.fail_next(RuntimeError("bağlantı koptu"))
        sender.run_due()
        waiting = next(item for item in messages(campaign) if item.error_kind == service.ERROR_UNKNOWN)
        seen: list[dict] = []

        def receiver(_sender, **payload):
            seen.append(payload)

        events.outreach_message_sent.connect(receiver)
        try:
            assert campaigns.mark_messages_sent(world.user.id, [waiting.id]) == 1
        finally:
            events.outreach_message_sent.disconnect(receiver)
        assert [item["message_id"] for item in seen] == [waiting.id]
        assert seen[0]["user_id"] == world.user.id
        assert seen[0]["company_id"] == waiting.company_id


class TestBulkSendRedirect:
    def test_old_run_parameter_is_replaced(self, client, world, login, fake_mail):
        campaign = make_campaign(world, start=False)
        first = messages(campaign)[0]
        login(client, world.user)
        response = client.post(
            "/outreach/messages/bulk",
            data={"ids": [first.id], "action": "send", "next": "/outreach/recipients?run=999&state=queued"},
        )
        assert response.status_code == 302
        query = parse_qs(urlsplit(response.headers["Location"]).query)
        run = db.session.scalar(db.select(TaskRun).where(TaskRun.user_id == world.user.id))
        assert query["run"] == [str(run.id)]
        assert query["state"] == ["queued"]

    def test_foreign_run_log_is_not_shown(self, client, world, theirs, login):
        run = factories.make_task_run(theirs.user, title="Yabancının gizli işi")
        login(client, world.user)
        for path in ("/outreach/recipients", "/outreach/replies", "/outreach/accounts"):
            html = client.get(f"{path}?run={run.id}").get_data(as_text=True)
            assert "Yabancının gizli işi" not in html


class TestScanSentAndReplyWindow:
    def _old_mail(self, world: World, when, **extra) -> mail.InboundMail:
        return mail.InboundMail(uid=extra.pop("uid", "1"), from_email=world.account.email, date=when, **extra)

    def test_scan_reopens_the_reply_window(self, user, fake_mail, monkeypatch, frozen_time):
        """Eski yazışma bulununca, ona daha önce gelmiş yanıt da bir sonraki taramada yakalanmalı."""
        world = make_world(user, 1)
        world.account.reply_checked_at = frozen_time.now - timedelta(hours=2)
        db.session.commit()
        sent_at = frozen_time.now - timedelta(days=30)
        box = _SentBox(
            sent=[self._old_mail(world, sent_at, to_emails=("ik@sirket1.example",))],
            inbox=[
                mail.InboundMail(
                    uid="9",
                    from_email="ik@sirket1.example",
                    subject="Re: Tanışma",
                    date=frozen_time.now - timedelta(days=20),
                )
            ],
        )
        monkeypatch.setattr(mail, "get_mailbox", lambda _account: box)
        assert replies.scan_sent(user.id, world.account.id).marked == 1
        assert replies.check_account(user.id, world.account.id).replies == 1

    def test_scan_does_not_duplicate_messages_this_app_sent(self, user, fake_mail, monkeypatch, frozen_time):
        world = make_world(user, 1)
        campaign = make_campaign(world)
        sender.run_due()
        own = messages(campaign)[0]
        own.status = MessageStatus.FAILED
        own.error_kind = service.ERROR_BOUNCE
        db.session.commit()
        box = _SentBox(
            sent=[
                self._old_mail(world, own.sent_at, to_emails=(own.to_email,), message_id=own.smtp_message_id)
            ]
        )
        monkeypatch.setattr(mail, "get_mailbox", lambda _account: box)
        assert replies.scan_sent(user.id, world.account.id).marked == 0
        assert len(db.session.scalars(db.select(OutreachMessage)).all()) == 1


class TestTurkishSearch:
    def test_campaign_search_ignores_turkish_letter_case(self, world):
        campaign = make_campaign(world, start=False)
        campaign.name = "İstanbul Şubesi kampanyası"
        db.session.commit()
        for needle in ("istanbul", "ŞUBESİ", "şubesi"):
            found = db.session.scalars(campaigns.campaigns_query(world.user.id, needle)).all()
            assert [item.id for item in found] == [campaign.id], needle

    def test_message_search_finds_company_by_folded_name(self, world):
        campaign = make_campaign(world, start=False)
        world.companies[0].name = "Çağdaş Işık Lojistik"
        world.companies[0].name_norm = "cagdas isik lojistik"
        db.session.commit()
        for needle in ("çağdaş", "ISIK", "ışık"):
            found = db.session.scalars(
                campaigns.messages_query(world.user.id, campaign_id=campaign.id, q=needle)
            ).all()
            assert [item.company_id for item in found] == [world.companies[0].id], needle

    def test_template_search_ignores_turkish_letter_case(self, world):
        template = factories.make_mail_template(world.user, name="İlk tanışma", subject="Şirketiniz")
        for needle in ("ilk", "şirketiniz", "ŞİRKETİNİZ"):
            found = db.session.scalars(template_service.templates_query(world.user.id, needle)).all()
            assert template.id in [item.id for item in found], needle


class TestTasksWithForeignIds:
    """Arka plan işi yabancı kimlikle başlatılsa da başkasının kaydına dokunmaz."""

    def _run(self, user, fn, **params) -> TaskRun:
        run = start_task(user.id, "outreach.test", "Deneme", fn, **params)
        db.session.expire_all()
        return db.session.get(TaskRun, run.id)

    def test_send_now_with_foreign_campaign(self, user, theirs, fake_mail):
        campaign = make_campaign(theirs)
        run = self._run(user, tasks.send_now_task, campaign_id=campaign.id)
        assert run.status == TaskStatus.FAILED
        assert fake_mail.sent == []
        assert {str(item.status) for item in messages(campaign)} == {"queued"}

    def test_send_selected_with_foreign_messages(self, user, theirs, fake_mail):
        campaign = make_campaign(theirs)
        ids = [item.id for item in messages(campaign)]
        run = self._run(user, tasks.send_selected_task, message_ids=ids)
        assert run.status == TaskStatus.DONE
        assert fake_mail.sent == []
        assert {str(item.status) for item in messages(campaign)} == {"queued"}

    def test_account_tasks_with_foreign_account(self, user, theirs, fake_mail):
        for fn in (tasks.verify_connection_task, tasks.scan_sent_task):
            run = self._run(user, fn, account_id=theirs.account.id)
            assert run.status == TaskStatus.FAILED, fn.__name__
        db.session.refresh(theirs.account)
        assert theirs.account.verified_at is None

    def test_reply_check_reads_only_own_accounts(self, user, theirs, fake_mail):
        campaign = make_campaign(theirs)
        sender.run_due()
        fake_mail.add_reply(messages(campaign)[0].to_email, "Re: başvuru")
        make_world(user, 1)
        run = self._run(user, tasks.check_replies_task)
        assert run.status == TaskStatus.DONE
        assert all(item.replied_at is None for item in messages(campaign))


class TestCsrfAndMethods:
    def _post_rules(self, app):
        for rule in app.url_map.iter_rules():
            if rule.endpoint.startswith("outreach.") and "POST" in rule.methods:
                yield rule

    def test_every_post_requires_a_csrf_token(self, app_factory):
        app = app_factory(WTF_CSRF_ENABLED=True)
        owner = factories.make_user("csrf@example.com")
        client = app.test_client()
        with client.session_transaction() as session:
            session["_user_id"] = owner.get_id()
            session["_fresh"] = True
        checked = 0
        for rule in self._post_rules(app):
            path = rule.rule.replace("<int:id>", "1")
            response = client.post(path, data={})
            assert response.status_code == 400, rule.endpoint
            checked += 1
        assert checked >= 20

    def test_state_changing_endpoints_reject_get(self, client, world, login):
        campaign = make_campaign(world, start=False)
        login(client, world.user)
        for path in (
            f"/outreach/campaigns/{campaign.id}/start",
            f"/outreach/campaigns/{campaign.id}/stop",
            f"/outreach/campaigns/{campaign.id}/send-now",
            f"/outreach/campaigns/{campaign.id}/delete",
            "/outreach/messages/bulk",
            "/outreach/replies/check",
            "/outreach/replies/scan-sent",
            f"/outreach/templates/{world.template.id}/delete",
            f"/outreach/accounts/{world.account.id}/delete",
            f"/outreach/accounts/{world.account.id}/test",
        ):
            assert client.get(path).status_code == 405, path
        assert reload(campaign).status == CampaignStatus.DRAFT


class TestPublishedTemplateBoundaries:
    def test_private_template_cannot_be_cloned(self, client, user, theirs, login):
        login(client, user)
        response = client.post(f"/community/mail_template/{theirs.template.id}/clone")
        assert response.status_code == 404
        assert db.session.scalar(db.select(MailTemplate).where(MailTemplate.user_id == user.id)) is None

    def test_published_template_cannot_be_used_or_changed_by_others(self, client, user, theirs, login):
        factories.publish(theirs.template)
        mine = make_world(user, 1)
        login(client, user)
        for action in ("duplicate", "default", "delete"):
            path = f"/outreach/templates/{theirs.template.id}/{action}"
            assert client.post(path).status_code == 404, action
        with pytest.raises(DomainError):
            campaigns.create_campaign(
                user.id,
                campaigns.CampaignInput(
                    name="Yabancı şablonla",
                    mail_account_id=mine.account.id,
                    template_id=theirs.template.id,
                    interval_minutes=5,
                    batch_size=3,
                ),
                campaigns.Selection(),
            )
        db.session.refresh(theirs.template)
        assert theirs.template.is_default is True

    def test_preview_of_published_template_uses_viewers_companies_only(self, client, user, theirs, login):
        factories.publish(theirs.template)
        login(client, user)
        foreign = theirs.companies[0]
        html = client.get(f"/outreach/templates/{theirs.template.id}?company_id={foreign.id}").get_data(
            as_text=True
        )
        assert foreign.name not in html
        assert "sirket1.example" not in html


class TestRecontactAfterReply:
    """ "Yine de gönder" kampanyası, planın aldığı alıcıyı gönderim anında sessizce atlamamalı."""

    def _replied_world(self, user) -> World:
        world = make_world(user, 1)
        first = make_campaign(world)
        sender.run_due()
        replies.mark_replied(user.id, messages(first)[0].id)
        return world

    def test_plan_and_sender_agree_on_replied_company(self, user, fake_mail, frozen_time):
        world = self._replied_world(user)
        fake_mail.sent.clear()
        frozen_time.tick(60)
        again = make_campaign(world, allow_recontact=True)
        assert len(messages(again)) == 1
        sender.run_due()
        assert [str(item.status) for item in messages(again)] == ["sent"]
        assert len(fake_mail.sent) == 1

    def test_reply_arriving_after_queueing_still_stops_other_addresses(self, user, fake_mail, frozen_time):
        world = make_world(user, 1)
        factories.make_contact(world.companies[0], "kariyer@sirket1.example")
        campaign = make_campaign(world, batch_size=1, allow_recontact=True)
        sender.run_due()
        frozen_time.tick(60)
        replies.mark_replied(user.id, messages(campaign)[0].id)
        sender.send_now(user.id, campaign.id)
        assert [str(item.status) for item in messages(campaign)] == ["sent", "skipped"]


class TestInactiveUsers:
    def test_scheduler_does_not_send_for_deactivated_user(self, user, fake_mail):
        world = make_world(user, 2)
        campaign = make_campaign(world)
        user.is_active = False
        db.session.commit()
        totals = sender.run_due()
        assert totals["sent"] == 0
        assert fake_mail.sent == []
        assert {str(item.status) for item in messages(campaign)} == {"queued"}
        user.is_active = True
        db.session.commit()
        assert sender.run_due()["sent"] == 2

    def test_reply_scan_skips_deactivated_user(self, user, fake_mail):
        world = make_world(user, 1)
        campaign = make_campaign(world)
        sender.run_due()
        fake_mail.add_reply(messages(campaign)[0].to_email, "Re: başvuru")
        user.is_active = False
        db.session.commit()
        assert replies.check_all()["accounts"] == 0
        assert messages(campaign)[0].replied_at is None


class TestReplyCountedOnce:
    def test_same_reply_is_not_attached_to_an_older_message_on_rescan(self, user, fake_mail, frozen_time):
        """Aynı adrese iki ileti gittiyse, tek yanıt ikinci taramada eski iletiye de yazılmamalı."""
        world = make_world(user, 1)
        first = make_campaign(world)
        sender.run_due()
        frozen_time.tick(3600)
        second = make_campaign(world, allow_recontact=True)
        sender.run_due()
        frozen_time.tick(600)
        fake_mail.add_reply("ik@sirket1.example", "Re: başvuru", date=frozen_time.now)
        seen: list[dict] = []

        def receiver(_sender, **payload):
            seen.append(payload)

        events.outreach_reply_received.connect(receiver)
        try:
            frozen_time.tick(60)
            assert replies.check_account(user.id, world.account.id).replies == 1
            frozen_time.tick(600)
            assert replies.check_account(user.id, world.account.id).replies == 0
        finally:
            events.outreach_reply_received.disconnect(receiver)
        assert messages(second)[0].replied_at is not None
        assert messages(first)[0].replied_at is None
        assert len(seen) == 1


class TestQueueOrder:
    def test_same_priority_is_ordered_by_turkish_alphabet(self, user, fake_mail):
        world = make_world(user, 0)
        for name in ("Zirve", "Çınar", "İnci", "Ada", "Şafak", "Işık"):
            company = factories.make_company(user, name)
            factories.make_contact(company, f"ik@{name.encode('ascii', 'ignore').decode().lower()}x.example")
        important = factories.make_company(user, "Yıldız", priority=5)
        factories.make_contact(important, "ik@yildiz.example")
        campaign = make_campaign(world, start=False)
        order = [item.company.name for item in messages(campaign)]
        assert order == ["Yıldız", "Ada", "Çınar", "Işık", "İnci", "Şafak", "Zirve"]


class TestOutputEscaping:
    """Kullanıcının ve posta sunucusunun yazdığı metinler sayfaya HTML olarak karışmamalı."""

    PAYLOAD = '"><img src=x onerror=alert(1)>'

    def test_user_and_server_text_is_escaped_everywhere(self, client, world, login, fake_mail):
        payload = self.PAYLOAD
        world.companies[0].name = f"Şirket {payload}"
        world.template.name = f"Şablon {payload}"
        world.template.subject = f"Konu {payload} {{{{sirket}}}}"
        world.account.label = f"Hesap {payload}"
        db.session.commit()
        campaign = make_campaign(world)
        campaign.name = f"Kampanya {payload}"
        campaign.stop_reason = f"Sunucu dedi ki {payload}"
        db.session.commit()
        fake_mail.fail_for("ik@sirket2.example", mail.MailPermanentError(f"550 {payload}"))
        sender.run_due()
        fake_mail.add_reply("ik@sirket1.example", f"Re: {payload}", from_name=payload)
        replies.check_user(world.user.id)
        campaign.stop_reason = f"Sunucu dedi ki {payload}"
        db.session.commit()
        service.add_suppression(world.user.id, "x@engelli.example", f"Neden {payload}")
        login(client, world.user)
        pages = (
            "/outreach/",
            f"/outreach/campaigns/{campaign.id}",
            f"/outreach/campaigns/{campaign.id}/activity",
            f"/outreach/campaigns/{campaign.id}/edit",
            "/outreach/campaigns/new",
            "/outreach/recipients",
            "/outreach/recipients?state=failed",
            "/outreach/replies",
            "/outreach/templates",
            f"/outreach/templates/{world.template.id}",
            f"/outreach/templates/{world.template.id}?company_id={world.companies[0].id}",
            f"/outreach/templates/{world.template.id}/edit",
            "/outreach/accounts",
            f"/outreach/accounts/{world.account.id}/edit",
            "/outreach/suppressions",
        )
        for path in pages:
            response = client.get(path)
            assert response.status_code == 200, path
            html = response.get_data(as_text=True)
            assert "<img src=x" not in html, path
            assert 'onerror=alert(1)>"' not in html, path
        preview = client.post(
            "/outreach/templates/preview",
            data={"subject": payload, "body": f"<script>{payload}</script>", "preview_company_id": ""},
        ).get_data(as_text=True)
        assert "<img src=x" not in preview
        assert "<script>" not in preview

    def test_no_inline_script_or_event_handler_in_pages(self, client, world, login):
        campaign = make_campaign(world)
        login(client, world.user)
        for path in (
            "/outreach/",
            f"/outreach/campaigns/{campaign.id}",
            "/outreach/campaigns/new",
            "/outreach/recipients",
            "/outreach/replies",
            "/outreach/templates",
            "/outreach/templates/new",
            f"/outreach/templates/{world.template.id}",
            "/outreach/accounts",
            "/outreach/accounts/new",
            "/outreach/suppressions",
        ):
            html = client.get(path).get_data(as_text=True)
            for script in re.findall(r"<script\b[^>]*>(.*?)</script>", html, flags=re.S):
                assert script.strip() == "", path
            assert not re.search(r"<[^>]+\son[a-z]+\s*=", html), path
            assert "hx-on" not in html, path

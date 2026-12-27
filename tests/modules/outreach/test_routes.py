"""Outreach uçları: duman testleri, kiracı yalıtımı, form akışları."""

from __future__ import annotations

import io
from typing import ClassVar

import pytest

from app.core import files
from app.core.enums import CampaignStatus, MessageStatus
from app.core.timeutil import utcnow
from app.extensions import db
from app.models.outreach import Attachment, Campaign, MailAccount, MailTemplate, OutreachMessage, Suppression
from app.models.system import TaskRun
from app.modules.outreach import campaigns, sender, service
from tests import factories
from tests.modules.outreach.helpers import World, make_campaign, make_world, messages, reload, statuses

PDF = b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\ntrailer\n<<>>\n%%EOF\n"


def _attachment(world: World, filename: str = "ozgecmis.pdf") -> Attachment:
    stored = files.save_bytes(world.user.id, "attachments", PDF, filename)
    return factories.make_attachment(
        world.user, filename=filename, stored_name=stored.stored_name, size=stored.size, mime=stored.mime
    )


@pytest.fixture
def world(user, fake_mail) -> World:
    return make_world(user, 3)


@pytest.fixture
def theirs(other_user, fake_mail) -> World:
    return make_world(other_user, 2)


LIST_PAGES = (
    "/outreach/",
    "/outreach/campaigns/new",
    "/outreach/recipients",
    "/outreach/replies",
    "/outreach/replies?view=bounce",
    "/outreach/replies?view=auto_reply",
    "/outreach/templates",
    "/outreach/templates/new",
    "/outreach/accounts",
    "/outreach/accounts/new",
    "/outreach/suppressions",
)


class TestSmoke:
    @pytest.mark.parametrize("path", LIST_PAGES)
    def test_pages_render_when_empty(self, client, user, login, path):
        login(client, user)
        response = client.get(path)
        assert response.status_code == 200
        assert "<h1" in response.get_data(as_text=True) or "empty-state" in response.get_data(as_text=True)

    @pytest.mark.parametrize("path", LIST_PAGES)
    def test_pages_require_login(self, client, path):
        response = client.get(path)
        assert response.status_code == 302
        assert "/auth/" in response.headers["Location"]

    @pytest.mark.parametrize("path", LIST_PAGES)
    def test_pages_render_with_data(self, client, world, login, path):
        campaign = make_campaign(world, batch_size=1)
        sender.run_due()
        first = messages(campaign)[0]
        first.replied_at = utcnow()
        first.reply_from = "ik@sirket1.example"
        first.reply_subject = "Ynt: başvurunuz"
        db.session.commit()
        service.add_suppression(world.user.id, "ornek.org", "İstemedi")
        _attachment(world)
        login(client, world.user)
        response = client.get(path)
        assert response.status_code == 200

    def test_detail_pages_render(self, client, world, login):
        campaign = make_campaign(world)
        attachment = _attachment(world)
        world.template.attachments = [attachment]
        db.session.commit()
        login(client, world.user)
        for path in (
            f"/outreach/campaigns/{campaign.id}",
            f"/outreach/campaigns/{campaign.id}?state=queued&q=sirket",
            f"/outreach/campaigns/{campaign.id}/activity",
            f"/outreach/recipients?campaign_id={campaign.id}&state=queued",
            f"/outreach/templates/{world.template.id}",
            f"/outreach/templates/{world.template.id}?company_id={world.companies[0].id}",
            f"/outreach/templates/{world.template.id}/edit",
            f"/outreach/accounts/{world.account.id}/edit",
        ):
            response = client.get(path)
            assert response.status_code == 200, path
        campaigns.pause_campaign(world.user.id, campaign.id)
        assert client.get(f"/outreach/campaigns/{campaign.id}/edit").status_code == 200

    def test_index_shows_quota_and_campaign(self, client, world, login):
        make_campaign(world, batch_size=2)
        sender.run_due()
        login(client, world.user)
        html = client.get("/outreach/").get_data(as_text=True)
        assert "Deneme kampanyası" in html
        assert "2 / 50" in html

    def test_static_assets_exist(self, client):
        assert client.get("/static/css/modules/outreach.css").status_code == 200
        assert client.get("/static/js/modules/outreach.js").status_code == 200

    def test_nav_and_commands_point_to_real_endpoints(self, app):
        from app.modules.outreach import COMMANDS, NAV

        endpoints = {NAV.endpoint, *(link.endpoint for link in NAV.links)}
        endpoints |= {command.endpoint for command in COMMANDS if command.endpoint}
        assert endpoints <= set(app.view_functions)


class TestTenantIsolation:
    def test_get_routes_hide_foreign_records(self, client, user, theirs, login):
        campaign = make_campaign(theirs)
        attachment = _attachment(theirs)
        login(client, user)
        for path in (
            f"/outreach/campaigns/{campaign.id}",
            f"/outreach/campaigns/{campaign.id}/activity",
            f"/outreach/campaigns/{campaign.id}/edit",
            f"/outreach/recipients?campaign_id={campaign.id}",
            f"/outreach/templates/{theirs.template.id}",
            f"/outreach/templates/{theirs.template.id}/edit",
            f"/outreach/attachments/{attachment.id}/download",
            f"/outreach/accounts/{theirs.account.id}/edit",
        ):
            assert client.get(path).status_code == 404, path

    def test_lists_show_only_own_rows(self, client, world, theirs, login):
        make_campaign(theirs)
        factories.make_mail_template(theirs.user, name="Yabancı şablon")
        service.add_suppression(theirs.user.id, "yabanci.example")
        login(client, world.user)
        for path in ("/outreach/", "/outreach/recipients", "/outreach/templates", "/outreach/suppressions"):
            html = client.get(path).get_data(as_text=True)
            assert "Yabancı şablon" not in html
            assert "yabanci.example" not in html
            assert "Deneme kampanyası" not in html
        assert "mehmet" not in client.get("/outreach/accounts").get_data(as_text=True)

    @pytest.mark.parametrize("action", ["start", "pause", "resume", "stop", "send-now", "delete", "edit"])
    def test_campaign_actions_on_foreign_campaign(self, client, user, theirs, login, fake_mail, action):
        campaign = make_campaign(theirs, start=action not in ("start", "delete"))
        before = reload(campaign).status
        login(client, user)
        response = client.post(f"/outreach/campaigns/{campaign.id}/{action}", data={"name": "Ele geçirildi"})
        assert response.status_code == 404
        fresh = reload(campaign)
        assert fresh.status == before
        assert fresh.name == "Deneme kampanyası"
        assert fake_mail.sent == []
        assert db.session.scalar(db.select(TaskRun).where(TaskRun.user_id == user.id)) is None

    def test_message_actions_on_foreign_messages(self, client, user, theirs, login, fake_mail):
        campaign = make_campaign(theirs)
        sender.run_due()
        fake_mail.sent.clear()
        sent, other = messages(make_campaign(theirs, allow_recontact=True))[0], messages(campaign)[0]
        login(client, user)
        assert client.post(f"/outreach/messages/{other.id}/replied").status_code == 404
        other.replied_at = utcnow()
        db.session.commit()
        assert client.post(f"/outreach/messages/{other.id}/unreplied").status_code == 404
        db.session.refresh(other)
        assert other.replied_at is not None
        for action in (
            "send",
            "requeue",
            "cancel",
            "mark_sent",
            "mark_replied",
            "suppress",
            "delete_mailbox",
        ):
            response = client.post(
                "/outreach/messages/bulk", data={"ids": [sent.id, other.id], "action": action}
            )
            assert response.status_code == 302, action
        db.session.expire_all()
        assert db.session.get(OutreachMessage, sent.id).status == MessageStatus.QUEUED
        assert fake_mail.sent == []
        assert db.session.scalar(db.select(Suppression).where(Suppression.user_id == user.id)) is None

    def test_template_actions_on_foreign_template(self, client, user, theirs, login):
        template_id = theirs.template.id
        login(client, user)
        for action in ("edit", "duplicate", "default", "delete"):
            response = client.post(
                f"/outreach/templates/{template_id}/{action}",
                data={"name": "x", "subject": "y", "body": "z", "language": "tr"},
            )
            assert response.status_code == 404, action
        db.session.expire_all()
        template = db.session.get(MailTemplate, template_id)
        assert template.is_default is True
        assert template.subject == "{{sirket}} için başvuru"
        assert db.session.scalar(db.select(MailTemplate).where(MailTemplate.user_id == user.id)) is None

    def test_foreign_attachment_cannot_be_deleted_or_linked(self, client, user, theirs, login):
        attachment = _attachment(theirs)
        login(client, user)
        assert client.post(f"/outreach/attachments/{attachment.id}/delete").status_code == 404
        assert db.session.get(Attachment, attachment.id) is not None
        assert files.exists(theirs.user.id, "attachments", attachment.stored_name)
        response = client.post(
            "/outreach/templates/new",
            data={
                "name": "Benim",
                "subject": "Merhaba",
                "body": "Metin",
                "language": "tr",
                "attachment_ids": [attachment.id],
            },
        )
        assert response.status_code == 302
        mine = db.session.scalar(db.select(MailTemplate).where(MailTemplate.user_id == user.id))
        assert mine.attachments == []

    def test_account_actions_on_foreign_account(self, client, user, theirs, login):
        account_id = theirs.account.id
        login(client, user)
        data = {
            "label": "x",
            "email": "ele@gecirildi.example",
            "smtp_host": "smtp.kotu.example",
            "smtp_port": 465,
            "imap_port": 993,
            "daily_limit": 5,
            "password": "yeni",
        }
        assert client.post(f"/outreach/accounts/{account_id}/edit", data=data).status_code == 404
        assert client.post(f"/outreach/accounts/{account_id}/test").status_code == 404
        assert client.post(f"/outreach/accounts/{account_id}/delete").status_code == 404
        assert client.post("/outreach/replies/scan-sent", data={"account_id": account_id}).status_code == 404
        db.session.expire_all()
        account = db.session.get(MailAccount, account_id)
        assert account is not None
        assert account.smtp_host == "smtp.example.com"

    def test_foreign_suppression_cannot_be_deleted(self, client, user, theirs, login):
        row = service.add_suppression(theirs.user.id, "x@yabanci.example")
        login(client, user)
        assert client.post(f"/outreach/suppressions/{row.id}/delete").status_code == 404
        assert db.session.get(Suppression, row.id) is not None

    def test_wizard_ignores_foreign_companies_tags_and_accounts(self, client, world, theirs, login):
        login(client, world.user)
        foreign_ids = ",".join(str(company.id) for company in theirs.companies)
        html = client.get(f"/outreach/campaigns/new?company_ids={foreign_ids}").get_data(as_text=True)
        # Yabancı kimlikler atılır; seçim "tüm şirketlerim"e dönmez, boş kalır.
        assert "sirket1.example" not in html
        assert "Seçilen kayıtlar bulunamadı" in html
        response = client.post(
            "/outreach/campaigns/new",
            data={
                "name": "Yabancı hesapla",
                "mail_account_id": theirs.account.id,
                "template_id": "",
                "interval_minutes": 5,
                "batch_size": 3,
            },
        )
        assert response.status_code == 400
        assert db.session.scalar(db.select(Campaign).where(Campaign.user_id == world.user.id)) is None


class TestCampaignFlow:
    def _create(self, client, world: World, **extra) -> Campaign:
        data = {
            "name": "Bahar kampanyası",
            "mail_account_id": world.account.id,
            "template_id": world.template.id,
            "interval_minutes": 10,
            "batch_size": 2,
            **extra,
        }
        response = client.post("/outreach/campaigns/new", data=data)
        assert response.status_code == 302, response.get_data(as_text=True)[:500]
        return db.session.scalar(db.select(Campaign).where(Campaign.name == "Bahar kampanyası"))

    def test_wizard_creates_draft_with_queue(self, client, world, login, fake_mail):
        login(client, world.user)
        campaign = self._create(client, world)
        assert campaign.status == CampaignStatus.DRAFT
        assert statuses(campaign) == ["queued", "queued", "queued"]
        assert fake_mail.sent == []  # taslak hiçbir şey göndermez

    def test_wizard_shows_exclusions_with_reasons(self, client, world, login):
        world.companies[0].is_enabled = False
        db.session.commit()
        service.add_suppression(world.user.id, "ik@sirket2.example")
        factories.make_company(world.user, "Adresi olmayan")
        login(client, world.user)
        html = client.get("/outreach/campaigns/new").get_data(as_text=True)
        assert "Pasif şirket" in html
        assert "Gönderilmeyecekler listesinde" in html
        assert "Adresi olmayan şirket" in html

    def test_wizard_selection_by_company_ids(self, client, world, login):
        login(client, world.user)
        campaign = self._create(client, world, company_ids=str(world.companies[1].id))
        assert [m.to_email for m in messages(campaign)] == ["ik@sirket2.example"]

    def test_start_pause_resume_stop(self, client, world, login, fake_mail):
        login(client, world.user)
        campaign = self._create(client, world)
        base = f"/outreach/campaigns/{campaign.id}"
        assert client.post(f"{base}/start").status_code == 302
        assert reload(campaign).status == CampaignStatus.RUNNING
        client.post(f"{base}/pause")
        assert reload(campaign).status == CampaignStatus.PAUSED
        client.post(f"{base}/resume")
        assert reload(campaign).status == CampaignStatus.RUNNING
        client.post(f"{base}/stop")
        assert reload(campaign).status == CampaignStatus.STOPPED
        assert statuses(campaign) == ["cancelled"] * 3
        assert fake_mail.sent == []

    def test_state_changes_reject_get(self, client, world, login):
        campaign = make_campaign(world, start=False)
        login(client, world.user)
        for action in ("start", "pause", "resume", "stop", "send-now", "delete"):
            assert client.get(f"/outreach/campaigns/{campaign.id}/{action}").status_code == 405
        assert reload(campaign).status == CampaignStatus.DRAFT

    def test_send_now_runs_as_task_and_shows_log(self, client, world, login, fake_mail):
        campaign = make_campaign(world, start=False, batch_size=2)
        login(client, world.user)
        response = client.post(f"/outreach/campaigns/{campaign.id}/send-now")
        assert response.status_code == 302
        assert len(fake_mail.sent) == 2
        run = db.session.scalar(db.select(TaskRun).where(TaskRun.kind == "outreach.send_now"))
        assert run.result["sent"] == 2
        page = client.get(response.headers["Location"])
        assert page.status_code == 200
        assert "2 ileti gönderildi" in page.get_data(as_text=True)

    def test_bulk_send_selected(self, client, world, login, fake_mail):
        campaign = make_campaign(world, start=False)
        ids = [m.id for m in messages(campaign)][:2]
        login(client, world.user)
        response = client.post(
            "/outreach/messages/bulk",
            data={"ids": ids, "action": "send", "next": f"/outreach/campaigns/{campaign.id}"},
        )
        assert response.status_code == 302
        assert f"/outreach/campaigns/{campaign.id}?run=" in response.headers["Location"]
        assert statuses(campaign) == ["sent", "sent", "queued"]

    def test_bulk_actions(self, client, world, login, fake_mail):
        campaign = make_campaign(world, start=False)
        first, second, third = messages(campaign)
        login(client, world.user)
        client.post("/outreach/messages/bulk", data={"ids": [first.id], "action": "cancel"})
        client.post("/outreach/messages/bulk", data={"ids": [second.id], "action": "suppress"})
        assert statuses(campaign) == ["cancelled", "skipped", "queued"]
        assert service.is_suppressed(world.user.id, "ik@sirket2.example")
        client.post("/outreach/messages/bulk", data={"ids": [first.id], "action": "requeue"})
        assert statuses(campaign)[0] == "queued"
        response = client.post("/outreach/messages/bulk", data={"ids": [third.id], "action": "yok"})
        assert response.status_code == 400
        response = client.post("/outreach/messages/bulk", data={"action": "cancel"}, follow_redirects=True)
        assert "Önce en az bir ileti seçin" in response.get_data(as_text=True)

    def test_edit_requires_paused_or_draft(self, client, world, login):
        campaign = make_campaign(world)
        login(client, world.user)
        data = {
            "name": "Yeni ad",
            "mail_account_id": world.account.id,
            "template_id": "",
            "interval_minutes": 30,
            "batch_size": 1,
        }
        response = client.post(f"/outreach/campaigns/{campaign.id}/edit", data=data)
        assert response.status_code == 400
        assert reload(campaign).name == "Deneme kampanyası"
        campaigns.pause_campaign(world.user.id, campaign.id)
        assert client.post(f"/outreach/campaigns/{campaign.id}/edit", data=data).status_code == 302
        fresh = reload(campaign)
        assert (fresh.name, fresh.interval_minutes, fresh.batch_size) == ("Yeni ad", 30, 1)

    def test_start_time_is_read_in_user_timezone(self, client, world, login, frozen_time):
        login(client, world.user)
        campaign = self._create(client, world, start_at="2026-01-16T10:00")
        # Europe/Istanbul UTC+3: 10:00 yerel = 07:00 UTC.
        assert campaign.start_at.hour == 7
        client.post(f"/outreach/campaigns/{campaign.id}/start")
        assert reload(campaign).status == CampaignStatus.SCHEDULED

    def test_delete_keeps_history(self, client, world, login, fake_mail):
        campaign = make_campaign(world, batch_size=1)
        sender.run_due()
        campaigns.pause_campaign(world.user.id, campaign.id)
        login(client, world.user)
        assert client.post(f"/outreach/campaigns/{campaign.id}/delete").status_code == 302
        assert db.session.get(Campaign, campaign.id) is None
        rows = db.session.scalars(db.select(OutreachMessage).order_by(OutreachMessage.id)).all()
        assert [str(row.status) for row in rows] == ["sent", "cancelled", "cancelled"]
        # Silinen kampanyanın gönderdiği şirkete yeni kampanya yeniden yazmaz.
        plan = campaigns.plan_recipients(world.user.id, campaigns.Selection())
        assert plan.excluded["already_contacted"] == 1


class TestAccountPages:
    DATA: ClassVar[dict[str, object]] = {
        "label": "Kişisel",
        "email": "Ayse@Example.com",
        "smtp_host": "smtp.example.com",
        "smtp_port": 465,
        "imap_host": "imap.example.com",
        "imap_port": 993,
        "daily_limit": 40,
        "password": "gizli-uygulama-sifresi",
    }

    def test_create_stores_password_encrypted_and_never_renders_it(self, client, user, login):
        login(client, user)
        assert client.post("/outreach/accounts/new", data=self.DATA).status_code == 302
        account = db.session.scalar(db.select(MailAccount).where(MailAccount.user_id == user.id))
        assert account.email == "ayse@example.com"
        assert "gizli-uygulama-sifresi" not in account.password_enc
        assert account.get_password() == "gizli-uygulama-sifresi"
        for path in ("/outreach/accounts", f"/outreach/accounts/{account.id}/edit"):
            html = client.get(path).get_data(as_text=True)
            assert "gizli-uygulama-sifresi" not in html
            assert account.password_enc not in html

    def test_form_offers_gmail_preset(self, client, user, login):
        login(client, user)
        html = client.get("/outreach/accounts/new").get_data(as_text=True)
        assert "smtp.gmail.com" in html
        assert "imap.gmail.com" in html
        assert "uygulama şifresi" in html

    def test_invalid_form_is_rejected(self, client, user, login):
        login(client, user)
        response = client.post("/outreach/accounts/new", data={**self.DATA, "password": ""})
        assert response.status_code == 400
        assert "Parola boş olamaz" in response.get_data(as_text=True)
        response = client.post("/outreach/accounts/new", data={**self.DATA, "daily_limit": 0})
        assert response.status_code == 400

    def test_connection_test_takes_nothing_from_the_request(self, client, world, login, monkeypatch):
        """Eski SEC-06: sınama, istekle gelen sunucuya kayıtlı parolayı göndermemeli."""
        from app.integrations import mail

        seen = []
        real = mail.get_transport

        def spy(account):
            seen.append((account.smtp_host, account.email))
            return real(account)

        monkeypatch.setattr(mail, "get_transport", spy)
        login(client, world.user)
        response = client.post(
            f"/outreach/accounts/{world.account.id}/test",
            data={"smtp_host": "saldirgan.example", "email": "x@saldirgan.example", "password": "x"},
        )
        assert response.status_code == 302
        assert seen == [("smtp.example.com", world.account.email)]
        db.session.refresh(world.account)
        assert world.account.verified_at is not None
        page = client.get(response.headers["Location"]).get_data(as_text=True)
        assert "Bağlantı başarılı" in page

    def test_failed_connection_test_is_reported(self, client, world, login, fake_mail):
        from app.integrations import mail

        fake_mail.connection_error = mail.MailAuthError("Sunucu kullanıcı adını ya da parolayı kabul etmedi.")
        login(client, world.user)
        response = client.post(f"/outreach/accounts/{world.account.id}/test")
        page = client.get(response.headers["Location"]).get_data(as_text=True)
        assert "Giriş reddedildi" in page
        db.session.refresh(world.account)
        assert world.account.verified_at is None

    def test_delete_pauses_running_campaigns(self, client, world, login):
        campaign = make_campaign(world)
        login(client, world.user)
        html = client.get("/outreach/accounts").get_data(as_text=True)
        assert "1 etkin kampanya" in html
        response = client.post(f"/outreach/accounts/{world.account.id}/delete", follow_redirects=True)
        assert "1 kampanya duraklatıldı" in response.get_data(as_text=True)
        fresh = reload(campaign)
        assert fresh.status == CampaignStatus.PAUSED
        assert fresh.mail_account_id is None


class TestTemplatePages:
    def test_create_edit_and_preview(self, client, world, login):
        login(client, world.user)
        response = client.post(
            "/outreach/templates/new",
            data={"name": "İkinci", "subject": "{{sirket}}", "body": "Sayın {{kisi}}", "language": "tr"},
        )
        assert response.status_code == 302
        template = db.session.scalar(db.select(MailTemplate).where(MailTemplate.name == "İkinci"))
        assert template.is_default is False  # ilk şablon varsayılan kalır
        response = client.post(
            f"/outreach/templates/{template.id}/edit",
            data={
                "name": "İkinci",
                "subject": "Yeni konu",
                "body": "Metin",
                "language": "en",
                "is_default": "y",
            },
        )
        assert response.status_code == 302
        db.session.expire_all()
        assert template.subject == "Yeni konu"
        assert template.is_default is True
        assert db.session.get(MailTemplate, world.template.id).is_default is False

    def test_live_preview_renders_for_chosen_company_and_warns(self, client, world, login):
        login(client, world.user)
        response = client.post(
            "/outreach/templates/preview",
            data={
                "subject": "{{sirket}} için",
                "body": "Merhaba {{kisi}}, {{bilinmeyen}} <script>alert(1)</script>",
                "preview_company_id": world.companies[1].id,
            },
        )
        html = response.get_data(as_text=True)
        assert response.status_code == 200
        assert "Şirket 2 için" in html
        assert "Tanınmayan değişken" in html
        assert "<script>alert(1)</script>" not in html
        assert "&lt;script&gt;" in html

    def test_preview_ignores_foreign_company(self, client, world, theirs, login):
        theirs.companies[0].name = "Gizli Holding"
        db.session.commit()
        login(client, world.user)
        response = client.post(
            "/outreach/templates/preview",
            data={"subject": "{{sirket}}", "body": "x", "preview_company_id": theirs.companies[0].id},
        )
        html = response.get_data(as_text=True)
        assert "Gizli Holding" not in html
        assert "Örnek Şirket" in html

    def test_unknown_variable_warning_on_detail(self, client, world, login):
        world.template.body = "Merhaba {{firma}}"
        db.session.commit()
        login(client, world.user)
        html = client.get(f"/outreach/templates/{world.template.id}").get_data(as_text=True)
        assert "Tanınmayan değişken var" in html

    def test_upload_same_name_twice_keeps_both(self, client, world, login):
        login(client, world.user)
        for content in (PDF, PDF + b"%ikinci"):
            response = client.post(
                "/outreach/attachments",
                data={"file": (io.BytesIO(content), "ozgecmis.pdf")},
                content_type="multipart/form-data",
            )
            assert response.status_code == 302
        rows = db.session.scalars(db.select(Attachment).order_by(Attachment.id)).all()
        assert [row.filename for row in rows] == ["ozgecmis.pdf", "ozgecmis.pdf"]
        assert rows[0].stored_name != rows[1].stored_name
        assert files.read_bytes(world.user.id, "attachments", rows[0].stored_name) == PDF
        download = client.get(f"/outreach/attachments/{rows[1].id}/download")
        assert download.status_code == 200
        assert download.data.endswith(b"%ikinci")

    def test_upload_rejects_disallowed_type(self, client, world, login):
        login(client, world.user)
        response = client.post(
            "/outreach/attachments",
            data={"file": (io.BytesIO(b"MZ\x90\x00"), "zararli.exe")},
            content_type="multipart/form-data",
        )
        assert response.status_code == 400
        assert db.session.scalar(db.select(Attachment)) is None

    def test_delete_attachment_removes_file_and_link(self, client, world, login):
        attachment = _attachment(world)
        world.template.attachments = [attachment]
        db.session.commit()
        stored_name = attachment.stored_name
        login(client, world.user)
        response = client.post(f"/outreach/attachments/{attachment.id}/delete", follow_redirects=True)
        assert "1 şablondan çıkarıldı" in response.get_data(as_text=True)
        assert not files.exists(world.user.id, "attachments", stored_name)
        db.session.expire_all()
        assert db.session.get(MailTemplate, world.template.id).attachments == []

    def test_duplicate_default_delete(self, client, world, login):
        login(client, world.user)
        response = client.post(f"/outreach/templates/{world.template.id}/duplicate")
        copy = db.session.scalar(db.select(MailTemplate).where(MailTemplate.name.like("%(kopya)")))
        assert response.headers["Location"].endswith(f"/outreach/templates/{copy.id}/edit")
        client.post(f"/outreach/templates/{copy.id}/default")
        db.session.expire_all()
        assert copy.is_default is True
        client.post(f"/outreach/templates/{copy.id}/delete")
        db.session.expire_all()
        assert db.session.get(MailTemplate, copy.id) is None
        assert db.session.get(MailTemplate, world.template.id).is_default is True


class TestPublishedTemplate:
    def test_published_template_is_readable_but_not_editable(self, client, user, theirs, login):
        attachment = _attachment(theirs, "gizli-ozgecmis.pdf")
        theirs.template.attachments = [attachment]
        db.session.commit()
        factories.publish(theirs.template)
        login(client, user)
        response = client.get(f"/outreach/templates/{theirs.template.id}")
        html = response.get_data(as_text=True)
        assert response.status_code == 200
        assert "Kendi alanıma kopyala" in html
        assert "gizli-ozgecmis.pdf" not in html
        assert f"/outreach/templates/{theirs.template.id}/edit" not in html
        assert f"/outreach/templates/{theirs.template.id}/delete" not in html
        assert client.get(f"/outreach/templates/{theirs.template.id}/edit").status_code == 404
        assert client.get(f"/outreach/attachments/{attachment.id}/download").status_code == 404

    def test_clone_copies_text_only(self, client, user, theirs, login):
        theirs.template.attachments = [_attachment(theirs)]
        db.session.commit()
        factories.publish(theirs.template)
        login(client, user)
        response = client.post(f"/community/mail_template/{theirs.template.id}/clone")
        assert response.status_code == 302
        copy = db.session.scalar(db.select(MailTemplate).where(MailTemplate.user_id == user.id))
        assert copy.subject == theirs.template.subject
        assert copy.body == theirs.template.body
        assert copy.attachments == []
        assert copy.is_default is False
        assert copy.is_published is False
        assert copy.origin_id == theirs.template.id

    def test_owner_can_publish_own_template(self, client, world, login):
        login(client, world.user)
        response = client.post(f"/community/mail_template/{world.template.id}/publish")
        assert response.status_code in (200, 302)
        db.session.refresh(world.template)
        assert world.template.is_published


class TestSuppressionPages:
    def test_add_address_and_domain(self, client, world, login):
        login(client, world.user)
        assert client.post("/outreach/suppressions", data={"target": "Ali@Baska.example"}).status_code == 302
        client.post("/outreach/suppressions", data={"target": "@kurum.example", "reason": "İstemedi"})
        rows = db.session.scalars(db.select(Suppression).order_by(Suppression.id)).all()
        assert [(row.email_norm, row.domain) for row in rows] == [
            ("ali@baska.example", None),
            (None, "kurum.example"),
        ]
        html = client.get("/outreach/suppressions?q=kurum").get_data(as_text=True)
        assert "kurum.example" in html
        assert "ali@baska.example" not in html

    def test_invalid_target_shows_error(self, client, world, login):
        login(client, world.user)
        response = client.post("/outreach/suppressions", data={"target": "bu bir adres değil"})
        assert response.status_code == 400
        assert "Geçerli bir e-posta adresi ya da alan adı yazın" in response.get_data(as_text=True)

    def test_delete(self, client, world, login):
        row = service.add_suppression(world.user.id, "x@ornek.com")
        login(client, world.user)
        assert client.post(f"/outreach/suppressions/{row.id}/delete").status_code == 302
        assert db.session.get(Suppression, row.id) is None


class TestReplyPages:
    def test_check_replies_runs_task_and_marks_reply(self, client, world, login, fake_mail):
        campaign = make_campaign(world, batch_size=1)
        sender.run_due()
        fake_mail.add_reply("ik@sirket1.example", "Ynt: Şirket 1 için başvuru")
        login(client, world.user)
        response = client.post("/outreach/replies/check")
        assert response.status_code == 302
        first = messages(campaign)[0]
        assert first.replied_at is not None
        html = client.get(response.headers["Location"]).get_data(as_text=True)
        assert "Ynt: Şirket 1 için başvuru" in html
        assert "1 yanıt" in html

    def test_manual_mark_and_unmark(self, client, world, login, fake_mail):
        campaign = make_campaign(world, batch_size=1)
        sender.run_due()
        first = messages(campaign)[0]
        login(client, world.user)
        assert client.post(f"/outreach/messages/{first.id}/replied").status_code == 302
        db.session.refresh(first)
        assert first.replied_at is not None
        client.post(f"/outreach/messages/{first.id}/unreplied")
        db.session.refresh(first)
        assert first.replied_at is None

    def test_scan_sent_starts_task(self, client, world, login):
        login(client, world.user)
        response = client.post(
            "/outreach/replies/scan-sent", data={"account_id": world.account.id, "days": 90}
        )
        assert response.status_code == 302
        run = db.session.scalar(db.select(TaskRun).where(TaskRun.kind == "outreach.scan_sent"))
        assert run is not None
        # Sahte posta kutusunun da Gönderilenler klasörü vardır; boş klasör "desteklenmiyor" demek değildir.
        assert run.result["supported"] is True
        assert run.result["scanned"] == 0

    def test_next_must_be_local(self, client, world, login, fake_mail):
        campaign = make_campaign(world, batch_size=1)
        sender.run_due()
        first = messages(campaign)[0]
        login(client, world.user)
        response = client.post(
            f"/outreach/messages/{first.id}/replied", data={"next": "https://kotu.example/"}
        )
        assert response.headers["Location"].endswith("/outreach/replies")

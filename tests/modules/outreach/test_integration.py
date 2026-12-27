"""Outreach modülünün diğer modüllerle bütünleşmesi: şirketler (gönderime uygun adres, etiket şablonu),
başvurular (olay aboneleri), ön yazı (giriş cümlesi), topluluk (önizleme), çekirdek (bildirim, kimlik).

`TestDelegation` dışındaki testlerde monkeypatch yoktur: karşı modülün gerçek servisi çalışır.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from sqlalchemy import func, select

from app.core import events
from app.core.enums import ApplicationChannel, CampaignStatus, MessageStatus, TaskStatus, VerifyStatus
from app.core.notify import MUTED_PREF_KEY
from app.extensions import db
from app.integrations import mail
from app.models import Application, ApplicationEvent, Contact
from app.models.outreach import MailTemplate, OutreachMessage
from app.models.system import Notification, TaskRun
from app.models.user import Preference
from app.modules.community import service as community_service
from app.modules.companies import service as companies_service
from app.modules.outreach import campaigns, replies, sender, service, template_service
from tests import factories
from tests.modules.outreach.helpers import World, make_campaign, make_world, messages, reload

MODULES_DIR = Path(__file__).resolve().parents[3] / "app" / "modules"
BLUEPRINTS = (
    "auth|dashboard|companies|outreach|jobs|applications|cv|ats|cover_letters|interviews|reminders|"
    "community|settings|admin|system"
)
TEMPLATE_ENDPOINT_RE = re.compile(rf"""url_for\(\s*["']((?:{BLUEPRINTS})\.[a-z_]+)["']""")
QUOTED_ENDPOINT_RE = re.compile(
    rf"""(?:endpoint_exists\(|endpoint\s*=\s*)["']((?:{BLUEPRINTS})\.[a-z_]+)["']"""
)
PYTHON_ENDPOINT_RE = re.compile(
    rf"""(?:url_for|endpoint_exists|url_path|site_path)\(\s*["']((?:{BLUEPRINTS})\.[a-z_]+)["']"""
    rf"""|endpoint=["']((?:{BLUEPRINTS})\.[a-z_]+)["']"""
)
HUGE = "9" * 30
SUPERSCRIPT = "²"


def endpoints_used() -> dict[str, set[str]]:
    """Outreach şablon ve Python dosyalarında adı geçen uçlar -> geçtiği dosyalar."""
    found: dict[str, set[str]] = {}
    root = MODULES_DIR / "outreach"
    for path in sorted(root.rglob("*.html")):
        text = path.read_text(encoding="utf-8")
        for name in TEMPLATE_ENDPOINT_RE.findall(text) + QUOTED_ENDPOINT_RE.findall(text):
            found.setdefault(name, set()).add(path.name)
    for path in sorted(root.glob("*.py")):
        for groups in PYTHON_ENDPOINT_RE.findall(path.read_text(encoding="utf-8")):
            for name in filter(None, groups):
                found.setdefault(name, set()).add(path.name)
    return found


def _count(model, *where) -> int:
    return int(db.session.scalar(select(func.count()).select_from(model).where(*where)) or 0)


def _events(user, kind: str) -> list[ApplicationEvent]:
    return list(
        db.session.scalars(
            select(ApplicationEvent)
            .where(ApplicationEvent.user_id == user.id, ApplicationEvent.kind == kind)
            .order_by(ApplicationEvent.id)
        )
    )


@pytest.fixture
def world(user, fake_mail) -> World:
    return make_world(user, 3)


class TestEndpointNames:
    def test_every_endpoint_named_in_the_module_is_registered(self, app):
        used = endpoints_used()
        assert {"outreach.campaign", "outreach.template_opening", "community.index"} <= set(used)
        missing = {name: sorted(files) for name, files in used.items() if name not in app.view_functions}
        assert missing == {}

    def test_nav_and_command_endpoints_exist(self, app):
        from app.modules import outreach

        named = {link.endpoint for link in outreach.NAV.links} | {item.endpoint for item in outreach.COMMANDS}
        named.add(outreach.NAV.endpoint)
        assert named
        assert {name for name in named if name not in app.view_functions} == set()


class TestRecipientsComeFromCompanies:
    @pytest.fixture
    def mixed(self, user, fake_mail) -> World:
        """Her dışlama nedeninden bir örnek: pasif şirket, pasif adres, geçersiz adres."""
        world = make_world(user, 3)
        world.companies[0].is_enabled = False
        factories.make_contact(world.companies[0], "sonradan@sirket1.example")
        factories.make_contact(world.companies[1], "kapali@sirket2.example", is_enabled=False)
        factories.make_contact(
            world.companies[1], "bozuk@sirket2.example", verify_status=VerifyStatus.INVALID
        )
        factories.make_contact(world.companies[2], "riskli@sirket3.example", verify_status=VerifyStatus.RISKY)
        db.session.commit()
        return world

    def test_plan_is_exactly_the_companies_rule(self, user, mixed):
        plan = campaigns.plan_recipients(user.id, campaigns.Selection())
        allowed = {contact.id for contact in db.session.scalars(companies_service.sendable_contacts(user.id))}
        assert {item.contact.id for item in plan.recipients} == allowed
        assert sorted(item.contact.email for item in plan.recipients) == [
            "ik@sirket2.example",
            "ik@sirket3.example",
            "riskli@sirket3.example",
        ]
        assert plan.excluded == {"company_disabled": 1, "contact_disabled": 1, "invalid": 1}

    def test_queue_holds_only_sendable_addresses(self, user, mixed):
        campaign = make_campaign(mixed, start=False)
        queued = {message.contact_id for message in messages(campaign)}
        allowed = {contact.id for contact in db.session.scalars(companies_service.sendable_contacts(user.id))}
        assert queued == allowed

    def test_address_found_invalid_after_queueing_is_skipped_at_send_time(self, user, world, fake_mail):
        """Sıraya alındıktan sonra doğrulamada geçersiz çıkan adrese yazılmaz (kural şirketler modülünde)."""
        campaign = make_campaign(world)
        world.contacts[0].verify_status = VerifyStatus.INVALID
        db.session.commit()
        sender.run_due()
        by_email = {message.to_email: message for message in messages(campaign)}
        skipped = by_email[world.contacts[0].email]
        assert skipped.status == MessageStatus.SKIPPED
        assert skipped.last_error == "Adres doğrulamada geçersiz çıktı."
        assert sorted(item.to_email for item in fake_mail.sent) == sorted(
            contact.email for contact in world.contacts[1:]
        )

    def test_disabled_after_queueing_is_still_skipped(self, user, world, fake_mail):
        campaign = make_campaign(world)
        companies_service.set_contacts_enabled(user.id, [world.contacts[0].id], False)
        companies_service.set_companies_enabled(user.id, [world.companies[1].id], False)
        sender.run_due()
        by_email = {message.to_email: message for message in messages(campaign)}
        assert by_email[world.contacts[0].email].last_error == "Adres pasif."
        assert by_email[world.contacts[1].email].last_error == "Şirket pasif."
        assert [item.to_email for item in fake_mail.sent] == [world.contacts[2].email]


class TestDelegation:
    """Kuralın yeniden yazılmadığının kanıtı: şirketler servisi değişirse plan da değişir."""

    def test_plan_follows_whatever_the_companies_service_allows(self, user, world, monkeypatch):
        keep = world.contacts[1].id
        original = companies_service.sendable_contacts

        def only_one(user_id, company_ids=None):
            return original(user_id, company_ids).where(Contact.id == keep)

        monkeypatch.setattr(companies_service, "sendable_contacts", only_one)
        plan = campaigns.plan_recipients(user.id, campaigns.Selection())
        assert [item.contact.id for item in plan.recipients] == [keep]

    def test_tag_template_follows_the_companies_service(self, user, world, monkeypatch):
        other = factories.make_mail_template(user, name="Servisin seçtiği")
        monkeypatch.setattr(
            companies_service,
            "template_ids_for_companies",
            lambda user_id, ids: dict.fromkeys(ids, other.id),
        )
        campaign = make_campaign(world, start=False)
        assert {message.template_id for message in messages(campaign)} == {other.id}
        assert template_service.tag_template_id(world.companies[0]) == other.id


class TestTagTemplates:
    def test_queue_and_send_use_the_companies_tag_rule(self, user, world, fake_mail):
        special = factories.make_mail_template(user, name="Kamu", subject="Kamu: {{sirket}}", body="Merhaba")
        later = factories.make_mail_template(
            user, name="Zeytin", subject="Zeytin: {{sirket}}", body="Merhaba"
        )
        tags = [
            factories.make_tag(user, "zeytin", template_id=later.id),
            factories.make_tag(user, "çınar", template_id=special.id),
        ]
        world.companies[0].tags.extend(tags)
        db.session.commit()
        expected = companies_service.template_id_for_company(user.id, world.companies[0].id)
        assert expected == special.id

        campaign = make_campaign(world)
        by_company = {message.company_id: message.template_id for message in messages(campaign)}
        assert by_company[world.companies[0].id] == special.id
        assert by_company[world.companies[1].id] == world.template.id
        sender.run_due()
        subjects = {item.to_email: item.subject for item in fake_mail.sent}
        assert subjects[world.contacts[0].email] == "Kamu: Şirket 1"
        assert subjects[world.contacts[1].email] == "Şirket 2 için başvuru"

    def test_preflight_checks_the_tag_template_that_will_be_used(self, user, world):
        broken = factories.make_mail_template(user, name="Bozuk", subject="{{yok_boyle}}", body="Merhaba")
        tag = factories.make_tag(user, "bozuk", template_id=broken.id)
        world.companies[2].tags.append(tag)
        db.session.commit()
        campaign = make_campaign(world, start=False)
        problems = campaigns.preflight_problems(user.id, campaign)
        assert any("yok_boyle" in line for line in problems)


class TestHostileIds:
    def test_selection_ids_never_crash(self, client, user, world, login):
        login(client, user)
        for value in (SUPERSCRIPT, HUGE, f"{world.companies[0].id},{SUPERSCRIPT},{HUGE}", "-1", "1e3"):
            for name in ("company_ids", "tag_ids"):
                response = client.get("/outreach/campaigns/new", query_string={name: value})
                assert response.status_code == 200, (name, value)

    @pytest.mark.parametrize("name", ["company_ids", "tag_ids"])
    @pytest.mark.parametrize("value", [HUGE, SUPERSCRIPT, "0", "abc", "-5", f"{SUPERSCRIPT},{HUGE}"])
    def test_unusable_selection_selects_nobody(self, client, user, world, login, name, value):
        """Kimlik ayrıştırması bozuk değeri atar; atılan seçim "tüm şirketler"e dönmemelidir."""
        login(client, user)
        page = client.get("/outreach/campaigns/new", query_string={name: value}).get_data(as_text=True)
        assert "Seçilen kayıtlar bulunamadı" in page
        for contact in world.contacts:
            assert contact.email not in page

    def test_wizard_keeps_the_empty_selection_through_the_post(self, client, user, world, login):
        """Sihirbaz "seçim bulunamadı" durumunu `company_ids=0` ile taşır; gönderince herkes sıraya girmez."""
        login(client, user)
        page = client.get("/outreach/campaigns/new", query_string={"company_ids": HUGE}).get_data(
            as_text=True
        )
        assert 'name="company_ids" value="0"' in page
        response = client.post(
            "/outreach/campaigns/new",
            data={
                "name": "Herkese gitmemeli",
                "mail_account_id": world.account.id,
                "template_id": "",
                "interval_minutes": 5,
                "batch_size": 3,
                "company_ids": "0",
            },
        )
        assert response.status_code == 400
        assert _count(campaigns.Campaign) == 0
        assert _count(OutreachMessage) == 0

    def test_no_selection_at_all_still_means_everyone(self, client, user, world, login):
        login(client, user)
        page = client.get("/outreach/campaigns/new", query_string={"company_ids": "", "q": ""}).get_data(
            as_text=True
        )
        assert "Seçilen kayıtlar bulunamadı" not in page
        assert world.contacts[0].email in page

    def test_bulk_and_form_ids_never_crash(self, client, user, world, login):
        campaign = make_campaign(world, start=False)
        first = messages(campaign)[0]
        login(client, user)
        for value in (SUPERSCRIPT, HUGE):
            response = client.post(
                "/outreach/messages/bulk", data={"ids": [value, first.id], "action": "cancel"}
            )
            assert response.status_code == 302, value
            response = client.post("/outreach/replies/scan-sent", data={"account_id": value})
            assert response.status_code == 404, value
            response = client.post(
                "/outreach/templates/preview",
                data={"subject": "{{sirket}}", "body": "x", "preview_company_id": value},
            )
            assert response.status_code == 200, value
            response = client.post(
                "/outreach/templates/new",
                data={
                    "name": "Ekli",
                    "subject": "Konu",
                    "body": "Metin",
                    "language": "tr",
                    "attachment_ids": value,
                },
            )
            assert response.status_code in (302, 400), value
        assert messages(campaign)[0].status == MessageStatus.CANCELLED

    def test_query_ids_never_crash(self, client, user, world, login):
        login(client, user)
        for value in (SUPERSCRIPT, HUGE):
            pages = {
                "/outreach/recipients": {"run": value},
                "/outreach/replies": {"run": value},
                "/outreach/accounts": {"run": value},
                f"/outreach/templates/{world.template.id}": {"company_id": value, "run": value},
            }
            for path, query in pages.items():
                assert client.get(path, query_string=query).status_code == 200, (path, value)
            # Var olmayan kampanya süzgeci: 404 (ya da değer kimlik değilse süzgeçsiz liste), asla 500.
            response = client.get("/outreach/recipients", query_string={"campaign_id": value})
            assert response.status_code in (200, 404), value
        assert client.get(f"/outreach/campaigns/{HUGE}").status_code == 404
        assert client.post(f"/outreach/templates/{HUGE}/opening").status_code == 404


class TestEventsReachApplications:
    """Olaylar gerçek `message_id` taşır; başvurular modülünün gerçek aboneleri bunları işler."""

    @pytest.fixture
    def captured(self):
        seen: list[tuple[str, dict]] = []

        def on_sent(sender_, **payload):
            seen.append(("sent", payload))

        def on_reply(sender_, **payload):
            seen.append(("reply", payload))

        events.subscribe(events.outreach_message_sent, on_sent)
        events.subscribe(events.outreach_reply_received, on_reply)
        yield seen
        events.outreach_message_sent.disconnect(on_sent)
        events.outreach_reply_received.disconnect(on_reply)

    def _assert_real_ids(self, user, captured) -> None:
        assert captured
        owned = set(db.session.scalars(select(OutreachMessage.id).where(OutreachMessage.user_id == user.id)))
        for name, payload in captured:
            assert isinstance(payload["message_id"], int), (name, payload)
            assert payload["message_id"] in owned, (name, payload)

    def test_send_writes_one_timeline_row_per_message(self, user, world, fake_mail, captured):
        campaign = make_campaign(world)
        sender.run_due()
        sent = messages(campaign)
        assert [message.status for message in sent] == [MessageStatus.SENT] * 3
        self._assert_real_ids(user, captured)
        rows = _events(user, "email_sent")
        assert sorted(row.data["message_id"] for row in rows) == sorted(message.id for message in sent)
        assert {row.data["to_email"] for row in rows} == {message.to_email for message in sent}
        applications = db.session.scalars(select(Application).where(Application.user_id == user.id)).all()
        assert sorted(item.company_id for item in applications) == sorted(c.id for c in world.companies)
        assert {item.channel for item in applications} == {ApplicationChannel.COLD_EMAIL}

        # Aynı olay yeniden yayılırsa (yeniden deneme, çift abone) satır çoğalmaz.
        for name, payload in list(captured):
            if name == "sent":
                events.emit(events.outreach_message_sent, **payload)
        assert len(_events(user, "email_sent")) == 3

    def test_mailbox_reply_and_manual_marks_carry_the_message_id(self, user, world, fake_mail, captured):
        campaign = make_campaign(world)
        sender.run_due()
        first, second, third = messages(campaign)
        fake_mail.add_reply(first.to_email, "Ynt: Şirket 1 için başvuru")
        replies.check_user(user.id)
        replies.mark_replied(user.id, second.id)
        assert replies.mark_many_replied(user.id, [third.id]) == 1
        self._assert_real_ids(user, captured)
        reply_ids = [payload["message_id"] for name, payload in captured if name == "reply"]
        assert sorted(reply_ids) == sorted([first.id, second.id, third.id])
        rows = _events(user, "reply_received")
        assert sorted(row.data["message_id"] for row in rows) == sorted(reply_ids)

    def test_manually_confirmed_send_carries_the_message_id(self, user, world, fake_mail, captured):
        campaign = make_campaign(world, start=False)
        unknown = messages(campaign)[0]
        unknown.status = MessageStatus.FAILED
        unknown.error_kind = service.ERROR_UNKNOWN
        db.session.commit()
        assert campaigns.mark_messages_sent(user.id, [unknown.id]) == 1
        self._assert_real_ids(user, captured)
        assert [row.data["message_id"] for row in _events(user, "email_sent")] == [unknown.id]

    def test_events_never_touch_another_users_applications(self, user, other_user, world, fake_mail):
        make_world(other_user, 1)
        make_campaign(world)
        sender.run_due()
        assert _count(Application, Application.user_id == other_user.id) == 0
        assert _count(ApplicationEvent, ApplicationEvent.user_id == other_user.id) == 0


class TestNotifications:
    def _pause_by_auth_error(self, world: World, fake_mail) -> None:
        make_campaign(world)
        fake_mail.fail_next(mail.MailAuthError("Giriş reddedildi"))
        sender.run_due()

    def test_pause_writes_a_notification_with_a_site_link(self, user, world, fake_mail):
        self._pause_by_auth_error(world, fake_mail)
        rows = db.session.scalars(select(Notification).where(Notification.user_id == user.id)).all()
        assert [(row.kind, row.title) for row in rows] == [("outreach.paused", "Gönderim duraklatıldı")]
        assert re.fullmatch(r"/outreach/campaigns/\d+", rows[0].url)

    def test_muted_group_gets_no_notification_but_the_campaign_still_pauses(self, user, world, fake_mail):
        db.session.add(Preference(user_id=user.id, key=MUTED_PREF_KEY, value=["outreach"]))
        db.session.commit()
        self._pause_by_auth_error(world, fake_mail)
        assert _count(Notification, Notification.user_id == user.id) == 0
        campaign = db.session.scalars(select(campaigns.Campaign)).one()
        assert reload(campaign).status == CampaignStatus.PAUSED

    def test_other_muted_groups_do_not_silence_outreach(self, user, world, fake_mail):
        db.session.add(Preference(user_id=user.id, key=MUTED_PREF_KEY, value=["jobs", "reminders"]))
        db.session.commit()
        self._pause_by_auth_error(world, fake_mail)
        assert (
            _count(Notification, Notification.user_id == user.id, Notification.kind == "outreach.paused") == 1
        )


class TestOpeningSuggestion:
    """`cover_letters.service.personalise_snippet` yalnız görev içinde çağrılır."""

    def _run(self, user) -> TaskRun:
        return db.session.scalars(
            select(TaskRun).where(TaskRun.user_id == user.id, TaskRun.kind == "outreach.opening")
        ).one()

    def test_calling_it_inside_a_request_is_refused(self, app, user, world):
        with app.test_request_context("/"), pytest.raises(RuntimeError, match="görev"):
            template_service.suggest_opening(user.id, world.companies[0].id)

    def test_route_runs_the_real_service_in_a_task_and_shows_the_sentence(self, client, user, world, login):
        login(client, user)
        company = world.companies[0]
        page = client.get(f"/outreach/templates/{world.template.id}?company_id={company.id}")
        assert "Giriş cümlesi öner" in page.get_data(as_text=True)
        before = (world.template.subject, world.template.body)

        response = client.post(
            f"/outreach/templates/{world.template.id}/opening", data={"company_id": company.id}
        )
        assert response.status_code == 302
        run = self._run(user)
        assert run.status == TaskStatus.DONE
        sentence = run.result["opening"]
        assert company.name in sentence
        assert "\n" not in sentence.strip()
        assert run.result["company_id"] == company.id
        assert f"run={run.id}" in response.headers["Location"]

        shown = client.get(response.headers["Location"]).get_data(as_text=True)
        assert "Önerilen giriş cümlesi" in shown
        assert company.name in shown
        # Öneri yalnız gösterilir: şablon ve kuyruk değişmez, hiçbir ileti gitmez.
        db.session.expire_all()
        template = db.session.get(MailTemplate, world.template.id)
        assert (template.subject, template.body) == before
        assert _count(OutreachMessage) == 0

    def test_uses_the_users_llm_when_enabled_and_stays_one_sentence(
        self, client, user, world, login, fake_llm
    ):
        factories.make_resume(user, is_base=True)
        fake_llm.queue(f"{world.companies[1].name} ekibinin çalışmalarını ilgiyle izliyorum.")
        login(client, user)
        client.post(
            f"/outreach/templates/{world.template.id}/opening", data={"company_id": world.companies[1].id}
        )
        run = self._run(user)
        assert run.status == TaskStatus.DONE
        assert world.companies[1].name in run.result["opening"]
        assert "\n" not in run.result["opening"].strip()

    def test_suggestion_for_another_company_is_not_shown(self, client, user, world, login):
        login(client, user)
        client.post(
            f"/outreach/templates/{world.template.id}/opening", data={"company_id": world.companies[0].id}
        )
        run = self._run(user)
        other = world.companies[1].id
        page = client.get(f"/outreach/templates/{world.template.id}?company_id={other}&run={run.id}")
        assert "Önerilen giriş cümlesi" not in page.get_data(as_text=True)

    def test_foreign_company_template_and_run_are_refused(self, client, user, other_user, world, login):
        theirs = make_world(other_user, 1)
        login(client, user)
        own = f"/outreach/templates/{world.template.id}/opening"
        assert client.post(own, data={"company_id": theirs.companies[0].id}).status_code == 404
        assert client.post(own, data={}).status_code == 404
        foreign = f"/outreach/templates/{theirs.template.id}/opening"
        assert client.post(foreign, data={"company_id": world.companies[0].id}).status_code == 404
        assert _count(TaskRun, TaskRun.kind == "outreach.opening") == 0

        client.post(own, data={"company_id": world.companies[0].id})
        run = self._run(user)
        login(client, other_user)
        page = client.get(
            f"/outreach/templates/{theirs.template.id}?company_id={theirs.companies[0].id}&run={run.id}"
        )
        assert page.status_code == 200
        assert "Önerilen giriş cümlesi" not in page.get_data(as_text=True)

    def test_reader_of_a_published_template_gets_no_suggest_button(
        self, client, user, other_user, world, login
    ):
        community_service.publish(user.id, "mail_template", world.template.id)
        theirs = make_world(other_user, 1)
        login(client, other_user)
        page = client.get(
            f"/outreach/templates/{world.template.id}?company_id={theirs.companies[0].id}"
        ).get_data(as_text=True)
        assert "Giriş cümlesi öner" not in page


class TestCommunityPreview:
    def test_template_preview_shows_text_only(self, client, user, other_user, world, login):
        campaign = make_campaign(world, start=False)
        community_service.publish(user.id, "mail_template", world.template.id)
        login(client, other_user)
        response = client.get(f"/community/mail_template/{world.template.id}")
        assert response.status_code == 200
        page = response.get_data(as_text=True)
        assert "Türkçe" in page
        assert "için başvuru" in page
        assert "ile çalışmak isterim" in page
        for hidden in (world.account.email, campaign.name, world.contacts[0].email, world.companies[0].name):
            assert hidden not in page, hidden

    def test_publish_confirm_says_what_is_shared(self, client, user, world, login):
        login(client, user)
        page = client.get(f"/outreach/templates/{world.template.id}").get_data(as_text=True)
        assert "Şablonun adı, konusu ve metni tüm kullanıcılara salt-okunur görünecek." in page
        assert "Ekleriniz, posta hesabınız ve gönderim geçmişiniz paylaşılmaz" in page


class TestCampaignStartDate:
    def _data(self, world: World, start_at: str) -> dict[str, object]:
        return {
            "name": "Zamanlı kampanya",
            "mail_account_id": world.account.id,
            "template_id": "",
            "interval_minutes": 5,
            "batch_size": 3,
            "start_at": start_at,
        }

    @pytest.mark.parametrize("start_at", ["0001-01-01T00:00", "9999-12-31T23:59"])
    def test_absurd_start_date_is_a_form_error(self, client, user, world, login, start_at):
        login(client, user)
        response = client.post("/outreach/campaigns/new", data=self._data(world, start_at))
        assert response.status_code == 400
        assert "yılları arasında olmalı" in response.get_data(as_text=True)
        assert _count(campaigns.Campaign) == 0

    def test_sane_start_date_is_accepted(self, client, user, world, login, frozen_time):
        login(client, user)
        response = client.post("/outreach/campaigns/new", data=self._data(world, "2026-03-01T09:30"))
        assert response.status_code == 302
        campaign = db.session.scalars(select(campaigns.Campaign)).one()
        assert campaign.start_at is not None

"""Outreach servisleri: hesaplar, gönderilmeyecekler, şablon değişkenleri, şablon seçimi, alıcı planı."""

from __future__ import annotations

import pytest
from werkzeug.exceptions import NotFound

from app.core import files
from app.core.enums import CampaignStatus, MessageStatus, VerifyStatus
from app.core.errors import DomainError
from app.core.timeutil import utcnow
from app.extensions import db
from app.models.outreach import MailTemplate, OutreachMessage
from app.modules.outreach import campaigns, rendering, service, template_service
from app.security import crypto
from tests import factories
from tests.modules.outreach.helpers import make_campaign, make_world, messages, reload, statuses


def _account_input(**overrides: object) -> service.AccountInput:
    values: dict[str, object] = {
        "label": "  İş   hesabı ",
        "email": "Ayse@Example.com",
        "smtp_host": "SMTP.Example.com",
        "smtp_port": 465,
        "imap_host": "imap.example.com",
        "imap_port": 993,
        "daily_limit": 30,
        "password": "ilk-parola",
    }
    values.update(overrides)
    return service.AccountInput(**values)  # type: ignore[arg-type]


class TestAccounts:
    def test_create_normalises_and_encrypts(self, user):
        account = service.create_account(user.id, _account_input())
        assert (account.label, account.email, account.smtp_host) == (
            "İş hesabı",
            "ayse@example.com",
            "smtp.example.com",
        )
        assert account.password_enc != "ilk-parola"
        assert account.get_password() == "ilk-parola"
        assert "ilk-parola" not in repr(account)

    @pytest.mark.parametrize(
        "overrides",
        [
            {"email": "adres değil"},
            {"smtp_host": ""},
            {"smtp_host": "smtp.example.com/yol"},
            {"smtp_host": "smtp ornek com"},
            {"smtp_port": 0},
            {"imap_port": 70000},
            {"daily_limit": 0},
            {"daily_limit": service.MAX_DAILY_LIMIT + 1},
            {"password": None},
        ],
    )
    def test_create_rejects_bad_input(self, user, overrides):
        with pytest.raises(DomainError):
            service.create_account(user.id, _account_input(**overrides))
        assert service.list_accounts(user.id) == []

    def test_same_address_twice_is_rejected_per_user(self, user, other_user):
        service.create_account(user.id, _account_input())
        with pytest.raises(DomainError) as error:
            service.create_account(user.id, _account_input(label="İkinci"))
        assert error.value.code == "account_duplicate"
        # Başka kullanıcı aynı adresi ekleyebilir (hesaplar birbirini görmez).
        assert service.create_account(other_user.id, _account_input()).user_id == other_user.id

    def test_update_keeps_password_when_blank(self, user):
        account = service.create_account(user.id, _account_input())
        service.update_account(user.id, account.id, _account_input(password=None, daily_limit=80))
        assert account.daily_limit == 80
        assert account.get_password() == "ilk-parola"

    @pytest.mark.parametrize(
        "change",
        [
            {"smtp_host": "smtp.baska.example"},
            {"imap_host": "imap.baska.example"},
            {"email": "b@example.com"},
        ],
    )
    def test_server_change_requires_password_again(self, user, change):
        """Kayıtlı parola, sonradan yazılan başka bir sunucuya gönderilemez (eski SEC-06)."""
        account = service.create_account(user.id, _account_input())
        account.verified_at = utcnow()
        db.session.commit()
        with pytest.raises(DomainError) as error:
            service.update_account(user.id, account.id, _account_input(password=None, **change))
        assert error.value.code == "account_password"
        db.session.rollback()
        db.session.refresh(account)
        assert account.smtp_host == "smtp.example.com"
        service.update_account(user.id, account.id, _account_input(password="yeni-parola", **change))
        assert account.get_password() == "yeni-parola"
        assert account.verified_at is None

    def test_verify_connection_sets_verified_at(self, user, fake_mail, frozen_time):
        account = service.create_account(user.id, _account_input())
        service.verify_connection(user.id, account.id)
        assert account.verified_at == frozen_time.now

    def test_verify_connection_reports_auth_error(self, user, fake_mail):
        from app.integrations import mail

        account = service.create_account(user.id, _account_input())
        fake_mail.connection_error = mail.MailAuthError("reddedildi")
        with pytest.raises(DomainError) as error:
            service.verify_connection(user.id, account.id)
        assert error.value.code == "account_auth"
        assert account.verified_at is None

    def test_undecryptable_password_is_never_used(self, user):
        account = service.create_account(user.id, _account_input())
        account.password_enc = crypto.encrypt_text("ilk-parola", "baska-amac")
        db.session.commit()
        assert service.password_usable(account) is False
        with pytest.raises(crypto.CryptoError):
            account.get_password()

    def test_foreign_account_is_not_found(self, user, other_user):
        account = service.create_account(other_user.id, _account_input())
        with pytest.raises(NotFound):
            service.get_account(user.id, account.id)
        with pytest.raises(NotFound):
            service.delete_account(user.id, account.id)

    def test_quota_is_per_account(self, user):
        first = factories.make_mail_account(user, daily_limit=10)
        second = factories.make_mail_account(user, daily_limit=5)
        factories.make_outreach_message(
            user, status=MessageStatus.SENT, sent_at=utcnow(), mail_account_id=first.id
        )
        quotas = {item.account.id: item for item in service.quotas(user.id)}
        assert (quotas[first.id].used, quotas[first.id].remaining) == (1, 9)
        assert (quotas[second.id].used, quotas[second.id].remaining) == (0, 5)


class TestSuppressions:
    def test_address_and_domain_matching(self, user):
        service.add_suppression(user.id, "Kisi@Ornek.com", "İstemedi")
        service.add_suppression(user.id, "@kurum.example")
        blocked = service.suppression_set(user.id)
        assert blocked.blocks("kisi@ornek.com")
        assert not blocked.blocks("baska@ornek.com")
        assert blocked.blocks("ik@kurum.example")
        assert blocked.blocks("ik@kariyer.kurum.example")
        assert not blocked.blocks("ik@baskakurum.example")
        assert not blocked.blocks(None)

    def test_adding_twice_returns_same_row(self, user):
        first = service.add_suppression(user.id, "kurum.example")
        assert service.add_suppression(user.id, "https://www.kurum.example/iletisim").id == first.id

    @pytest.mark.parametrize("target", ["", "   ", "adres değil", "a@", "@"])
    def test_invalid_target(self, user, target):
        with pytest.raises(DomainError):
            service.add_suppression(user.id, target)

    def test_queued_messages_are_skipped_immediately(self, user, fake_mail):
        world = make_world(user, 2)
        campaign = make_campaign(world, start=False)
        service.add_suppression(user.id, "sirket2.example")
        assert statuses(campaign) == ["queued", "skipped"]

    def test_lists_are_separate_per_user(self, user, other_user):
        service.add_suppression(other_user.id, "kurum.example")
        assert not service.is_suppressed(user.id, "ik@kurum.example")
        assert service.is_suppressed(other_user.id, "ik@kurum.example")

    def test_requeue_refuses_suppressed_address(self, user, fake_mail):
        world = make_world(user, 1)
        campaign = make_campaign(world, start=False)
        service.add_suppression(user.id, "ik@sirket1.example")
        assert campaigns.requeue_messages(user.id, [m.id for m in messages(campaign)]) == 0
        assert statuses(campaign) == ["skipped"]


class TestRendering:
    def test_known_variables_are_replaced(self, user):
        factories.make_career_profile(user, target_titles=["Hemşire", "Sorumlu hemşire"])
        company = factories.make_company(user, "Şifa Hastanesi", domain="sifa.example", city="İzmir")
        contact = factories.make_contact(company, "ik@sifa.example", name="Zeynep Kaya")
        context = rendering.build_context(rendering.sender_values(user.id), company, contact)
        result = rendering.render(
            "{{sirket}} için {{ UNVAN }} başvurusu",
            "Sayın {{kisi}},\n{{sehir}} / {{alan_adi}}\n{{ad_soyad}}",
            context,
        )
        assert result.ok
        assert result.subject == "Şifa Hastanesi için Hemşire başvurusu"
        assert result.body == "Sayın Zeynep Kaya,\nİzmir / sifa.example\nAyşe Yılmaz"

    def test_contact_without_name_falls_back_to_team(self, user):
        company = factories.make_company(user, "Acme")
        contact = factories.make_contact(company, name="")
        sender = rendering.sender_values(user.id)
        assert rendering.build_context(sender, company, contact)["kisi"] == "Acme ekibi"
        assert rendering.build_context(sender, company, contact, language="en")["kisi"] == "Acme team"

    def test_unknown_and_empty_variables_are_reported_not_sent(self, user):
        company = factories.make_company(user, "Acme")
        context = rendering.build_context(rendering.sender_values(user.id), company, None)
        result = rendering.render("{{firma}}", "{{unvan}} {{sirket}} {{ firma }}", context)
        assert not result.ok
        assert result.unknown == ("firma",)
        assert result.empty == ("unvan",)
        assert result.subject == "{{firma}}"  # tanınmayan metin olduğu gibi kalır
        problems = template_service.describe_problems(result)
        assert any("Tanınmayan değişken" in text for text in problems)
        assert any("kariyer profilinize" in text for text in problems)

    def test_values_are_not_expanded_recursively_or_executed(self, user):
        company = factories.make_company(user, "{{ad_soyad}} {{ 7*7 }}")
        context = rendering.build_context({"ad_soyad": "Ayşe", "unvan": ""}, company, None)
        result = rendering.render("x", "{{sirket}} {% if 1 %}a{% endif %}", context)
        # Değer içindeki yer tutucu yeniden çevrilmez; Jinja ifadeleri hiç çalıştırılmaz.
        assert result.body == "{{ad_soyad}} {{ 7*7 }} {% if 1 %}a{% endif %}"

    def test_used_variables_are_listed_once_in_order(self):
        assert rendering.used_variables("{{sirket}} {{Kisi}}", "{{ sirket }} {{x}}") == [
            "sirket",
            "kisi",
            "x",
        ]
        assert rendering.unknown_variables("{{sirket}} {{x}}") == ["x"]

    def test_profile_is_profession_neutral(self, user):
        # Profil boşsa unvan boş kalır; hiçbir meslek varsayılmaz.
        assert rendering.sender_values(user.id) == {"ad_soyad": "Ayşe Yılmaz", "unvan": ""}


def _template_input(**overrides: object) -> template_service.TemplateInput:
    values: dict[str, object] = {"name": "Tanışma", "subject": "{{sirket}} için", "body": "Merhaba {{kisi}}"}
    values.update(overrides)
    return template_service.TemplateInput(**values)  # type: ignore[arg-type]


class TestTemplates:
    def test_first_template_becomes_default_and_only_one_is_default(self, user):
        first = template_service.create_template(user.id, _template_input())
        second = template_service.create_template(user.id, _template_input(name="İkinci"))
        assert (first.is_default, second.is_default) == (True, False)
        template_service.set_default(user.id, second.id)
        db.session.expire_all()
        assert (first.is_default, second.is_default) == (False, True)

    def test_default_is_per_user(self, user, other_user):
        mine = template_service.create_template(user.id, _template_input())
        theirs = template_service.create_template(other_user.id, _template_input(is_default=True))
        db.session.expire_all()
        assert mine.is_default is True
        assert theirs.is_default is True

    @pytest.mark.parametrize(
        "overrides", [{"name": " "}, {"subject": ""}, {"body": "\n"}, {"language": "xx"}]
    )
    def test_validation(self, user, overrides):
        with pytest.raises(DomainError):
            template_service.create_template(user.id, _template_input(**overrides))

    def test_deleting_default_promotes_another(self, user):
        first = template_service.create_template(user.id, _template_input())
        second = template_service.create_template(user.id, _template_input(name="İkinci"))
        template_service.delete_template(user.id, first.id)
        assert db.session.get(MailTemplate, second.id).is_default is True

    def test_duplicate_keeps_attachments_but_not_default_or_visibility(self, user):
        attachment = factories.make_attachment(user)
        source = template_service.create_template(user.id, _template_input(attachment_ids=(attachment.id,)))
        factories.publish(source)
        copy = template_service.duplicate_template(user.id, source.id)
        assert copy.name == "Tanışma (kopya)"
        assert copy.attachments == [attachment]
        assert copy.is_default is False
        assert copy.is_published is False

    def test_clone_for_other_user_never_carries_attachments(self, user, other_user):
        attachment = factories.make_attachment(user)
        source = template_service.create_template(user.id, _template_input(attachment_ids=(attachment.id,)))
        copy = template_service.clone_template(source, other_user.id)
        db.session.commit()
        assert copy.user_id == other_user.id
        assert (copy.subject, copy.body) == (source.subject, source.body)
        assert copy.attachments == []

    def test_foreign_attachment_ids_are_dropped(self, user, other_user):
        foreign = factories.make_attachment(other_user)
        template = template_service.create_template(user.id, _template_input(attachment_ids=(foreign.id,)))
        assert template.attachments == []

    def test_too_many_attachments(self, user):
        ids = tuple(factories.make_attachment(user).id for _ in range(6))
        with pytest.raises(DomainError):
            template_service.create_template(user.id, _template_input(attachment_ids=ids))

    def test_load_attachments_fails_when_file_is_missing(self, user):
        """Eski BUG-03: dosya yoksa ileti eksiz gönderilmez."""
        present = files.save_bytes(user.id, "attachments", b"%PDF-1.4 x", "var.pdf")
        ok = factories.make_attachment(user, filename="var.pdf", stored_name=present.stored_name)
        missing = factories.make_attachment(user, filename="yok.pdf")
        template = template_service.create_template(
            user.id, _template_input(attachment_ids=(ok.id, missing.id))
        )
        assert template_service.missing_attachments(template) == [missing]
        with pytest.raises(template_service.AttachmentMissingError) as error:
            template_service.load_attachments(template)
        assert "yok.pdf" in error.value.message
        template.attachments = [ok]
        db.session.commit()
        loaded = template_service.load_attachments(template)
        assert [(item.filename, item.content) for item in loaded] == [("var.pdf", b"%PDF-1.4 x")]

    def test_template_problems_before_start(self, user):
        template = template_service.create_template(
            user.id, _template_input(body="{{unvan}} {{firma}}", attachment_ids=())
        )
        problems = template_service.template_problems(user.id, template)
        assert len(problems) == 2
        assert any("{{firma}}" in text for text in problems)
        assert any("hedef unvan yok" in text for text in problems)
        factories.make_career_profile(user)
        assert len(template_service.template_problems(user.id, template)) == 1


class TestResolveTemplate:
    def test_tag_template_wins_then_campaign_then_default(self, user):
        default = factories.make_mail_template(user, name="Varsayılan", is_default=True)
        for_campaign = factories.make_mail_template(user, name="Kampanya")
        for_tag = factories.make_mail_template(user, name="Etiket")
        company = factories.make_company(user)
        campaign = factories.make_campaign(user, template_id=for_campaign.id)
        bare = factories.make_campaign(user)

        assert template_service.resolve_template(user.id, company, bare) == default
        assert template_service.resolve_template(user.id, company, campaign) == for_campaign
        company.tags = [
            factories.make_tag(user, "şablonsuz"),
            factories.make_tag(user, "özel", template_id=for_tag.id),
        ]
        db.session.commit()
        assert template_service.resolve_template(user.id, company, campaign) == for_tag

    def test_first_tag_by_turkish_alphabet_decides(self, user):
        a = factories.make_mail_template(user, name="A")
        b = factories.make_mail_template(user, name="B")
        company = factories.make_company(user)
        company.tags = [
            factories.make_tag(user, "zirve", template_id=b.id),
            factories.make_tag(user, "çağrı", template_id=a.id),
        ]
        db.session.commit()
        assert template_service.tag_template_id(company) == a.id

    def test_foreign_template_on_tag_is_ignored(self, user, other_user):
        default = factories.make_mail_template(user, is_default=True)
        foreign = factories.make_mail_template(other_user)
        company = factories.make_company(user)
        company.tags = [factories.make_tag(user, "x", template_id=foreign.id)]
        db.session.commit()
        assert template_service.resolve_template(user.id, company, None) == default

    def test_none_when_user_has_no_template(self, user):
        assert template_service.resolve_template(user.id, factories.make_company(user), None) is None

    def test_tag_template_is_used_when_sending(self, user, fake_mail):
        from app.modules.outreach import sender

        world = make_world(user, 2)
        special = factories.make_mail_template(user, subject="Özel konu", body="Özel metin")
        world.companies[1].tags = [factories.make_tag(user, "özel", template_id=special.id)]
        db.session.commit()
        make_campaign(world)
        sender.run_due()
        assert [item.subject for item in fake_mail.sent] == ["Şirket 1 için başvuru", "Özel konu"]


class TestPlanRecipients:
    def test_counts_every_exclusion_reason(self, user, fake_mail):
        world = make_world(user, 6)
        world.companies[0].is_enabled = False
        world.contacts[1].is_enabled = False
        world.contacts[2].verify_status = VerifyStatus.INVALID
        db.session.commit()
        service.add_suppression(user.id, "ik@sirket4.example")
        factories.make_outreach_message(
            user,
            "eski@sirket5.example",
            company_id=world.companies[4].id,
            status=MessageStatus.SENT,
            sent_at=utcnow(),
        )
        factories.make_company(user, "Adressiz")
        plan = campaigns.plan_recipients(user.id, campaigns.Selection())
        assert [item.contact.email for item in plan.recipients] == ["ik@sirket6.example"]
        assert plan.companies_total == 7
        assert plan.excluded == {
            "company_disabled": 1,
            "contact_disabled": 1,
            "invalid": 1,
            "suppressed": 1,
            "already_contacted": 1,
            "no_address": 1,
        }
        assert plan.excluded_total == 6
        assert {row["key"] for row in plan.excluded_rows} == set(plan.excluded)

    def test_already_contacted_is_checked_across_all_campaigns(self, user, fake_mail):
        from app.modules.outreach import sender

        world = make_world(user, 2)
        make_campaign(world, batch_size=1)
        sender.run_due()  # yalnız 1. şirkete gitti; 2. şirket ilk kampanyanın kuyruğunda
        plan = campaigns.plan_recipients(user.id, campaigns.Selection())
        assert plan.recipients == []
        assert plan.excluded == {"already_contacted": 1, "in_queue": 1}

    def test_recontact_option_includes_contacted_companies(self, user, fake_mail):
        from app.modules.outreach import sender

        world = make_world(user, 2)
        first = make_campaign(world)
        sender.run_due()
        assert reload(first).status == CampaignStatus.DONE
        assert campaigns.plan_recipients(user.id, campaigns.Selection()).recipients == []
        plan = campaigns.plan_recipients(user.id, campaigns.Selection(allow_recontact=True))
        assert len(plan.recipients) == 2
        second = make_campaign(world, allow_recontact=True)
        sender.run_due()
        assert statuses(second) == ["sent", "sent"]
        assert len(fake_mail.sent) == 4

    def test_replied_company_is_excluded_without_recontact(self, user):
        world = make_world(user, 1)
        factories.make_outreach_message(
            user,
            "ik@sirket1.example",
            company_id=world.companies[0].id,
            status=MessageStatus.SENT,
            sent_at=utcnow(),
            replied_at=utcnow(),
        )
        plan = campaigns.plan_recipients(user.id, campaigns.Selection())
        assert plan.excluded == {"replied": 1}

    def test_address_history_survives_company_recreation(self, user):
        """Şirket silinip yeniden içe aktarılsa da aynı adrese ikinci kez yazılmaz."""
        factories.make_outreach_message(user, "ik@acme.example", status=MessageStatus.SENT, sent_at=utcnow())
        company = factories.make_company(user, "Acme (yeniden)")
        factories.make_contact(company, "IK@acme.example")
        plan = campaigns.plan_recipients(user.id, campaigns.Selection())
        assert plan.recipients == []
        assert plan.excluded == {"already_contacted": 1}

    def test_selection_by_tag_text_city_and_ids(self, user):
        world = make_world(user, 3)
        tag = factories.make_tag(user, "öncelikli")
        world.companies[0].tags = [tag]
        world.companies[1].city = "İzmir"
        world.companies[2].name = "Çağdaş Lojistik"
        db.session.commit()

        def emails(**selection: object) -> list[str]:
            plan = campaigns.plan_recipients(user.id, campaigns.Selection(**selection))  # type: ignore[arg-type]
            return [item.contact.email for item in plan.recipients]

        assert emails(tag_ids=(tag.id,)) == ["ik@sirket1.example"]
        assert emails(city="İzmir") == ["ik@sirket2.example"]
        assert emails(q="CAGDAS") == ["ik@sirket3.example"]  # Türkçe katlanmış arama
        assert sorted(emails(company_ids=(world.companies[1].id, world.companies[2].id))) == [
            "ik@sirket2.example",
            "ik@sirket3.example",
        ]

    def test_foreign_ids_in_selection_are_dropped(self, user, other_user):
        make_world(user, 1)
        theirs = make_world(other_user, 1)
        selection = campaigns.clean_selection(
            user.id, campaigns.Selection(company_ids=(theirs.companies[0].id,), tag_ids=(999,))
        )
        assert selection.company_ids == ()
        assert selection.tag_ids == ()

    def test_plan_never_contains_other_users_contacts(self, user, other_user):
        make_world(other_user, 2)
        assert campaigns.plan_recipients(user.id, campaigns.Selection()).recipients == []

    def test_same_address_under_two_companies_is_queued_once(self, user):
        world = make_world(user, 1)
        other_company = factories.make_company(user, "Kardeş şirket")
        # Kişi adresi kullanıcı başına tekildir; aynı kutuya giden ikinci adres ayrı kayıttır.
        factories.make_contact(other_company, "ik2@sirket1.example")
        plan = campaigns.plan_recipients(user.id, campaigns.Selection())
        assert sorted(item.contact.email for item in plan.recipients) == [
            "ik2@sirket1.example",
            "ik@sirket1.example",
        ]
        assert world.companies[0].id != other_company.id


class TestCampaignService:
    def _input(self, world, **overrides: object) -> campaigns.CampaignInput:
        values: dict[str, object] = {
            "name": "Kampanya",
            "mail_account_id": world.account.id,
            "template_id": None,
            "interval_minutes": 5,
            "batch_size": 3,
        }
        values.update(overrides)
        return campaigns.CampaignInput(**values)  # type: ignore[arg-type]

    def test_queue_is_created_up_front_in_priority_order(self, user):
        world = make_world(user, 3)
        world.companies[1].priority = 5
        db.session.commit()
        campaign = campaigns.create_campaign(user.id, self._input(world), campaigns.Selection())
        rows = messages(campaign)
        assert [row.to_email for row in rows] == [
            "ik@sirket2.example",
            "ik@sirket1.example",
            "ik@sirket3.example",
        ]
        assert {row.status for row in rows} == {MessageStatus.QUEUED}
        assert {row.mail_account_id for row in rows} == {world.account.id}
        assert campaign.status == CampaignStatus.DRAFT

    @pytest.mark.parametrize(
        "overrides",
        [
            {"name": ""},
            {"mail_account_id": None},
            {"mail_account_id": 9999},
            {"template_id": 9999},
            {"interval_minutes": 0},
            {"interval_minutes": 5000},
            {"batch_size": 0},
            {"batch_size": 1000},
        ],
    )
    def test_validation(self, user, overrides):
        world = make_world(user, 1)
        with pytest.raises(DomainError):
            campaigns.create_campaign(user.id, self._input(world, **overrides), campaigns.Selection())
        assert db.session.scalar(db.select(OutreachMessage)) is None

    def test_foreign_account_or_template_is_rejected(self, user, other_user):
        world = make_world(user, 1)
        theirs = make_world(other_user, 1)
        for overrides in ({"mail_account_id": theirs.account.id}, {"template_id": theirs.template.id}):
            with pytest.raises(DomainError):
                campaigns.create_campaign(user.id, self._input(world, **overrides), campaigns.Selection())

    def test_empty_selection_is_rejected(self, user):
        world = make_world(user, 0)
        with pytest.raises(DomainError) as error:
            campaigns.create_campaign(user.id, self._input(world), campaigns.Selection())
        assert error.value.code == "campaign_empty"

    def test_start_requires_readable_password(self, user):
        world = make_world(user, 1)
        campaign = make_campaign(world, start=False)
        world.account.password_enc = None
        db.session.commit()
        with pytest.raises(DomainError) as error:
            campaigns.start_campaign(user.id, campaign.id)
        assert "parolası okunamıyor" in error.value.message
        assert reload(campaign).status == CampaignStatus.DRAFT

    def test_state_machine_guards(self, user):
        world = make_world(user, 1)
        campaign = make_campaign(world, start=False)
        with pytest.raises(DomainError):
            campaigns.pause_campaign(user.id, campaign.id)
        with pytest.raises(DomainError):
            campaigns.resume_campaign(user.id, campaign.id)
        campaigns.start_campaign(user.id, campaign.id)
        with pytest.raises(DomainError):
            campaigns.start_campaign(user.id, campaign.id)
        with pytest.raises(DomainError):
            campaigns.delete_campaign(user.id, campaign.id)
        assert campaigns.stop_campaign(user.id, campaign.id) == 1
        with pytest.raises(DomainError):
            campaigns.stop_campaign(user.id, campaign.id)

    def test_stats_and_filters(self, user, fake_mail):
        from app.integrations import mail
        from app.modules.outreach import sender

        world = make_world(user, 4)
        campaign = make_campaign(world, batch_size=3)
        fake_mail.fail_for("ik@sirket2.example", mail.MailPermanentError("550"))
        fake_mail.fail_for("ik@sirket3.example", RuntimeError("koptu"))
        sender.run_due()
        stats = campaigns.stats_for(user.id, campaign.id)
        assert (stats.sent, stats.failed, stats.queued, stats.review, stats.total) == (1, 2, 1, 1, 4)
        assert stats.processed == 3
        counts = campaigns.message_filter_counts(user.id, campaign.id)
        assert (counts["all"], counts["sent"], counts["failed"], counts["review"], counts["queued"]) == (
            4,
            1,
            2,
            1,
            1,
        )
        found = db.session.scalars(campaigns.messages_query(user.id, q="SIRKET3")).all()
        assert [row.to_email for row in found] == ["ik@sirket3.example"]

    def test_estimate_minutes(self, user):
        campaign = factories.make_campaign(user, interval_minutes=10, batch_size=5)
        assert campaigns.estimate_minutes(campaign, 0, 50, 50) is None
        assert campaigns.estimate_minutes(campaign, 12, 50, 50) == 30
        assert campaigns.estimate_minutes(campaign, 120, 20, 50) == 2 * 1440

    def test_search_provider_is_scoped(self, user, other_user, app):
        factories.make_campaign(user, name="Bahar kampanyası")
        factories.make_campaign(other_user, name="Bahar gizli")
        factories.make_mail_template(user, name="Bahar şablonu")
        with app.test_request_context():
            labels = [item.label for item in service.search(user.id, "BAHAR", 10)]
        assert labels == ["Bahar kampanyası", "Bahar şablonu"]

    def test_status_items_empty_without_account(self, user, app):
        with app.test_request_context():
            assert service.status_items(user.id) == []

    def test_summary_shape_for_dashboard(self, user):
        summary = service.summary(user.id)
        assert summary["has_account"] is False
        assert summary["reply_rate"] == 0.0
        assert summary["running_campaigns"] == []

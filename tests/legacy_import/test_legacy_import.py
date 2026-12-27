"""`flask legacy-import run`: eski tek kullanıcılı aracın verisinin bir hesaba aktarılması."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import func, select

from app import legacy_import
from app.core import files
from app.core.enums import ApplicationChannel, ApplicationStage, MessageStatus, VerifyStatus
from app.extensions import db
from app.legacy_import import ImportOptions, LegacyImportError, run_import
from app.legacy_import import importer as importer_module
from app.legacy_import.importer import LEGACY_KEY_PREFIX, legacy_message_key
from app.legacy_import.report import render
from app.legacy_import.source import read_legacy_database
from app.models import (
    Application,
    ApplicationEvent,
    Attachment,
    Campaign,
    Company,
    Contact,
    MailAccount,
    MailTemplate,
    Notification,
    OutreachMessage,
    Reminder,
    Suppression,
    Tag,
    TaskRun,
)
from app.models.user import Credential, Preference
from app.modules.applications import service as applications_service
from app.modules.companies import service as companies_service
from app.modules.outreach import campaigns
from tests import factories
from tests.legacy_import import legacy_db

#: Sahibine göre sayılan tablolar (yinelenebilirlik ve yalıtım karşılaştırmaları).
OWNED_MODELS = (
    Company,
    Contact,
    Tag,
    MailTemplate,
    Attachment,
    MailAccount,
    OutreachMessage,
    Application,
    ApplicationEvent,
    Campaign,
    Suppression,
    Notification,
    Reminder,
    TaskRun,
    Preference,
    Credential,
)


def owned_counts(user) -> dict[str, int]:
    return {
        model.__name__: int(
            db.session.scalar(select(func.count()).select_from(model).where(model.user_id == user.id)) or 0
        )
        for model in OWNED_MODELS
    }


@pytest.fixture
def source(tmp_path: Path) -> Path:
    folder = tmp_path / "eski"
    folder.mkdir()
    return legacy_db.build_current(folder / "mailer.db")


@pytest.fixture
def uploads(tmp_path: Path) -> Path:
    return legacy_db.build_uploads(tmp_path / "eski-uploads")


def do_import(user, source: Path, **options) -> legacy_import.Summary:
    summary = run_import(ImportOptions(db_path=source, user_id=user.id, **options))
    db.session.expire_all()
    return summary


def cli(app, *args: str):
    return app.test_cli_runner().invoke(args=["legacy-import", "run", *args])


def message_for(user, email: str) -> OutreachMessage:
    return db.session.scalars(
        select(OutreachMessage).where(OutreachMessage.user_id == user.id, OutreachMessage.to_email == email)
    ).one()


def company_named(user, name: str) -> Company:
    return db.session.scalars(select(Company).where(Company.user_id == user.id, Company.name == name)).one()


class TestFullImport:
    def test_cli_imports_everything_and_prints_turkish_summary(self, app, user, source, uploads):
        result = cli(app, "--db", str(source), "--user", user.email, "--uploads", str(uploads))
        assert result.exit_code == 0, result.output
        for label in ("Tür", "Bulunan", "Aktarılan", "Zaten var", "Atlanan", "Şirketler", "Gönderim geçmişi"):
            assert label in result.output
        assert "PAROLASIZ" in result.output
        assert "Tamamlandı" in result.output
        assert owned_counts(user)["Company"] == 4

    def test_counts_per_kind(self, user, source, uploads):
        counts = do_import(user, source, uploads=uploads).counts()
        # tür: (bulunan, aktarılan, zaten var, atlanan)
        assert counts["companies"] == (5, 4, 0, 1)
        assert counts["contacts"] == (9, 6, 0, 3)
        assert counts["tags"] == (1, 1, 0, 0)
        assert counts["company_tags"] == (1, 1, 0, 0)
        assert counts["templates"] == (3, 2, 0, 1)
        assert counts["attachments"] == (2, 1, 0, 1)
        assert counts["messages"] == (4, 4, 0, 0)
        assert counts["replies"] == (2, 2, 0, 0)
        assert counts["applications"] == (2, 2, 0, 0)
        assert counts["mail_account"] == (1, 1, 0, 0)
        assert counts["prefixes"] == (2, 1, 1, 0)
        assert counts["pending"] == (3, 0, 0, 3)
        assert counts["schedules"] == (2, 0, 0, 2)
        assert counts["send_settings"] == (1, 0, 0, 1)
        assert counts["suppressions"] == (0, 0, 0, 0)
        assert counts["verification"] == (0, 0, 0, 0)

    def test_companies_contacts_and_flags(self, user, source):
        do_import(user, source)
        acme = company_named(user, "Acme Yazılım")
        assert acme.domain == "acme.example"
        assert acme.website == "https://www.acme.example"
        assert acme.priority == 1
        assert acme.is_enabled is True
        assert [tag.name for tag in acme.tags] == ["ajans"]
        assert sorted(contact.email_norm for contact in acme.contacts) == [
            "ik@acme.example",
            "info@acme.example",
        ]
        assert {contact.source for contact in acme.contacts} == {"import"}
        # Eski araç doğrulama sonucu saklamıyordu: adresler "bilinmiyor" kalır.
        assert {contact.verify_status for contact in acme.contacts} == {VerifyStatus.UNKNOWN}

        beta = company_named(user, "Beta Lojistik")
        assert beta.is_enabled is False  # bütün adresleri kapalıydı: şirket düzeyinde kapalı
        assert beta.priority == 0
        assert len(beta.contacts) == 2

        # Adı olmayan satır alan adından şirket olur; genel sağlayıcıdaki adsız adres aktarılmaz.
        epsilon = db.session.scalars(
            select(Company).where(Company.user_id == user.id, Company.domain == "epsilon.example")
        ).one()
        assert [contact.email_norm for contact in epsilon.contacts] == ["kariyer@epsilon.example"]
        emails = set(db.session.scalars(select(Contact.email_norm).where(Contact.user_id == user.id)))
        assert "kisi@gmail.com" not in emails
        assert "bozuk-adres" not in emails

    def test_mixed_enabled_state_disables_only_those_addresses(self, user, source):
        connection = sqlite3.connect(source)
        connection.execute("UPDATE contacts SET enabled = 0 WHERE email = 'ik@acme.example'")
        connection.commit()
        connection.close()
        do_import(user, source)
        acme = company_named(user, "Acme Yazılım")
        assert acme.is_enabled is True
        assert {contact.email_norm: contact.is_enabled for contact in acme.contacts} == {
            "info@acme.example": True,
            "ik@acme.example": False,
        }

    def test_templates_tags_and_attachments(self, app, user, source, uploads):
        do_import(user, source, uploads=uploads)
        templates = {
            item.name: item
            for item in db.session.scalars(select(MailTemplate).where(MailTemplate.user_id == user.id))
        }
        assert set(templates) == {"Genel", "Ajans"}  # konusu ve metni boş "Taslak" aktarılmaz
        assert templates["Genel"].is_default is True
        assert templates["Ajans"].is_default is False
        assert templates["Ajans"].subject == "İş birliği"
        assert templates["Genel"].created_at == datetime(2025, 1, 10, 5, 0, tzinfo=UTC)

        tag = db.session.scalars(select(Tag).where(Tag.user_id == user.id)).one()
        assert tag.template_id == templates["Ajans"].id
        acme = company_named(user, "Acme Yazılım")
        assert companies_service.template_id_for_company(user.id, acme.id) == templates["Ajans"].id

        attachment = db.session.scalars(select(Attachment).where(Attachment.user_id == user.id)).one()
        assert attachment.filename == "ozgecmis.pdf"
        assert attachment.mime == "application/pdf"
        assert templates["Genel"].attachments == [attachment]
        assert files.read_bytes(user.id, "attachments", attachment.stored_name) == legacy_db.PDF_BYTES
        # Kaynak dosya kopyalandı, taşınmadı.
        assert (uploads / "templates" / "1" / "ozgecmis.pdf").read_bytes() == legacy_db.PDF_BYTES

    def test_attachments_are_skipped_without_uploads_and_picked_up_later(self, user, source, uploads):
        first = do_import(user, source)
        assert first.counts()["attachments"] == (2, 0, 0, 2)
        assert "ek klasörü verilmedi (--uploads)" in first.rows["attachments"].skipped
        second = do_import(user, source, uploads=uploads)
        assert second.counts()["attachments"] == (2, 1, 0, 1)
        assert second.total_imported == 1
        assert owned_counts(user)["Attachment"] == 1

    def test_attachment_outside_uploads_folder_is_never_read(self, user, source, tmp_path):
        outside = tmp_path / "disarida.pdf"
        outside.write_bytes(legacy_db.PDF_BYTES)
        connection = sqlite3.connect(source)
        connection.execute(
            "UPDATE attachments SET filename = ?, path = ? WHERE template_id = 1",
            ("../disarida.pdf", str(outside)),
        )
        connection.commit()
        connection.close()
        empty = tmp_path / "bos-uploads"
        empty.mkdir()
        summary = do_import(user, source, uploads=empty)
        assert summary.counts()["attachments"] == (2, 0, 0, 2)
        assert owned_counts(user)["Attachment"] == 0

    def test_sent_history_status_and_replies(self, user, source):
        do_import(user, source)
        messages = {
            item.to_email: item
            for item in db.session.scalars(select(OutreachMessage).where(OutreachMessage.user_id == user.id))
        }
        assert set(messages) == {
            "info@acme.example",
            "ik@acme.example",
            "jobs@gamma.example",
            "kariyer@epsilon.example",
        }
        sent = messages["info@acme.example"]
        assert sent.status == MessageStatus.SENT
        assert sent.source == "legacy"
        assert sent.campaign_id is None
        assert sent.smtp_message_id == legacy_message_key("info@acme.example")
        assert sent.company_id == company_named(user, "Acme Yazılım").id
        assert sent.contact.email_norm == "info@acme.example"
        assert sent.subject == "İş birliği"  # etiketin şablonu
        assert messages["kariyer@epsilon.example"].subject == "Açık pozisyonlar hakkında"  # genel şablon
        assert messages["kariyer@epsilon.example"].replied_at is None

        failed = messages["jobs@gamma.example"]
        assert failed.status == MessageStatus.FAILED
        assert failed.error_kind == "permanent"
        assert failed.sent_at is None

        account = db.session.scalars(select(MailAccount).where(MailAccount.user_id == user.id)).one()
        assert {item.mail_account_id for item in messages.values()} == {account.id}

    def test_original_timestamps_are_kept(self, user, source, frozen_time):
        # Eski araç yerel saati dilimsiz yazıyordu; kullanıcı Europe/Istanbul (UTC+3) dilimindedir.
        do_import(user, source)
        sent = message_for(user, "info@acme.example")
        assert sent.sent_at == datetime(2025, 3, 1, 7, 0, tzinfo=UTC)
        assert sent.replied_at == datetime(2025, 3, 5, 9, 30, tzinfo=UTC)
        assert message_for(user, "ik@acme.example").sent_at == datetime(2025, 3, 1, 7, 5, tzinfo=UTC)
        assert message_for(user, "kariyer@epsilon.example").sent_at == datetime(2025, 4, 2, 6, 0, tzinfo=UTC)
        # Bugünün kotasına sayılmaz: hiçbiri aktarım anının tarihini taşımaz.
        stamps = db.session.scalars(
            select(OutreachMessage.sent_at).where(
                OutreachMessage.user_id == user.id, OutreachMessage.sent_at.is_not(None)
            )
        ).all()
        assert all(stamp < frozen_time.now for stamp in stamps)

    def test_timezone_option_overrides_user_timezone(self, user, source):
        do_import(user, source, timezone="UTC")
        assert message_for(user, "info@acme.example").sent_at == datetime(2025, 3, 1, 10, 0, tzinfo=UTC)

    def test_invalid_timezone_is_rejected(self, user, source):
        with pytest.raises(LegacyImportError):
            do_import(user, source, timezone="Mars/Olympus")
        assert owned_counts(user)["Company"] == 0

    def test_mail_account_settings_and_prefixes(self, user, source):
        do_import(user, source)
        account = db.session.scalars(select(MailAccount).where(MailAccount.user_id == user.id)).one()
        assert account.email == "eski.hesap@example.com"
        assert (account.smtp_host, account.smtp_port) == ("smtp.gmail.com", 465)
        assert (account.imap_host, account.imap_port) == ("imap.gmail.com", 993)
        assert account.daily_limit == 40
        assert account.verified_at is None
        assert companies_service.get_prefixes(user.id) == ["info", "ik", "kariyer", "hr", "satis"]

    def test_unlimited_daily_limit_becomes_default(self, user, source):
        connection = sqlite3.connect(source)
        connection.execute("UPDATE settings SET daily_limit = 0")
        connection.commit()
        connection.close()
        summary = do_import(user, source)
        account = db.session.scalars(select(MailAccount).where(MailAccount.user_id == user.id)).one()
        assert account.daily_limit == 50
        assert any("50 ileti/gün" in note for note in summary.notes)


class TestApplications:
    def test_mailed_companies_get_the_outreach_application(self, user, source):
        do_import(user, source)
        acme = company_named(user, "Acme Yazılım")
        application = db.session.scalars(
            select(Application).where(Application.user_id == user.id, Application.company_id == acme.id)
        ).one()
        assert application.channel == ApplicationChannel.COLD_EMAIL
        assert application.title == "Doğrudan başvuru"
        assert application.company_name == "Acme Yazılım"
        assert application.applied_at == datetime(2025, 3, 1, 7, 0, tzinfo=UTC)
        # Outreach kuralı: aynı şirket için ikinci kayıt açılmaz, içe aktarılan kayıt döner.
        assert applications_service.get_or_create_for_outreach(user.id, acme.id).id == application.id
        assert owned_counts(user)["Application"] == 2
        assert {item.application_id for item in acme_messages(user, acme)} == {application.id}

    def test_reply_follows_the_users_rule(self, user, source):
        do_import(user, source)
        acme = company_named(user, "Acme Yazılım")
        application = applications_service.get_or_create_for_outreach(user.id, acme.id)
        rules = applications_service.get_rules(user.id)
        expected = ApplicationStage.SCREENING if rules.reply_moves_to_screening else ApplicationStage.APPLIED
        assert application.stage == expected
        epsilon = db.session.scalars(
            select(Company).where(Company.user_id == user.id, Company.domain == "epsilon.example")
        ).one()
        waiting = applications_service.get_or_create_for_outreach(user.id, epsilon.id)
        assert waiting.stage == ApplicationStage.APPLIED
        assert waiting.stage_changed_at == datetime(2025, 4, 2, 6, 0, tzinfo=UTC)

    def test_timeline_events_carry_original_times(self, user, source):
        do_import(user, source)
        acme = company_named(user, "Acme Yazılım")
        application = applications_service.get_or_create_for_outreach(user.id, acme.id)
        events = db.session.scalars(
            select(ApplicationEvent).where(ApplicationEvent.application_id == application.id)
        ).all()
        by_kind: dict[str, list[ApplicationEvent]] = {}
        for item in events:
            by_kind.setdefault(item.kind, []).append(item)
        assert len(by_kind["created"]) == 1
        assert by_kind["created"][0].occurred_at == datetime(2025, 3, 1, 7, 0, tzinfo=UTC)
        assert sorted(item.occurred_at for item in by_kind["email_sent"]) == [
            datetime(2025, 3, 1, 7, 0, tzinfo=UTC),
            datetime(2025, 3, 1, 7, 5, tzinfo=UTC),
        ]
        # Eski araç yanıtı şirket düzeyinde işaretliyordu: tek yanıt olayı.
        assert [item.occurred_at for item in by_kind["reply_received"]] == [
            datetime(2025, 3, 5, 9, 30, tzinfo=UTC)
        ]

    def test_no_application_for_companies_that_were_never_mailed(self, user, source):
        do_import(user, source)
        for name in ("Beta Lojistik", "Gamma Sağlık"):
            company = company_named(user, name)
            assert (
                db.session.scalar(
                    select(func.count()).select_from(Application).where(Application.company_id == company.id)
                )
                == 0
            )


def acme_messages(user, company: Company) -> list[OutreachMessage]:
    return list(
        db.session.scalars(
            select(OutreachMessage).where(
                OutreachMessage.user_id == user.id, OutreachMessage.company_id == company.id
            )
        )
    )


class TestNothingIsSent:
    def test_no_notification_reminder_task_or_queue(self, app, user, source, uploads, fake_mail):
        result = cli(app, "--db", str(source), "--user", user.email, "--uploads", str(uploads))
        assert result.exit_code == 0, result.output
        counts = owned_counts(user)
        assert counts["Notification"] == 0
        assert counts["Reminder"] == 0
        assert counts["TaskRun"] == 0
        assert counts["Campaign"] == 0
        assert counts["Suppression"] == 0
        assert db.session.scalar(select(func.count()).select_from(TaskRun)) == 0
        statuses = set(
            db.session.scalars(select(OutreachMessage.status).where(OutreachMessage.user_id == user.id))
        )
        assert statuses == {MessageStatus.SENT, MessageStatus.FAILED}
        assert fake_mail.sent == []

    def test_pending_addresses_stay_sendable_but_mailed_ones_are_not_contacted_twice(self, user, source):
        do_import(user, source)
        acme = company_named(user, "Acme Yazılım")
        epsilon = db.session.scalars(
            select(Company).where(Company.user_id == user.id, Company.domain == "epsilon.example")
        ).one()
        gamma = company_named(user, "Gamma Sağlık")
        # Yeni kampanyalar bu şirketleri ve adresleri "daha önce yazılmış" sayar.
        assert campaigns.contacted_company_ids(user.id) == {acme.id, epsilon.id}
        assert campaigns.contacted_emails(user.id) == {
            "info@acme.example",
            "ik@acme.example",
            "kariyer@epsilon.example",
        }
        assert campaigns.replied_company_ids(user.id) == {acme.id}
        # Eski araçta gönderilememiş adres yeniden yazılabilir durumda kalır.
        sendable = {
            item.email_norm for item in db.session.scalars(companies_service.sendable_contacts(user.id))
        }
        assert "jobs@gamma.example" in sendable
        assert gamma.id not in campaigns.contacted_company_ids(user.id)

    def test_running_the_periodic_jobs_afterwards_sends_nothing(self, app, user, source, fake_mail):
        do_import(user, source)
        result = app.test_cli_runner().invoke(args=["tick"])
        assert result.exit_code == 0, result.output
        assert fake_mail.sent == []


class TestIdempotency:
    def test_second_run_creates_nothing(self, user, source, uploads):
        first = do_import(user, source, uploads=uploads)
        before = owned_counts(user)
        stored = sorted(path.name for path in files.user_dir(user.id, "attachments").iterdir())
        second = do_import(user, source, uploads=uploads)
        assert owned_counts(user) == before
        assert second.total_imported == 0
        assert sorted(path.name for path in files.user_dir(user.id, "attachments").iterdir()) == stored
        for kind, (found, imported, present, skipped) in second.counts().items():
            assert imported == 0, kind
            assert found == first.counts()[kind][0], kind
            assert present + skipped == found, kind
        assert second.counts()["messages"] == (4, 0, 4, 0)
        assert second.counts()["applications"] == (2, 0, 2, 0)

    def test_existing_records_of_the_user_are_matched_not_duplicated(self, user, source):
        # Şirket kimlik kuralı: şirket eki ve büyük/küçük harf farkı aynı şirkettir.
        company = factories.make_company(user, "ACME YAZILIM A.Ş.", domain=None, notes="kendi notum")
        factories.make_contact(company, "info@acme.example", name="Var Olan Kişi")
        factories.make_tag(user, "Ajans")
        summary = do_import(user, source)
        counts = summary.counts()
        assert counts["companies"] == (5, 3, 1, 1)
        assert counts["contacts"] == (9, 5, 1, 3)
        assert counts["tags"] == (1, 0, 1, 0)
        db.session.refresh(company)
        assert company.name == "ACME YAZILIM A.Ş."
        assert company.notes == "kendi notum"
        assert sorted(contact.email_norm for contact in company.contacts) == [
            "ik@acme.example",
            "info@acme.example",
        ]
        kept = db.session.scalars(select(Contact).where(Contact.email_norm == "info@acme.example")).one()
        assert kept.name == "Var Olan Kişi"
        assert message_for(user, "info@acme.example").company_id == company.id

    def test_message_sent_by_the_old_tool_after_the_first_import_is_upgraded(self, user, source):
        do_import(user, source)
        assert message_for(user, "jobs@gamma.example").status == MessageStatus.FAILED
        connection = sqlite3.connect(source)
        connection.execute(
            "UPDATE contacts SET status = 'sent', sent_at = '2025-06-01T08:00:00' "
            "WHERE email = 'jobs@gamma.example'"
        )
        connection.commit()
        connection.close()
        before = owned_counts(user)
        summary = do_import(user, source)
        message = message_for(user, "jobs@gamma.example")
        assert message.status == MessageStatus.SENT
        assert message.sent_at == datetime(2025, 6, 1, 5, 0, tzinfo=UTC)
        assert message.last_error is None
        after = owned_counts(user)
        assert after["OutreachMessage"] == before["OutreachMessage"]
        assert after["Application"] == before["Application"] + 1
        assert any("güncellendi" in note for note in summary.notes)

    def test_message_key_is_stable_and_does_not_expose_the_address(self):
        key = legacy_message_key("info@acme.example")
        assert key == legacy_message_key("info@acme.example")
        assert key.startswith(LEGACY_KEY_PREFIX)
        assert "acme" not in key
        assert key != legacy_message_key("ik@acme.example")


class TestDryRun:
    def test_dry_run_writes_nothing_and_prints_the_same_summary(self, app, user, source, uploads):
        before = owned_counts(user)
        result = cli(app, "--db", str(source), "--user", user.email, "--uploads", str(uploads), "--dry-run")
        assert result.exit_code == 0, result.output
        assert "Kuru çalıştırma: hiçbir şey yazılmadı." in result.output
        db.session.expire_all()
        assert owned_counts(user) == before
        assert not files.user_dir(user.id).exists()

        dry = do_import(user, source, uploads=uploads, dry_run=True)
        assert owned_counts(user) == before
        real = do_import(user, source, uploads=uploads)
        assert dry.counts() == real.counts()
        assert owned_counts(user)["Company"] == 4

    def test_commit_is_restored_after_the_run(self, user, source):
        do_import(user, source, dry_run=True)
        assert "commit" not in vars(db.session())
        factories.make_company(user, "Sonradan Eklenen")
        db.session.rollback()
        assert company_named(user, "Sonradan Eklenen") is not None


class TestRejectedInput:
    def test_unknown_user(self, app, user, source):
        result = cli(app, "--db", str(source), "--user", "yok@example.com")
        assert result.exit_code != 0
        assert "kullanıcı yok" in result.output
        assert owned_counts(user)["Company"] == 0

    def test_missing_file(self, app, user, tmp_path):
        result = cli(app, "--db", str(tmp_path / "yok.db"), "--user", user.email)
        assert result.exit_code != 0
        assert "bulunamadı" in result.output

    def test_file_that_is_not_sqlite(self, app, user, tmp_path):
        wrong = tmp_path / "liste.db"
        wrong.write_text("sirket;e-posta\nAcme;info@acme.example\n", encoding="utf-8")
        result = cli(app, "--db", str(wrong), "--user", user.email)
        assert result.exit_code != 0
        assert "SQLite veritabanı değil" in result.output
        assert "Hiçbir şey yazılmadı." in result.output
        assert owned_counts(user)["Company"] == 0

    def test_sqlite_file_with_another_schema(self, app, user, tmp_path):
        wrong = tmp_path / "baska.db"
        connection = sqlite3.connect(wrong)
        connection.execute("CREATE TABLE notes (id INTEGER PRIMARY KEY, body TEXT)")
        connection.execute("CREATE TABLE contacts (id INTEGER PRIMARY KEY, phone TEXT)")
        connection.commit()
        connection.close()
        result = cli(app, "--db", str(wrong), "--user", user.email)
        assert result.exit_code != 0
        assert "eski aracın veritabanı gibi görünmüyor" in result.output
        assert owned_counts(user)["Company"] == 0

    def test_contacts_table_without_expected_columns(self, user, tmp_path):
        wrong = tmp_path / "benzer.db"
        connection = sqlite3.connect(wrong)
        connection.execute("CREATE TABLE settings (id INTEGER PRIMARY KEY)")
        connection.execute("CREATE TABLE contacts (id INTEGER PRIMARY KEY, phone TEXT)")
        connection.commit()
        connection.close()
        with pytest.raises(LegacyImportError):
            do_import(user, wrong)

    def test_the_new_platform_database_is_refused(self, app, user):
        own = Path(app.config["DATA_DIR"]) / "app.db"
        result = cli(app, "--db", str(own), "--user", user.email)
        assert result.exit_code != 0
        assert "platformun" in result.output

    def test_missing_uploads_folder(self, app, user, source, tmp_path):
        result = cli(app, "--db", str(source), "--user", user.email, "--uploads", str(tmp_path / "yok"))
        assert result.exit_code != 0
        assert owned_counts(user)["Company"] == 0


class TestAtomicity:
    def test_error_in_the_middle_writes_nothing(self, app, user, source, uploads, monkeypatch):
        def boom(self) -> None:
            raise RuntimeError("info@acme.example için beklenmeyen hata")

        monkeypatch.setattr(importer_module._Import, "_applications", boom)
        before = owned_counts(user)
        result = cli(app, "--db", str(source), "--user", user.email, "--uploads", str(uploads))
        assert result.exit_code != 0
        assert "hiçbir şey yazılmadı" in result.output
        # Hata iletisi adres içerebilir: --verbose olmadan gösterilmez.
        assert "acme" not in result.output
        db.session.expire_all()
        assert owned_counts(user) == before
        # Diske yazılmış ek dosyası da geri alınır.
        attachments_dir = files.user_dir(user.id, "attachments")
        assert not attachments_dir.exists() or list(attachments_dir.iterdir()) == []
        assert "commit" not in vars(db.session())

    def test_verbose_shows_the_error_detail(self, app, user, source, monkeypatch):
        def boom(self) -> None:
            raise RuntimeError("ayrıntılı hata metni")

        monkeypatch.setattr(importer_module._Import, "_messages", boom)
        result = cli(app, "--db", str(source), "--user", user.email, "--verbose")
        assert result.exit_code != 0
        assert "ayrıntılı hata metni" in result.output

    def test_rollback_inside_a_service_aborts_the_whole_import(self, user, source, monkeypatch):
        original = companies_service.set_prefixes

        def rolls_back(user_id: int, values):
            db.session.rollback()
            return original(user_id, values)

        monkeypatch.setattr(companies_service, "set_prefixes", rolls_back)
        before = owned_counts(user)
        with pytest.raises(LegacyImportError):
            do_import(user, source)
        db.session.expire_all()
        assert owned_counts(user) == before


class TestTenantIsolation:
    def test_other_users_data_is_untouched_and_nothing_lands_in_their_account(
        self, user, other_user, source, uploads
    ):
        # Diğer kullanıcının, eski veriyle aynı kimliği taşıyan kayıtları var.
        theirs = factories.make_company(
            other_user, "Acme Yazılım", domain="acme.example", notes="onların notu"
        )
        their_contact = factories.make_contact(theirs, "info@acme.example", name="Onların Kişisi")
        their_template = factories.make_mail_template(other_user, name="Genel", subject="Onların konusu")
        their_tag = factories.make_tag(other_user, "ajans")
        factories.make_mail_account(other_user, email="eski.hesap@example.com")
        before = owned_counts(other_user)
        snapshot = (theirs.updated_at, their_contact.updated_at, their_template.updated_at)

        summary = do_import(user, source, uploads=uploads)

        assert owned_counts(other_user) == before
        for item in (theirs, their_contact, their_template, their_tag):
            db.session.refresh(item)
        assert (theirs.updated_at, their_contact.updated_at, their_template.updated_at) == snapshot
        assert theirs.notes == "onların notu"
        assert theirs.tags == []
        assert their_template.subject == "Onların konusu"
        assert their_template.attachments == []
        assert their_tag.template_id is None
        assert not files.user_dir(other_user.id).exists()

        # Diğer kullanıcının kayıtları "zaten var" sayılmaz: her şey hedef hesaba yeni yazılır.
        counts = summary.counts()
        assert counts["companies"][2] == 0
        assert counts["contacts"][2] == 0
        assert counts["templates"][2] == 0
        assert counts["mail_account"] == (1, 1, 0, 0)
        mine = company_named(user, "Acme Yazılım")
        assert mine.id != theirs.id
        # Hedef hesaba yazılan hiçbir kayıt diğer kullanıcının kaydına bağlanmaz.
        for message in db.session.scalars(select(OutreachMessage).where(OutreachMessage.user_id == user.id)):
            assert (
                message.company_id is None or db.session.get(Company, message.company_id).user_id == user.id
            )
            assert (
                message.contact_id is None or db.session.get(Contact, message.contact_id).user_id == user.id
            )
            assert message.template_id is None or (
                db.session.get(MailTemplate, message.template_id).user_id == user.id
            )
            assert db.session.get(MailAccount, message.mail_account_id).user_id == user.id
        for tag in db.session.scalars(select(Tag).where(Tag.user_id == user.id)):
            assert db.session.get(MailTemplate, tag.template_id).user_id == user.id
        for contact in db.session.scalars(select(Contact).where(Contact.user_id == user.id)):
            assert contact.company.user_id == user.id
        for application in db.session.scalars(select(Application).where(Application.user_id == user.id)):
            assert db.session.get(Company, application.company_id).user_id == user.id


class TestSecrets:
    def test_password_is_not_imported_and_never_printed(self, app, user, source, uploads):
        result = cli(app, "--db", str(source), "--user", user.email, "--uploads", str(uploads), "--verbose")
        assert result.exit_code == 0, result.output
        assert legacy_db.SECRET_SENTINEL not in result.output
        assert "Parola ve API anahtarları aktarılmadı" in result.output
        assert "iptal edin" in result.output

        account = db.session.scalars(select(MailAccount).where(MailAccount.user_id == user.id)).one()
        assert account.password_enc is None
        assert account.has_password is False
        assert owned_counts(user)["Credential"] == 0

        # İşaret değeri yeni veritabanının hiçbir yerine (WAL dahil) yazılmadı.
        db.session.commit()
        data_dir = Path(app.config["DATA_DIR"])
        needle = legacy_db.SECRET_SENTINEL.encode()
        for path in data_dir.rglob("*"):
            if path.is_file():
                assert needle not in path.read_bytes(), path.name

    def test_reader_never_loads_the_password_column(self, source):
        data = read_legacy_database(source)
        assert data.settings.had_password is True
        assert legacy_db.SECRET_SENTINEL not in repr(data)

    def test_existing_account_keeps_its_own_password(self, user, source):
        factories.make_mail_account(
            user, email="eski.hesap@example.com", password="yeni-parola", daily_limit=15
        )
        summary = do_import(user, source)
        assert summary.counts()["mail_account"] == (1, 0, 1, 0)
        account = db.session.scalars(select(MailAccount).where(MailAccount.user_id == user.id)).one()
        assert account.get_password() == "yeni-parola"
        assert account.daily_limit == 15


class TestOutputPrivacy:
    PRIVATE = ("acme", "beta", "gamma", "epsilon", "gmail", "example", "Acme", "Lojistik", "ozgecmis", "@")

    def test_summary_has_no_addresses_or_names_without_verbose(self, app, user, source, uploads):
        result = cli(app, "--db", str(source), "--user", user.email, "--uploads", str(uploads))
        assert result.exit_code == 0, result.output
        for fragment in self.PRIVATE:
            assert fragment not in result.output, fragment

    def test_verbose_lists_skipped_records(self, user, source):
        summary = do_import(user, source)
        quiet = render(summary)
        loud = render(summary, verbose=True)
        assert "kisi@gmail.com" not in quiet
        assert "kisi@gmail.com" in loud
        assert "bozuk-adres" in loud
        assert "yinelenen adres" in quiet


class TestReadOnlySource:
    def test_source_file_is_unchanged(self, user, source, uploads):
        digest = legacy_db.file_hash(source)
        listing = sorted(path.name for path in source.parent.iterdir())
        stat = source.stat()
        do_import(user, source, uploads=uploads, dry_run=True)
        do_import(user, source, uploads=uploads)
        do_import(user, source, uploads=uploads)
        assert legacy_db.file_hash(source) == digest
        assert source.stat().st_mtime_ns == stat.st_mtime_ns
        # Yan dosya (-journal, -wal, -shm) da oluşmadı.
        assert sorted(path.name for path in source.parent.iterdir()) == listing

    def test_connection_refuses_writes(self, source):
        from app.legacy_import.source import _connect

        connection = _connect(source)
        try:
            with pytest.raises(sqlite3.OperationalError):
                connection.execute("DELETE FROM contacts")
            with pytest.raises(sqlite3.OperationalError):
                connection.execute("CREATE TABLE yeni (id INTEGER)")
        finally:
            connection.close()

    def test_read_only_file_can_be_imported(self, user, source):
        source.chmod(0o444)
        try:
            assert do_import(user, source).counts()["companies"] == (5, 4, 0, 1)
        finally:
            source.chmod(0o644)


class TestOlderSchema:
    @pytest.fixture
    def old_source(self, tmp_path: Path) -> Path:
        folder = tmp_path / "ilk-surum"
        folder.mkdir()
        return legacy_db.build_old(folder / "mailer.db")

    def test_fixture_really_lacks_the_newer_tables_and_columns(self, old_source):
        connection = sqlite3.connect(old_source)
        tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        columns = {row[1] for row in connection.execute("PRAGMA table_info(contacts)")}
        settings = {row[1] for row in connection.execute("PRAGMA table_info(settings)")}
        connection.close()
        assert not {"mail_templates", "tags", "mail_variants"} & tables
        assert not {"enabled", "replied", "replied_at", "website", "priority", "tag_id"} & columns
        assert "daily_limit" not in settings

    def test_old_schema_is_imported_with_defaults(self, user, old_source, uploads):
        digest = legacy_db.file_hash(old_source)
        summary = do_import(user, old_source, uploads=uploads)
        counts = summary.counts()
        assert counts["companies"] == (1, 1, 0, 0)
        assert counts["contacts"] == (2, 2, 0, 0)
        assert counts["messages"] == (1, 1, 0, 0)
        assert counts["pending"] == (1, 0, 0, 1)
        assert counts["templates"] == (1, 1, 0, 0)
        assert counts["attachments"] == (1, 1, 0, 0)
        assert counts["tags"] == (0, 0, 0, 0)
        assert counts["mail_account"] == (1, 1, 0, 0)
        assert legacy_db.file_hash(old_source) == digest

        zeta = company_named(user, "Zeta Mimarlık")
        assert zeta.is_enabled is True
        assert zeta.priority == 0
        assert all(contact.is_enabled for contact in zeta.contacts)
        # Şablonlardan önceki tek konu/metin çifti "Genel" şablon olur; şablonsuz ek ona bağlanır.
        template = db.session.scalars(select(MailTemplate).where(MailTemplate.user_id == user.id)).one()
        assert (template.name, template.subject, template.is_default) == ("Genel", "Eski konu", True)
        assert [item.filename for item in template.attachments] == ["ozgecmis.pdf"]
        message = message_for(user, "info@zeta.example")
        assert message.sent_at == datetime(2024, 11, 20, 12, 45, tzinfo=UTC)
        assert message.subject == "Eski konu"
        account = db.session.scalars(select(MailAccount).where(MailAccount.user_id == user.id)).one()
        assert account.password_enc is None
        assert account.imap_host is None  # Gmail değil: gelen sunucu tahmin edilmez
        assert account.smtp_port == 587
        assert account.daily_limit == 50
        assert any("Eski şema sürümü" in note and "mail_templates" in note for note in summary.notes)

    def test_old_schema_is_idempotent(self, user, old_source, uploads):
        do_import(user, old_source, uploads=uploads)
        before = owned_counts(user)
        second = do_import(user, old_source, uploads=uploads)
        assert second.total_imported == 0
        assert owned_counts(user) == before


class TestCliSurface:
    def test_group_help_lists_the_command(self, app):
        result = app.test_cli_runner().invoke(args=["legacy-import", "--help"])
        assert result.exit_code == 0
        assert "run" in result.output
        assert "henüz yazılmadı" not in result.output

    def test_command_help_documents_the_options(self, app):
        result = cli(app, "--help")
        assert result.exit_code == 0
        for option in ("--db", "--user", "--dry-run", "--uploads", "--verbose", "--timezone"):
            assert option in result.output

    def test_db_and_user_are_required(self, app, user, source):
        assert cli(app, "--user", user.email).exit_code != 0
        assert cli(app, "--db", str(source)).exit_code != 0

    def test_package_never_imports_the_legacy_code(self):
        root = Path(legacy_import.__file__).parent
        for path in root.glob("*.py"):
            text = path.read_text(encoding="utf-8")
            assert "import legacy" not in text.replace("import legacy_", "").replace("app.legacy_import", "")
            assert "smtplib" not in text
            assert "start_task" not in text

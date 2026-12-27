"""Eski veri aktarımının bağımsız incelemesinde bulunan kusurların testleri.

Her sınıf bir kusur ailesini kanıtlar: kaynak dosyanın yanına yan dosya yazılması, bozuk metnin bütün
aktarımı durdurması, saat dilimi, yeniden gönderime yol açabilecek durum eşlemesi, tuhaf veri.
"""

from __future__ import annotations

import sqlite3
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import func, select

from app.core.enums import MessageStatus
from app.extensions import db
from app.legacy_import import ImportOptions, LegacyImportError, run_import
from app.legacy_import.report import render
from app.legacy_import.source import read_legacy_database
from app.models import Application, Company, Contact, MailAccount, OutreachMessage, Tag
from app.modules.companies import service as companies_service
from app.modules.outreach import campaigns
from app.modules.outreach import service as outreach_service
from tests.legacy_import import legacy_db

CONTACT_COLUMNS = "name, email, status, sent_at, enabled, replied, replied_at, website, priority, tag_id"


@pytest.fixture
def source(tmp_path: Path) -> Path:
    folder = tmp_path / "eski"
    folder.mkdir()
    return legacy_db.build_current(folder / "mailer.db")


def do_import(user, source: Path, **options):
    summary = run_import(ImportOptions(db_path=source, user_id=user.id, **options))
    db.session.expire_all()
    return summary


def execute(source: Path, sql: str, *params: object) -> None:
    connection = sqlite3.connect(source)
    try:
        connection.execute(sql, params)
        connection.commit()
    finally:
        connection.close()


def add_rows(source: Path, rows: list[tuple]) -> None:
    connection = sqlite3.connect(source)
    try:
        connection.executemany(
            f"INSERT INTO contacts ({CONTACT_COLUMNS}) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",  # noqa: S608
            rows,
        )
        connection.commit()
    finally:
        connection.close()


def row(name, email, status="pending", sent_at=None, enabled=1, replied=0, replied_at=None, tag_id=None):
    return (name, email, status, sent_at, enabled, replied, replied_at, None, 0, tag_id)


def message_for(user, email: str) -> OutreachMessage:
    return db.session.scalars(
        select(OutreachMessage).where(OutreachMessage.user_id == user.id, OutreachMessage.to_email == email)
    ).one()


def listing(source: Path) -> list[str]:
    return sorted(path.name for path in source.parent.iterdir())


def planned_addresses(user) -> set[str]:
    plan = campaigns.plan_recipients(user.id, campaigns.Selection())
    return {item.contact.email_norm for item in plan.recipients}


class TestSourceIsNeverTouched:
    def test_wal_mode_source_gets_no_side_files(self, user, source):
        # WAL kipindeki bir veritabanını `mode=ro` ile açmak bile yanına `-shm`/`-wal` dosyası yazar.
        connection = sqlite3.connect(source)
        assert connection.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal"
        connection.close()
        before = listing(source)
        assert before == ["mailer.db"]
        digest = legacy_db.file_hash(source)
        mtime = source.stat().st_mtime_ns

        summary = do_import(user, source, dry_run=True)
        assert listing(source) == before
        do_import(user, source)
        assert listing(source) == before
        assert legacy_db.file_hash(source) == digest
        assert source.stat().st_mtime_ns == mtime
        assert summary.counts()["contacts"][0] == 9
        assert db.session.scalar(select(func.count()).select_from(Contact)) == 6

    def test_wal_with_unsaved_changes_is_refused_without_touching_anything(self, user, source):
        # Yazan bir bağlantı açıkken `-wal` dosyasında henüz ana dosyaya işlenmemiş satırlar durur:
        # ana dosyayı tek başına okumak eksik veri aktarırdı, WAL'ı okumak ise yan dosyalara yazardı.
        writer = sqlite3.connect(source)
        try:
            writer.execute("PRAGMA journal_mode=WAL")
            writer.execute("PRAGMA wal_autocheckpoint=0")
            writer.execute(
                "INSERT INTO contacts (name, email, status) VALUES ('Yeni', 'yeni@yeni.example', 'sent')"
            )
            writer.commit()
            wal = source.with_name(source.name + "-wal")
            assert wal.stat().st_size > 0
            sizes = {path.name: path.stat().st_size for path in source.parent.iterdir()}
            digest = legacy_db.file_hash(source)
            with pytest.raises(LegacyImportError) as caught:
                do_import(user, source)
            assert caught.value.code == "legacy_busy"
            assert {path.name: path.stat().st_size for path in source.parent.iterdir()} == sizes
            assert legacy_db.file_hash(source) == digest
        finally:
            writer.close()
        assert db.session.scalar(select(func.count()).select_from(Company)) == 0

    def test_hot_journal_is_refused_with_a_clear_message(self, user, source):
        # Yarım kalmış bir yazmanın `-journal` dosyası: salt-okunur bağlantı geri saramaz.
        journal = source.with_name(source.name + "-journal")
        journal.write_bytes(b"\xd9\xd5\x05\xf9\x20\xa1\x63\xd7" + b"\x00" * 600)
        before = listing(source)
        with pytest.raises(LegacyImportError) as caught:
            do_import(user, source)
        assert caught.value.code == "legacy_busy"
        assert listing(source) == before
        assert journal.stat().st_size == 608

    def test_source_is_not_locked_after_reading(self, source):
        read_legacy_database(source)
        # Okuma bitti: eski araç (ya da başka bir süreç) hemen yazabilmelidir.
        connection = sqlite3.connect(source, timeout=0)
        try:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute("UPDATE contacts SET priority = priority")
            connection.rollback()
        finally:
            connection.close()


class TestBrokenText:
    def test_invalid_utf8_in_one_row_does_not_block_the_import(self, user, source):
        execute(
            source,
            "INSERT INTO contacts (name, email, status) "
            "VALUES (CAST(? AS TEXT), 'info@latin.example', 'sent')",
            "Şirket".encode("cp1254") + b" \xff\xfe A.\xde.",
        )
        summary = do_import(user, source)
        assert summary.counts()["contacts"][0] == 10
        message = message_for(user, "info@latin.example")
        assert message.status == MessageStatus.SENT
        assert message.company is not None
        assert "A." in message.company.name

    def test_blob_values_in_text_columns_are_read_as_text(self, user, source):
        execute(
            source,
            "INSERT INTO contacts (name, email, status) VALUES (?, ?, 'pending')",
            "Blob A.Ş.".encode(),
            b"info@blob.example",
        )
        do_import(user, source)
        contact = db.session.scalars(select(Contact).where(Contact.email_norm == "info@blob.example")).one()
        assert contact.company.name == "Blob A.Ş."

    def test_odd_values_do_not_crash(self, user, source):
        long_name = "Çok Uzun Adlı Şirket " * 30
        add_rows(
            source,
            [
                row(long_name, "info@uzun.example", "sent", "2025-01-01T10:00:00"),
                row("Tuhaf\x00Ad\u200b\t Ltd", "  <IK@Tuhaf.Example>  ", "SENT ", "bozuk-tarih"),
                row(None, "a@b", "sent"),
                row("Sıfır Tarih", "info@sifir.example", "sent", "0001-01-01T00:00:00"),
                row("Gelecek", "info@gelecek.example", "sent", "2999-01-01T00:00:00"),
                row("Durum Yok", "info@durumyok.example", None),
                row("Sayı", "info@sayi.example", "sent", 20250101),
                row("Etiket Yok", "info@etiketyok.example", "pending", tag_id=999),
                row("İKİ ADRES", "a@iki.example; b@iki.example", "sent", "2025-01-01T10:00:00"),
            ],
        )
        execute(source, "UPDATE settings SET smtp_port = 'abc', daily_limit = -5, interval_minutes = 'x'")
        execute(
            source,
            "INSERT INTO mail_templates (name, subject, body, is_general, created_at) VALUES (?, ?, ?, 0, ?)",
            "Uzun " * 40,
            "Konu " * 100,
            "Metin",
            "tarih değil",
        )
        execute(
            source,
            "INSERT INTO tags (name, template_id, created_at) VALUES (?, 777, '')",
            "çok uzun etiket adı " * 10,
        )
        summary = do_import(user, source)
        again = do_import(user, source)
        assert again.total_imported == 0, again.counts()
        assert summary.counts()["contacts"][0] == 18
        assert message_for(user, "ik@tuhaf.example").status == MessageStatus.SENT
        company = db.session.scalars(select(Company).where(Company.domain == "uzun.example")).one()
        assert len(company.name) <= 200

    def test_duplicate_tag_and_template_names_after_normalisation(self, user, source):
        execute(
            source,
            "INSERT INTO mail_templates (name, subject, body, is_general, created_at) "
            "VALUES ('  Ajans   2 ', 'K', 'M', 0, '2025-01-01T00:00:00')",
        )
        execute(
            source,
            "INSERT INTO mail_templates (name, subject, body, is_general, created_at) "
            "VALUES ('Ajans 2', 'K2', 'M2', 0, '2025-01-01T00:00:00')",
        )
        execute(source, "INSERT INTO tags (name, template_id, created_at) VALUES ('AJANS ', 1, '2025-01-01')")
        do_import(user, source)
        assert do_import(user, source).total_imported == 0
        assert db.session.scalar(select(func.count()).select_from(Tag).where(Tag.user_id == user.id)) >= 1


class TestTimestamps:
    def test_gmail_marked_rows_carry_their_own_offset(self, user, source):
        # "Gmail'den işaretle" akışı tarihi saat dilimli (`+03:00`) yazar; `--timezone` bunu değiştirmez.
        add_rows(
            source,
            [
                row("Gmail A", "info@gmaila.example", "sent", "2025-06-01T10:00:00+03:00", 1, 1,
                    "2025-06-02T08:15:00-05:00"),
                row("Gmail B", "info@gmailb.example", "sent", "2025-06-01 10:00:00"),
            ],
        )  # fmt: skip
        do_import(user, source, timezone="UTC")
        aware = message_for(user, "info@gmaila.example")
        assert aware.sent_at == datetime(2025, 6, 1, 7, 0, tzinfo=UTC)
        assert aware.replied_at == datetime(2025, 6, 2, 13, 15, tzinfo=UTC)
        assert message_for(user, "info@gmailb.example").sent_at == datetime(2025, 6, 1, 10, 0, tzinfo=UTC)

    def test_output_states_the_assumed_timezone_of_naive_timestamps(self, user, source):
        # Eski araç `datetime.now()` yazıyordu: Docker'da (TZ tanımsız) bu UTC'dir, kullanıcının dilimi
        # değil. Varsayım sessiz kalmamalı; çıktı hangi dilimin kullanıldığını ve seçeneği söylemeli.
        text = render(do_import(user, source, dry_run=True))
        assert "Europe/Istanbul" in text
        assert "--timezone UTC" in text
        text = render(do_import(user, source, dry_run=True, timezone="UTC"))
        assert "--timezone UTC" not in text

    def test_future_timestamp_is_clamped_to_the_import_time(self, user, source, frozen_time):
        add_rows(
            source,
            [
                row(
                    "Gelecek",
                    "info@gelecek.example",
                    "sent",
                    "2099-01-01T00:00:00",
                    1,
                    1,
                    "2099-02-01T00:00:00",
                )
            ],
        )
        do_import(user, source)
        message = message_for(user, "info@gelecek.example")
        assert message.sent_at == frozen_time.now
        assert message.replied_at == frozen_time.now

    def test_reply_is_never_dated_before_the_send(self, user, source):
        add_rows(
            source,
            [row("Ters", "info@ters.example", "sent", "2025-06-10T10:00:00", 1, 1, "2025-06-01T10:00:00")],
        )
        do_import(user, source)
        message = message_for(user, "info@ters.example")
        assert message.replied_at is not None
        assert message.replied_at >= message.sent_at

    def test_undated_sent_rows_do_not_use_todays_quota(self, user, source, frozen_time):
        add_rows(source, [row(f"Tarihsiz {i}", f"info@tarihsiz{i}.example", "sent") for i in range(5)])
        do_import(user, source)
        account = db.session.scalars(select(MailAccount).where(MailAccount.user_id == user.id)).one()
        assert outreach_service.sent_today(user.id, account.id) == 0
        # Geçmiş yine de korunur: adres "daha önce yazılmış" sayılır.
        assert "info@tarihsiz0.example" in campaigns.contacted_emails(user.id)

    def test_rows_really_sent_today_do_use_todays_quota(self, user, source, frozen_time):
        add_rows(source, [row("Bugün", "info@bugun.example", "sent", "2026-01-15T11:30:00")])
        do_import(user, source)
        account = db.session.scalars(select(MailAccount).where(MailAccount.user_id == user.id)).one()
        assert outreach_service.sent_today(user.id, account.id) == 1


class TestNobodyIsMailedTwice:
    def test_campaign_plan_after_import_contains_only_never_mailed_enabled_addresses(self, user, source):
        add_rows(
            source,
            [
                # Şirketin bir adresine yazılmış, diğeri bekliyor: şirket "yazılmış"tır.
                row("Kısmi", "info@kismi.example", "sent", "2025-05-01T10:00:00"),
                row("Kısmi", "ik@kismi.example", "pending"),
                # Hiç yazılmamış, açık.
                row("Taze", "info@taze.example", "pending"),
                # Adı olmayan ücretsiz posta adresi: kişi aktarılmaz ama gönderim geçmişi kalmalı.
                row("", "biri@gmail.com", "sent", "2025-05-01T10:00:00"),
            ],
        )
        do_import(user, source)
        assert planned_addresses(user) == {"jobs@gamma.example", "info@taze.example"}

    def test_skipped_free_mail_address_stays_blocked_when_added_later(self, user, source):
        add_rows(source, [row("", "biri@gmail.com", "sent", "2025-05-01T10:00:00")])
        do_import(user, source)
        assert message_for(user, "biri@gmail.com").status == MessageStatus.SENT
        company = companies_service.find_or_create_company(user.id, "Sonradan", None)
        companies_service.add_contact(user.id, company.id, "Biri@Gmail.com")
        assert "biri@gmail.com" not in planned_addresses(user)

    def test_sent_duplicate_wins_over_a_pending_duplicate_whatever_the_order(self, user, source):
        add_rows(
            source,
            [
                row("Çift", "info@cift.example", "pending"),
                row("Çift", " INFO@cift.example", "failed"),
                row("Çift", "Info@Cift.Example", "sent", "2025-05-01T10:00:00"),
            ],
        )
        do_import(user, source)
        assert message_for(user, "info@cift.example").status == MessageStatus.SENT
        assert "info@cift.example" not in planned_addresses(user)

    def test_reply_on_a_duplicate_row_is_not_lost(self, user, source):
        # Yanıt eski araçta şirket düzeyindedir; seçilen satırda işaret yoksa da yinelenen satırdaki sayılır.
        add_rows(
            source,
            [
                row("Yankı", "info@yanki.example", "sent", "2025-05-01T10:00:00"),
                row(
                    "Yankı", "INFO@yanki.example", "sent", "2025-05-01T10:00:00", 1, 1, "2025-05-03T09:00:00"
                ),
            ],
        )
        do_import(user, source)
        message = message_for(user, "info@yanki.example")
        assert message.replied_at == datetime(2025, 5, 3, 6, 0, tzinfo=UTC)
        assert message.company_id in campaigns.replied_company_ids(user.id)

    def test_company_reply_mark_without_a_sent_row_keeps_the_company_out_of_campaigns(self, user, source):
        # Gönderilmiş satır sonradan silinmiş, şirketin kalan satırlarında yanıt işareti durmuş olabilir:
        # yanıt vermiş şirkete yeni kampanya kendiliğinden yazmamalı.
        add_rows(
            source,
            [
                row("Yanıtlı", "info@yanitli.example", "pending", None, 1, 1, "2025-05-03T09:00:00"),
                row("Yanıtlı", "ik@yanitli.example", "failed", None, 1, 1, "2025-05-03T09:00:00"),
            ],
        )
        summary = do_import(user, source)
        company = db.session.scalars(select(Company).where(Company.name == "Yanıtlı")).one()
        assert company.id in campaigns.replied_company_ids(user.id)
        assert not planned_addresses(user) & {"info@yanitli.example", "ik@yanitli.example"}
        # Hiçbir ileti sıraya girmedi ve gönderilmiş sayılmadı.
        statuses = set(db.session.scalars(select(OutreachMessage.status)))
        assert statuses <= {MessageStatus.SENT, MessageStatus.FAILED}
        assert company.id not in campaigns.contacted_company_ids(user.id)
        assert do_import(user, source).total_imported == 0
        assert summary.counts()["replies"][1] >= 1

    def test_reply_mark_on_pending_only_company_becomes_an_unsendable_marker(
        self, app, user, source, fake_mail
    ):
        add_rows(
            source,
            [
                row("İşaretli", "info@isaretli.example", "pending", None, 1, 1, "2025-05-03T09:00:00+03:00"),
                row("İşaretli", "ik@isaretli.example", "pending", None, 1, 1, None),
            ],
        )
        summary = do_import(user, source)
        marker = message_for(user, "info@isaretli.example")
        assert marker.status == MessageStatus.SKIPPED
        assert marker.campaign_id is None
        assert marker.sent_at is None
        assert marker.replied_at == datetime(2025, 5, 3, 6, 0, tzinfo=UTC)
        assert marker.company_id in campaigns.replied_company_ids(user.id)
        assert not planned_addresses(user) & {"info@isaretli.example", "ik@isaretli.example"}
        # İşaret kaydı gönderilemez, yeniden sıraya alınamaz; başvuru da açmaz.
        assert campaigns.requeue_messages(user.id, [marker.id]) == 0
        assert app.test_cli_runner().invoke(args=["tick"]).exit_code == 0
        assert fake_mail.sent == []
        assert (
            db.session.scalar(
                select(func.count())
                .select_from(Application)
                .where(Application.company_id == marker.company_id)
            )
            == 0
        )
        assert "yanıt işareti" in render(summary)
        again = do_import(user, source)
        assert again.total_imported == 0
        assert (
            db.session.scalar(
                select(func.count()).select_from(OutreachMessage).where(OutreachMessage.status == "skipped")
            )
            == 1
        )
        # Eski araç sonradan bu adrese gönderdiyse işaret kaydı "gönderildi"ye yükselir.
        execute(
            source,
            "UPDATE contacts SET status = 'sent', sent_at = '2025-06-01T10:00:00' "
            "WHERE email = 'info@isaretli.example'",
        )
        do_import(user, source)
        upgraded = message_for(user, "info@isaretli.example")
        assert upgraded.status == MessageStatus.SENT
        assert upgraded.sent_at == datetime(2025, 6, 1, 7, 0, tzinfo=UTC)

    def test_disabled_rows_stay_out_when_the_company_already_exists(self, user, source):
        existing = companies_service.find_or_create_company(user.id, "Beta Lojistik", "beta.example")
        do_import(user, source)
        assert db.session.get(Company, existing.id).is_enabled is True
        assert not planned_addresses(user) & {"hr@beta.example", "info@beta.example"}

    def test_two_old_names_sharing_a_domain_do_not_reopen_a_mailed_company(self, user, source):
        add_rows(
            source,
            [
                row("Holding A", "info@holding.example", "sent", "2025-05-01T10:00:00"),
                row("Holding B", "ik@holding.example", "pending"),
            ],
        )
        do_import(user, source)
        assert "ik@holding.example" not in planned_addresses(user)

    def test_failed_history_rows_cannot_be_requeued(self, user, source):
        do_import(user, source)
        failed = message_for(user, "jobs@gamma.example")
        assert campaigns.requeue_messages(user.id, [failed.id]) == 0
        assert message_for(user, "jobs@gamma.example").status == MessageStatus.FAILED


class TestScale:
    def test_many_rows_import_in_reasonable_time_and_stay_idempotent(self, user, source):
        rows = []
        for index in range(1500):
            status = ("sent", "pending", "failed")[index % 3]
            stamp = "2025-05-01T10:00:00" if status == "sent" else None
            rows.append(row(f"Şirket {index // 2}", f"k{index}@sirket{index // 2}.example", status, stamp))
        add_rows(source, rows)
        started = time.monotonic()
        summary = do_import(user, source)
        elapsed = time.monotonic() - started
        assert summary.counts()["contacts"][1] == 1506
        assert elapsed < 60, elapsed
        assert db.session.scalar(select(func.count()).select_from(Application)) == 502
        assert do_import(user, source).total_imported == 0

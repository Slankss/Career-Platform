"""Yanıt takibi: eşleştirme, otomatik yanıt, geri dönen ileti, olaylar ve Gönderilenler taraması."""

from __future__ import annotations

from datetime import timedelta

import pytest

from app.core import events
from app.core.enums import MessageStatus
from app.core.errors import DomainError
from app.extensions import db
from app.integrations import mail
from app.models.outreach import OutreachMessage
from app.modules.outreach import campaigns, replies, sender, service
from tests import factories
from tests.modules.outreach.helpers import World, make_campaign, make_world, messages


@pytest.fixture
def sent_world(user, fake_mail, frozen_time) -> World:
    """Üç şirkete ileti gitmiş, yanıt bekleyen dünya."""
    world = make_world(user, 3)
    make_campaign(world)
    sender.run_due()
    frozen_time.tick(timedelta(hours=2))
    return world


def _sent(user) -> list[OutreachMessage]:
    db.session.expire_all()
    return list(
        db.session.scalars(
            db.select(OutreachMessage).where(OutreachMessage.user_id == user.id).order_by(OutreachMessage.id)
        )
    )


@pytest.fixture
def reply_events():
    seen: list[dict] = []

    def on_reply(_sender, **payload):
        seen.append(payload)

    events.subscribe(events.outreach_reply_received, on_reply)
    yield seen
    events.outreach_reply_received.disconnect(on_reply)


class TestClassification:
    @pytest.mark.parametrize(
        ("from_email", "subject", "headers", "expected"),
        [
            ("mailer-daemon@googlemail.com", "Delivery Status Notification (Failure)", {}, True),
            ("postmaster@kurum.example", "Bilgi", {}, True),
            ("destek@kurum.example", "İletiniz teslim edilemedi", {}, True),
            ("x@kurum.example", "Undeliverable: başvuru", {}, True),
            ("x@kurum.example", "Bilgi", {"X-Failed-Recipients": "a@b.example"}, True),
            (
                "x@kurum.example",
                "Bilgi",
                {"content-type": "multipart/report; report-type=delivery-status"},
                True,
            ),
            ("ik@kurum.example", "Ynt: başvurunuz", {}, False),
        ],
    )
    def test_is_bounce(self, from_email, subject, headers, expected):
        inbound = mail.InboundMail(uid="1", from_email=from_email, subject=subject, headers=headers)
        assert replies.is_bounce(inbound) is expected

    @pytest.mark.parametrize(
        ("from_email", "subject", "headers", "expected"),
        [
            ("ik@kurum.example", "Otomatik yanıt: İzindeyim", {}, True),
            ("ik@kurum.example", "Automatic reply: out of office", {}, True),
            ("ik@kurum.example", "Ofis dışında", {}, True),
            ("ik@kurum.example", "Bilgi", {"Auto-Submitted": "auto-replied"}, True),
            ("ik@kurum.example", "Bilgi", {"auto-submitted": "no"}, False),
            ("ik@kurum.example", "Bilgi", {"Precedence": "bulk"}, True),
            ("ik@kurum.example", "Bilgi", {"X-Autoreply": "yes"}, True),
            ("no-reply@kurum.example", "Başvurunuz alındı", {}, True),
            ("ik@kurum.example", "Ynt: başvurunuz hakkında", {}, False),
            ("ik@kurum.example", "Yıllık izin planınızı konuşalım mı", {}, False),
        ],
    )
    def test_is_auto_reply(self, from_email, subject, headers, expected):
        inbound = mail.InboundMail(uid="1", from_email=from_email, subject=subject, headers=headers)
        assert replies.is_auto_reply(inbound) is expected


class TestMatching:
    def test_reply_from_same_address(self, user, sent_world, fake_mail, reply_events, frozen_time):
        fake_mail.add_reply("IK@Sirket1.example", "Ynt: Şirket 1 için başvuru")
        result = replies.check_account(user.id, sent_world.account.id)
        assert (result.scanned, result.replies) == (1, 1)
        first, second, _third = _sent(user)
        assert first.replied_at == frozen_time.now
        assert first.reply_from == "ik@sirket1.example"
        assert first.reply_subject == "Ynt: Şirket 1 için başvuru"
        assert first.display_status == "replied"
        assert second.replied_at is None
        assert reply_events == [
            {
                "user_id": user.id,
                "message_id": first.id,
                "company_id": sent_world.companies[0].id,
                "reply_at": frozen_time.now,
                "from_email": "ik@sirket1.example",
                "subject": "Ynt: Şirket 1 için başvuru",
            }
        ]

    def test_reply_in_thread_from_unrelated_address(self, user, sent_world, fake_mail):
        second = _sent(user)[1]
        fake_mail.add_reply("zeynep.kaya@gmail.com", "Ynt", in_reply_to=second.smtp_message_id)
        fake_mail.add_reply("ali@outlook.com", "Ynt", references=("<x@y>", _sent(user)[2].smtp_message_id))
        assert replies.check_account(user.id, sent_world.account.id).replies == 2
        first, second, third = _sent(user)
        assert first.replied_at is None
        assert second.reply_from == "zeynep.kaya@gmail.com"
        assert third.reply_from == "ali@outlook.com"

    def test_reply_from_colleague_on_company_domain(self, user, sent_world, fake_mail):
        fake_mail.add_reply("mudur@kariyer.sirket2.example", "Başvurunuz hakkında")
        assert replies.check_account(user.id, sent_world.account.id).replies == 1
        assert _sent(user)[1].reply_from == "mudur@kariyer.sirket2.example"

    def test_domain_shared_by_two_companies_is_not_guessed(self, user, fake_mail, frozen_time):
        world = make_world(user, 1)
        sibling = factories.make_company(user, "Kardeş kurum", domain="kardes.example")
        factories.make_contact(sibling, "ik@ortak.example")
        factories.make_contact(world.companies[0], "bilgi@ortak.example")
        make_campaign(world)
        sender.run_due()
        frozen_time.tick(3600)
        fake_mail.add_reply("baskasi@ortak.example", "Merhaba", from_name="Şirket 1")
        assert replies.check_account(user.id, world.account.id).replies == 0

    def test_free_mail_domain_never_matches_by_domain(self, user, fake_mail, frozen_time):
        world = make_world(user, 0)
        company = factories.make_company(user, "Küçük Büro", domain=None)
        factories.make_contact(company, "kucukburo@gmail.com")
        make_campaign(world)
        sender.run_due()
        frozen_time.tick(3600)
        fake_mail.add_reply("bambaska@gmail.com", "Selam")
        assert replies.check_account(user.id, world.account.id).replies == 0
        fake_mail.add_reply("kucukburo@gmail.com", "Ynt")
        assert replies.check_account(user.id, world.account.id).replies == 1

    def test_turkish_company_name_in_sender_name(self, user, fake_mail, frozen_time):
        world = make_world(user, 0)
        company = factories.make_company(user, "Çağdaş Işık Lojistik A.Ş.", domain="cagdasisik.example")
        factories.make_contact(company, "ik@cagdasisik.example")
        make_campaign(world)
        sender.run_due()
        frozen_time.tick(3600)
        fake_mail.add_reply(
            "ayse.k@gmail.com", "Görüşme", from_name="ÇAĞDAŞ IŞIK LOJİSTİK - İnsan Kaynakları"
        )
        assert replies.check_account(user.id, world.account.id).replies == 1

    def test_short_or_ambiguous_names_are_not_matched(self, user, fake_mail, frozen_time):
        world = make_world(user, 0)
        for name, domain in (
            ("Abc", "abc.example"),
            ("Yıldız Yapı", "y1.example"),
            ("Yıldız Yapı", "y2.example"),
        ):
            company = factories.make_company(user, name, domain=domain, name_norm=None)
            factories.make_contact(company, f"ik@{domain}")
        make_campaign(world)
        sender.run_due()
        frozen_time.tick(3600)
        fake_mail.add_reply("biri@gmail.com", "Selam", from_name="Abc")
        fake_mail.add_reply("diger@gmail.com", "Selam", from_name="Yıldız Yapı")
        fake_mail.add_reply("ucuncu@gmail.com", "Yapı malzemeleri kampanyası", from_name="Yapı Market")
        assert replies.check_account(user.id, world.account.id).replies == 0

    def test_mail_older_than_our_message_is_not_a_reply(self, user, sent_world, fake_mail, frozen_time):
        fake_mail.add_reply("ik@sirket1.example", "Eski bülten", date=frozen_time.now - timedelta(days=3))
        result = replies.check_account(user.id, sent_world.account.id)
        assert result.replies == 0

    def test_own_messages_are_ignored(self, user, sent_world, fake_mail):
        fake_mail.add_reply(
            sent_world.account.email, "Kendime not", in_reply_to=_sent(user)[0].smtp_message_id
        )
        assert replies.check_account(user.id, sent_world.account.id).replies == 0

    def test_second_scan_does_not_count_twice(self, user, sent_world, fake_mail, reply_events, frozen_time):
        fake_mail.add_reply("ik@sirket1.example", "Ynt")
        replies.check_account(user.id, sent_world.account.id)
        db.session.refresh(sent_world.account)
        assert sent_world.account.reply_checked_at == frozen_time.now
        frozen_time.tick(600)
        fake_mail.add_reply("ik@sirket1.example", "Ynt: ek bilgi")
        assert replies.check_account(user.id, sent_world.account.id).replies == 0
        assert len(reply_events) == 1
        assert _sent(user)[0].reply_subject == "Ynt"

    def test_other_users_messages_are_never_touched(self, user, other_user, fake_mail, frozen_time):
        mine = make_world(user, 1)
        theirs = make_world(other_user, 1)
        make_campaign(mine)
        make_campaign(theirs)
        sender.run_due()
        frozen_time.tick(3600)
        # İki kullanıcı da aynı adrese yazdı; yanıt yalnız taranan hesabın sahibine işlenir.
        fake_mail.add_reply("ik@sirket1.example", "Ynt")
        replies.check_account(user.id, mine.account.id)
        assert _sent(user)[0].replied_at is not None
        assert _sent(other_user)[0].replied_at is None
        with pytest.raises(Exception, match="404"):
            replies.check_account(user.id, theirs.account.id)


class TestAutoReplyAndBounce:
    def test_auto_reply_is_recorded_but_not_a_reply(self, user, sent_world, fake_mail, reply_events):
        fake_mail.add_reply(
            "ik@sirket1.example", "Otomatik yanıt: İzindeyim", headers={"Auto-Submitted": "auto-replied"}
        )
        result = replies.check_account(user.id, sent_world.account.id)
        assert (result.replies, result.auto_replies) == (0, 1)
        first = _sent(user)[0]
        assert first.auto_reply_at is not None
        assert first.replied_at is None
        assert reply_events == []
        # Sonradan gelen gerçek yanıt yine sayılır.
        fake_mail.add_reply("ik@sirket1.example", "Ynt: başvurunuz")
        assert replies.check_account(user.id, sent_world.account.id).replies == 1

    def test_bounce_marks_message_failed_and_suggests_suppression(self, user, sent_world, fake_mail):
        lines: list[tuple[str, str]] = []
        fake_mail.add_reply(
            "mailer-daemon@googlemail.com",
            "Delivery Status Notification (Failure)",
            body_text="Address not found: ik@sirket2.example could not be delivered.",
        )
        result = replies.check_account(
            user.id, sent_world.account.id, log=lambda m, lv: lines.append((m, lv))
        )
        assert (result.bounces, result.replies) == (1, 0)
        second = _sent(user)[1]
        assert second.status == MessageStatus.FAILED
        assert second.error_kind == service.ERROR_BOUNCE
        assert "geri döndü" in second.last_error
        assert any("gönderilmeyecekler listesine" in text and level == "warn" for text, level in lines)
        # Geri dönen ileti yine de o günün kotasından düşmüştür.
        assert second.sent_at is not None
        assert service.sent_today(user.id, sent_world.account.id) == 3
        counts = campaigns.message_filter_counts(user.id)
        assert counts["bounce"] == 1
        assert campaigns.suppress_message_addresses(user.id, [second.id], "Geri döndü") == 1
        assert service.is_suppressed(user.id, "ik@sirket2.example")

    def test_bounce_by_thread_reference(self, user, sent_world, fake_mail):
        third = _sent(user)[2]
        fake_mail.add_reply("postmaster@sirket3.example", "Undeliverable", in_reply_to=third.smtp_message_id)
        assert replies.check_account(user.id, sent_world.account.id).bounces == 1
        assert _sent(user)[2].error_kind == service.ERROR_BOUNCE

    def test_bounce_naming_unknown_address_changes_nothing(self, user, sent_world, fake_mail):
        fake_mail.add_reply("mailer-daemon@x.example", "Undeliverable", body_text="hic@yazmadim.example")
        assert replies.check_account(user.id, sent_world.account.id).bounces == 0
        assert {str(m.status) for m in _sent(user)} == {"sent"}


class TestCheckUserAndAll:
    def test_check_user_requires_account(self, user):
        with pytest.raises(DomainError) as error:
            replies.check_user(user.id)
        assert error.value.code == "account_missing"

    def test_mailbox_error_is_reported_per_account(self, user, sent_world, fake_mail):
        fake_mail.connection_error = mail.MailAuthError("reddedildi")
        with pytest.raises(DomainError) as error:
            replies.check_user(user.id)
        assert "girişi reddedildi" in error.value.message

    def test_account_without_sent_mail_is_skipped_quietly(self, user, fake_mail):
        world = make_world(user, 1)
        lines: list[str] = []
        result = replies.check_user(user.id, log=lambda message, _level: lines.append(message))
        assert result.scanned == 0
        assert any("yanıt beklenen ileti yok" in line for line in lines)
        assert world.account.reply_checked_at is None

    def test_periodic_job_scans_all_users(self, user, other_user, fake_mail, frozen_time):
        mine = make_world(user, 1)
        theirs = make_world(other_user, 2)
        make_campaign(mine)
        make_campaign(theirs)
        sender.run_due()
        frozen_time.tick(3600)
        fake_mail.add_reply("ik@sirket2.example", "Ynt")
        totals = replies.check_all()
        assert totals == {"accounts": 2, "replies": 1, "errors": 0}
        assert _sent(other_user)[1].replied_at is not None
        assert _sent(user)[0].replied_at is None

    def test_periodic_job_survives_one_failing_account(self, user, sent_world, fake_mail):
        fake_mail.connection_error = mail.MailTemporaryError("zaman aşımı")
        assert replies.check_all() == {"accounts": 0, "replies": 0, "errors": 1}

    def test_manual_mark_emits_event_once(self, user, sent_world, reply_events):
        first = _sent(user)[0]
        replies.mark_replied(user.id, first.id)
        replies.mark_replied(user.id, first.id)
        assert len(reply_events) == 1
        assert reply_events[0]["from_email"] == "ik@sirket1.example"
        assert replies.mark_many_replied(user.id, [m.id for m in _sent(user)]) == 2
        replies.unmark_replied(user.id, first.id)
        assert _sent(user)[0].replied_at is None

    def test_only_sent_messages_can_be_marked(self, user, fake_mail):
        world = make_world(user, 1)
        campaign = make_campaign(world, start=False)
        with pytest.raises(DomainError):
            replies.mark_replied(user.id, messages(campaign)[0].id)


class _StubMailbox:
    """Gerçek IMAP okuyucunun arayüzünü taklit eder (alan adı terimleri, Gönderilenler klasörü)."""

    supports_from_terms = True

    def __init__(self, inbox=(), sent=()):
        self.inbox = list(inbox)
        self.sent = list(sent)
        self.truncated = False
        self.calls: list[dict] = []
        self.closed = False

    def search(self, *, since=None, from_addresses=None, query=None, limit=500):
        self.calls.append({"from": list(from_addresses or []), "limit": limit})
        if not from_addresses:
            return list(self.inbox)
        return [item for item in self.inbox if any(term in item.from_email for term in from_addresses)]

    def search_sent(self, *, since=None, limit=2000):
        return list(self.sent)

    def close(self):
        self.closed = True


class TestRealMailboxShape:
    def test_searches_by_company_domain_and_bounce_senders(self, user, sent_world, monkeypatch, frozen_time):
        box = _StubMailbox(
            inbox=[
                mail.InboundMail(
                    uid="7", from_email="ik@sirket1.example", subject="Ynt", date=frozen_time.now
                ),
                mail.InboundMail(
                    uid="8", from_email="bulten@haber.example", subject="Bülten", date=frozen_time.now
                ),
            ]
        )
        monkeypatch.setattr(mail, "get_mailbox", lambda _account: box)
        result = replies.check_account(user.id, sent_world.account.id)
        assert result.replies == 1
        assert box.closed
        assert sorted(box.calls[0]["from"]) == ["sirket1.example", "sirket2.example", "sirket3.example"]
        assert box.calls[1]["from"] == ["mailer-daemon", "postmaster"]

    def test_truncated_search_is_retried_then_reported(self, user, sent_world, monkeypatch):
        box = _StubMailbox()
        box.truncated = True
        monkeypatch.setattr(mail, "get_mailbox", lambda _account: box)
        lines: list[str] = []
        result = replies.check_account(user.id, sent_world.account.id, log=lambda m, _l: lines.append(m))
        assert result.truncated is True
        assert [call["limit"] for call in box.calls[:3]] == list(replies.SEARCH_LIMITS)
        assert any("daha eski yanıtlar atlanmış olabilir" in line for line in lines)


class TestScanSent:
    def test_marks_previously_contacted_companies(self, user, fake_mail, monkeypatch, frozen_time):
        world = make_world(user, 3)
        earlier = frozen_time.now - timedelta(days=40)
        box = _StubMailbox(
            sent=[
                mail.InboundMail(
                    uid="1",
                    from_email=world.account.email,
                    subject="Tanışma",
                    to_emails=("IK@sirket1.example", world.account.email),
                    date=earlier,
                    message_id="<eski-1@example.com>",
                ),
                mail.InboundMail(
                    uid="2",
                    from_email=world.account.email,
                    to_emails=("mudur@sirket2.example",),
                    date=earlier,
                ),
                mail.InboundMail(
                    uid="3",
                    from_email=world.account.email,
                    to_emails=("biri@bilinmeyen.example",),
                    date=earlier,
                ),
            ]
        )
        monkeypatch.setattr(mail, "get_mailbox", lambda _account: box)
        result = replies.scan_sent(user.id, world.account.id)
        assert (result.scanned, result.marked, result.supported) == (3, 2, True)
        rows = _sent(user)
        assert [(row.to_email, row.source, str(row.status)) for row in rows] == [
            ("ik@sirket1.example", "mailbox", "sent"),
            ("mudur@sirket2.example", "mailbox", "sent"),
        ]
        assert rows[0].contact_id == world.contacts[0].id
        assert rows[1].company_id == world.companies[1].id
        assert rows[0].sent_at == earlier
        # Yeni kampanya bu şirketlere ikinci kez yazmaz.
        plan = campaigns.plan_recipients(user.id, campaigns.Selection())
        assert [item.contact.email for item in plan.recipients] == ["ik@sirket3.example"]
        assert plan.excluded == {"already_contacted": 2}
        # İkinci tarama aynı kayıtları yeniden eklemez.
        assert replies.scan_sent(user.id, world.account.id).marked == 0
        # Yanlış eşleşme elle geri alınabilir.
        assert campaigns.delete_mailbox_records(user.id, [rows[1].id]) == 1

    def test_confirms_unknown_outcome_found_in_sent_folder(self, user, fake_mail, monkeypatch):
        world = make_world(user, 1)
        campaign = make_campaign(world)
        fake_mail.fail_next(RuntimeError("bağlantı koptu"))
        sender.run_due()
        waiting = messages(campaign)[0]
        assert waiting.error_kind == service.ERROR_UNKNOWN
        box = _StubMailbox(
            sent=[
                mail.InboundMail(
                    uid="1",
                    from_email=world.account.email,
                    to_emails=(waiting.to_email,),
                    message_id=waiting.smtp_message_id,
                )
            ]
        )
        monkeypatch.setattr(mail, "get_mailbox", lambda _account: box)
        result = replies.scan_sent(user.id, world.account.id)
        assert result.confirmed == 1
        assert messages(campaign)[0].status == MessageStatus.SENT

    def test_reader_without_sent_folder_reports_unsupported(self, user, fake_mail, monkeypatch):
        class InboxOnly:
            """Gönderilenler klasörünü okuyamayan okuyucu (`search_sent` yok)."""

            def close(self) -> None:
                return None

        world = make_world(user, 1)
        monkeypatch.setattr(mail, "get_mailbox", lambda _account: InboxOnly())
        result = replies.scan_sent(user.id, world.account.id)
        assert result.supported is False
        assert _sent(user) == []

    def test_fake_backend_scans_its_sent_folder(self, user, fake_mail):
        """Monkeypatch yok: sahte posta kutusunun kendi Gönderilenler klasörü okunur."""
        world = make_world(user, 2)
        fake_mail.add_sent(world.contacts[0].email, "Eski yazışma", message_id="<eski-1@posta.example>")
        fake_mail.add_sent("biri@baska-kurum.example", "İlgisiz")
        result = replies.scan_sent(user.id, world.account.id)
        assert result.supported is True
        assert result.scanned == 2
        rows = _sent(user)
        assert [(row.to_email, row.source, row.company_id) for row in rows] == [
            (world.contacts[0].email, "mailbox", world.companies[0].id)
        ]
        # Kayıt artık "daha önce yazılmış" sayılır: yeni kampanya bu şirketi dışarıda bırakır.
        plan = campaigns.plan_recipients(user.id, campaigns.Selection())
        assert [item.company.id for item in plan.recipients] == [world.companies[1].id]
        assert plan.excluded.get("already_contacted") == 1

    def test_foreign_account_is_rejected(self, user, other_user, fake_mail):
        theirs = make_world(other_user, 1)
        with pytest.raises(Exception, match="404"):
            replies.scan_sent(user.id, theirs.account.id)

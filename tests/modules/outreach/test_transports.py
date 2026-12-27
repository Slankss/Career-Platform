"""Gerçek SMTP / IMAP taşıyıcıları: smtplib ve imaplib sahteleriyle, ağa hiç çıkmadan."""

from __future__ import annotations

import email
import imaplib
import smtplib
import ssl
from datetime import UTC, datetime
from email import policy
from typing import ClassVar

import pytest

from app.integrations import mail
from app.integrations.mail import imap as imap_module
from app.integrations.mail import smtp as smtp_module
from app.integrations.mail.base import MailAccountConfig, MailAttachment, OutboundMail

PUBLIC_IP = "93.184.216.34"


def _config(**overrides: object) -> MailAccountConfig:
    values: dict[str, object] = {
        "email": "ayse@example.com",
        "password": "cok-gizli-parola",
        "smtp_host": "smtp.example.com",
        "smtp_port": 465,
        "imap_host": "imap.example.com",
        "imap_port": 993,
    }
    values.update(overrides)
    return MailAccountConfig(**values)  # type: ignore[arg-type]


class FakeSmtp:
    """smtplib.SMTP / SMTP_SSL yerine geçer; yapılan çağrıları sırayla kaydeder."""

    instances: ClassVar[list[FakeSmtp]] = []
    login_error: Exception | None = None
    rcpt_codes: ClassVar[dict[str, tuple[int, bytes]]] = {}
    data_result: tuple[int, bytes] | Exception = (250, b"OK")
    starttls_offered = True
    kind = "plain"

    def __init__(self, host, port, timeout=None, context=None):
        self.host, self.port, self.timeout, self.context = host, port, timeout, context
        self.calls: list[str] = []
        self.payload = b""
        self.recipients: list[str] = []
        FakeSmtp.instances.append(self)

    def ehlo(self):
        self.calls.append("ehlo")

    def has_extn(self, name):
        return self.starttls_offered and name == "starttls"

    def starttls(self, context=None):
        self.calls.append("starttls")
        self.tls_context = context

    def login(self, user, password):
        self.calls.append("login")
        self.credentials = (user, password)
        if FakeSmtp.login_error is not None:
            raise FakeSmtp.login_error

    def mail(self, sender):
        self.calls.append("mail")
        return 250, b"OK"

    def rcpt(self, recipient):
        self.recipients.append(recipient)
        return FakeSmtp.rcpt_codes.get(recipient, (250, b"OK"))

    def rset(self):
        self.calls.append("rset")

    def data(self, payload):
        self.calls.append("data")
        self.payload = payload
        if isinstance(FakeSmtp.data_result, Exception):
            raise FakeSmtp.data_result
        return FakeSmtp.data_result

    def noop(self):
        self.calls.append("noop")
        return 250, b"OK"

    def quit(self):
        self.calls.append("quit")

    def close(self):
        self.calls.append("close")


class FakeSmtpSsl(FakeSmtp):
    kind = "ssl"


@pytest.fixture
def smtp(monkeypatch):
    FakeSmtp.instances = []
    FakeSmtp.login_error = None
    FakeSmtp.rcpt_codes = {}
    FakeSmtp.data_result = (250, b"OK")
    FakeSmtp.starttls_offered = True
    monkeypatch.setattr(smtp_module.smtplib, "SMTP", FakeSmtp)
    monkeypatch.setattr(smtp_module.smtplib, "SMTP_SSL", FakeSmtpSsl)
    monkeypatch.setattr(smtp_module, "resolve_host", lambda _host: [PUBLIC_IP])
    return FakeSmtp


def _mail(**overrides: object) -> OutboundMail:
    values: dict[str, object] = {
        "to_email": "ik@sirket.example",
        "subject": "Şirketinize başvuru – İş güvenliği uzmanı",
        "body_text": "Merhaba,\n\nÖzgeçmişim ektedir.\n\nİyi çalışmalar,\nAyşe Yılmaz",
        "from_name": "Ayşe Yılmaz",
    }
    values.update(overrides)
    return OutboundMail(**values)  # type: ignore[arg-type]


class TestSmtpTransport:
    def test_port_465_uses_implicit_tls(self, smtp):
        transport = smtp_module.SmtpTransport(_config())
        result = transport.send(_mail())
        server = smtp.instances[-1]
        assert server.kind == "ssl"
        assert (server.host, server.port) == ("smtp.example.com", 465)
        assert isinstance(server.context, ssl.SSLContext)
        assert server.context.verify_mode == ssl.CERT_REQUIRED
        assert server.credentials == ("ayse@example.com", "cok-gizli-parola")
        assert "starttls" not in server.calls
        assert result.ok
        assert result.message_id
        assert result.message_id.endswith("@example.com>")

    def test_port_587_upgrades_with_starttls_before_login(self, smtp):
        smtp_module.SmtpTransport(_config(smtp_port=587)).send(_mail())
        server = smtp.instances[-1]
        assert server.kind == "plain"
        assert server.calls[:4] == ["ehlo", "starttls", "ehlo", "login"]

    def test_password_is_never_sent_without_tls(self, smtp):
        smtp.starttls_offered = False
        with pytest.raises(mail.MailPermanentError) as error:
            smtp_module.SmtpTransport(_config(smtp_port=587)).send(_mail())
        assert "STARTTLS" in str(error.value)
        assert "login" not in smtp.instances[-1].calls

    def test_message_is_utf8_mime_with_attachment(self, smtp):
        outbound = _mail(
            attachments=[MailAttachment("Özgeçmiş Ayşe.pdf", b"%PDF-1.4 icerik", "application/pdf")],
            reply_to="yanit@example.com",
        )
        smtp_module.SmtpTransport(_config()).send(outbound)
        parsed = email.message_from_bytes(smtp.instances[-1].payload, policy=policy.default)
        assert parsed["Subject"] == "Şirketinize başvuru – İş güvenliği uzmanı"
        assert str(parsed["From"]) == "Ayşe Yılmaz <ayse@example.com>"
        assert parsed["To"] == "ik@sirket.example"
        assert parsed["Reply-To"] == "yanit@example.com"
        assert parsed["Message-ID"] == outbound.message_id
        assert parsed["Date"]
        assert "Özgeçmişim ektedir." in parsed.get_body(preferencelist=("plain",)).get_content()
        (attachment,) = list(parsed.iter_attachments())
        assert attachment.get_filename() == "Özgeçmiş Ayşe.pdf"
        assert attachment.get_content_type() == "application/pdf"
        assert attachment.get_content() == b"%PDF-1.4 icerik"
        # Ham iletide parola da, ASCII dışı çıplak üstbilgi de yoktur.
        raw = smtp.instances[-1].payload
        assert b"cok-gizli-parola" not in raw
        assert raw.split(b"\r\n\r\n", 1)[0].isascii()

    def test_header_injection_is_neutralised(self, smtp):
        outbound = _mail(
            subject="Merhaba\r\nBcc: kurban@example.org",
            headers={"X-Kampanya": "a\r\nBcc: kurban@example.org", "Bcc": "x@example.org", "Kötü Ad": "x"},
        )
        smtp_module.SmtpTransport(_config()).send(outbound)
        server = smtp.instances[-1]
        parsed = email.message_from_bytes(server.payload, policy=policy.default)
        assert parsed["Bcc"] is None
        assert "\n" not in parsed["Subject"]
        assert server.recipients == ["ik@sirket.example"]

    def test_cc_and_bcc_are_envelope_recipients_but_bcc_is_not_a_header(self, smtp):
        smtp_module.SmtpTransport(_config()).send(_mail(cc=["c@example.org"], bcc=["gizli@example.org"]))
        server = smtp.instances[-1]
        assert server.recipients == ["ik@sirket.example", "c@example.org", "gizli@example.org"]
        assert b"gizli@example.org" not in server.payload

    def test_connection_is_reused_and_closed(self, smtp):
        transport = smtp_module.SmtpTransport(_config())
        transport.send(_mail())
        transport.send(_mail(to_email="ik2@sirket.example"))
        assert len(smtp.instances) == 1
        transport.close()
        assert smtp.instances[-1].calls[-1] == "quit"
        transport.close()  # ikinci kapatma sorun çıkarmaz

    def test_auth_error(self, smtp):
        smtp.login_error = smtplib.SMTPAuthenticationError(535, b"5.7.8 cok-gizli-parola rejected")
        with pytest.raises(mail.MailAuthError) as error:
            smtp_module.SmtpTransport(_config()).send(_mail())
        assert "cok-gizli-parola" not in str(error.value)

    @pytest.mark.parametrize(
        ("code", "expected"),
        [(550, mail.MailPermanentError), (553, mail.MailPermanentError), (450, mail.MailTemporaryError)],
    )
    def test_refused_recipient(self, smtp, code, expected):
        smtp.rcpt_codes = {"ik@sirket.example": (code, b"mailbox unavailable")}
        with pytest.raises(expected) as error:
            smtp_module.SmtpTransport(_config()).send(_mail())
        assert type(error.value) is expected
        assert "data" not in smtp.instances[-1].calls  # ileti verisi hiç gitmedi
        assert str(code) in str(error.value)

    @pytest.mark.parametrize(
        ("result", "expected"),
        [((552, b"too big"), mail.MailPermanentError), ((451, b"try later"), mail.MailTemporaryError)],
    )
    def test_data_rejected_is_a_definite_failure(self, smtp, result, expected):
        smtp.data_result = result
        with pytest.raises(expected) as error:
            smtp_module.SmtpTransport(_config()).send(_mail())
        assert not getattr(error.value, "uncertain", False)

    @pytest.mark.parametrize(
        "failure", [smtplib.SMTPServerDisconnected("koptu"), TimeoutError(), OSError("x")]
    )
    def test_lost_connection_after_data_is_unknown_outcome(self, smtp, failure):
        """Veri gittikten sonra yanıt gelmezse ileti gitmiş olabilir: yeniden denenmez."""
        smtp.data_result = failure
        with pytest.raises(smtp_module.MailDeliveryUnknownError) as error:
            smtp_module.SmtpTransport(_config()).send(_mail())
        assert error.value.uncertain is True

    def test_test_connection_logs_in_and_closes(self, smtp):
        smtp_module.SmtpTransport(_config()).test_connection()
        assert smtp.instances[-1].calls == ["login", "noop", "quit"]

    def test_invalid_recipient_never_opens_a_connection(self, smtp):
        with pytest.raises(mail.MailPermanentError):
            smtp_module.SmtpTransport(_config()).send(_mail(to_email="adres-degil"))
        assert smtp.instances == []


class TestPublicHostGuard:
    @pytest.mark.parametrize("address", ["127.0.0.1", "10.0.0.5", "192.168.1.1", "169.254.169.254", "::1"])
    def test_internal_addresses_are_refused(self, monkeypatch, address):
        monkeypatch.setattr(smtp_module, "resolve_host", lambda _host: [address])
        with pytest.raises(mail.MailPermanentError) as error:
            smtp_module.ensure_public_host("ic-sunucu.example")
        assert "iç ağ" in str(error.value)

    def test_one_internal_address_among_public_ones_is_enough_to_refuse(self, monkeypatch):
        monkeypatch.setattr(smtp_module, "resolve_host", lambda _host: [PUBLIC_IP, "10.0.0.5"])
        with pytest.raises(mail.MailPermanentError):
            smtp_module.ensure_public_host("karisik.example")

    def test_transport_does_not_connect_to_internal_host(self, smtp, monkeypatch):
        monkeypatch.setattr(smtp_module, "resolve_host", lambda _host: ["127.0.0.1"])
        with pytest.raises(mail.MailPermanentError):
            smtp_module.SmtpTransport(_config()).test_connection()
        assert smtp.instances == []

    def test_empty_and_unresolvable_host(self, monkeypatch):
        with pytest.raises(mail.MailPermanentError):
            smtp_module.ensure_public_host(" ")
        monkeypatch.setattr(smtp_module, "resolve_host", lambda _host: [])
        with pytest.raises(mail.MailTemporaryError):
            smtp_module.ensure_public_host("yok.example")


HEADER = (
    b"From: =?utf-8?b?w4dhxJ9kYcWfIExvamlzdGlr?= <IK@Sirket.example>\r\n"
    b"To: Ayse <ayse@example.com>\r\n"
    b"Cc: diger@example.com\r\n"
    b"Subject: =?utf-8?q?Ynt=3A_Ba=C5=9Fvurunuz?=\r\n"
    b"Date: Tue, 06 Jan 2026 10:00:00 +0300\r\n"
    b"Message-ID: <yanit-1@sirket.example>\r\n"
    b"In-Reply-To: <bizim-1@example.com>\r\n"
    b"References: <ilk@example.com> <bizim-1@example.com>\r\n"
    b"Auto-Submitted: auto-replied\r\n\r\n"
)


class TestImapParsing:
    def test_parse_message(self):
        parsed = imap_module.parse_message("42", HEADER, "Teşekkürler".encode())
        assert parsed is not None
        assert parsed.uid == "42"
        assert parsed.from_email == "ik@sirket.example"
        assert parsed.from_name == "Çağdaş Lojistik"
        assert parsed.subject == "Ynt: Başvurunuz"
        assert parsed.to_emails == ("ayse@example.com", "diger@example.com")
        assert parsed.date == datetime(2026, 1, 6, 7, 0, tzinfo=UTC)
        assert parsed.message_id == "<yanit-1@sirket.example>"
        assert parsed.in_reply_to == "<bizim-1@example.com>"
        assert parsed.references == ("<ilk@example.com>", "<bizim-1@example.com>")
        assert parsed.headers == {"Auto-Submitted": "auto-replied"}
        assert parsed.body_text == "Teşekkürler"

    def test_message_without_sender_is_skipped(self):
        assert imap_module.parse_message("1", b"Subject: x\r\n\r\n") is None

    def test_broken_date_and_bytes_do_not_raise(self):
        parsed = imap_module.parse_message("1", b"From: a@b.example\r\nDate: dun aksam\r\n\r\n", b"\xff\xfe")
        assert parsed is not None
        assert parsed.date is None

    def test_iter_fetch_parts_handles_uid_before_or_after_literals(self):
        data = [
            (b"1 (UID 7 BODY[HEADER.FIELDS (FROM)] {10}", b"H-7"),
            (b" BODY[TEXT]<0> {3}", b"B-7"),
            b")",
            (b"2 (BODY[HEADER.FIELDS (FROM)] {10}", b"H-8"),
            b" UID 8)",
            b"gurultu",
        ]
        assert list(imap_module.iter_fetch_parts(data)) == [("7", b"H-7", b"B-7"), ("8", b"H-8", b"")]

    def test_term_and_text_cleaning(self):
        assert imap_module.clean_term(" Sirket.Example ") == "sirket.example"
        assert imap_module.clean_term('x" OR ALL') is None
        assert imap_module.clean_term("a\r\nb") is None
        assert imap_module.clean_text("başvuru\r\nA1 DELETE") == "başvuru A1 DELETE"
        assert imap_module.imap_date(datetime(2026, 1, 5, 23, 0, tzinfo=UTC)) == "05-Jan-2026"


class FakeImap:
    """imaplib.IMAP4_SSL yerine geçer."""

    instances: ClassVar[list[FakeImap]] = []
    capabilities: tuple[str, ...] = ("IMAP4REV1",)
    login_error: Exception | None = None
    folders: ClassVar[list[bytes]] = [b'(\\HasNoChildren) "/" "INBOX"']
    search_uids: bytes = b"3 9 5"
    utf8_supported = True

    def __init__(self, host, port, ssl_context=None, timeout=None):
        self.host, self.port, self.ssl_context = host, port, ssl_context
        self.selected: list[tuple[str, bool]] = []
        self.commands: list[tuple] = []
        self.literals: list[bytes] = []
        self.literal: bytes | None = None
        self.logged_out = False
        FakeImap.instances.append(self)

    def login(self, user, password):
        if FakeImap.login_error is not None:
            raise FakeImap.login_error

    def list(self):
        return "OK", list(FakeImap.folders)

    def select(self, folder, readonly=False):
        self.selected.append((folder, readonly))
        known = {b.rsplit(b' "/" ', 1)[1].decode() for b in FakeImap.folders} | {"INBOX"}
        return ("OK", [b"1"]) if folder in known else ("NO", [b"yok"])

    def uid(self, command, *args):
        self.commands.append((command, *args))
        if command == "SEARCH":
            literal, self.literal = self.literal, None
            if literal is not None:
                self.literals.append(literal)
                if not FakeImap.utf8_supported:
                    raise imaplib.IMAP4.error("BADCHARSET")
            return "OK", [FakeImap.search_uids]
        data: list = []
        for uid in args[0].split(","):
            data.append((f"1 (UID {uid} BODY[HEADER.FIELDS (FROM)] {{10}}".encode(), HEADER))
            data.append(b")")
        return "OK", data

    def logout(self):
        self.logged_out = True

    def shutdown(self):
        self.logged_out = True


@pytest.fixture
def imap(monkeypatch):
    FakeImap.instances = []
    FakeImap.capabilities = ("IMAP4REV1",)
    FakeImap.login_error = None
    FakeImap.folders = [b'(\\HasNoChildren) "/" "INBOX"', b'(\\HasNoChildren \\Sent) "/" "Giden"']
    FakeImap.search_uids = b"3 9 5"
    FakeImap.utf8_supported = True
    monkeypatch.setattr(imap_module.imaplib, "IMAP4_SSL", FakeImap)
    monkeypatch.setattr(smtp_module, "resolve_host", lambda _host: [PUBLIC_IP])
    return FakeImap


class TestImapMailbox:
    def test_standard_search_is_read_only_and_newest_first(self, imap):
        box = imap_module.ImapMailbox(_config())
        since = datetime(2026, 1, 5, 12, 0, tzinfo=UTC)
        found = box.search(since=since, from_addresses=["sirket.example", 'kötü" OR ALL'])
        server = imap.instances[-1]
        assert server.selected == [("INBOX", True)]
        assert server.commands[0] == ("SEARCH", 'SINCE 05-Jan-2026 FROM "sirket.example"')
        assert server.commands[1][1] == "9,5,3"
        assert "BODY.PEEK" in server.commands[1][2]
        assert [item.uid for item in found] == ["9", "5", "3"]
        assert box.truncated is False
        assert {command[0] for command in server.commands} == {"SEARCH", "FETCH"}  # yazan komut yok

    def test_only_invalid_terms_returns_nothing_without_connecting(self, imap):
        assert imap_module.ImapMailbox(_config()).search(from_addresses=['a" OR ALL']) == []
        assert imap.instances == []

    def test_limit_marks_truncated_and_keeps_newest(self, imap):
        box = imap_module.ImapMailbox(_config())
        found = box.search(limit=2)
        assert [item.uid for item in found] == ["9", "5"]
        assert box.truncated is True

    def test_mail_before_since_hour_is_dropped(self, imap):
        box = imap_module.ImapMailbox(_config())
        assert box.search(since=datetime(2026, 1, 6, 8, 0, tzinfo=UTC)) == []
        assert len(box.search(since=datetime(2026, 1, 6, 6, 0, tzinfo=UTC))) == 3

    def test_gmail_uses_all_mail_and_raw_query(self, imap):
        imap.capabilities = ("IMAP4REV1", "X-GM-EXT-1")
        imap.folders = [
            b'(\\HasNoChildren) "/" "INBOX"',
            b'(\\All \\HasNoChildren) "/" "[Gmail]/T&APw-m Postalar"',
            b'(\\HasNoChildren \\Sent) "/" "[Gmail]/G&APY-nderilmi&AV8- Postalar"',
        ]
        box = imap_module.ImapMailbox(_config())
        box.search(since=datetime(2026, 1, 5, tzinfo=UTC), from_addresses=["a.example", "b.example"])
        server = imap.instances[-1]
        assert server.selected == [('"[Gmail]/T&APw-m Postalar"', True)]
        assert server.commands[0] == (
            "SEARCH",
            'X-GM-RAW "(from:a.example OR from:b.example) after:2026/01/04"',
        )

    def test_gmail_turkish_query_goes_as_utf8_literal(self, imap):
        """Eski sürüm Türkçe harfli aramada ASCII kodlama hatasıyla çöküyordu."""
        imap.capabilities = ("X-GM-EXT-1",)
        box = imap_module.ImapMailbox(_config())
        box.search(query="başvuru özgeçmiş")
        server = imap.instances[-1]
        assert server.commands[0] == ("SEARCH", "CHARSET", "UTF-8", "X-GM-RAW")
        assert server.literals == ["başvuru özgeçmiş".encode()]

    def test_standard_turkish_query_falls_back_to_folded_ascii(self, imap):
        imap.utf8_supported = False
        box = imap_module.ImapMailbox(_config())
        box.search(query="başvuru")
        server = imap.instances[-1]
        assert server.commands[0] == ("SEARCH", "CHARSET", "UTF-8", "TEXT")
        assert server.commands[1] == ("SEARCH", 'TEXT "basvuru"')

    def test_many_terms_are_chunked(self, imap):
        box = imap_module.ImapMailbox(_config())
        box.search(from_addresses=[f"s{i}.example" for i in range(imap_module.TERM_CHUNK + 1)])
        searches = [command for command in imap.instances[-1].commands if command[0] == "SEARCH"]
        assert len(searches) == 2
        assert searches[0][1].count("FROM ") == imap_module.TERM_CHUNK
        assert searches[0][1].count("OR ") == imap_module.TERM_CHUNK - 1

    def test_search_sent_opens_flagged_folder_read_only(self, imap):
        box = imap_module.ImapMailbox(_config())
        found = box.search_sent()
        assert imap.instances[-1].selected == [('"Giden"', True)]
        assert found[0].to_emails == ("ayse@example.com", "diger@example.com")

    def test_missing_sent_folder(self, imap):
        imap.folders = [b'(\\HasNoChildren) "/" "INBOX"']
        with pytest.raises(mail.MailPermanentError) as error:
            imap_module.ImapMailbox(_config()).search_sent()
        assert "Gönderilenler klasörü bulunamadı" in str(error.value)
        assert imap.instances[-1].logged_out

    def test_auth_error_closes_connection(self, imap):
        imap.login_error = imaplib.IMAP4.error("[AUTHENTICATIONFAILED] cok-gizli-parola")
        with pytest.raises(mail.MailAuthError) as error:
            imap_module.ImapMailbox(_config()).search()
        assert "cok-gizli-parola" not in str(error.value)
        assert imap.instances[-1].logged_out

    def test_missing_imap_host(self, imap):
        with pytest.raises(mail.MailPermanentError):
            imap_module.ImapMailbox(_config(imap_host=None)).search()
        assert imap.instances == []

    def test_internal_imap_host_is_refused(self, imap, monkeypatch):
        monkeypatch.setattr(smtp_module, "resolve_host", lambda _host: ["192.168.1.10"])
        with pytest.raises(mail.MailPermanentError):
            imap_module.ImapMailbox(_config()).test_connection()
        assert imap.instances == []

    def test_test_connection_selects_and_logs_out(self, imap):
        imap_module.ImapMailbox(_config()).test_connection()
        server = imap.instances[-1]
        assert server.selected == [("INBOX", True)]
        assert server.logged_out

    def test_dropped_connection_is_temporary(self, imap, monkeypatch):
        def boom(self, command, *args):
            raise imaplib.IMAP4.abort("socket error")

        monkeypatch.setattr(FakeImap, "uid", boom)
        with pytest.raises(mail.MailTemporaryError):
            imap_module.ImapMailbox(_config()).search()


class TestFactory:
    def test_fake_backend_is_used_in_tests(self, app, fake_mail):
        transport = mail.get_transport(_config())
        assert not isinstance(transport, smtp_module.SmtpTransport)
        assert not isinstance(mail.get_mailbox(_config()), imap_module.ImapMailbox)

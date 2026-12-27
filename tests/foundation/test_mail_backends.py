"""Posta tabanı: gönderen süzgeci (sahte = IMAP), Gönderilenler, gövde çözme, sabitlenmiş IP bağlantısı.

Hiçbir test ağa çıkmaz: `resolve_host`, `socket.create_connection` ve TLS bağlamı sahtedir.
"""

from __future__ import annotations

import base64
import imaplib
import quopri
import smtplib
import ssl
from datetime import timedelta
from typing import ClassVar

import pytest

from app.integrations import mail
from app.integrations.mail import imap as imap_module
from app.integrations.mail import smtp as smtp_module
from app.integrations.mail.base import FakeMailbox, MailAccountConfig, SenderFilter, sender_filter
from app.integrations.mail.imap import ImapMailbox, decode_body, html_to_text, parse_message
from app.integrations.mail.smtp import SmtpTransport, ensure_public_host, open_pinned_socket
from tests import factories

SENDERS = [
    "ik@acme.example",
    "kariyer@acme.example",
    "ik@is.acme.example",
    "ik@notacme.example",
    "ik@acme.example.evil.test",
    "mailer-daemon@posta.example",
    "bulten@haber.example",
]

#: (from_addresses, from_domains, beklenen gönderenler)
FILTER_CASES = [
    (None, None, SENDERS),
    (["IK@Acme.example"], None, ["ik@acme.example"]),
    (["mailer-daemon"], None, ["mailer-daemon@posta.example"]),
    (None, ["acme.example"], ["ik@acme.example", "kariyer@acme.example", "ik@is.acme.example"]),
    (None, ["@ACME.example."], ["ik@acme.example", "kariyer@acme.example", "ik@is.acme.example"]),
    (["bulten@haber.example"], ["is.acme.example"], ["ik@is.acme.example", "bulten@haber.example"]),
    (["geçersiz adres"], None, []),
    (None, ["bozuk alan"], []),
    ([], [], SENDERS),
]


class TestSenderFilter:
    def test_full_address_is_exact(self):
        senders = sender_filter(["ik@acme.example"], None)
        assert senders.matches("IK@acme.example")
        assert not senders.matches("ik@acme.example.evil.test")
        assert not senders.matches("yedek-ik@acme.example")

    def test_partial_term_is_substring(self):
        senders = sender_filter(["mailer-daemon"], None)
        assert senders.matches("MAILER-DAEMON@posta.example")
        assert not senders.matches("ik@acme.example")

    def test_domain_matches_itself_and_subdomains_only(self):
        senders = sender_filter(None, ["acme.example"])
        assert senders.matches("ik@acme.example")
        assert senders.matches("ik@is.acme.example")
        assert not senders.matches("ik@notacme.example")
        assert not senders.matches("ik@acme.example.evil.test")
        assert not senders.matches("acme.example@baska.example")

    def test_requested_but_unusable_filter_matches_nothing(self):
        senders = sender_filter(["<script>"], ["a b"])
        assert senders.requested
        assert senders.empty
        assert not senders.matches("ik@acme.example")

    def test_no_filter_matches_everything(self):
        senders = sender_filter(None, None)
        assert not senders.requested
        assert not senders.empty
        assert senders.matches("ik@acme.example")
        assert isinstance(senders, SenderFilter)

    def test_cleaners(self):
        assert mail.clean_term(" IK@Acme.example ") == "ik@acme.example"
        assert mail.clean_term('a"b') is None
        assert mail.clean_domain("@Acme.Example.") == "acme.example"
        assert mail.clean_domain("acme") is None
        assert mail.clean_domain("a b.example") is None
        assert imap_module.clean_term is mail.clean_term


class TestFakeMailbox:
    @pytest.mark.parametrize(("addresses", "domains", "expected"), FILTER_CASES)
    def test_sender_filter_cases(self, user, fake_mail, addresses, domains, expected):
        for sender in SENDERS:
            fake_mail.add_reply(sender, "Konu")
        mailbox = mail.get_mailbox(factories.make_mail_account(user))
        found = mailbox.search(from_addresses=addresses, from_domains=domains)
        assert sorted(item.from_email for item in found) == sorted(expected)

    def test_supports_terms_like_the_imap_backend(self):
        assert FakeMailbox.supports_from_terms is True
        assert ImapMailbox.supports_from_terms is True

    def test_truncated_flag(self, user, fake_mail):
        for index in range(3):
            fake_mail.add_reply(f"kisi{index}@acme.example", "Konu")
        mailbox = mail.get_mailbox(factories.make_mail_account(user))
        assert len(mailbox.search(limit=2)) == 2
        assert mailbox.truncated is True
        assert len(mailbox.search(limit=5)) == 3
        assert mailbox.truncated is False

    def test_body_bytes_is_accepted(self, user, fake_mail):
        fake_mail.add_reply("uyari@ilan.example", "Yeni ilanlar", body_html="<p>Muhasebe Uzmanı</p>")
        mailbox = mail.get_mailbox(factories.make_mail_account(user))
        found = mailbox.search(from_domains=["ilan.example"], body_bytes=mail.ALERT_BODY_BYTES)
        assert [item.body_html for item in found] == ["<p>Muhasebe Uzmanı</p>"]

    def test_sent_mail_lands_in_the_sent_folder(self, user, fake_mail, frozen_time):
        account = factories.make_mail_account(user, email="ayse@example.com")
        result = mail.get_transport(account).send(
            mail.OutboundMail(to_email="IK@Acme.example", subject="Başvuru", body_text="Merhaba")
        )
        mailbox = mail.get_mailbox(account)
        sent = mailbox.search_sent()
        assert [(item.to_emails, item.subject, item.from_email) for item in sent] == [
            (("ik@acme.example",), "Başvuru", "ayse@example.com")
        ]
        assert sent[0].message_id == result.message_id
        assert sent[0].date == frozen_time.now
        assert mailbox.search() == []

    def test_failed_send_is_not_filed(self, user, fake_mail):
        account = factories.make_mail_account(user)
        fake_mail.fail_next(mail.MailTemporaryError("Sunucu meşgul"))
        with pytest.raises(mail.MailTemporaryError):
            mail.get_transport(account).send(
                mail.OutboundMail(to_email="a@b.example", subject="s", body_text="b")
            )
        assert mail.get_mailbox(account).search_sent() == []

    def test_search_sent_since_limit_and_order(self, user, fake_mail, frozen_time):
        mailbox = mail.get_mailbox(factories.make_mail_account(user))
        fake_mail.add_sent("eski@acme.example", "Eski", date=frozen_time.now - timedelta(days=40))
        fake_mail.add_sent("orta@acme.example", "Orta", date=frozen_time.now - timedelta(days=2))
        fake_mail.add_sent("yeni@acme.example", "Yeni", date=frozen_time.now)
        assert [item.subject for item in mailbox.search_sent()] == ["Yeni", "Orta", "Eski"]
        recent = mailbox.search_sent(since=frozen_time.now - timedelta(days=7))
        assert [item.subject for item in recent] == ["Yeni", "Orta"]
        assert [item.subject for item in mailbox.search_sent(limit=1)] == ["Yeni"]
        assert mailbox.truncated is True

    def test_clear_empties_the_sent_folder(self, user, fake_mail):
        fake_mail.add_sent("a@b.example", "Konu")
        fake_mail.clear()
        assert fake_mail.sent_folder == []

    def test_connection_error_applies_to_search_sent(self, user, fake_mail):
        fake_mail.connection_error = mail.MailAuthError("Kimlik doğrulanamadı")
        with pytest.raises(mail.MailAuthError):
            mail.get_mailbox(factories.make_mail_account(user)).search_sent()


# --- IMAP: sahte sunucu ----------------------------------------------------------------------------


def _header(sender: str, extra: str = "") -> bytes:
    return (
        f"From: Gonderen <{sender}>\r\nTo: ayse@example.com\r\nSubject: Konu\r\n"
        f"Date: Thu, 15 Jan 2026 08:00:00 +0000\r\nMessage-ID: <{sender}>\r\n{extra}\r\n"
    ).encode()


class ScriptedImap:
    """`imaplib.IMAP4_SSL` yerine: verilen iletileri döner, gönderilen komutları kaydeder."""

    messages: ClassVar[list[tuple[bytes, bytes]]] = []
    commands: ClassVar[list[tuple]] = []
    instances = 0
    capabilities = ("IMAP4REV1",)

    def __init__(self, host, port, ssl_context=None, timeout=None):
        type(self).instances += 1
        self.host = host

    def login(self, user, password):
        return "OK", [b""]

    def select(self, folder, readonly=False):
        return "OK", [b"1"]

    def list(self, *args):
        return "OK", []

    def uid(self, command, *args):
        type(self).commands.append((command, *args))
        if command == "SEARCH":
            numbers = " ".join(str(index + 1) for index in range(len(self.messages)))
            return "OK", [numbers.encode()]
        data: list = []
        for index, (header, body) in enumerate(self.messages, start=1):
            data.append(
                (f"{index} (UID {index} BODY[HEADER.FIELDS (FROM)] {{{len(header)}}}".encode(), header)
            )
            data.append((f" BODY[TEXT]<0> {{{len(body)}}}".encode(), body))
            data.append(b")")
        return "OK", data

    def logout(self):
        return "BYE", [b""]

    def shutdown(self):
        return None


@pytest.fixture
def scripted_imap(monkeypatch):
    ScriptedImap.messages = [(_header(sender), b"Merhaba") for sender in SENDERS]
    ScriptedImap.commands = []
    ScriptedImap.instances = 0
    monkeypatch.setattr(smtp_module, "resolve_host", lambda host: ["93.184.216.34"])
    monkeypatch.setattr(imap_module.imaplib, "IMAP4_SSL", ScriptedImap)
    return ScriptedImap


IMAP_CONFIG = MailAccountConfig(
    email="ayse@example.com", password="x", smtp_host="smtp.example.com", imap_host="imap.example.com"
)


class TestImapSenderFilter:
    @pytest.mark.parametrize(("addresses", "domains", "expected"), FILTER_CASES)
    def test_same_cases_as_the_fake_backend(self, scripted_imap, addresses, domains, expected):
        """Sunucu `FROM` ölçütü alt dize arar (hepsini döndüğünü varsay); kesin kural yerelde uygulanır."""
        found = ImapMailbox(IMAP_CONFIG).search(from_addresses=addresses, from_domains=domains)
        assert sorted(item.from_email for item in found) == sorted(expected)

    def test_unusable_filter_never_connects(self, scripted_imap):
        assert ImapMailbox(IMAP_CONFIG).search(from_addresses=['a"b']) == []
        assert ImapMailbox(IMAP_CONFIG).search(from_domains=["bozuk alan"]) == []
        assert scripted_imap.instances == 0

    def test_domains_are_sent_to_the_server_as_from_terms(self, scripted_imap):
        ImapMailbox(IMAP_CONFIG).search(from_addresses=["ik@acme.example"], from_domains=["haber.example"])
        search = next(command for command in scripted_imap.commands if command[0] == "SEARCH")
        assert search[-1] == 'OR FROM "ik@acme.example" FROM "haber.example"'

    def test_body_bytes_changes_the_fetch_window(self, scripted_imap):
        ImapMailbox(IMAP_CONFIG).search(body_bytes=mail.ALERT_BODY_BYTES)
        fetch = next(command for command in scripted_imap.commands if command[0] == "FETCH")
        assert f"BODY.PEEK[TEXT]<0.{mail.ALERT_BODY_BYTES}>" in fetch[-1]

    def test_fetch_window_defaults_and_bounds(self):
        assert f"<0.{imap_module.BODY_PREVIEW_BYTES}>" in imap_module.fetch_items()
        assert f"<0.{mail.MAX_BODY_BYTES}>" in imap_module.fetch_items(10**12)
        assert "<0.1>" in imap_module.fetch_items(-5)
        assert "BODY.PEEK" in imap_module.fetch_items()
        assert "CONTENT-TRANSFER-ENCODING" in imap_module.fetch_items()


# --- Gövde çözme -----------------------------------------------------------------------------------

TURKISH = "Sayın Ayşe Yılmaz, görüşmeye çağırıyoruz. Ücret: 45.000 ₺"


def _parse(extra_headers: str, body: bytes):
    return parse_message("7", _header("ik@acme.example", extra_headers), body)


class TestBodyDecoding:
    def test_plain_utf8_is_kept(self):
        parsed = _parse('Content-Type: text/plain; charset="utf-8"\r\n', TURKISH.encode())
        assert parsed.body_text == TURKISH
        assert parsed.body_html is None

    def test_no_content_type_is_read_as_utf8(self):
        assert _parse("", TURKISH.encode()).body_text == TURKISH

    def test_quoted_printable(self):
        body = quopri.encodestring(TURKISH.encode())
        assert b"=C5=9F" in body
        parsed = _parse(
            'Content-Type: text/plain; charset="utf-8"\r\nContent-Transfer-Encoding: quoted-printable\r\n',
            body,
        )
        assert parsed.body_text == TURKISH

    def test_base64(self):
        body = base64.encodebytes(TURKISH.encode())
        parsed = _parse(
            'Content-Type: text/plain; charset="utf-8"\r\nContent-Transfer-Encoding: base64\r\n', body
        )
        assert parsed.body_text == TURKISH

    def test_base64_cut_at_the_byte_window_still_decodes(self):
        long_text = "Görüşme daveti. " * 400
        body = base64.encodebytes(long_text.encode())[:4096]
        parsed = _parse(
            'Content-Type: text/plain; charset="utf-8"\r\nContent-Transfer-Encoding: base64\r\n', body
        )
        assert parsed.body_text.startswith("Görüşme daveti. Görüşme daveti.")
        assert len(parsed.body_text) > 2500

    def test_other_charset(self):
        parsed = _parse(
            'Content-Type: text/plain; charset="iso-8859-9"\r\n', "Teşekkürler, İyi günler".encode("cp1254")
        )
        assert parsed.body_text == "Teşekkürler, İyi günler"

    def test_unknown_charset_and_bad_bytes_do_not_raise(self):
        assert _parse('Content-Type: text/plain; charset="olmayan-9"\r\n', b"Merhaba").body_text == "Merhaba"
        assert "\ufffd" in _parse("", b"\xff\xfe").body_text

    def test_html_only_message_fills_html_and_a_text_preview(self):
        html = (
            "<html><head><style>p{color:red}</style></head><body><p>Yeni ilan: <b>Hemşire</b></p>"
            "<script>x()</script><p>İzmir</p></body></html>"
        )
        parsed = _parse(
            'Content-Type: text/html; charset="utf-8"\r\nContent-Transfer-Encoding: quoted-printable\r\n',
            quopri.encodestring(html.encode()),
        )
        assert parsed.body_html == html
        assert parsed.body_text == "Yeni ilan: Hemşire\nİzmir"

    def test_multipart_alternative_splits_text_and_html(self):
        body = (
            "--SINIR\r\nContent-Type: text/plain; charset=utf-8\r\nContent-Transfer-Encoding: base64\r\n\r\n"
            + base64.b64encode("Düz metin gövde".encode()).decode()
            + "\r\n--SINIR\r\nContent-Type: text/html; charset=utf-8\r\n"
            "Content-Transfer-Encoding: quoted-printable\r\n\r\n"
            + quopri.encodestring("<p>Zengin gövde ₺</p>".encode()).decode()
            + "\r\n--SINIR\r\nContent-Type: application/pdf\r\n"
            "Content-Disposition: attachment; filename=a.pdf\r\n"
            "Content-Transfer-Encoding: base64\r\n\r\nJVBERi0xLjQK\r\n--SINIR--\r\n"
        ).encode()
        parsed = _parse('Content-Type: multipart/alternative; boundary="SINIR"\r\n', body)
        assert parsed.body_text == "Düz metin gövde"
        assert parsed.body_html == "<p>Zengin gövde ₺</p>"
        assert "PDF" not in parsed.body_text

    def test_multipart_cut_before_the_closing_boundary(self):
        body = (
            "--SINIR\r\nContent-Type: text/plain; charset=utf-8\r\n\r\nİlk parça tamam\r\n"
            "--SINIR\r\nContent-Type: text/html; charset=utf-8\r\n\r\n<p>Yarım kal"
        ).encode()
        parsed = _parse('Content-Type: multipart/alternative; boundary="SINIR"\r\n', body)
        assert parsed.body_text == "İlk parça tamam"
        assert parsed.body_html.startswith("<p>Yarım kal")

    def test_delivery_report_fields_reach_the_text(self):
        body = (
            "--RAPOR\r\nContent-Type: text/plain; charset=utf-8\r\n\r\nİleti teslim edilemedi.\r\n"
            "--RAPOR\r\nContent-Type: message/delivery-status\r\n\r\n"
            "Reporting-MTA: dns; posta.example\r\n\r\n"
            "Final-Recipient: rfc822; yok@acme.example\r\nAction: failed\r\nStatus: 5.1.1\r\n\r\n"
            "--RAPOR\r\nContent-Type: message/rfc822\r\n\r\n"
            "From: ayse@example.com\r\nTo: yok@acme.example\r\nSubject: Asil konu\r\n\r\nGovde\r\n"
            "--RAPOR--\r\n"
        ).encode()
        parsed = _parse(
            'Content-Type: multipart/report; report-type=delivery-status; boundary="RAPOR"\r\n', body
        )
        assert "İleti teslim edilemedi." in parsed.body_text
        assert "Final-Recipient: rfc822; yok@acme.example" in parsed.body_text
        assert "Status: 5.1.1" in parsed.body_text
        assert "To: yok@acme.example" in parsed.body_text

    def test_empty_body(self):
        assert decode_body(b"Subject: x\r\n\r\n", b"") == ("", None)
        parsed = _parse("", b"")
        assert (parsed.body_text, parsed.body_html) == ("", None)

    def test_html_to_text_survives_broken_markup(self):
        assert html_to_text("<div>Bir<br>İki</div><p>Üç &amp; Dört") == "Bir\nİki\nÜç & Dört"
        assert html_to_text("<<<>>> <b") == "<<<>>>"
        assert html_to_text("") == ""


# --- DNS yeniden bağlama: tek çözüm, denetlenmiş IP'ye bağlantı, TLS adı sunucu adı --------------------

PUBLIC_IP = "93.184.216.34"
PRIVATE_IP = "10.0.0.5"


class Rebinder:
    """İlk çözümde genel, sonrakilerde iç ağ adresi dönen ad sunucusu (saldırgan denetimindeki DNS)."""

    def __init__(self, first=(PUBLIC_IP,), later=(PRIVATE_IP,)):
        self.calls: list[str] = []
        self.first, self.later = list(first), list(later)

    def __call__(self, host: str) -> list[str]:
        self.calls.append(host)
        return self.first if len(self.calls) == 1 else self.later


class FakeSocket:
    def __init__(self, address):
        self.address = address
        self.closed = False

    def close(self):
        self.closed = True


class Network:
    """`socket.create_connection` ve TLS sarma yerine geçer; nereye bağlanıldığını kaydeder."""

    def __init__(self, monkeypatch, refuse=()):
        self.connections: list[tuple[str, int]] = []
        self.tls_names: list[str | None] = []
        self.refuse = set(refuse)
        monkeypatch.setattr(smtp_module.socket, "create_connection", self.connect)
        monkeypatch.setattr(ssl.SSLContext, "wrap_socket", self.wrap, raising=True)

    def connect(self, address, timeout=None, source_address=None):
        self.connections.append(address)
        if address[0] in self.refuse:
            raise ConnectionRefusedError(61, "refused")
        return FakeSocket(address)

    def wrap(self, sock, server_hostname=None, **kwargs):
        self.tls_names.append(server_hostname)
        raise ssl.SSLError("sahte el sıkışma burada durur")


class TestPinnedConnections:
    def test_ensure_public_host_returns_validated_addresses(self, monkeypatch):
        monkeypatch.setattr(smtp_module, "resolve_host", lambda host: [PUBLIC_IP, "2606:2800:220:1::1"])
        assert ensure_public_host("smtp.example.com.") == [PUBLIC_IP, "2606:2800:220:1::1"]

    @pytest.mark.parametrize("address", [PRIVATE_IP, "127.0.0.1", "169.254.169.254", "::1", "fd00::1"])
    def test_any_internal_address_rejects_the_host(self, monkeypatch, address):
        monkeypatch.setattr(smtp_module, "resolve_host", lambda host: [PUBLIC_IP, address])
        with pytest.raises(mail.MailPermanentError):
            ensure_public_host("smtp.example.com")

    def test_pinned_socket_refuses_hostnames(self, monkeypatch):
        network = Network(monkeypatch)
        with pytest.raises(ValueError):
            open_pinned_socket(["smtp.example.com"], 465, 5)
        assert network.connections == []

    def test_pinned_socket_tries_each_validated_address(self, monkeypatch):
        network = Network(monkeypatch, refuse={PUBLIC_IP})
        sock = open_pinned_socket([PUBLIC_IP, "93.184.216.35"], 587, 5)
        assert sock.address == ("93.184.216.35", 587)
        assert network.connections == [(PUBLIC_IP, 587), ("93.184.216.35", 587)]
        with pytest.raises(OSError):
            open_pinned_socket([PUBLIC_IP], 587, 5)
        with pytest.raises(OSError):
            open_pinned_socket([], 587, 5)

    def test_smtp_ssl_connects_to_the_validated_ip_with_hostname_tls(self, monkeypatch):
        rebinder = Rebinder()
        monkeypatch.setattr(smtp_module, "resolve_host", rebinder)
        network = Network(monkeypatch)
        config = MailAccountConfig(
            email="ayse@example.com", password="x", smtp_host="smtp.example.com", smtp_port=465
        )
        with pytest.raises(mail.MailError):
            SmtpTransport(config).send(mail.OutboundMail(to_email="a@b.example", subject="s", body_text="b"))
        assert rebinder.calls == ["smtp.example.com"]
        assert network.connections == [(PUBLIC_IP, 465)]
        assert network.tls_names == ["smtp.example.com"]

    def test_smtp_starttls_connects_to_the_validated_ip(self, monkeypatch):
        rebinder = Rebinder()
        monkeypatch.setattr(smtp_module, "resolve_host", rebinder)
        network = Network(monkeypatch, refuse={PUBLIC_IP})
        config = MailAccountConfig(
            email="ayse@example.com", password="x", smtp_host="smtp.example.com", smtp_port=587
        )
        with pytest.raises(mail.MailError):
            SmtpTransport(config).test_connection()
        assert rebinder.calls == ["smtp.example.com"]
        assert network.connections == [(PUBLIC_IP, 587)]
        assert PRIVATE_IP not in [address for address, _port in network.connections]

    def test_smtp_starttls_keeps_the_hostname_for_tls(self):
        """STARTTLS'te smtplib soketi `self._host` ile sarar; sabitlenmiş sınıf bu adı değiştirmez."""
        import inspect

        pinned = smtp_module.pinned_class(smtplib.SMTP, [PUBLIC_IP])
        assert issubclass(pinned, smtplib.SMTP)
        assert pinned.pinned_addresses == (PUBLIC_IP,)
        assert pinned._get_socket is not smtplib.SMTP._get_socket
        # STARTTLS yolu stdlib'in kendisidir ve soketi bağlanılan IP ile değil sunucu adıyla sarar.
        assert pinned.starttls is smtplib.SMTP.starttls
        assert "server_hostname=self._host" in inspect.getsource(smtplib.SMTP.starttls)

    def test_imap_connects_to_the_validated_ip_with_hostname_tls(self, monkeypatch):
        rebinder = Rebinder()
        monkeypatch.setattr(smtp_module, "resolve_host", rebinder)
        network = Network(monkeypatch)
        with pytest.raises(mail.MailError):
            ImapMailbox(IMAP_CONFIG).search()
        assert rebinder.calls == ["imap.example.com"]
        assert network.connections == [(PUBLIC_IP, 993)]
        assert network.tls_names == ["imap.example.com"]

    def test_imap_pinned_class_is_the_real_ssl_client(self):
        pinned = smtp_module.pinned_class(imaplib.IMAP4_SSL, [PUBLIC_IP], imap_module._PinnedImapMixin)
        assert issubclass(pinned, imaplib.IMAP4_SSL)
        assert pinned._create_socket is not imaplib.IMAP4_SSL._create_socket

    def test_host_that_resolves_to_internal_address_never_connects(self, monkeypatch):
        monkeypatch.setattr(smtp_module, "resolve_host", lambda host: [PRIVATE_IP])
        network = Network(monkeypatch)
        config = MailAccountConfig(
            email="ayse@example.com", password="x", smtp_host="ic.example.com", imap_host="ic.example.com"
        )
        with pytest.raises(mail.MailPermanentError):
            SmtpTransport(config).send(mail.OutboundMail(to_email="a@b.example", subject="s", body_text="b"))
        with pytest.raises(mail.MailPermanentError):
            ImapMailbox(config).search()
        assert network.connections == []

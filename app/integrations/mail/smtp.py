"""Gerçek SMTP taşıyıcısı. Yalnız `MAIL_BACKEND=smtp` (üretim) iken `get_transport` tarafından kurulur.

Sertifika ve ana makine adı `ssl.create_default_context()` ile doğrulanır; şifresiz oturumda parola
gönderilmez. Hatalar üç türe indirilir: `MailAuthError` (gönderim durur), `MailTemporaryError`
(sonra yeniden denenir), `MailPermanentError` (yeniden denenmez).
"""

from __future__ import annotations

import ipaddress
import re
import smtplib
import socket
import ssl
from collections.abc import Sequence
from email.headerregistry import Address
from email.message import EmailMessage
from email.policy import SMTP as SMTP_POLICY
from email.utils import format_datetime, make_msgid
from typing import Any

from app.core.timeutil import utcnow
from app.integrations.mail.base import (
    MailAccountConfig,
    MailAuthError,
    MailError,
    MailPermanentError,
    MailTemporaryError,
    OutboundMail,
    SendResult,
)


class MailDeliveryUnknownError(MailError):
    """İleti verisi gönderildi ama sunucunun yanıtı alınamadı: teslim edilip edilmediği bilinmiyor.

    Otomatik yeniden denenmez (aynı ileti ikinci kez gidebilir); kullanıcı elle karar verir.
    """

    uncertain = True


DEFAULT_TIMEOUT = 30.0
IMPLICIT_TLS_PORT = 465
_AUTH_CODES = frozenset({530, 534, 535, 538})
_HEADER_BREAK_RE = re.compile(r"[\r\n\x00]+")
#: Kullanıcının üstbilgi olarak veremeyeceği adlar (taşıyıcı kendisi yazar).
_RESERVED_HEADERS = frozenset(
    {"from", "to", "cc", "bcc", "subject", "date", "message-id", "reply-to", "content-type", "mime-version"}
)


def resolve_host(host: str) -> list[str]:
    """Ana makinenin çözüldüğü IP adresleri (testte değiştirilebilsin diye ayrı işlev)."""
    infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    return sorted({str(info[4][0]) for info in infos})


def ensure_public_host(host: str) -> list[str]:
    """Posta sunucusu adı iç ağa çözülüyorsa bağlanmayı reddeder; denetlenmiş IP adreslerini döner.

    Sunucu adını kullanıcı verir; bu denetim olmadan bağlantı sınaması iç ağı yoklama aracına dönüşür.
    Ad YALNIZ burada, bir kez çözülür. Bağlantı dönen adreslere kurulur (`pinned_class`); smtplib /
    imaplib adı yeniden çözseydi, iki çözüm arasında DNS kaydını değiştiren biri denetimi atlatıp iç
    ağa bağlatabilirdi (DNS yeniden bağlama).
    """
    name = (host or "").strip().rstrip(".")
    if not name:
        raise MailPermanentError("Posta sunucusu adresi boş.")
    try:
        addresses = resolve_host(name)
    except (socket.gaierror, UnicodeError) as exc:
        raise MailTemporaryError("Posta sunucusunun adresi çözülemedi.") from exc
    if not addresses:
        raise MailTemporaryError("Posta sunucusunun adresi çözülemedi.")
    checked: list[str] = []
    for raw in addresses:
        try:
            address = ipaddress.ip_address(raw.split("%", 1)[0])
        except ValueError as exc:
            raise MailPermanentError("Posta sunucusu adresi kabul edilmedi.") from exc
        if not address.is_global:
            raise MailPermanentError("Posta sunucusu adresi kabul edilmedi (iç ağ adresi).")
        checked.append(str(address))
    return checked


def open_pinned_socket(
    addresses: Sequence[str], port: int, timeout: float | None, source_address: Any = None
) -> socket.socket:
    """Denetlenmiş IP adreslerinden ilk yanıt verene TCP bağlantısı kurar. Ad çözümü yapılmaz."""
    last_error: OSError | None = None
    for raw in addresses:
        # Yalnız IP değişmezi kabul edilir: buraya ad ulaşırsa `create_connection` onu yeniden çözerdi.
        address = str(ipaddress.ip_address(raw))
        try:
            return socket.create_connection((address, int(port)), timeout, source_address)
        except OSError as exc:
            last_error = exc
    raise last_error or OSError("Bağlanılacak denetlenmiş adres yok.")


class _PinnedSmtpMixin:
    """smtplib bağlantısını ada değil, önceden denetlenmiş adreslere kurar.

    TLS el sıkışması yine sunucu ADIYLA yapılır (`server_hostname=self._host`): sertifika ve ad
    doğrulaması değişmez. STARTTLS'te smtplib soketi aynı adla kendisi sarar.
    """

    pinned_addresses: tuple[str, ...] = ()

    def _get_socket(self, host: str, port: int, timeout: float | None) -> socket.socket:
        sock = open_pinned_socket(self.pinned_addresses, port, timeout, getattr(self, "source_address", None))
        context = getattr(self, "context", None)
        if context is None:  # düz SMTP: şifreleme STARTTLS ile sonradan başlar
            return sock
        try:
            return context.wrap_socket(sock, server_hostname=self._host)  # type: ignore[attr-defined]
        except BaseException:
            sock.close()
            raise


def pinned_class(base: type, addresses: Sequence[str], mixin: type = _PinnedSmtpMixin) -> type:
    """`base`'in (ör. `smtplib.SMTP_SSL`) yalnız `addresses` içindeki IP'lere bağlanan alt sınıfı."""
    return type(f"Pinned{base.__name__}", (mixin, base), {"pinned_addresses": tuple(addresses)})


def _clean_header(value: str | None) -> str:
    """Üstbilgi değerinden satır sonlarını atar (üstbilgi ekleme saldırısına karşı)."""
    return _HEADER_BREAK_RE.sub(" ", value or "").strip()


def _address(email: str, name: str | None = None) -> Address:
    local, _, domain = _clean_header(email).rpartition("@")
    if not local or not domain or not local.isascii():
        raise MailPermanentError("Geçersiz e-posta adresi.")
    try:
        domain = domain.encode("idna").decode("ascii")
    except UnicodeError as exc:
        raise MailPermanentError("Geçersiz e-posta adresi.") from exc
    return Address(display_name=_clean_header(name), username=local, domain=domain)


def _envelope_address(email: str) -> str:
    address = _address(email)
    return f"{address.username}@{address.domain}"


def build_message(mail: OutboundMail, config: MailAccountConfig) -> EmailMessage:
    """`OutboundMail`'den UTF-8 üstbilgili MIME iletisi üretir; `mail.message_id` boşsa doldurur."""
    from_email = mail.from_email or config.email
    message = EmailMessage(policy=SMTP_POLICY)
    try:
        message["From"] = _address(from_email, mail.from_name)
        message["To"] = _address(mail.to_email)
        if mail.cc:
            message["Cc"] = [_address(item) for item in mail.cc]
        if mail.reply_to:
            message["Reply-To"] = _address(mail.reply_to)
        message["Subject"] = _clean_header(mail.subject)
    except (ValueError, IndexError) as exc:
        raise MailPermanentError("İleti üstbilgileri oluşturulamadı (adres ya da konu geçersiz).") from exc
    message["Date"] = format_datetime(utcnow())
    if not mail.message_id:
        mail.message_id = make_msgid(domain=from_email.rpartition("@")[2] or None)
    message["Message-ID"] = _clean_header(mail.message_id)
    for name, value in mail.headers.items():
        if name.lower() in _RESERVED_HEADERS or not re.fullmatch(r"[A-Za-z0-9-]+", name):
            continue
        message[name] = _clean_header(value)

    message.set_content(mail.body_text or "", subtype="plain", charset="utf-8")
    if mail.body_html:
        message.add_alternative(mail.body_html, subtype="html", charset="utf-8")
    for attachment in mail.attachments:
        maintype, _, subtype = (attachment.mime or "application/octet-stream").partition("/")
        message.add_attachment(
            attachment.content,
            maintype=maintype or "application",
            subtype=subtype or "octet-stream",
            filename=_clean_header(attachment.filename) or "ek",
        )
    return message


def _reply_text(error: smtplib.SMTPResponseException) -> str:
    raw = error.smtp_error
    text = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else str(raw)
    return _clean_header(text)[:200]


def _from_response(error: smtplib.SMTPResponseException, what: str) -> MailError:
    code = int(error.smtp_code or 0)
    detail = f"{what} ({code}: {_reply_text(error)})"
    if code in _AUTH_CODES:
        return MailAuthError(detail)
    if 400 <= code < 500:
        return MailTemporaryError(detail)
    return MailPermanentError(detail)


def _from_refused(error: smtplib.SMTPRecipientsRefused) -> MailError:
    codes = [int(code) for code, _ in error.recipients.values()]
    reply = next(iter(error.recipients.values()), (0, b""))
    text = reply[1].decode("utf-8", "replace") if isinstance(reply[1], bytes) else str(reply[1])
    detail = f"Alıcı adresi reddedildi ({reply[0]}: {_clean_header(text)[:200]})"
    if codes and all(400 <= code < 500 for code in codes):
        return MailTemporaryError(detail)
    return MailPermanentError(detail)


def translate_error(error: Exception) -> MailError:
    """smtplib / soket / TLS hatasını posta hata türlerinden birine çevirir. Parola iletiye girmez."""
    if isinstance(error, MailError):
        return error
    if isinstance(error, smtplib.SMTPAuthenticationError):
        return MailAuthError("Sunucu kullanıcı adını ya da parolayı kabul etmedi.")
    if isinstance(error, smtplib.SMTPRecipientsRefused):
        return _from_refused(error)
    if isinstance(error, smtplib.SMTPSenderRefused):
        return _from_response(error, "Gönderen adresi reddedildi")
    if isinstance(error, smtplib.SMTPNotSupportedError):
        return MailPermanentError("Sunucu gereken özelliği desteklemiyor.")
    if isinstance(error, smtplib.SMTPResponseException):
        return _from_response(error, "Sunucu iletiyi kabul etmedi")
    if isinstance(error, ssl.SSLCertVerificationError):
        return MailPermanentError("Sunucunun sertifikası doğrulanamadı; bağlantı kurulmadı.")
    if isinstance(error, (smtplib.SMTPException, ssl.SSLError, TimeoutError, OSError)):
        return MailTemporaryError(f"Sunucuya bağlanılamadı ya da bağlantı koptu ({type(error).__name__}).")
    return MailTemporaryError(f"Beklenmeyen gönderim hatası ({type(error).__name__}).")


class SmtpTransport:
    """Tek hesap için SMTP oturumu. Bağlantı ilk gönderimde kurulur, `close()` ile kapatılır."""

    def __init__(self, config: MailAccountConfig, *, timeout: float = DEFAULT_TIMEOUT):
        self.config = config
        self.timeout = timeout
        self._server: smtplib.SMTP | None = None

    def _open(self) -> smtplib.SMTP:
        host, port = (self.config.smtp_host or "").strip().rstrip("."), int(self.config.smtp_port)
        # Ad bir kez çözülür ve denetlenir; bağlantı o adreslere kurulur, TLS adı `host` olarak kalır.
        addresses = ensure_public_host(host)
        context = ssl.create_default_context()
        server: smtplib.SMTP
        if port == IMPLICIT_TLS_PORT:
            server = pinned_class(smtplib.SMTP_SSL, addresses)(
                host, port, timeout=self.timeout, context=context
            )
        else:
            server = pinned_class(smtplib.SMTP, addresses)(host, port, timeout=self.timeout)
            server.ehlo()
            if not server.has_extn("starttls"):
                server.close()
                # Şifresiz oturumda parola gönderilmez.
                raise MailPermanentError("Sunucu şifreli bağlantı (STARTTLS) sunmuyor; bağlantı kurulmadı.")
            server.starttls(context=context)
            server.ehlo()
        server.login(self.config.email, self.config.password)
        return server

    def _connect(self) -> smtplib.SMTP:
        if self._server is None:
            try:
                self._server = self._open()
            except Exception as exc:
                raise translate_error(exc) from None
        return self._server

    def _envelope(self, server: smtplib.SMTP, recipients: list[str]) -> None:
        """MAIL FROM + RCPT TO. Bu aşamada ileti verisi gitmemiştir; hata kesin bir rettir."""
        code, reply = server.mail(self.config.email)
        if code != 250:
            server.rset()
            raise smtplib.SMTPSenderRefused(code, reply, self.config.email)
        refused: dict[str, tuple[int, bytes]] = {}
        for recipient in recipients:
            code, reply = server.rcpt(recipient)
            if code not in (250, 251):
                refused[recipient] = (code, reply)
        if refused:
            server.rset()
            raise smtplib.SMTPRecipientsRefused(refused)

    def _deliver(self, message: EmailMessage, recipients: list[str]) -> None:
        payload = message.as_bytes()
        server = self._connect()
        try:
            self._envelope(server, recipients)
        except smtplib.SMTPServerDisconnected:
            # Zarf aşamasında kopan bağlantı: veri gitmedi, bir kez yeniden bağlanıp denemek güvenli.
            self.close()
            server = self._connect()
            self._envelope(server, recipients)
        try:
            code, reply = server.data(payload)
        except smtplib.SMTPDataError:
            raise
        except (smtplib.SMTPException, OSError):
            # Veri yola çıktıktan sonra yanıt alınamadı: ileti gitmiş olabilir, yeniden denemek çift gönderir.
            raise MailDeliveryUnknownError(
                "Sunucu iletiyi aldıktan sonra yanıt vermedi; iletinin gidip gitmediği bilinmiyor."
            ) from None
        if code != 250:
            raise smtplib.SMTPDataError(code, reply)

    def send(self, mail: OutboundMail) -> SendResult:
        message = build_message(mail, self.config)
        recipients = [_envelope_address(item) for item in (mail.to_email, *mail.cc, *mail.bcc)]
        try:
            self._deliver(message, recipients)
        except Exception as exc:
            self.close()
            raise translate_error(exc) from None
        return SendResult(ok=True, message_id=mail.message_id)

    def test_connection(self) -> None:
        try:
            self._connect().noop()
        except Exception as exc:
            raise translate_error(exc) from None
        finally:
            self.close()

    def close(self) -> None:
        server, self._server = self._server, None
        if server is None:
            return
        try:
            server.quit()
        except (smtplib.SMTPException, OSError):
            server.close()

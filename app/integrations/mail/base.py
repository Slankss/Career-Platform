"""Posta sözleşmeleri, hata türleri, sahte (bellek içi) uygulamalar ve fabrika işlevleri.

`MAIL_BACKEND=fake` iken (test ve geliştirmede her zaman) hiçbir sunucuya bağlanılmaz; gönderilenler
uygulama başına bellekte toplanır (`app.extensions["fake_mail"]`).
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol, runtime_checkable

from flask import current_app

from app.core.timeutil import utcnow


class MailError(Exception):
    """Posta işlemi başarısız."""


class MailAuthError(MailError):
    """Kimlik doğrulama reddedildi. Gönderim durdurulmalı; aynı parolayla yeniden denenmez."""


class MailTemporaryError(MailError):
    """Geçici hata (bağlantı, zaman aşımı, 4xx). Daha sonra yeniden denenebilir."""


class MailPermanentError(MailError):
    """Kalıcı hata (geçersiz alıcı, 5xx). Yeniden denenmez."""


@dataclass(frozen=True, slots=True)
class MailAccountConfig:
    """Bir posta hesabının bağlantı bilgileri (çözülmüş parolayla). Loglanmaz, şablona verilmez."""

    email: str
    password: str = field(repr=False)
    smtp_host: str = ""
    smtp_port: int = 465
    imap_host: str | None = None
    imap_port: int = 993
    label: str = ""


@dataclass(frozen=True, slots=True)
class MailAttachment:
    filename: str
    content: bytes = field(repr=False)
    mime: str = "application/octet-stream"


@dataclass(slots=True)
class OutboundMail:
    to_email: str
    subject: str
    body_text: str
    from_email: str = ""
    from_name: str | None = None
    body_html: str | None = None
    reply_to: str | None = None
    cc: Sequence[str] = ()
    bcc: Sequence[str] = ()
    attachments: Sequence[MailAttachment] = ()
    headers: dict[str, str] = field(default_factory=dict)
    #: Boşsa taşıyıcı üretir; yanıt eşleştirmesi için saklanır.
    message_id: str | None = None


@dataclass(frozen=True, slots=True)
class SendResult:
    ok: bool
    message_id: str | None = None
    error: str | None = None
    #: Hata geçiciyse True (yeniden denenebilir).
    temporary: bool = False


@dataclass(slots=True)
class InboundMail:
    uid: str
    from_email: str
    subject: str = ""
    from_name: str = ""
    to_emails: Sequence[str] = ()
    date: datetime | None = None
    message_id: str | None = None
    in_reply_to: str | None = None
    references: Sequence[str] = ()
    #: Düz metin gövde (aktarım kodlaması çözülmüş). İleti yalnız HTML ise HTML'den çıkarılan metin.
    body_text: str = ""
    headers: dict[str, str] = field(default_factory=dict)
    #: HTML gövde (varsa, aktarım kodlaması çözülmüş, TEMİZLENMEMİŞ). Yalnız ayrıştırıcılara verilir;
    #: şablonda gösterilecekse önce `nh3` ile temizlenir. IMAP'te okunan bayt sınırına kadar gelir.
    body_html: str | None = None


#: `search(body_bytes=...)` için: HTML gövdesi ayrıştırılacak iletilerde (ilan uyarıları) okunacak bayt.
ALERT_BODY_BYTES = 262_144
#: `body_bytes` üst sınırı (ileti başına).
MAX_BODY_BYTES = 1_048_576

# --- Gönderen süzgeci (sahte ve IMAP okuyucuda aynı anlam) -----------------------------------------

_TERM_RE = re.compile(r"^[A-Za-z0-9._%+\-@]{1,254}$")
_DOMAIN_RE = re.compile(
    r"^(?=.{1,253}$)[a-z0-9](?:[a-z0-9\-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9\-]*[a-z0-9])?)+$"
)


def clean_term(value: str | None) -> str | None:
    """Gönderen terimi (adres, alan adı ya da `mailer-daemon` gibi yerel ad); uygunsuzsa None."""
    term = (value or "").strip().lower()
    return term if _TERM_RE.match(term) else None


def clean_domain(value: str | None) -> str | None:
    """Gönderen alan adı (`"@Sirket.Example."` -> `"sirket.example"`); alan adı değilse None."""
    domain = (value or "").strip().lower().lstrip("@").strip(".")
    return domain if _DOMAIN_RE.match(domain) else None


@dataclass(frozen=True, slots=True)
class SenderFilter:
    """`search(from_addresses=..., from_domains=...)` süzgecinin tek tanımı.

    Bir ileti, gönderen ADRESİ (görünen ad değil) şu koşullardan birini sağlıyorsa eşleşir:

    - `from_addresses` içindeki tam bir adrese (`kisi@sirket.example`) harfi harfine eşitse
      (büyük/küçük harf ayrılmaz);
    - `from_addresses` içindeki `@` içermeyen bir terimi (`mailer-daemon`, `sirket.example`) ya da
      yarım adresi (`@sirket.example`) alt dize olarak içeriyorsa;
    - alan adı `from_domains` içindeki bir alan adına eşitse ya da onun alt alan adıysa
      (`sirket.example` -> `ik@sirket.example`, `ik@posta.sirket.example`; `ik@digersirket.example` değil).

    İkisi de verilmediyse her ileti eşleşir. Verilen değerlerin hepsi geçersizse hiçbir ileti eşleşmez.
    """

    terms: tuple[str, ...] = ()
    domains: tuple[str, ...] = ()
    #: Çağıran bir süzgeç istedi mi (değerler geçersiz çıkıp elense bile True).
    requested: bool = False

    @property
    def empty(self) -> bool:
        """Süzgeç istendi ama geçerli hiçbir değer kalmadı: sonuç her zaman boştur."""
        return self.requested and not self.terms and not self.domains

    def matches(self, from_email: str | None) -> bool:
        if not self.requested:
            return True
        address = (from_email or "").strip().lower()
        if not address:
            return False
        for term in self.terms:
            local, at, host = term.partition("@")
            if at and local and host:
                if address == term:
                    return True
            elif term in address:
                return True
        host = address.rpartition("@")[2]
        return any(host == domain or host.endswith("." + domain) for domain in self.domains)


def sender_filter(
    from_addresses: Sequence[str] | None = None, from_domains: Sequence[str] | None = None
) -> SenderFilter:
    """Çağıranın verdiği adres/terim ve alan adı listelerinden `SenderFilter` üretir (geçersizler atılır)."""
    terms = tuple(dict.fromkeys(t for t in (clean_term(item) for item in from_addresses or ()) if t))
    domains = tuple(dict.fromkeys(d for d in (clean_domain(item) for item in from_domains or ()) if d))
    return SenderFilter(terms=terms, domains=domains, requested=bool(from_addresses or from_domains))


@runtime_checkable
class MailTransport(Protocol):
    """Gönderim taşıyıcısı. Hata durumunda `MailAuthError` / `MailTemporaryError` / `MailPermanentError`."""

    def send(self, mail: OutboundMail) -> SendResult: ...

    def test_connection(self) -> None: ...

    def close(self) -> None: ...


@runtime_checkable
class MailboxReader(Protocol):
    """Posta kutusu okuyucu (yanıt taraması, adres içe aktarma, e-posta uyarıları).

    `from_addresses` ve `from_domains` birlikte verilirse birinden birine uyan ileti gelir; anlamı
    `SenderFilter` tanımlar ve sahte okuyucu ile IMAP okuyucuda aynıdır. `body_bytes`, ileti başına
    okunacak gövde baytıdır (None: okuyucunun kısa önizleme varsayılanı; HTML gövde gereken taramalar
    `ALERT_BODY_BYTES` verir). Sonuç sınırı aşıldıysa okuyucunun `truncated` özniteliği True olur.
    """

    #: `from_addresses` içinde alan adı ve yerel ad parçaları (alt dize) da verilebilir.
    supports_from_terms: bool
    truncated: bool

    def test_connection(self) -> None: ...

    def search(
        self,
        *,
        since: datetime | None = None,
        from_addresses: Sequence[str] | None = None,
        query: str | None = None,
        limit: int = 500,
        from_domains: Sequence[str] | None = None,
        body_bytes: int | None = None,
    ) -> list[InboundMail]: ...

    def search_sent(self, *, since: datetime | None = None, limit: int = 2000) -> list[InboundMail]: ...

    def close(self) -> None: ...


@dataclass
class FakeMailState:
    """Sahte posta durumunun tamamı: gönderilenler, gelen kutusu ve sıradaki yapay hatalar."""

    sent: list[OutboundMail] = field(default_factory=list)
    inbox: list[InboundMail] = field(default_factory=list)
    #: "Gönderilenler" klasörü: uygulamanın gönderdiklerinin kopyası (gerçek sunucudaki gibi) ve
    #: `add_sent` ile eklenen, başka bir posta programından yazılmış iletiler.
    sent_folder: list[InboundMail] = field(default_factory=list)
    #: Sıradaki `send` çağrılarında fırlatılacak hatalar (ilk giren ilk çıkar).
    send_errors: list[Exception] = field(default_factory=list)
    #: Alıcı adresi -> her gönderimde fırlatılacak hata.
    recipient_errors: dict[str, Exception] = field(default_factory=dict)
    connection_error: Exception | None = None

    def clear(self) -> None:
        self.sent.clear()
        self.inbox.clear()
        self.sent_folder.clear()
        self.send_errors.clear()
        self.recipient_errors.clear()
        self.connection_error = None

    def fail_next(self, error: Exception) -> None:
        self.send_errors.append(error)

    def fail_for(self, to_email: str, error: Exception) -> None:
        self.recipient_errors[to_email.lower()] = error

    def add_reply(self, from_email: str, subject: str = "", **kwargs: Any) -> InboundMail:
        """Gelen kutusuna bir ileti ekler (yanıt taraması testleri için)."""
        mail = InboundMail(
            uid=kwargs.pop("uid", uuid.uuid4().hex),
            from_email=from_email,
            subject=subject,
            date=kwargs.pop("date", None) or utcnow(),
            **kwargs,
        )
        self.inbox.append(mail)
        return mail

    def add_sent(self, to_email: str, subject: str = "", **kwargs: Any) -> InboundMail:
        """ "Gönderilenler" klasörüne, uygulama dışından yazılmış bir ileti ekler (klasör taraması için).

        `from_email` verilmezse boş kalır; alıcılar `to_emails` içindedir (`to_email` + `cc=[...]`).
        """
        recipients = [to_email, *kwargs.pop("cc", ())]
        mail = InboundMail(
            uid=kwargs.pop("uid", uuid.uuid4().hex),
            from_email=kwargs.pop("from_email", ""),
            subject=subject,
            to_emails=tuple(item.strip().lower() for item in recipients if item),
            date=kwargs.pop("date", None) or utcnow(),
            **kwargs,
        )
        self.sent_folder.append(mail)
        return mail

    @property
    def last(self) -> OutboundMail | None:
        return self.sent[-1] if self.sent else None


def fake_state() -> FakeMailState:
    """Geçerli uygulamanın sahte posta durumu."""
    state = current_app.extensions.get("fake_mail")
    if state is None:
        state = current_app.extensions["fake_mail"] = FakeMailState()
    return state


class FakeTransport:
    """Hiçbir yere bağlanmayan taşıyıcı; iletileri `FakeMailState.sent` içine yazar."""

    def __init__(self, config: MailAccountConfig, state: FakeMailState | None = None):
        self.config = config
        self.state = state if state is not None else fake_state()

    def send(self, mail: OutboundMail) -> SendResult:
        if self.state.connection_error is not None:
            raise self.state.connection_error
        if self.state.send_errors:
            raise self.state.send_errors.pop(0)
        error = self.state.recipient_errors.get(mail.to_email.lower())
        if error is not None:
            raise error
        if not mail.from_email:
            mail.from_email = self.config.email
        if not mail.message_id:
            domain = (self.config.email.rpartition("@")[2] or "fake.invalid").strip()
            mail.message_id = f"<{uuid.uuid4().hex}@{domain}>"
        self.state.sent.append(mail)
        # Gerçek sunucu gönderileni "Gönderilenler" klasörüne de koyar; klasör taraması bunu görür.
        self.state.sent_folder.append(
            InboundMail(
                uid=uuid.uuid4().hex,
                from_email=mail.from_email.strip().lower(),
                subject=mail.subject,
                to_emails=tuple(item.strip().lower() for item in (mail.to_email, *mail.cc) if item),
                date=utcnow(),
                message_id=mail.message_id,
                body_text=mail.body_text,
                body_html=mail.body_html,
            )
        )
        return SendResult(ok=True, message_id=mail.message_id)

    def test_connection(self) -> None:
        if self.state.connection_error is not None:
            raise self.state.connection_error

    def close(self) -> None:
        return None


class FakeMailbox:
    """`FakeMailState` üzerinde çalışan posta kutusu (gelen kutusu + "Gönderilenler").

    Gönderen süzgeci IMAP okuyucuyla aynı `SenderFilter` kuralını uygular.
    """

    #: IMAP okuyucudaki gibi: `from_addresses` alan adı ve yerel ad parçalarını da eşleştirir.
    supports_from_terms = True

    def __init__(self, config: MailAccountConfig, state: FakeMailState | None = None):
        self.config = config
        self.state = state if state is not None else fake_state()
        #: Son aramada sonuç sınırı yüzünden atlanan ileti oldu mu.
        self.truncated = False

    def test_connection(self) -> None:
        if self.state.connection_error is not None:
            raise self.state.connection_error

    def search(
        self,
        *,
        since: datetime | None = None,
        from_addresses: Sequence[str] | None = None,
        query: str | None = None,
        limit: int = 500,
        from_domains: Sequence[str] | None = None,
        body_bytes: int | None = None,
    ) -> list[InboundMail]:
        if self.state.connection_error is not None:
            raise self.state.connection_error
        self.truncated = False
        senders = sender_filter(from_addresses, from_domains)
        if senders.empty:
            return []
        needle = (query or "").lower()
        result: list[InboundMail] = []
        for mail in self.state.inbox:
            if since is not None and mail.date is not None and mail.date < since:
                continue
            if not senders.matches(mail.from_email):
                continue
            if needle and needle not in f"{mail.subject} {mail.body_text} {mail.from_email}".lower():
                continue
            if len(result) >= max(1, limit):
                self.truncated = True
                break
            result.append(mail)
        return result

    def search_sent(self, *, since: datetime | None = None, limit: int = 2000) -> list[InboundMail]:
        """ "Gönderilenler" klasöründeki iletiler, yeniden eskiye (alıcılar `to_emails` içinde)."""
        if self.state.connection_error is not None:
            raise self.state.connection_error
        self.truncated = False
        found = [
            mail
            for mail in self.state.sent_folder
            if since is None or mail.date is None or mail.date >= since
        ]
        found.sort(key=lambda mail: mail.date or utcnow(), reverse=True)
        if len(found) > max(1, limit):
            self.truncated = True
            found = found[: max(1, limit)]
        return found

    def close(self) -> None:
        return None


def account_config(mail_account: Any) -> MailAccountConfig:
    """`MailAccount` modelinden (ya da hazır `MailAccountConfig`'ten) bağlantı bilgisi üretir.

    Parola burada çözülür; çözülemezse `CryptoError` yükselir (şifreli değer parola diye kullanılmaz).
    """
    if isinstance(mail_account, MailAccountConfig):
        return mail_account
    return MailAccountConfig(
        email=mail_account.email,
        password=mail_account.get_password(),
        smtp_host=mail_account.smtp_host or "",
        smtp_port=int(mail_account.smtp_port or 465),
        imap_host=mail_account.imap_host or None,
        imap_port=int(mail_account.imap_port or 993),
        label=mail_account.label or "",
    )


def _use_real_backend() -> bool:
    return current_app.config.get("MAIL_BACKEND") == "smtp"


def get_transport(mail_account: Any) -> MailTransport:
    """Hesap için gönderim taşıyıcısı. `MAIL_BACKEND=smtp` değilse her zaman `FakeTransport`."""
    if not _use_real_backend():
        config = (
            mail_account
            if isinstance(mail_account, MailAccountConfig)
            else MailAccountConfig(
                email=mail_account.email, password="", label=getattr(mail_account, "label", "") or ""
            )
        )
        return FakeTransport(config)
    from app.integrations.mail.smtp import SmtpTransport

    return SmtpTransport(account_config(mail_account))


def get_mailbox(mail_account: Any) -> MailboxReader:
    """Hesap için posta kutusu okuyucu. `MAIL_BACKEND=smtp` değilse her zaman `FakeMailbox`."""
    if not _use_real_backend():
        config = (
            mail_account
            if isinstance(mail_account, MailAccountConfig)
            else MailAccountConfig(
                email=mail_account.email, password="", label=getattr(mail_account, "label", "") or ""
            )
        )
        return FakeMailbox(config)
    from app.integrations.mail.imap import ImapMailbox

    return ImapMailbox(account_config(mail_account))

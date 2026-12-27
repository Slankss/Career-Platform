"""Gerçek IMAP okuyucu. Yalnız `MAIL_BACKEND=smtp` (üretim) iken `get_mailbox` tarafından kurulur.

Salt-okunur çalışır: klasör `EXAMINE` ile açılır, iletiler `BODY.PEEK` ile okunur (okundu işareti
değişmez). Sertifika `ssl.create_default_context()` ile doğrulanır. Gmail'de arama `X-GM-RAW` ile,
diğer sunucularda standart `FROM` / `TEXT` ölçütleriyle yapılır; ASCII dışı metin UTF-8 literal olarak
(`CHARSET UTF-8`) gönderilir, böylece Türkçe karakterli sorgular çalışır.
"""

from __future__ import annotations

import base64
import binascii
import contextlib
import email
import imaplib
import logging
import re
import ssl
from collections.abc import Iterator, Sequence
from datetime import UTC, datetime, timedelta
from email.header import decode_header, make_header
from email.message import Message
from email.utils import getaddresses, parsedate_to_datetime
from html.parser import HTMLParser
from typing import Any

from app.core.text import fold
from app.integrations.mail.base import (
    MAX_BODY_BYTES,
    InboundMail,
    MailAccountConfig,
    MailAuthError,
    MailError,
    MailPermanentError,
    MailTemporaryError,
    clean_term,
    sender_filter,
)

logger = logging.getLogger(__name__)

__all__ = ["ImapMailbox", "clean_term", "decode_body", "html_to_text", "parse_message"]

DEFAULT_TIMEOUT = 30.0
FETCH_CHUNK = 100
#: Tek SEARCH komutunda birleştirilen gönderen terimi sayısı (komut satırı sınırlarının altında kalır).
TERM_CHUNK = 40
BODY_PREVIEW_BYTES = 4096
GMAIL_CAPABILITY = "X-GM-EXT-1"

_HEADER_FIELDS = (
    "FROM TO CC SUBJECT DATE MESSAGE-ID IN-REPLY-TO REFERENCES AUTO-SUBMITTED PRECEDENCE "
    "X-AUTOREPLY X-AUTORESPOND X-AUTO-RESPONSE-SUPPRESS X-FAILED-RECIPIENTS CONTENT-TYPE "
    "CONTENT-TRANSFER-ENCODING"
)
_FETCH_ITEMS = f"(BODY.PEEK[HEADER.FIELDS ({_HEADER_FIELDS})] BODY.PEEK[TEXT]<0.{BODY_PREVIEW_BYTES}>)"
_KEPT_HEADERS = (
    "Auto-Submitted",
    "Precedence",
    "X-Autoreply",
    "X-Autorespond",
    "X-Auto-Response-Suppress",
    "X-Failed-Recipients",
    "Content-Type",
)
_NON_BASE64_RE = re.compile(rb"[^A-Za-z0-9+/]")
_SPACE_RE = re.compile(r"[ \t\r\f\v\u00a0]+")
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]+")
_UID_RE = re.compile(rb"UID (\d+)")
_MSGID_RE = re.compile(r"<[^<>\s]+>")
_IMAP_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
#: `\Sent` bayrağı olmayan sunucular için yaygın adlar (ASCII dışı adlar bayrakla bulunur).
_SENT_NAMES = ("Sent", "Sent Items", "Sent Messages", "INBOX.Sent")


def clean_text(value: str | None) -> str:
    """Serbest sorgu metninden denetim karakterlerini (CR/LF dahil) atar: komut ekleme yapılamasın."""
    return _CONTROL_RE.sub(" ", value or "").strip()[:500]


def _quote(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def imap_date(moment: datetime) -> str:
    """`SINCE` ölçütü için tarih: `05-Jan-2026` (yerel ayardan bağımsız)."""
    day = moment.astimezone(UTC)
    return f"{day.day:02d}-{_IMAP_MONTHS[day.month - 1]}-{day.year}"


def _or_chain(criteria: list[str]) -> str:
    """IMAP `OR` yalnız iki ölçüt alır; listeyi iç içe `OR` zincirine çevirir."""
    chain = criteria[-1]
    for item in reversed(criteria[:-1]):
        chain = f"OR {item} {chain}"
    return chain


def _decode_header(value: Any) -> str:
    if not value:
        return ""
    try:
        return str(make_header(decode_header(str(value)))).strip()
    except (ValueError, LookupError, UnicodeError):
        return str(value).strip()


def _parse_date(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def parse_message(uid: str, header_bytes: bytes, body_bytes: bytes = b"") -> InboundMail | None:
    """FETCH yanıtındaki üstbilgi (ve gövde başı) baytlarından `InboundMail` üretir."""
    headers: Message = email.message_from_bytes(header_bytes)
    senders = getaddresses([str(headers.get("From", ""))])
    from_name, from_email = senders[0] if senders else ("", "")
    from_email = (from_email or "").strip().lower()
    if "@" not in from_email:
        return None
    recipients = [
        address.strip().lower()
        for _, address in getaddresses([str(headers.get(name, "")) for name in ("To", "Cc")])
        if "@" in address
    ]
    kept = {name: _decode_header(headers.get(name)) for name in _KEPT_HEADERS if headers.get(name)}
    body_text, body_html = decode_body(header_bytes, body_bytes)
    return InboundMail(
        uid=uid,
        from_email=from_email,
        from_name=_decode_header(from_name),
        subject=_decode_header(headers.get("Subject")),
        to_emails=tuple(recipients),
        date=_parse_date(headers.get("Date")),
        message_id=(str(headers.get("Message-ID") or "").strip() or None),
        in_reply_to=(str(headers.get("In-Reply-To") or "").strip() or None),
        references=tuple(_MSGID_RE.findall(str(headers.get("References") or ""))),
        body_text=body_text,
        body_html=body_html,
        headers=kept,
    )


# --- Gövde çözme ----------------------------------------------------------------------------------


class _TextExtractor(HTMLParser):
    """HTML'den okunur düz metin: betik ve stil atılır, blok öğeleri satır sonu olur."""

    _SKIP = frozenset({"script", "style", "head", "title", "template", "noscript"})
    _BREAK = frozenset(
        {"br", "p", "div", "tr", "li", "h1", "h2", "h3", "h4", "h5", "h6", "table", "section", "article"}
    )

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._chunks: list[str] = []
        self._skipping = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self._SKIP:
            self._skipping += 1
        elif tag in self._BREAK:
            self._chunks.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in self._SKIP:
            self._skipping = max(0, self._skipping - 1)
        elif tag in self._BREAK:
            self._chunks.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._skipping:
            self._chunks.append(data)

    def text(self) -> str:
        lines = (_SPACE_RE.sub(" ", line).strip() for line in "".join(self._chunks).splitlines())
        return "\n".join(line for line in lines if line)


def html_to_text(html: str) -> str:
    """HTML gövdeden önizleme metni (etiketsiz). Bozuk HTML hata vermez."""
    parser = _TextExtractor()
    try:
        parser.feed(html)
        parser.close()
    except Exception:  # yarım kesilmiş / bozuk işaretleme: o ana kadar toplanan metin yeter
        logger.debug("HTML gövde tam ayrıştırılamadı.", exc_info=True)
    return parser.text()


def _part_text(part: Message) -> str:
    """Tek MIME parçasının metni: aktarım kodlaması (base64, quoted-printable) ve karakter kümesi çözülür.

    Gövde bayt sınırında kesilmiş olabilir; yarım kalan base64 dörtlüsü ya da çok baytlı karakter
    hataya değil, sondaki birkaç karakterin kaybına yol açar.
    """
    encoding = str(part.get("Content-Transfer-Encoding") or "").strip().lower()
    data: bytes
    if encoding == "base64":
        raw = part.get_payload(decode=False)
        if not isinstance(raw, str):
            return ""
        compact = _NON_BASE64_RE.sub(b"", raw.encode("ascii", "ignore"))
        compact = compact[: len(compact) - (1 if len(compact) % 4 == 1 else 0)]
        compact += b"=" * (-len(compact) % 4)
        try:
            data = base64.b64decode(compact)
        except (binascii.Error, ValueError):
            return ""
    else:
        # 7bit / 8bit / binary: ham baytlar; quoted-printable: çözülmüş baytlar.
        decoded = part.get_payload(decode=True)
        if not isinstance(decoded, bytes):
            return ""
        data = decoded
    charset = part.get_content_charset() or "utf-8"
    try:
        return data.decode(charset, "replace")
    except (LookupError, ValueError):
        return data.decode("utf-8", "replace")


def decode_body(header_bytes: bytes, body_bytes: bytes) -> tuple[str, str | None]:
    """Okunan gövde baytlarından `(düz metin, HTML ya da None)` üretir.

    `Content-Type` ve `Content-Transfer-Encoding` üstbilgileriyle birlikte MIME olarak ayrıştırılır:
    çok parçalı iletide `text/plain` ve `text/html` parçaları ayrılır, ekler atlanır. Teslim raporu
    (`message/delivery-status`) ve iade edilen iletinin üstbilgileri düz metne eklenir; geri dönen
    ileti taraması başarısız alıcıyı oradan okur. Yalnız HTML varsa düz metin HTML'den çıkarılır.
    """
    if not body_bytes:
        return "", None
    try:
        message = email.message_from_bytes(header_bytes.rstrip(b"\r\n") + b"\r\n\r\n" + body_bytes)
    except Exception:  # ayrıştırıcı bozuk girdide de çökmez; yine de ham metne düşülür
        logger.debug("İleti gövdesi MIME olarak ayrıştırılamadı.", exc_info=True)
        return body_bytes.decode("utf-8", "replace"), None
    plain: list[str] = []
    html: list[str] = []
    for part in message.walk():
        content_type = part.get_content_type()
        if content_type == "message/delivery-status":
            plain.append("\n".join(f"{name}: {value}" for sub in part.walk() for name, value in sub.items()))
            continue
        if content_type == "message/rfc822":
            inner = part.get_payload()
            if isinstance(inner, list) and inner:
                plain.append("\n".join(f"{name}: {value}" for name, value in inner[0].items()))
            continue
        if part.is_multipart():
            continue
        if str(part.get("Content-Disposition") or "").strip().lower().startswith("attachment"):
            continue
        if content_type in ("text/plain", "text/rfc822-headers"):
            plain.append(_part_text(part))
        elif content_type == "text/html":
            html.append(_part_text(part))
    body_html = "\n".join(item for item in html if item.strip()) or None
    body_text = "\n\n".join(item for item in plain if item.strip())
    if not body_text and body_html:
        body_text = html_to_text(body_html)
    return body_text, body_html


def fetch_items(body_bytes: int | None = None) -> str:
    """FETCH öğeleri: seçilmiş üstbilgiler + gövdenin ilk `body_bytes` baytı (okundu işareti değişmez)."""
    size = BODY_PREVIEW_BYTES if body_bytes is None else max(1, min(int(body_bytes), MAX_BODY_BYTES))
    return f"(BODY.PEEK[HEADER.FIELDS ({_HEADER_FIELDS})] BODY.PEEK[TEXT]<0.{size}>)"


def iter_fetch_parts(data: Sequence[Any]) -> Iterator[tuple[str, bytes, bytes]]:
    """imaplib FETCH yanıtını ileti başına `(uid, üstbilgi, gövde başı)` üçlülerine ayırır.

    Sunucu UID'yi literal'lerden önce ya da kapanış parçasında verebilir; ikisi de aranır.
    """
    envelope = b""
    header = body = b""
    for part in data:
        if isinstance(part, tuple) and len(part) >= 2:
            marker, payload = bytes(part[0]), bytes(part[1])
            envelope += marker
            if b"HEADER.FIELDS" in marker.upper():
                header = payload
            elif b"BODY[TEXT]" in marker.upper():
                body = payload
            continue
        if isinstance(part, bytes | bytearray):
            envelope += bytes(part)
        match = _UID_RE.search(envelope)
        if match and header:
            yield match.group(1).decode("ascii"), header, body
        envelope, header, body = b"", b"", b""
    match = _UID_RE.search(envelope)
    if match and header:
        yield match.group(1).decode("ascii"), header, body


def translate_error(error: Exception) -> MailError:
    """imaplib / soket / TLS hatasını posta hata türlerinden birine çevirir. Parola iletiye girmez."""
    if isinstance(error, MailError):
        return error
    if isinstance(error, ssl.SSLCertVerificationError):
        return MailPermanentError("Sunucunun sertifikası doğrulanamadı; bağlantı kurulmadı.")
    if isinstance(error, imaplib.IMAP4.abort | ssl.SSLError | TimeoutError | OSError):
        return MailTemporaryError(
            f"Posta kutusuna bağlanılamadı ya da bağlantı koptu ({type(error).__name__})."
        )
    if isinstance(error, imaplib.IMAP4.error):
        return MailPermanentError("Posta kutusu sunucusu isteği kabul etmedi.")
    return MailTemporaryError(f"Beklenmeyen posta kutusu hatası ({type(error).__name__}).")


class _PinnedImapMixin:
    """imaplib bağlantısını ada değil, önceden denetlenmiş adreslere kurar (bkz. `smtp.ensure_public_host`).

    TLS el sıkışması sunucu ADIYLA yapılır (`server_hostname=self.host`): sertifika doğrulaması değişmez.
    """

    pinned_addresses: tuple[str, ...] = ()

    def _create_socket(self, timeout: float | None) -> Any:
        from app.integrations.mail.smtp import open_pinned_socket

        sock = open_pinned_socket(self.pinned_addresses, self.port, timeout)  # type: ignore[attr-defined]
        try:
            return self.ssl_context.wrap_socket(sock, server_hostname=self.host)  # type: ignore[attr-defined]
        except BaseException:
            sock.close()
            raise


class ImapMailbox:
    """Tek hesap için salt-okunur IMAP oturumu. Bağlantı ilk kullanımda kurulur, `close()` ile kapanır."""

    #: `search(from_addresses=...)` alan adı ve yerel ad parçalarını da (alt dize) eşleştirir.
    supports_from_terms = True

    def __init__(self, config: MailAccountConfig, *, timeout: float = DEFAULT_TIMEOUT):
        self.config = config
        self.timeout = timeout
        #: Son aramada sonuç sınırı yüzünden atlanan ileti oldu mu (çağıran kullanıcıya bildirir).
        self.truncated = False
        self._imap: imaplib.IMAP4_SSL | None = None
        self._is_gmail = False

    # --- bağlantı ---------------------------------------------------------------------------------

    def _open(self) -> imaplib.IMAP4_SSL:
        from app.integrations.mail.smtp import ensure_public_host, pinned_class

        host = (self.config.imap_host or "").strip().rstrip(".")
        if not host:
            raise MailPermanentError("Bu posta hesabı için gelen posta (IMAP) sunucusu tanımlı değil.")
        # Ad bir kez çözülür ve denetlenir; bağlantı o adreslere kurulur, TLS adı `host` olarak kalır.
        addresses = ensure_public_host(host)
        imap = pinned_class(imaplib.IMAP4_SSL, addresses, _PinnedImapMixin)(
            host, int(self.config.imap_port), ssl_context=ssl.create_default_context(), timeout=self.timeout
        )
        try:
            imap.login(self.config.email, self.config.password)
        except imaplib.IMAP4.abort:
            self._shutdown(imap)
            raise
        except imaplib.IMAP4.error:
            self._shutdown(imap)
            raise MailAuthError("Sunucu kullanıcı adını ya da parolayı kabul etmedi.") from None
        except BaseException:
            self._shutdown(imap)
            raise
        self._is_gmail = GMAIL_CAPABILITY in {str(item).upper() for item in (imap.capabilities or ())}
        return imap

    def _connect(self) -> imaplib.IMAP4_SSL:
        if self._imap is None:
            try:
                self._imap = self._open()
            except Exception as exc:
                raise translate_error(exc) from None
        return self._imap

    @staticmethod
    def _shutdown(imap: imaplib.IMAP4_SSL) -> None:
        try:
            imap.logout()
        except (imaplib.IMAP4.error, OSError):
            with contextlib.suppress(imaplib.IMAP4.error, OSError):
                imap.shutdown()

    def close(self) -> None:
        imap, self._imap = self._imap, None
        if imap is not None:
            self._shutdown(imap)

    def test_connection(self) -> None:
        try:
            self._select(self._connect(), sent=False)
        except Exception as exc:
            raise translate_error(exc) from None
        finally:
            self.close()

    # --- klasör -----------------------------------------------------------------------------------

    def _folder_with_flag(self, imap: imaplib.IMAP4_SSL, flag: str) -> str | None:
        """Özel kullanım bayrağını (`\\All`, `\\Sent`) taşıyan klasör; ad hesabın diline göre değişir."""
        typ, lines = imap.list()
        if typ != "OK":
            return None
        for line in lines or ():
            text = line.decode("utf-8", "replace") if isinstance(line, bytes) else str(line or "")
            flags, _, rest = text.partition(")")
            if flag.lower() not in flags.lower():
                continue
            name = rest.strip().partition(" ")[2].strip()
            if name:
                return name if name.startswith('"') else _quote(name)
        return None

    def _select(self, imap: imaplib.IMAP4_SSL, *, sent: bool) -> str:
        """Klasörü salt-okunur açar (EXAMINE). Gelen için Gmail'de "Tüm postalar", diğerlerinde INBOX."""
        candidates: list[str] = []
        if sent:
            flagged = self._folder_with_flag(imap, "\\Sent")
            candidates = [flagged] if flagged else []
            candidates += [_quote(name) for name in _SENT_NAMES]
        elif self._is_gmail:
            flagged = self._folder_with_flag(imap, "\\All")
            candidates = [flagged] if flagged else []
        if not sent:
            candidates.append("INBOX")
        for folder in candidates:
            try:
                typ, _ = imap.select(folder, readonly=True)
            except imaplib.IMAP4.abort:
                raise
            except imaplib.IMAP4.error:
                continue
            if typ == "OK":
                return folder
        raise MailPermanentError(
            "Gönderilenler klasörü bulunamadı." if sent else "Posta kutusu açılamadı (IMAP kapalı olabilir)."
        )

    # --- arama ------------------------------------------------------------------------------------

    def _uid_search(self, imap: imaplib.IMAP4_SSL, criteria: str, literal: str | None = None) -> list[bytes]:
        """`UID SEARCH`. `literal` verilirse komutun son bağımsız değişkeni UTF-8 literal olarak gider."""
        if literal is None:
            typ, data = imap.uid("SEARCH", criteria)
        else:
            imap.literal = literal.encode("utf-8")
            typ, data = imap.uid("SEARCH", "CHARSET", "UTF-8", criteria)
        if typ != "OK":
            raise MailPermanentError("Posta kutusu araması başarısız oldu.")
        return (data[0] or b"").split() if data else []

    def _gmail_search(
        self, imap: imaplib.IMAP4_SSL, since: datetime | None, terms: list[str], query: str
    ) -> list[bytes]:
        parts: list[str] = []
        if terms:
            parts.append("(" + " OR ".join(f"from:{term}" for term in terms) + ")")
        if since is not None:
            parts.append(f"after:{(since - timedelta(days=1)).astimezone(UTC):%Y/%m/%d}")
        if query:
            parts.append(query)
        raw = " ".join(parts) or "in:anywhere"
        if raw.isascii():
            return self._uid_search(imap, f"X-GM-RAW {_quote(raw)}")
        return self._uid_search(imap, "X-GM-RAW", literal=raw)

    def _standard_search(
        self, imap: imaplib.IMAP4_SSL, since: datetime | None, terms: list[str], query: str
    ) -> list[bytes]:
        criteria: list[str] = []
        if since is not None:
            criteria.append(f"SINCE {imap_date(since)}")
        if terms:
            criteria.append(_or_chain([f"FROM {_quote(term)}" for term in terms]))
        if not query:
            return self._uid_search(imap, " ".join(criteria) or "ALL")
        if query.isascii():
            return self._uid_search(imap, " ".join([*criteria, f"TEXT {_quote(query)}"]))
        try:
            return self._uid_search(imap, " ".join([*criteria, "TEXT"]), literal=query)
        except (imaplib.IMAP4.error, MailPermanentError):
            # Sunucu UTF-8 aramayı desteklemiyor: Türkçe harfleri katlayıp ASCII ile yeniden dene.
            return self._uid_search(imap, " ".join([*criteria, f"TEXT {_quote(fold(query))}"]))

    def _search_uids(
        self, imap: imaplib.IMAP4_SSL, since: datetime | None, terms: list[str], query: str
    ) -> list[bytes]:
        seen: dict[bytes, None] = {}
        chunks = [terms[i : i + TERM_CHUNK] for i in range(0, len(terms), TERM_CHUNK)] or [[]]
        for chunk in chunks:
            finder = self._gmail_search if self._is_gmail else self._standard_search
            for uid in finder(imap, since, chunk, query):
                seen.setdefault(uid, None)
        return sorted(seen, key=int, reverse=True)

    def _fetch(
        self, imap: imaplib.IMAP4_SSL, uids: list[bytes], body_bytes: int | None = None
    ) -> list[InboundMail]:
        result: list[InboundMail] = []
        items = fetch_items(body_bytes)
        for start in range(0, len(uids), FETCH_CHUNK):
            typ, data = imap.uid("FETCH", b",".join(uids[start : start + FETCH_CHUNK]).decode("ascii"), items)
            if typ != "OK":
                raise MailTemporaryError("Posta kutusundan iletiler okunamadı.")
            for uid, header, body in iter_fetch_parts(data or ()):
                mail = parse_message(uid, header, body)
                if mail is not None:
                    result.append(mail)
        return result

    def _run_search(
        self,
        *,
        sent: bool,
        since: datetime | None,
        from_addresses: Sequence[str] | None,
        query: str | None,
        limit: int,
        from_domains: Sequence[str] | None = None,
        body_bytes: int | None = None,
    ) -> list[InboundMail]:
        senders = sender_filter(from_addresses, from_domains)
        if senders.empty:
            return []
        # Sunucu `FROM` ölçütü üstbilginin tamamında (görünen ad dahil) alt dize arar: bu bir ön
        # süzgeçtir. Kesin kural (`SenderFilter`) aşağıda, okunan adres üzerinde uygulanır.
        terms = list(dict.fromkeys([*senders.terms, *senders.domains]))
        self.truncated = False
        try:
            imap = self._connect()
            self._select(imap, sent=sent)
            uids = self._search_uids(imap, since, terms, clean_text(query))
            if len(uids) > max(1, limit):
                self.truncated = True
                uids = uids[: max(1, limit)]
            mails = self._fetch(imap, uids, body_bytes)
        except Exception as exc:
            self.close()
            raise translate_error(exc) from None
        if since is not None:
            # SINCE gün hassasiyetindedir; saat farkını burada ayıkla.
            mails = [mail for mail in mails if mail.date is None or mail.date >= since]
        if senders.requested:
            mails = [mail for mail in mails if senders.matches(mail.from_email)]
        return mails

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
        """Gelen iletiler, yeniden eskiye. Sınır aşılırsa `self.truncated` True olur.

        Gönderen süzgecinin anlamı `base.SenderFilter`'dadır (sahte okuyucuyla aynı). `body_bytes`
        ileti başına okunacak gövde baytıdır (varsayılan `BODY_PREVIEW_BYTES`, en çok `MAX_BODY_BYTES`).
        """
        return self._run_search(
            sent=False,
            since=since,
            from_addresses=from_addresses,
            query=query,
            limit=limit,
            from_domains=from_domains,
            body_bytes=body_bytes,
        )

    def search_sent(self, *, since: datetime | None = None, limit: int = 2000) -> list[InboundMail]:
        """Gönderilenler klasöründeki iletiler (alıcılar `to_emails` içinde)."""
        return self._run_search(sent=True, since=since, from_addresses=None, query=None, limit=limit)

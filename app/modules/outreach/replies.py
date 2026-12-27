"""Yanıt takibi: gelen iletileri gönderilenlerle eşleştirir; otomatik yanıtı ve geri döneni ayırır.

Eşleştirme sırası (ilk tutan kazanır): yazışma zinciri (In-Reply-To / References), gönderen adresi,
gönderenin alan adı (genel posta sağlayıcıları hariç, yalnız tek şirkete çıkıyorsa), şirket adı
(Türkçe katlanmış, korumalı). Belirsiz eşleşme yanıt sayılmaz.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.core import events
from app.core.enums import MessageStatus
from app.core.errors import DomainError
from app.core.tenancy import get_owned_or_404, owned
from app.core.text import (
    email_domain,
    fold,
    is_free_mail,
    is_noreply,
    normalize_company_name,
    normalize_email,
    registrable_domain,
    truncate,
)
from app.core.timeutil import utcnow
from app.extensions import db
from app.integrations import mail
from app.models.company import Company, Contact
from app.models.outreach import MailAccount, OutreachMessage
from app.models.user import User
from app.modules.outreach import campaigns, service
from app.security import crypto

logger = logging.getLogger(__name__)

LOOKBACK_DAYS = 120
#: Sonuç sınırı basamakları; sınır aşılırsa bir üst basamakla yeniden aranır.
SEARCH_LIMITS = (500, 2000, 5000)
#: Bu kadar günden kısa pencerede süzgeçsiz arama da yapılır (zincir ve ad eşleşmesi için).
OPEN_SEARCH_DAYS = 7
OPEN_SEARCH_LIMIT = 1000
CLOCK_SKEW = timedelta(minutes=2)
MIN_NAME_LENGTH = 4
MIN_PARTIAL_NAME_LENGTH = 6
BOUNCE_SENDERS = ("mailer-daemon", "postmaster")
BOUNCE_TEXT = "Adres iletiyi kabul etmedi (ileti geri döndü)."

_BOUNCE_SUBJECT_RE = re.compile(
    r"(delivery status notification|undeliver|delivery (has )?failed|mail delivery (failed|subsystem)|"
    r"returned to sender|returned mail|failure notice|teslim edilemedi|iletilemedi|ulastirilamadi|"
    r"teslim edilemeyen|gonderilemedi)"
)
_AUTO_SUBJECT_RE = re.compile(
    r"^\s*(automatic reply|auto[- ]?reply|autoreply|out of (the )?office|otomatik yanit|otomatik cevap|"
    r"ofis disinda|isyeri disinda|izindeyim|yillik izindeyim)"
)
_AUTO_HEADERS = ("X-Autoreply", "X-Autorespond")
_AUTO_PRECEDENCE = frozenset({"auto_reply", "auto-reply", "bulk", "junk", "list"})
_ADDRESS_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")

LogFn = Callable[[str, str], None]


def _noop(_message: str, _level: str = "info") -> None:
    return None


# --- Sınıflandırma --------------------------------------------------------------------------------


def _header(inbound: mail.InboundMail, name: str) -> str:
    wanted = name.lower()
    for key, value in (inbound.headers or {}).items():
        if key.lower() == wanted:
            return str(value or "")
    return ""


def is_bounce(inbound: mail.InboundMail) -> bool:
    """Teslim edilemedi bildirimi mi? (Gönderen, içerik türü ya da konuya göre.)"""
    local = normalize_email(inbound.from_email).partition("@")[0]
    if any(local.startswith(name) for name in BOUNCE_SENDERS):
        return True
    if "delivery-status" in _header(inbound, "Content-Type").lower():
        return True
    return bool(_header(inbound, "X-Failed-Recipients")) or bool(
        _BOUNCE_SUBJECT_RE.search(fold(inbound.subject))
    )


def is_auto_reply(inbound: mail.InboundMail) -> bool:
    """Otomatik yanıt mı? (İzin iletisi, "başvurunuz alındı" gibi yanıt alınamayan adresler.)"""
    submitted = _header(inbound, "Auto-Submitted").strip().lower()
    if submitted and submitted != "no":
        return True
    if any(_header(inbound, name) for name in _AUTO_HEADERS):
        return True
    if _header(inbound, "Precedence").strip().lower() in _AUTO_PRECEDENCE:
        return True
    return is_noreply(inbound.from_email) or bool(_AUTO_SUBJECT_RE.search(fold(inbound.subject)))


def bounced_addresses(inbound: mail.InboundMail, known: Iterable[str]) -> set[str]:
    """Bildirimde adı geçen, bizim yazdığımız adresler."""
    text = f"{_header(inbound, 'X-Failed-Recipients')} {inbound.body_text or ''} {inbound.subject or ''}"
    found = {normalize_email(item) for item in _ADDRESS_RE.findall(text)}
    return found & set(known)


# --- Eşleştirme dizini ----------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Match:
    message: OutreachMessage
    #: thread | email | domain | name
    how: str


@dataclass(slots=True)
class SentIndex:
    """Yanıt beklenen iletilerin arama dizini (bir hesabın gönderdikleri)."""

    by_message_id: dict[str, OutreachMessage] = field(default_factory=dict)
    by_email: dict[str, list[OutreachMessage]] = field(default_factory=dict)
    by_company: dict[int, list[OutreachMessage]] = field(default_factory=dict)
    domain_companies: dict[str, set[int]] = field(default_factory=dict)
    name_companies: dict[str, set[int]] = field(default_factory=dict)
    replied_companies: set[int] = field(default_factory=set)
    #: Kayda geçmiş yanıtlar (yanıtlayan adres, zaman): aynı ileti yeniden okununca başka iletiye yazılmasın.
    recorded: set[tuple[str, datetime]] = field(default_factory=set)

    @property
    def emails(self) -> set[str]:
        return set(self.by_email)

    def add(self, message: OutreachMessage) -> None:
        address = normalize_email(message.to_email)
        if message.smtp_message_id:
            self.by_message_id[message.smtp_message_id.strip()] = message
        self.by_email.setdefault(address, []).append(message)
        if message.replied_at is not None and message.reply_from:
            self.recorded.add((message.reply_from, message.replied_at))
        company = message.company
        if company is None:
            return
        self.by_company.setdefault(company.id, []).append(message)
        if message.replied_at is not None:
            self.replied_companies.add(company.id)
        for raw in (email_domain(address), company.domain or ""):
            domain = registrable_domain(raw)
            if domain and not is_free_mail(domain):
                self.domain_companies.setdefault(domain, set()).add(company.id)
        name = company.name_norm or normalize_company_name(company.name)
        if len(name) >= MIN_NAME_LENGTH:
            self.name_companies.setdefault(name, set()).add(company.id)

    def search_terms(self) -> list[str]:
        """Sunucu taraflı arama terimleri: kurumsal alan adı, genel sağlayıcıda tam adres."""
        terms: dict[str, None] = {}
        for address in self.by_email:
            domain = email_domain(address)
            terms.setdefault(
                address if is_free_mail(domain) or not domain else registrable_domain(domain), None
            )
        for domain in self.domain_companies:
            terms.setdefault(domain, None)
        return [term for term in terms if term]


def build_index(user_id: int, account_id: int, now: datetime | None = None) -> SentIndex:
    cutoff = (now or utcnow()) - timedelta(days=LOOKBACK_DAYS)
    stmt = (
        owned(OutreachMessage, user_id)
        .options(selectinload(OutreachMessage.company))
        .where(
            OutreachMessage.mail_account_id == account_id,
            OutreachMessage.status == MessageStatus.SENT,
            OutreachMessage.sent_at >= cutoff,
        )
        .order_by(OutreachMessage.sent_at)
    )
    index = SentIndex()
    for message in db.session.scalars(stmt):
        index.add(message)
    return index


def _after_send(message: OutreachMessage, when: datetime) -> bool:
    return message.sent_at is None or when >= message.sent_at - CLOCK_SKEW


def _latest_before(messages: list[OutreachMessage], when: datetime) -> OutreachMessage | None:
    """Yanıttan önce gönderilmiş, henüz yanıtlanmamış en son ileti."""
    candidates = [item for item in messages if item.replied_at is None and _after_send(item, when)]
    return candidates[-1] if candidates else None


def _company_match(index: SentIndex, company_ids: set[int] | None, when: datetime) -> OutreachMessage | None:
    """Şirket düzeyinde eşleşme: yalnız tek şirkete çıkıyorsa ve şirket daha önce yanıtlanmış sayılmadıysa."""
    if not company_ids or len(company_ids) != 1:
        return None
    company_id = next(iter(company_ids))
    if company_id in index.replied_companies:
        return None
    return _latest_before(index.by_company.get(company_id, []), when)


def _name_candidates(index: SentIndex, display_name: str) -> set[int] | None:
    name = normalize_company_name(display_name)
    if len(name) < MIN_NAME_LENGTH:
        return None
    if name in index.name_companies:
        return index.name_companies[name]
    padded = f" {name} "
    hits: set[int] = set()
    for known, company_ids in index.name_companies.items():
        if len(known) >= MIN_PARTIAL_NAME_LENGTH and f" {known} " in padded:
            hits |= company_ids
    return hits or None


def match_reply(index: SentIndex, inbound: mail.InboundMail, now: datetime | None = None) -> Match | None:
    """Gelen iletiyi gönderilmiş bir iletiyle eşleştirir; emin değilse None."""
    when = inbound.date or now or utcnow()
    for reference in (inbound.in_reply_to, *(inbound.references or ())):
        message = index.by_message_id.get((reference or "").strip())
        if message is not None and _after_send(message, when):
            return Match(message, "thread")
    address = normalize_email(inbound.from_email)
    message = _latest_before(index.by_email.get(address, []), when)
    if message is not None:
        return Match(message, "email")
    domain = registrable_domain(email_domain(address))
    corporate = bool(domain) and not is_free_mail(domain)
    if corporate:
        message = _company_match(index, index.domain_companies.get(domain), when)
        if message is not None:
            return Match(message, "domain")
        if domain in index.domain_companies:
            # Alan adı bilinen şirketlere ait ama belirsiz ya da zaten yanıtlanmış: ada göre tahmin yürütme.
            return None
    message = _company_match(index, _name_candidates(index, inbound.from_name), when)
    return Match(message, "name") if message is not None else None


# --- Posta kutusu ---------------------------------------------------------------------------------


def _open_mailbox(account: MailAccount) -> Any:
    try:
        return mail.get_mailbox(account)
    except crypto.CryptoError as exc:
        raise DomainError(
            "Posta hesabının kayıtlı parolası okunamıyor; hesabı düzenleyip parolayı yeniden girin.",
            code="account_password",
        ) from exc


def _search(mailbox: Any, **kwargs: Any) -> tuple[list[mail.InboundMail], bool]:
    """Arama yapar; sonuç sınırı aşıldıysa bir üst basamakla yeniden dener. Dönen: (iletiler, kesildi mi)."""
    found: list[mail.InboundMail] = []
    truncated = False
    for limit in SEARCH_LIMITS:
        found = mailbox.search(limit=limit, **kwargs)
        truncated = bool(getattr(mailbox, "truncated", False)) or len(found) >= limit
        if not truncated:
            break
    return found, truncated


def fetch_inbound(
    mailbox: Any, since: datetime, terms: list[str], now: datetime
) -> tuple[list[mail.InboundMail], bool]:
    """Yanıt adayı iletileri getirir (eskiden yeniye). Dönen ikinci değer: sonuçlar sınırda kesildi mi."""
    merged: dict[str, mail.InboundMail] = {}
    truncated = False
    if getattr(mailbox, "supports_from_terms", False):
        for group in (terms, list(BOUNCE_SENDERS)):
            if not group:
                continue
            found, cut = _search(mailbox, since=since, from_addresses=group)
            truncated = truncated or cut
            merged.update({item.uid: item for item in found})
        if now - since <= timedelta(days=OPEN_SEARCH_DAYS):
            for item in mailbox.search(since=since, limit=OPEN_SEARCH_LIMIT):
                merged.setdefault(item.uid, item)
    else:
        found, truncated = _search(mailbox, since=since)
        merged.update({item.uid: item for item in found})
    return sorted(merged.values(), key=lambda item: item.date or now), truncated


# --- Yanıt taraması -------------------------------------------------------------------------------


@dataclass(slots=True)
class ReplyCheckResult:
    scanned: int = 0
    replies: int = 0
    auto_replies: int = 0
    bounces: int = 0
    truncated: bool = False

    def merge(self, other: ReplyCheckResult) -> None:
        self.scanned += other.scanned
        self.replies += other.replies
        self.auto_replies += other.auto_replies
        self.bounces += other.bounces
        self.truncated = self.truncated or other.truncated

    def as_dict(self) -> dict[str, Any]:
        return {
            "scanned": self.scanned,
            "replies": self.replies,
            "auto_replies": self.auto_replies,
            "bounces": self.bounces,
            "truncated": self.truncated,
        }


def _record_reply(message: OutreachMessage, inbound: mail.InboundMail, when: datetime) -> dict[str, Any]:
    message.replied_at = when
    message.reply_from = normalize_email(inbound.from_email)[:254]
    message.reply_subject = truncate(inbound.subject, 290) or None
    return {
        "user_id": message.user_id,
        "message_id": message.id,
        "company_id": message.company_id,
        "reply_at": when,
        "from_email": message.reply_from,
        "subject": message.reply_subject or "",
    }


def _apply_bounce(index: SentIndex, inbound: mail.InboundMail, when: datetime) -> list[OutreachMessage]:
    """Geri dönen iletileri başarısız yapar ve döner (adres için gönderilmeyecekler listesi önerilir)."""
    bounced: list[OutreachMessage] = []
    targets = [
        index.by_message_id.get((ref or "").strip()) for ref in (inbound.in_reply_to, *inbound.references)
    ]
    for address in bounced_addresses(inbound, index.emails):
        targets.extend(index.by_email.get(address, []))
    for message in targets:
        if message is None or message.status != MessageStatus.SENT or message.replied_at is not None:
            continue
        if not _after_send(message, when):
            continue
        message.status = MessageStatus.FAILED
        message.error_kind = service.ERROR_BOUNCE
        message.last_error = BOUNCE_TEXT
        bounced.append(message)
    return bounced


def process_inbound(
    index: SentIndex, inbound: list[mail.InboundMail], own_email: str, log: LogFn
) -> ReplyCheckResult:
    """Getirilen iletileri sınıflandırıp kayda işler; olayları commit'ten sonra yayar."""
    result = ReplyCheckResult(scanned=len(inbound))
    payloads: list[dict[str, Any]] = []
    own = normalize_email(own_email)
    for item in inbound:
        if normalize_email(item.from_email) == own:
            continue
        when = item.date or utcnow()
        if is_bounce(item):
            for message in _apply_bounce(index, item, when):
                result.bounces += 1
                log(
                    f"Geri döndü: {message.to_email}. Adresi gönderilmeyecekler listesine ekleyebilirsiniz.",
                    "warn",
                )
            continue
        seen_key = (normalize_email(item.from_email)[:254], when)
        if seen_key in index.recorded:
            # Taramalar bir saat örtüşür: bu yanıt daha önce işlendi, eski bir iletiye ikinci kez yazılmaz.
            continue
        match = match_reply(index, item)
        if match is None:
            continue
        message = match.message
        if is_auto_reply(item):
            if message.auto_reply_at is None:
                message.auto_reply_at = when
                result.auto_replies += 1
                log(f"Otomatik yanıt: {item.from_email} (yanıt sayılmadı).", "info")
            continue
        if message.replied_at is not None:
            continue
        payloads.append(_record_reply(message, item, when))
        index.recorded.add(seen_key)
        if message.company_id is not None:
            index.replied_companies.add(message.company_id)
        result.replies += 1
        log(f"Yanıt geldi: {item.from_email} → {message.to_email}", "info")
    db.session.commit()
    for payload in payloads:
        events.emit(events.outreach_reply_received, **payload)
    return result


def check_account(user_id: int, account_id: int, log: LogFn | None = None) -> ReplyCheckResult:
    """Bir posta hesabının kutusunu tarar ve yanıtları işler. Ağ çağrısı yapar: görev içinde çalışır."""
    log = log or _noop
    account = get_owned_or_404(MailAccount, account_id, user_id)
    started = utcnow()
    index = build_index(user_id, account.id, started)
    if not index.by_email:
        log(f"{account.email}: yanıt beklenen ileti yok.", "info")
        return ReplyCheckResult()
    earliest = min(
        (item.sent_at for items in index.by_email.values() for item in items if item.sent_at), default=started
    )
    since = max(earliest - CLOCK_SKEW, started - timedelta(days=LOOKBACK_DAYS))
    if account.reply_checked_at is not None:
        # Bir saat pay: önceki taramanın bitişiyle çakışan iletiler kaçmasın (aynı ileti ikinci kez sayılmaz).
        since = max(since, account.reply_checked_at - timedelta(hours=1))
    mailbox = _open_mailbox(account)
    try:
        inbound, truncated = fetch_inbound(mailbox, since, index.search_terms(), started)
    except mail.MailAuthError as exc:
        raise DomainError(
            f"{account.email}: posta kutusu girişi reddedildi. {exc}", code="account_auth"
        ) from exc
    except mail.MailError as exc:
        raise DomainError(
            f"{account.email}: posta kutusu okunamadı. {exc}", code="account_connection"
        ) from exc
    finally:
        mailbox.close()
    result = process_inbound(index, inbound, account.email, log)
    result.truncated = truncated
    if truncated:
        log(
            f"{account.email}: çok fazla ileti bulundu, en yeni {SEARCH_LIMITS[-1]} ileti tarandı; "
            "daha eski yanıtlar atlanmış olabilir.",
            "warn",
        )
    account = get_owned_or_404(MailAccount, account_id, user_id)
    account.reply_checked_at = started
    db.session.commit()
    log(
        f"{account.email}: {result.scanned} ileti tarandı, {result.replies} yanıt, "
        f"{result.auto_replies} otomatik yanıt, {result.bounces} geri dönen.",
        "info",
    )
    return result


def check_user(
    user_id: int, log: LogFn | None = None, should_stop: Callable[[], bool] | None = None
) -> ReplyCheckResult:
    """Kullanıcının tüm hesaplarını tarar. Bir hesaptaki hata diğerlerini durdurmaz; hata günlüğe yazılır."""
    log = log or _noop
    total = ReplyCheckResult()
    accounts = service.list_accounts(user_id)
    if not accounts:
        raise DomainError("Önce bir posta hesabı ekleyin.", code="account_missing")
    errors: list[str] = []
    for account in accounts:
        if should_stop is not None and should_stop():
            break
        try:
            total.merge(check_account(user_id, account.id, log))
        except DomainError as exc:
            db.session.rollback()
            errors.append(exc.message)
            log(exc.message, "error")
    if errors and len(errors) == len(accounts):
        raise DomainError(errors[0], code="reply_check_failed")
    return total


def check_all() -> dict[str, int]:
    """Periyodik iş: yanıt bekleyen iletisi olan tüm hesapları tarar."""
    cutoff = utcnow() - timedelta(days=LOOKBACK_DAYS)
    pairs = db.session.execute(
        select(OutreachMessage.user_id, OutreachMessage.mail_account_id)
        .where(
            OutreachMessage.status == MessageStatus.SENT,
            OutreachMessage.replied_at.is_(None),
            OutreachMessage.mail_account_id.is_not(None),
            OutreachMessage.sent_at >= cutoff,
            OutreachMessage.user_id.in_(select(User.id).where(User.is_active.is_(True))),
        )
        .distinct()
    ).all()
    totals = {"accounts": 0, "replies": 0, "errors": 0}
    for user_id, account_id in pairs:
        try:
            result = check_account(int(user_id), int(account_id))
        except Exception as exc:
            db.session.rollback()
            totals["errors"] += 1
            # Sunucu hata metni kişisel veri içerebilir; yalnız tür loglanır.
            logger.warning("Yanıt taraması başarısız (account_id=%s): %s", account_id, type(exc).__name__)
            continue
        totals["accounts"] += 1
        totals["replies"] += result.replies
    return totals


# --- Elle işaretleme ------------------------------------------------------------------------------


def mark_replied(user_id: int, message_id: int) -> OutreachMessage:
    """İletiyi elle "yanıt geldi" yapar (yanıt başka bir kanaldan geldiyse)."""
    message = get_owned_or_404(OutreachMessage, message_id, user_id)
    if message.status != MessageStatus.SENT:
        raise DomainError("Yalnız gönderilmiş ileti yanıtlandı olarak işaretlenebilir.", code="message_state")
    if message.replied_at is None:
        message.replied_at = utcnow()
        payload = {
            "user_id": user_id,
            "message_id": message.id,
            "company_id": message.company_id,
            "reply_at": message.replied_at,
            "from_email": message.reply_from or message.to_email,
            "subject": message.reply_subject or "",
        }
        db.session.commit()
        events.emit(events.outreach_reply_received, **payload)
    return message


def mark_many_replied(user_id: int, ids: Iterable[int]) -> int:
    """Seçilen gönderilmiş iletileri elle "yanıt geldi" yapar; değişen ileti sayısını döner."""
    wanted = [int(item) for item in ids]
    if not wanted:
        return 0
    pending = db.session.scalars(
        owned(OutreachMessage, user_id).where(
            OutreachMessage.id.in_(wanted),
            OutreachMessage.status == MessageStatus.SENT,
            OutreachMessage.replied_at.is_(None),
        )
    ).all()
    for message in pending:
        mark_replied(user_id, message.id)
    return len(pending)


def unmark_replied(user_id: int, message_id: int) -> OutreachMessage:
    message = get_owned_or_404(OutreachMessage, message_id, user_id)
    message.replied_at = None
    message.reply_from = None
    message.reply_subject = None
    db.session.commit()
    return message


# --- "Daha önce yazdıklarım" taraması -------------------------------------------------------------


@dataclass(slots=True)
class SentScanResult:
    scanned: int = 0
    marked: int = 0
    confirmed: int = 0
    truncated: bool = False
    supported: bool = True

    def as_dict(self) -> dict[str, Any]:
        return {
            "scanned": self.scanned,
            "marked": self.marked,
            "confirmed": self.confirmed,
            "truncated": self.truncated,
            "supported": self.supported,
        }


def sent_mail(mailbox: Any, since: datetime, limit: int) -> tuple[list[mail.InboundMail], bool] | None:
    """Gönderilenler klasöründeki iletiler; okuyucu bunu desteklemiyorsa None."""
    reader = getattr(mailbox, "search_sent", None)
    if reader is None:
        return None
    found = reader(since=since, limit=limit)
    return found, bool(getattr(mailbox, "truncated", False))


def _company_lookup(user_id: int) -> tuple[dict[str, Contact], dict[str, set[int]]]:
    """(adres -> kişi, kurumsal alan adı -> şirket kimlikleri)."""
    by_email: dict[str, Contact] = {}
    by_domain: dict[str, set[int]] = {}
    for contact in db.session.scalars(owned(Contact, user_id)):
        by_email[contact.email_norm] = contact
        domain = registrable_domain(email_domain(contact.email_norm))
        if domain and not is_free_mail(domain):
            by_domain.setdefault(domain, set()).add(contact.company_id)
    for company_id, raw in db.session.execute(
        select(Company.id, Company.domain).where(Company.user_id == user_id, Company.domain.is_not(None))
    ):
        domain = registrable_domain(raw)
        if domain and not is_free_mail(domain):
            by_domain.setdefault(domain, set()).add(int(company_id))
    return by_email, by_domain


def _known_message_ids(user_id: int, sent: list[mail.InboundMail]) -> set[str]:
    """Gönderilenler'deki iletilerden, bu uygulamanın kendi gönderdikleri (Message-ID eşleşmesiyle)."""
    ids = sorted({(item.message_id or "").strip() for item in sent} - {""})
    known: set[str] = set()
    for start in range(0, len(ids), 500):
        known.update(
            db.session.scalars(
                select(OutreachMessage.smtp_message_id).where(
                    OutreachMessage.user_id == user_id,
                    OutreachMessage.smtp_message_id.in_(ids[start : start + 500]),
                )
            )
        )
    return known


def _confirm_unknown(user_id: int, sent: list[mail.InboundMail]) -> int:
    """Sonucu bilinmeyen iletilerden Gönderilenler'de bulunanları "gönderildi" yapar."""
    ids = {(item.message_id or "").strip() for item in sent} - {""}
    if not ids:
        return 0
    waiting = db.session.scalars(
        owned(OutreachMessage, user_id).where(
            OutreachMessage.status == MessageStatus.FAILED,
            OutreachMessage.error_kind == service.ERROR_UNKNOWN,
            OutreachMessage.smtp_message_id.in_(ids),
        )
    ).all()
    return campaigns.mark_messages_sent(user_id, [item.id for item in waiting]) if waiting else 0


def scan_sent(user_id: int, account_id: int, *, days: int = 365, log: LogFn | None = None) -> SentScanResult:
    """Gönderilenler klasörünü tarar: daha önce elle yazılmış şirketleri "yazıldı" olarak kaydeder.

    Kayıtlar `source="mailbox"` taşır; böylece yeni kampanyalar bu şirketleri "daha önce yazılmış" sayar.
    """
    log = log or _noop
    account = get_owned_or_404(MailAccount, account_id, user_id)
    now = utcnow()
    mailbox = _open_mailbox(account)
    try:
        found = sent_mail(mailbox, now - timedelta(days=max(1, min(days, 3650))), SEARCH_LIMITS[-1])
    except mail.MailAuthError as exc:
        raise DomainError(
            f"{account.email}: posta kutusu girişi reddedildi. {exc}", code="account_auth"
        ) from exc
    except mail.MailError as exc:
        raise DomainError(
            f"{account.email}: posta kutusu okunamadı. {exc}", code="account_connection"
        ) from exc
    finally:
        mailbox.close()
    if found is None:
        log("Bu posta bağlantısı Gönderilenler klasörünü okuyamıyor.", "warn")
        return SentScanResult(supported=False)
    sent, truncated = found
    result = SentScanResult(scanned=len(sent), truncated=truncated)
    result.confirmed = _confirm_unknown(user_id, sent)

    by_email, by_domain = _company_lookup(user_id)
    contacted = campaigns.contacted_company_ids(user_id)
    known_addresses = campaigns.contacted_emails(user_id)
    own = normalize_email(account.email)
    ours = _known_message_ids(user_id, sent)
    for item in sorted(sent, key=lambda entry: entry.date or now):
        if (item.message_id or "").strip() in ours:
            # Bu uygulamanın gönderdiği ileti (ör. sonradan geri dönmüş): ikinci kez kaydedilmez.
            continue
        for raw in item.to_emails:
            address = normalize_email(raw)
            if not address or address == own or address in known_addresses:
                continue
            contact = by_email.get(address)
            company_id = contact.company_id if contact else None
            if company_id is None:
                hits = by_domain.get(registrable_domain(email_domain(address)), set())
                company_id = next(iter(hits)) if len(hits) == 1 else None
            if company_id is None or company_id in contacted:
                continue
            db.session.add(
                OutreachMessage(
                    user_id=user_id,
                    company_id=company_id,
                    contact_id=contact.id if contact else None,
                    to_email=address,
                    subject=truncate(item.subject, 290),
                    status=MessageStatus.SENT,
                    sent_at=item.date or now,
                    attempts=1,
                    smtp_message_id=(item.message_id or None),
                    # Hesap yazılır: bugün elle gönderilenler de sağlayıcının günlük kotasından düşer.
                    mail_account_id=account.id,
                    source="mailbox",
                )
            )
            contacted.add(company_id)
            known_addresses.add(address)
            result.marked += 1
            log(f"Daha önce yazılmış: {address}", "info")
    if result.marked:
        # Eski yazışmalara gelmiş yanıtlar son taramadan önceye düşer; sonraki tarama pencereyi baştan alsın.
        account.reply_checked_at = None
    db.session.commit()
    if truncated:
        log(f"Çok fazla ileti var: yalnız en yeni {SEARCH_LIMITS[-1]} ileti tarandı.", "warn")
    log(
        f"{result.scanned} gönderilmiş ileti tarandı, "
        f"{result.marked} şirket “daha önce yazıldı” olarak kaydedildi.",
        "info",
    )
    return result

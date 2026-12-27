"""Outreach ortak iş kuralları: posta hesapları, gönderilmeyecekler listesi, günlük kota ve özetler.

İşlevler `user_id` alır, `current_user`'a bakmaz. Diğer parçalar: `template_service` (şablon ve ekler),
`campaigns` (alıcı seçimi, kuyruk, kampanya durumu), `sender` (gönderim), `replies` (yanıt takibi).
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import Select, and_, func, or_, select

from app.core import nav
from app.core.enums import CampaignStatus, MessageStatus
from app.core.errors import DomainError
from app.core.notify import site_path
from app.core.search import LIKE_ESCAPE, like_pattern, text_match
from app.core.tenancy import get_owned_or_404, owned
from app.core.text import email_domain, extract_domain, fold, is_valid_email, normalize_email, normalize_ws
from app.core.timeutil import DEFAULT_TIMEZONE, day_bounds, utcnow
from app.extensions import db
from app.integrations import mail
from app.models.outreach import Campaign, MailAccount, MailTemplate, OutreachMessage, Suppression
from app.models.user import User
from app.security import crypto

MAX_DAILY_LIMIT = 2000
MAX_ACTIVITY_LINES = 200
#: Hata türleri (`OutreachMessage.error_kind`).
ERROR_UNKNOWN = "unknown"
ERROR_BOUNCE = "bounce"

GMAIL_PRESET: dict[str, Any] = {
    "smtp_host": "smtp.gmail.com",
    "smtp_port": 465,
    "imap_host": "imap.gmail.com",
    "imap_port": 993,
}
#: Sunucuyu belirleyen alanlar: biri değişirse kayıtlı parola yeni sunucuya gönderilmez (yeniden istenir).
_SERVER_FIELDS = ("email", "smtp_host", "smtp_port", "imap_host", "imap_port")


# --- Yardımcılar ----------------------------------------------------------------------------------


#: Uç için site içi yol; istek dışında (görev, periyodik iş) da çalışır. Bildirimler `core.notify.notify`
#: ile yazılır (kullanıcı "outreach" kümesini susturduysa satır eklenmez).
url_path = site_path


def user_timezone(user_id: int) -> str:
    zone = db.session.scalar(select(User.timezone).where(User.id == user_id))
    return zone or DEFAULT_TIMEZONE


def log_activity(campaign: Campaign, message: str, level: str = "info") -> None:
    """Kampanyanın etkinlik günlüğüne satır ekler (commit etmez). Liste yeniden atanır, yerinde değişmez."""
    line = {"t": utcnow().isoformat(timespec="seconds"), "level": level, "msg": message[:500]}
    campaign.activity = [*(campaign.activity or []), line][-MAX_ACTIVITY_LINES:]


def count(stmt: Select[Any]) -> int:
    return int(db.session.scalar(select(func.count()).select_from(stmt.subquery())) or 0)


# --- Posta hesapları ------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class AccountInput:
    label: str
    email: str
    smtp_host: str
    smtp_port: int
    imap_host: str | None
    imap_port: int
    daily_limit: int
    #: Boşsa kayıtlı parola korunur (yeni hesapta zorunludur).
    password: str | None = None


def list_accounts(user_id: int) -> list[MailAccount]:
    return list(db.session.scalars(owned(MailAccount, user_id).order_by(MailAccount.id)))


def get_account(user_id: int, account_id: int) -> MailAccount:
    return get_owned_or_404(MailAccount, account_id, user_id)


def _clean_host(value: str | None, label: str, *, required: bool) -> str | None:
    text = (value or "").strip().lower()
    if not text:
        if required:
            raise DomainError(f"{label} boş olamaz.", code="account_host")
        return None
    host = extract_domain(text)
    if not host or host != text:
        raise DomainError(f"{label} bir sunucu adı olmalı (ör. smtp.ornek.com).", code="account_host")
    return host


def _clean_port(value: Any, label: str) -> int:
    try:
        port = int(value)
    except (TypeError, ValueError):
        port = 0
    if not 1 <= port <= 65535:
        raise DomainError(f"{label} 1 ile 65535 arasında olmalı.", code="account_port")
    return port


def _account_values(user_id: int, data: AccountInput, ignore_id: int | None) -> dict[str, Any]:
    email = normalize_email(data.email)
    if not is_valid_email(email):
        raise DomainError("Geçerli bir e-posta adresi girin.", code="account_email")
    clash = owned(MailAccount, user_id).where(MailAccount.email == email)
    if ignore_id is not None:
        clash = clash.where(MailAccount.id != ignore_id)
    if db.session.scalar(clash) is not None:
        raise DomainError(
            "Bu adresle kayıtlı bir posta hesabınız var.", code="account_duplicate", status_code=409
        )
    try:
        daily_limit = int(data.daily_limit)
    except (TypeError, ValueError):
        daily_limit = 0
    if not 1 <= daily_limit <= MAX_DAILY_LIMIT:
        raise DomainError(f"Günlük limit 1 ile {MAX_DAILY_LIMIT} arasında olmalı.", code="account_limit")
    return {
        "label": normalize_ws(data.label)[:100],
        "email": email,
        "smtp_host": _clean_host(data.smtp_host, "Giden posta sunucusu", required=True),
        "smtp_port": _clean_port(data.smtp_port, "Giden posta kapısı"),
        "imap_host": _clean_host(data.imap_host, "Gelen posta sunucusu", required=False),
        "imap_port": _clean_port(data.imap_port, "Gelen posta kapısı"),
        "daily_limit": daily_limit,
    }


def create_account(user_id: int, data: AccountInput) -> MailAccount:
    values = _account_values(user_id, data, None)
    if not data.password:
        raise DomainError("Parola boş olamaz.", code="account_password")
    account = MailAccount(user_id=user_id, **values)
    account.set_password(data.password)
    db.session.add(account)
    db.session.commit()
    return account


def update_account(user_id: int, account_id: int, data: AccountInput) -> MailAccount:
    """Hesabı günceller. Sunucu ya da adres değiştiyse parola yeniden girilmelidir.

    Kayıtlı parolanın, sonradan yazılan başka bir sunucuya gönderilmesi böylece engellenir.
    """
    account = get_account(user_id, account_id)
    values = _account_values(user_id, data, account.id)
    server_changed = any(getattr(account, name) != values[name] for name in _SERVER_FIELDS)
    if server_changed and not data.password:
        raise DomainError(
            "Adres ya da sunucu bilgisi değişti; parolayı yeniden girmeniz gerekir.", code="account_password"
        )
    for name, value in values.items():
        setattr(account, name, value)
    if data.password:
        account.set_password(data.password)
    if server_changed or data.password:
        account.verified_at = None
    db.session.commit()
    return account


def delete_account(user_id: int, account_id: int) -> int:
    """Hesabı siler; bu hesapla çalışan kampanyalar duraklatılır. Duraklatılan kampanya sayısını döner."""
    account = get_account(user_id, account_id)
    active = db.session.scalars(
        owned(Campaign, user_id).where(
            Campaign.mail_account_id == account.id,
            Campaign.status.in_((CampaignStatus.RUNNING, CampaignStatus.SCHEDULED)),
        )
    ).all()
    for campaign in active:
        campaign.status = CampaignStatus.PAUSED
        campaign.stop_reason = "Posta hesabı silindi; yeni bir hesap seçip sürdürün."
        campaign.next_run_at = None
        log_activity(campaign, "Posta hesabı silindiği için kampanya duraklatıldı.", "warn")
    db.session.delete(account)
    db.session.commit()
    return len(active)


def active_campaign_counts(user_id: int) -> dict[int, int]:
    """Hesap başına etkin (çalışan ya da zamanlanmış) kampanya sayısı; silme onayında sayıyla söylenir."""
    rows = db.session.execute(
        select(Campaign.mail_account_id, func.count(Campaign.id))
        .where(
            Campaign.user_id == user_id,
            Campaign.mail_account_id.is_not(None),
            Campaign.status.in_((CampaignStatus.RUNNING, CampaignStatus.SCHEDULED)),
        )
        .group_by(Campaign.mail_account_id)
    ).all()
    return {int(account_id): int(total) for account_id, total in rows}


def password_usable(account: MailAccount) -> bool:
    """Kayıtlı parola çözülebiliyor mu? (Anahtar değiştiyse çözülemez; şifreli metin parola sayılmaz.)"""
    if not account.has_password:
        return False
    try:
        account.get_password()
    except crypto.CryptoError:
        return False
    return True


def verify_connection(user_id: int, account_id: int) -> MailAccount:
    """Bağlantıyı yalnız kayıtlı parola ve kayıtlı sunucuyla sınar; başarılıysa `verified_at` yazılır.

    Dışarıdan sunucu ya da parola almaz. Ağ çağrısı yapar: istek içinde değil görevde çalıştırılır.
    """
    account = get_account(user_id, account_id)
    try:
        transport = mail.get_transport(account)
        try:
            transport.test_connection()
        finally:
            transport.close()
        if account.imap_host:
            mailbox = mail.get_mailbox(account)
            try:
                mailbox.test_connection()
            finally:
                mailbox.close()
    except crypto.CryptoError as exc:
        raise DomainError(
            "Kayıtlı parola çözülemedi; parolayı yeniden girin.", code="account_password"
        ) from exc
    except mail.MailAuthError as exc:
        raise DomainError(f"Giriş reddedildi: {exc}", code="account_auth") from exc
    except mail.MailError as exc:
        raise DomainError(f"Bağlantı kurulamadı: {exc}", code="account_connection") from exc
    account.verified_at = utcnow()
    db.session.commit()
    return account


# --- Günlük kota -----------------------------------------------------------------------------------


def quota_condition(
    account_id: int, day_start: datetime, day_end: datetime, model: Any = OutreachMessage
) -> Any:
    """Bir hesabın o günkü kotasına sayılan iletiler (`model`: alt sorguda takma adlı tablo verilebilir).

    Gönderilenler, o an gönderilmekte olanlar ve sonucu bilinmeyenler (gitmiş olabilir) sayılır. Satır
    silinmediği ve geri dönen ileti `sent_at` değerini koruduğu için sayaç sonradan düşmez.
    """
    in_day = and_(model.sent_at >= day_start, model.sent_at < day_end)
    claimed_in_day = and_(model.claimed_at >= day_start, model.claimed_at < day_end)
    return and_(
        model.mail_account_id == account_id,
        or_(
            in_day,
            model.status == MessageStatus.SENDING,
            and_(model.status == MessageStatus.FAILED, model.error_kind == ERROR_UNKNOWN, claimed_in_day),
        ),
    )


def sent_today(user_id: int, account_id: int, tz: str | None = None) -> int:
    """Hesabın, KULLANICININ saat dilimindeki bugüne ait kota kullanımı."""
    start, end = day_bounds(tz=tz or user_timezone(user_id))
    stmt = select(func.count(OutreachMessage.id)).where(
        OutreachMessage.user_id == user_id, quota_condition(account_id, start, end)
    )
    return int(db.session.scalar(stmt) or 0)


@dataclass(frozen=True, slots=True)
class Quota:
    account: MailAccount
    used: int

    @property
    def limit(self) -> int:
        return int(self.account.daily_limit)

    @property
    def remaining(self) -> int:
        return max(0, self.limit - self.used)


def quotas(user_id: int) -> list[Quota]:
    tz = user_timezone(user_id)
    return [Quota(account, sent_today(user_id, account.id, tz)) for account in list_accounts(user_id)]


# --- Gönderilmeyecekler ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SuppressionSet:
    """Kullanıcının gönderilmeyecekler listesi; adres ya da alan adı eşleşmesi."""

    emails: frozenset[str]
    domains: frozenset[str]

    def blocks(self, email: str | None) -> bool:
        address = normalize_email(email)
        if not address:
            return False
        if address in self.emails:
            return True
        domain = email_domain(address)
        return any(domain == item or domain.endswith("." + item) for item in self.domains)


def suppression_set(user_id: int) -> SuppressionSet:
    rows = db.session.execute(
        select(Suppression.email_norm, Suppression.domain).where(Suppression.user_id == user_id)
    ).all()
    return SuppressionSet(
        emails=frozenset(row.email_norm for row in rows if row.email_norm),
        domains=frozenset(row.domain for row in rows if row.domain),
    )


def is_suppressed(user_id: int, email: str | None) -> bool:
    return suppression_set(user_id).blocks(email)


def parse_suppression_target(value: str | None) -> tuple[str | None, str | None]:
    """Girdiyi (adres, alan adı) ikilisine çevirir: `a@x.com` adres, `x.com` ya da `@x.com` alan adıdır."""
    text = (value or "").strip().lower()
    if not text:
        raise DomainError("Bir adres ya da alan adı yazın.", code="suppression_empty")
    if "@" in text and not text.startswith("@"):
        email = normalize_email(text)
        if not is_valid_email(email):
            raise DomainError("Geçerli bir e-posta adresi ya da alan adı yazın.", code="suppression_invalid")
        return email, None
    domain = extract_domain(text.lstrip("@"))
    if not domain:
        raise DomainError("Geçerli bir e-posta adresi ya da alan adı yazın.", code="suppression_invalid")
    return None, domain


def add_suppression(
    user_id: int, target: str | None, reason: str = "", *, commit: bool = True
) -> Suppression:
    """Adresi ya da alan adını listeye ekler; zaten varsa var olan kaydı döner.

    Sıradaki iletilerden bu hedefe gidecek olanlar hemen "atlandı" yapılır.
    """
    email, domain = parse_suppression_target(target)
    column = Suppression.email_norm if email else Suppression.domain
    existing = db.session.scalar(owned(Suppression, user_id).where(column == (email or domain)))
    if existing is not None:
        return existing
    row = Suppression(user_id=user_id, email_norm=email, domain=domain, reason=normalize_ws(reason)[:200])
    db.session.add(row)
    db.session.flush()
    _skip_queued_for(
        user_id, SuppressionSet(frozenset({email} if email else ()), frozenset({domain} if domain else ()))
    )
    if commit:
        db.session.commit()
    return row


def _skip_queued_for(user_id: int, blocked: SuppressionSet) -> int:
    queued = db.session.scalars(
        owned(OutreachMessage, user_id).where(OutreachMessage.status == MessageStatus.QUEUED)
    )
    skipped = 0
    for message in queued:
        if blocked.blocks(message.to_email):
            message.status = MessageStatus.SKIPPED
            message.last_error = "Adres gönderilmeyecekler listesinde."
            skipped += 1
    return skipped


def add_suppressions(user_id: int, targets: Iterable[str], reason: str = "") -> int:
    """Birden çok hedef ekler; geçersizleri atlar. Eklenen (ya da zaten var olan) kayıt sayısını döner."""
    added = 0
    for target in targets:
        try:
            add_suppression(user_id, target, reason, commit=False)
        except DomainError:
            continue
        added += 1
    db.session.commit()
    return added


def delete_suppression(user_id: int, suppression_id: int) -> None:
    db.session.delete(get_owned_or_404(Suppression, suppression_id, user_id))
    db.session.commit()


def suppressions_query(user_id: int, q: str | None = None) -> Select[tuple[Suppression]]:
    stmt = owned(Suppression, user_id).order_by(Suppression.id.desc())
    needle = (q or "").strip()
    if needle:
        like = like_pattern(needle.lower())
        stmt = stmt.where(
            or_(
                Suppression.email_norm.like(like, escape=LIKE_ESCAPE),
                Suppression.domain.like(like, escape=LIKE_ESCAPE),
                text_match(Suppression.reason, needle),
            )
        )
    return stmt


# --- Özet, durum çubuğu, palet araması ------------------------------------------------------------


def _message_count(user_id: int, *conditions: Any) -> int:
    stmt = select(func.count(OutreachMessage.id)).where(OutreachMessage.user_id == user_id, *conditions)
    return int(db.session.scalar(stmt) or 0)


def needs_review_count(user_id: int) -> int:
    """Gidip gitmediği bilinmeyen, elle karar bekleyen iletiler."""
    return _message_count(
        user_id, OutreachMessage.status == MessageStatus.FAILED, OutreachMessage.error_kind == ERROR_UNKNOWN
    )


def summary(user_id: int) -> dict[str, Any]:
    """Pano için özet: bugünkü kota, toplamlar, yanıt oranı ve çalışan kampanyalar."""
    user_quotas = quotas(user_id)
    sent_total = _message_count(user_id, OutreachMessage.status == MessageStatus.SENT)
    replied_total = _message_count(user_id, OutreachMessage.replied_at.is_not(None))
    running = db.session.scalars(
        owned(Campaign, user_id)
        .where(Campaign.status.in_((CampaignStatus.RUNNING, CampaignStatus.SCHEDULED)))
        .order_by(Campaign.id.desc())
    ).all()
    return {
        "sent_today": sum(item.used for item in user_quotas),
        "daily_limit": sum(item.limit for item in user_quotas),
        "sent_total": sent_total,
        "replied_total": replied_total,
        "reply_rate": (replied_total / sent_total) if sent_total else 0.0,
        "queued": _message_count(user_id, OutreachMessage.status == MessageStatus.QUEUED),
        "failed": _message_count(user_id, OutreachMessage.status == MessageStatus.FAILED),
        "needs_review": needs_review_count(user_id),
        "running_campaigns": [
            {"id": item.id, "name": item.name, "status": str(item.status)} for item in running
        ],
        "paused_campaigns": count(
            owned(Campaign, user_id).where(
                Campaign.status == CampaignStatus.PAUSED, Campaign.stop_reason.is_not(None)
            )
        ),
        "last_reply_at": db.session.scalar(
            select(func.max(OutreachMessage.replied_at)).where(OutreachMessage.user_id == user_id)
        ),
        "has_account": bool(user_quotas),
    }


def status_items(user_id: int) -> list[nav.StatusItem]:
    """Durum çubuğu: kampanya durumu ve bugünkü kota (ör. 37/100). Her istekte çağrılır; ucuz tutulur."""
    accounts = db.session.execute(
        select(MailAccount.id, MailAccount.daily_limit).where(MailAccount.user_id == user_id)
    ).all()
    if not accounts:
        return []
    url = url_path("outreach.index")
    states = dict(
        db.session.execute(
            select(Campaign.status, func.count(Campaign.id))
            .where(
                Campaign.user_id == user_id,
                Campaign.status.in_(
                    (CampaignStatus.RUNNING, CampaignStatus.SCHEDULED, CampaignStatus.PAUSED)
                ),
            )
            .group_by(Campaign.status)
        ).all()
    )
    items: list[nav.StatusItem] = []
    if states.get(CampaignStatus.RUNNING):
        items.append(
            nav.StatusItem(
                key="outreach.state",
                label="Gönderim",
                value="çalışıyor",
                icon="play",
                tone="syn-green",
                url=url,
            )
        )
    elif states.get(CampaignStatus.PAUSED):
        items.append(
            nav.StatusItem(
                key="outreach.state",
                label="Gönderim",
                value="duraklatıldı",
                icon="pause",
                tone="syn-yellow",
                url=url,
            )
        )
    elif states.get(CampaignStatus.SCHEDULED):
        items.append(
            nav.StatusItem(
                key="outreach.state",
                label="Gönderim",
                value="zamanlandı",
                icon="calendar-clock",
                tone="syn-cyan",
                url=url,
            )
        )
    tz = user_timezone(user_id)
    used = sum(sent_today(user_id, row.id, tz) for row in accounts)
    limit = sum(int(row.daily_limit) for row in accounts)
    items.append(
        nav.StatusItem(
            key="outreach.quota",
            label="Bugün",
            value=f"{used}/{limit}",
            icon="send",
            tone="syn-yellow" if used >= limit else "syn-gray",
            url=url,
            title="Bugün gönderilen e-posta / günlük limit",
        )
    )
    return items


def search(user_id: int, query: str, limit: int) -> list[nav.SearchResult]:
    """Palet araması: kampanyalar ve şablonlar (yalnız kullanıcının kendi kayıtları)."""
    needle = fold(query)
    if not needle:
        return []
    results: list[nav.SearchResult] = []
    for campaign in db.session.scalars(owned(Campaign, user_id).order_by(Campaign.id.desc()).limit(200)):
        if needle in fold(campaign.name):
            results.append(
                nav.SearchResult(
                    label=campaign.name,
                    url=url_path("outreach.campaign", id=campaign.id),
                    kind="Kampanya",
                    icon="send",
                )
            )
    for template in db.session.scalars(owned(MailTemplate, user_id).order_by(MailTemplate.name).limit(200)):
        if needle in fold(template.name) or needle in fold(template.subject):
            results.append(
                nav.SearchResult(
                    label=template.name,
                    url=url_path("outreach.template_detail", id=template.id),
                    kind="E-posta şablonu",
                    icon="file-text",
                    detail=template.subject,
                )
            )
    return results[:limit]

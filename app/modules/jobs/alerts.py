"""E-posta iş uyarıları: kullanıcının posta kutusundaki ilan uyarısı iletilerinden özel ilan üretir.

Posta kutusu yalnız okunur (ileti silinmez, işaretlenmez). Özellik kullanıcı açana kadar kapalıdır.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from app.core import prefs
from app.core.errors import DomainError
from app.core.tenancy import owned
from app.core.text import email_domain, is_valid_email, normalize_email
from app.core.timeutil import parse_iso, utcnow
from app.extensions import db
from app.integrations.job_sources import email_alerts
from app.integrations.job_sources.base import NormalizedJob
from app.integrations.mail import ALERT_BODY_BYTES, MAX_BODY_BYTES, MailError
from app.models import MailAccount
from app.modules.jobs import bridge, ingest, service

PREF_KEY = "jobs.email_alerts"
FIRST_SCAN_DAYS = 14
#: Posta sunucusunun saat farkı ve geç teslim için önceki taramayla örtüşme payı.
OVERLAP_HOURS = 24
MAX_MAILS = 500
#: İleti başına okunan ham gövde baytı. Uyarı iletilerinde düz metin ve (kodlanmış) HTML parçaları aynı
#: sınırı paylaşır; çok ilanlı özetlerde HTML'in sonu kesilmesin diye genel sınırın iki katı istenir.
#: Yine de kesilen iletide ayrıştırıcı yarım kalan son kartı atar, eksikleri düz metin parçasından tamamlar.
ALERT_FETCH_BYTES = min(MAX_BODY_BYTES, 2 * ALERT_BODY_BYTES)
MAX_SENDERS = 20
_DOMAIN_RE = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,24}")

Log = Callable[[str, str], None]


@dataclass(slots=True)
class AlertSettings:
    enabled: bool = False
    mail_account_id: int | None = None
    #: Tanınan gönderenler (`email_alerts.ALERT_DOMAINS`) dışında uyarı gönderen adresler.
    senders: list[str] = field(default_factory=list)
    last_checked_at: datetime | None = None
    last_status: str | None = None
    last_error: str | None = None
    last_created: int = 0

    def to_pref(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "mail_account_id": self.mail_account_id,
            "senders": list(self.senders),
            "last_checked_at": self.last_checked_at.isoformat() if self.last_checked_at else None,
            "last_status": self.last_status,
            "last_error": self.last_error,
            "last_created": self.last_created,
        }


@dataclass(frozen=True, slots=True)
class ScanResult:
    mails: int
    alerts: int
    found: int
    created: int


def get_settings(user_id: int) -> AlertSettings:
    raw = prefs.get_pref(user_id, PREF_KEY)
    if not isinstance(raw, dict):
        return AlertSettings()
    account_id = raw.get("mail_account_id")
    senders = raw.get("senders")
    return AlertSettings(
        enabled=bool(raw.get("enabled")),
        mail_account_id=account_id if isinstance(account_id, int) else None,
        senders=[str(item) for item in senders] if isinstance(senders, list) else [],
        last_checked_at=parse_iso(raw.get("last_checked_at")) if raw.get("last_checked_at") else None,
        last_status=raw.get("last_status") if isinstance(raw.get("last_status"), str) else None,
        last_error=raw.get("last_error") if isinstance(raw.get("last_error"), str) else None,
        last_created=int(raw.get("last_created") or 0),
    )


def mail_accounts(user_id: int) -> list[MailAccount]:
    return list(db.session.scalars(owned(MailAccount, user_id).order_by(MailAccount.label, MailAccount.id)))


def clean_senders(values: Iterable[str]) -> list[str]:
    """Geçerli e-posta adresleri ve alan adları (`uyari@site.com` ya da `site.com`)."""
    result: list[str] = []
    for value in values:
        entry = (normalize_email(value) or "").removeprefix("@")
        if "@" not in entry:
            valid = bool(_DOMAIN_RE.fullmatch(entry))
        else:
            valid = is_valid_email(entry)
        if valid and entry not in result:
            result.append(entry)
    return result[:MAX_SENDERS]


def _listed(sender: str, extra_senders: set[str]) -> bool:
    address = normalize_email(sender) or ""
    domain = email_domain(address) or ""
    return address in extra_senders or any(
        domain == entry or domain.endswith(f".{entry}") for entry in extra_senders if "@" not in entry
    )


def save_settings(
    user_id: int, *, enabled: bool, mail_account_id: int | None, senders: Iterable[str]
) -> AlertSettings:
    settings = get_settings(user_id)
    account = None
    if mail_account_id is not None:
        account = db.session.scalars(
            owned(MailAccount, user_id).where(MailAccount.id == mail_account_id)
        ).first()
    if enabled and account is None:
        raise DomainError("Uyarıları açmak için bir posta hesabı seçin.", code="alerts_no_account")
    if settings.mail_account_id != (account.id if account else None):
        # Hesap değiştiyse yeni kutu baştan taranır.
        settings.last_checked_at = None
    settings.enabled = bool(enabled)
    settings.mail_account_id = account.id if account else None
    settings.senders = clean_senders(senders)
    prefs.set_pref(user_id, PREF_KEY, settings.to_pref())
    return settings


def _is_alert(sender: str, subject: str, extra_senders: set[str]) -> bool:
    """Yalnız bilinen uyarı gönderenleri ve kullanıcının eklediği adresler işlenir; başka ileti okunmaz."""
    return email_alerts.detect_alert_kind(sender, subject) != "generic" or _listed(sender, extra_senders)


def _read_alerts(
    account: MailAccount, since: datetime, senders: set[str]
) -> tuple[int, int, list[NormalizedJob]]:
    """Posta kutusundan yalnız uyarı gönderenlerinin iletilerini ister ve ilanlara ayrıştırır.

    Sunucuya gönderen süzgeci verilir: tanınan uyarı alan adları ile kullanıcının eklediği adres ve alan
    adları. Başka iletiler (kişisel yazışmalar) hiç indirilmez. Uyarı iletileri çoğunlukla yalnız HTML
    olduğu için gövde `ALERT_FETCH_BYTES` kadar okunur; HTML ve düz metin hâli ayrıştırıcıya verilir.
    """
    addresses = sorted(entry for entry in senders if "@" in entry)
    domains = sorted({*email_alerts.ALERT_DOMAINS, *(entry for entry in senders if "@" not in entry)})
    mailbox = bridge.open_mailbox(account)
    try:
        mails = mailbox.search(
            since=since,
            limit=MAX_MAILS,
            from_addresses=addresses or None,
            from_domains=domains,
            body_bytes=ALERT_FETCH_BYTES,
        )
    finally:
        mailbox.close()
    jobs: list[NormalizedJob] = []
    alerts = 0
    for mail in mails:
        # Okuyucu süzse de kural burada yeniden uygulanır: süzgeci uygulamayan bir okuyucu olsa bile
        # uyarı olmayan ileti ayrıştırılmaz.
        if not _is_alert(mail.from_email, mail.subject, senders):
            continue
        alerts += 1
        jobs.extend(
            email_alerts.parse_alert(
                sender=mail.from_email,
                subject=mail.subject,
                html=mail.body_html,
                text=mail.body_text,
                received_at=mail.date,
            )
        )
    return len(mails), alerts, jobs


def _record(user_id: int, settings: AlertSettings, *, status: str, error: str | None, created: int) -> None:
    settings.last_status, settings.last_error, settings.last_created = status, error, created
    prefs.set_pref(user_id, PREF_KEY, settings.to_pref())


def scan(user_id: int, log: Log = lambda _message, _level="info": None) -> ScanResult:
    """Posta kutusunu tarar ve bulunan ilanları kullanıcının özel ilanı olarak ekler."""
    settings = get_settings(user_id)
    if not settings.enabled or settings.mail_account_id is None:
        raise DomainError("E-posta uyarıları kapalı. Önce ayarlardan açın.", code="alerts_disabled")
    account = db.session.scalars(
        owned(MailAccount, user_id).where(MailAccount.id == settings.mail_account_id)
    ).first()
    if account is None:
        raise DomainError("Seçili posta hesabı artık yok. Yeni bir hesap seçin.", code="alerts_no_account")
    now = utcnow()
    since = (
        settings.last_checked_at - timedelta(hours=OVERLAP_HOURS)
        if settings.last_checked_at is not None
        else now - timedelta(days=FIRST_SCAN_DAYS)
    )
    try:
        mails, alerts, jobs = _read_alerts(account, since, set(settings.senders))
    except MailError as exc:
        _record(user_id, settings, status="error", error="Posta kutusu okunamadı.", created=0)
        raise DomainError(
            "Posta kutusu okunamadı. Hesabın bağlantı ayarlarını denetleyin.", code="alerts_mailbox"
        ) from exc
    stats = ingest.upsert_jobs(jobs, owner_user_id=user_id)
    settings.last_checked_at = now
    _record(user_id, settings, status="ok", error=None, created=stats.created)
    log(f"{mails} ileti okundu, {alerts} tanesi ilan uyarısı.", "info")
    log(f"{len(jobs)} ilan bulundu, {stats.created} tanesi yeni eklendi.", "info")
    return ScanResult(mails=mails, alerts=alerts, found=len(jobs), created=stats.created)


def scan_all() -> int:
    """Uyarısı açık etkin kullanıcıların kutularını tarar; yeni ilan bulunan kullanıcı sayısını verir."""
    notified = 0
    for user_id in service.active_user_ids():
        if not get_settings(user_id).enabled:
            continue
        try:
            result = scan(user_id)
        except DomainError:
            db.session.rollback()
            continue
        if result.created:
            service.notify(
                user_id,
                "jobs.email_alerts",
                f"E-posta uyarılarından {result.created} yeni ilan eklendi",
                url=service.url_path("jobs.mine"),
            )
            db.session.commit()
            notified += 1
    return notified

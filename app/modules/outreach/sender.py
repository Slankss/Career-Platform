"""Gönderici: zamanı gelen kampanyaların turunu çalıştırır, iletileri tek tek ve atomik sahiplenerek gönderir.

Eski uygulamanın hatalarına karşı tasarım:

- Çift gönderim olmaz: ileti gönderilmeden önce tek bir `UPDATE ... WHERE status='queued'` ile sahiplenilir;
  günlük limit ve "kampanya çalışıyor mu" denetimi aynı ifadenin içindedir. İki işçi ya da elle
  "şimdi gönder" aynı satırı alamaz, "Durdur" iki ileti arasında etkili olur.
- Başarısızlar kuyruğu tıkamaz: geçici hata sayaçla ve beklemeyle yeniden denenir, hiç denenmemiş
  iletilerin önüne geçmez; kalıcı hata sondur.
- Kimlik doğrulama hatası kampanyayı nedeniyle duraklatır, ileti başarısız sayılmaz.
- Sonucu belirsiz gönderim (yanıt alınamadı, işlem yarıda kaldı) yeniden gönderilmez; elle karar bekler.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import exists, func, or_, select, update
from sqlalchemy.orm import aliased

from app.core import events
from app.core.enums import CampaignStatus, MessageStatus
from app.core.errors import DomainError
from app.core.notify import notify
from app.core.tenancy import get_owned_or_404, owned, owned_ids
from app.core.text import email_domain, truncate
from app.core.timeutil import day_bounds, utcnow
from app.extensions import db
from app.integrations import mail
from app.models.company import Contact
from app.models.outreach import Campaign, MailAccount, OutreachMessage
from app.models.user import User
from app.modules.companies import service as companies_service
from app.modules.outreach import campaigns, rendering, service, template_service
from app.security import crypto

logger = logging.getLogger(__name__)

MAX_ATTEMPTS = 4
#: Geçici hatadan sonra bekleme süreleri (dakika): 1., 2., 3. başarısız denemeden sonra.
BACKOFF_MINUTES = (15, 60, 240)
#: Bu süreden uzun "gönderiliyor" kalan ileti yarıda kalmış sayılır (tek gönderim en çok ~1 dakika sürer).
STUCK_AFTER = timedelta(minutes=15)
MAX_CONSECUTIVE_TEMPORARY = 2
MANUAL_STATUSES = (
    CampaignStatus.DRAFT,
    CampaignStatus.SCHEDULED,
    CampaignStatus.RUNNING,
    CampaignStatus.PAUSED,
)

ERROR_TEMPORARY = "temporary"
ERROR_PERMANENT = "permanent"
ERROR_ATTACHMENT = "attachment"
ERROR_TEMPLATE = "template"
UNKNOWN_OUTCOME_TEXT = (
    "İletinin gidip gitmediği bilinmiyor. Gönderilenler klasörünüze bakın; gittiyse “Gönderildi say”, "
    "gitmediyse “Yeniden sıraya al” deyin."
)

LogFn = Callable[[str, str], None]


@dataclass(slots=True)
class BatchResult:
    sent: int = 0
    failed: int = 0
    retried: int = 0
    skipped: int = 0
    #: Tur neden bitti: empty | limit | paused | auth | attachment | temporary | cancelled | None (tur doldu)
    reason: str | None = None

    @property
    def handled(self) -> int:
        return self.sent + self.failed + self.retried + self.skipped


# --- Sahiplenme -----------------------------------------------------------------------------------


def claim_message(
    message_id: int,
    *,
    user_id: int,
    account_id: int,
    daily_limit: int,
    day_start: datetime,
    day_end: datetime,
    require_running_campaign: int | None = None,
    now: datetime | None = None,
) -> bool:
    """İletiyi atomik olarak "gönderiliyor" durumuna alır; alamazsa False.

    Tek SQL ifadesidir: satır hâlâ sırada mı, hesabın günlük kotası dolmamış mı ve (istenirse) kampanya
    hâlâ çalışıyor mu aynı anda denetlenir. Yarışan ikinci çağrı `rowcount == 0` görür.
    """
    other = aliased(OutreachMessage)
    used = (
        select(func.count(other.id))
        .where(other.user_id == user_id, service.quota_condition(account_id, day_start, day_end, other))
        .scalar_subquery()
    )
    stmt = (
        update(OutreachMessage)
        .where(
            OutreachMessage.id == message_id,
            OutreachMessage.user_id == user_id,
            OutreachMessage.status == MessageStatus.QUEUED,
            used < daily_limit,
        )
        .values(
            status=MessageStatus.SENDING,
            claimed_at=now or utcnow(),
            mail_account_id=account_id,
            next_attempt_at=None,
        )
        .execution_options(synchronize_session=False)
    )
    if require_running_campaign is not None:
        stmt = stmt.where(
            exists().where(Campaign.id == require_running_campaign, Campaign.status == CampaignStatus.RUNNING)
        )
    result = db.session.execute(stmt)
    db.session.commit()
    return bool(result.rowcount)


def _next_candidate(user_id: int, campaign_id: int, tried: set[int], now: datetime) -> int | None:
    """Sıradaki ileti: hiç denenmemişler önce, yeniden denenecekler (zamanı geldiyse) sonra."""
    stmt = (
        select(OutreachMessage.id)
        .where(
            OutreachMessage.user_id == user_id,
            OutreachMessage.campaign_id == campaign_id,
            OutreachMessage.status == MessageStatus.QUEUED,
            or_(OutreachMessage.next_attempt_at.is_(None), OutreachMessage.next_attempt_at <= now),
        )
        .order_by(OutreachMessage.attempts, OutreachMessage.id)
        .limit(1)
    )
    if tried:
        stmt = stmt.where(OutreachMessage.id.not_in(tried))
    return db.session.scalar(stmt)


# --- Tek ileti ------------------------------------------------------------------------------------


def _fresh(message_id: int) -> OutreachMessage:
    message = db.session.get(OutreachMessage, message_id, populate_existing=True)
    if message is None:  # sahiplenilmiş satır silinemez; yine de sessizce yanlış satıra yazma
        raise LookupError(f"İleti bulunamadı: {message_id}")
    return message


def _finish(message: OutreachMessage, status: MessageStatus, error: str | None, kind: str | None) -> None:
    message.status = status
    message.last_error = truncate(error, 480) if error else None
    message.error_kind = kind
    message.next_attempt_at = None
    db.session.commit()


def _still_sendable(user_id: int, contact: Contact) -> bool:
    """Adres hâlâ gönderime uygun mu? (`companies.service.sendable_contacts`: şirket ve adres etkin,
    doğrulamada geçersiz çıkmamış.) Sıraya alındıktan sonra geçersiz çıkan adrese yazılmaz."""
    stmt = (
        companies_service.sendable_contacts(user_id, [contact.company_id])
        .where(Contact.id == contact.id)
        .with_only_columns(Contact.id)
        .order_by(None)
    )
    return db.session.scalar(stmt) is not None


def _skip_reason(user_id: int, campaign: Campaign, message: OutreachMessage) -> str | None:
    """Sıraya alındıktan sonra durumu değişen alıcıyı son anda eler."""
    if service.is_suppressed(user_id, message.to_email):
        return "Adres gönderilmeyecekler listesinde."
    company, contact = message.company, message.contact
    if company is not None and not company.is_enabled:
        return "Şirket pasif."
    if contact is not None and not _still_sendable(user_id, contact):
        # Uygunluk kuralı şirketler modülündedir; burada yalnız nedenin adı konur.
        if not contact.is_enabled:
            return "Adres pasif."
        return "Adres doğrulamada geçersiz çıktı."
    if company is None:
        return None
    others = owned(OutreachMessage, user_id).where(
        OutreachMessage.company_id == company.id, OutreachMessage.id != message.id
    )
    replied = others.where(OutreachMessage.replied_at.is_not(None))
    if campaign.allow_recontact:
        # "Yine de gönder": sıraya alınmadan önceki yanıt bilerek göze alınmıştır (plan da bu alıcıyı alır);
        # yalnız sıraya alındıktan sonra gelen yanıt kalan adresleri durdurur.
        replied = replied.where(OutreachMessage.replied_at > message.created_at)
    if db.session.scalar(replied.limit(1)) is not None:
        return "Şirket yanıt verdi; kalan adreslerine yazılmadı."
    if campaign.allow_recontact:
        return None
    elsewhere = others.where(
        OutreachMessage.status == MessageStatus.SENT,
        or_(OutreachMessage.campaign_id.is_(None), OutreachMessage.campaign_id != campaign.id),
    )
    if db.session.scalar(elsewhere.limit(1)) is not None:
        return "Bu şirkete başka bir kampanyada yazıldı."
    return None


def _retry_later(message: OutreachMessage, error: str, now: datetime) -> bool:
    """Geçici hata: sayaç artar, ileti beklemeyle yeniden sıraya girer. Üst sınırda kalıcı başarısız olur."""
    message.attempts += 1
    if message.attempts >= MAX_ATTEMPTS:
        _finish(
            message,
            MessageStatus.FAILED,
            f"{error} ({message.attempts} deneme yapıldı, yeniden denenmeyecek.)",
            ERROR_TEMPORARY,
        )
        return False
    wait = BACKOFF_MINUTES[min(message.attempts, len(BACKOFF_MINUTES)) - 1]
    message.status = MessageStatus.QUEUED
    message.last_error = truncate(error, 480)
    message.error_kind = ERROR_TEMPORARY
    message.next_attempt_at = now + timedelta(minutes=wait)
    message.claimed_at = None
    db.session.commit()
    return True


def _release(message: OutreachMessage) -> None:
    """Sahiplenilen iletiyi denenmemiş gibi sıraya geri bırakır (hata iletiden kaynaklanmadıysa)."""
    message.status = MessageStatus.QUEUED
    message.claimed_at = None
    db.session.commit()


def _new_message_id(account: MailAccount) -> str:
    return f"<{uuid.uuid4().hex}@{email_domain(account.email) or 'localhost'}>"


def _sender_name(user_id: int) -> str | None:
    name = db.session.scalar(select(User.display_name).where(User.id == user_id))
    return name.strip() or None if name else None


def _prepare(
    user_id: int, campaign: Campaign, account: MailAccount, message: OutreachMessage, sender: dict[str, str]
) -> mail.OutboundMail:
    """İletiyi çevirir ve eklerini okur. Sorun varsa `DomainError` (şablon) ya da `AttachmentMissingError`."""
    template = template_service.resolve_template(user_id, message.company, campaign)
    if template is None:
        raise DomainError("Kullanılacak e-posta şablonu yok.", code="template_missing")
    context = rendering.build_context(
        sender, message.company, message.contact, to_email=message.to_email, language=template.language
    )
    rendered = rendering.render(template.subject, template.body, context)
    if not rendered.ok:
        raise DomainError(" ".join(template_service.describe_problems(rendered)), code="template_problem")
    attachments = template_service.load_attachments(template)
    message.template_id = template.id
    message.subject = rendered.subject[:300]
    message.body = rendered.body
    # Message-ID gönderimden ÖNCE saklanır: sonuç belirsiz kalırsa Gönderilenler'de bununla aranabilir.
    message.smtp_message_id = _new_message_id(account)
    db.session.commit()
    return mail.OutboundMail(
        to_email=message.to_email,
        subject=message.subject,
        body_text=message.body,
        from_email=account.email,
        from_name=sender.get("ad_soyad") or None,
        attachments=attachments,
        message_id=message.smtp_message_id,
    )


def _mark_sent(message: OutreachMessage) -> None:
    message.status = MessageStatus.SENT
    message.sent_at = utcnow()
    message.attempts += 1
    message.last_error = None
    message.error_kind = None
    db.session.commit()
    events.emit(
        events.outreach_message_sent,
        user_id=message.user_id,
        message_id=message.id,
        company_id=message.company_id,
        contact_id=message.contact_id,
    )


def _send_one(
    user_id: int,
    campaign: Campaign,
    account: MailAccount,
    transport: mail.MailTransport,
    message_id: int,
    sender: dict[str, str],
) -> tuple[str, str]:
    """Sahiplenilmiş tek iletiyi gönderir. Dönen: (sonuç, açıklama).

    Sonuç: sent | skipped | failed | retry | auth | attachment | unknown
    """
    message = _fresh(message_id)
    to_email = message.to_email
    reason = _skip_reason(user_id, campaign, message)
    if reason:
        _finish(message, MessageStatus.SKIPPED, reason, None)
        return "skipped", reason
    try:
        outbound = _prepare(user_id, campaign, account, message, sender)
    except template_service.AttachmentMissingError as exc:
        db.session.rollback()
        _finish(_fresh(message_id), MessageStatus.FAILED, exc.message, ERROR_ATTACHMENT)
        return "attachment", exc.message
    except DomainError as exc:
        db.session.rollback()
        _finish(_fresh(message_id), MessageStatus.FAILED, exc.message, ERROR_TEMPLATE)
        return "failed", exc.message

    try:
        transport.send(outbound)
    except mail.MailAuthError as exc:
        _release(_fresh(message_id))
        return "auth", str(exc)
    except mail.MailTemporaryError as exc:
        retried = _retry_later(_fresh(message_id), str(exc), utcnow())
        return ("retry" if retried else "failed"), str(exc)
    except mail.MailPermanentError as exc:
        _finish(_fresh(message_id), MessageStatus.FAILED, str(exc), ERROR_PERMANENT)
        return "failed", str(exc)
    except Exception as exc:
        # Belirsiz sonuç (veri gittikten sonra kopma, beklenmeyen hata): yeniden göndermek çift ileti olur.
        if not isinstance(exc, mail.MailError):
            logger.exception("Gönderimde beklenmeyen hata (message_id=%s)", message_id)
        db.session.rollback()
        _finish(_fresh(message_id), MessageStatus.FAILED, UNKNOWN_OUTCOME_TEXT, service.ERROR_UNKNOWN)
        return "unknown", UNKNOWN_OUTCOME_TEXT
    # Buradan sonra hata yakalanmaz: ileti gitti; kayıt yazılamazsa satır "gönderiliyor" kalır ve
    # yeniden gönderilmek yerine elle karara düşer.
    _mark_sent(_fresh(message_id))
    return "sent", to_email


# --- Tur ------------------------------------------------------------------------------------------


def _pause(campaign_id: int, reason: str, *, notify_title: str | None = None) -> None:
    campaign = db.session.get(Campaign, campaign_id, populate_existing=True)
    if campaign is None:
        return
    if campaign.status in campaigns.ACTIVE_STATUSES:
        campaign.status = CampaignStatus.PAUSED
        campaign.next_run_at = None
    campaign.stop_reason = truncate(reason, 190)
    service.log_activity(campaign, f"Kampanya duraklatıldı: {reason}", "error")
    if notify_title:
        notify(
            campaign.user_id,
            "outreach.paused",
            notify_title,
            f"“{campaign.name}”: {reason}",
            service.url_path("outreach.campaign", id=campaign.id),
        )
    db.session.commit()


def _why_not_claimed(user_id: int, campaign_id: int, account: MailAccount, manual: bool, tz: str) -> str:
    """Sahiplenme başarısızsa nedeni: kampanya durdu mu, kota mı doldu, yoksa satırı başkası mı aldı?"""
    if not manual:
        status = db.session.scalar(select(Campaign.status).where(Campaign.id == campaign_id))
        if status != CampaignStatus.RUNNING:
            return "paused"
    if service.sent_today(user_id, account.id, tz) >= account.daily_limit:
        return "limit"
    return "taken"


def _log(campaign_id: int, text: str, level: str, extra: LogFn | None) -> None:
    campaign = db.session.get(Campaign, campaign_id)
    if campaign is not None:
        service.log_activity(campaign, text, level)
        db.session.commit()
    if extra is not None:
        extra(text, level)


_OUTCOME_LOG: dict[str, tuple[str, str]] = {
    "sent": ("Gönderildi: {to}", "info"),
    "skipped": ("Atlandı: {to}. {detail}", "warn"),
    "failed": ("Başarısız: {to}. {detail}", "error"),
    "retry": ("Geçici hata, sonra yeniden denenecek: {to}. {detail}", "warn"),
    "unknown": ("Sonuç bilinmiyor: {to}. {detail}", "error"),
    "attachment": ("Başarısız: {to}. {detail}", "error"),
}


def _count_outcome(result: BatchResult, outcome: str) -> None:
    if outcome == "sent":
        result.sent += 1
    elif outcome == "skipped":
        result.skipped += 1
    elif outcome == "retry":
        result.retried += 1
    elif outcome in ("failed", "unknown", "attachment"):
        result.failed += 1


def send_batch(
    user_id: int,
    campaign_id: int,
    *,
    limit: int,
    manual: bool = False,
    message_ids: Iterable[int] | None = None,
    log: LogFn | None = None,
    should_stop: Callable[[], bool] | None = None,
) -> BatchResult:
    """Kampanyadan en çok `limit` ileti gönderir (ya da verilen iletileri). Her ileti ayrı sahiplenilir.

    `manual=True` elle "şimdi gönder" içindir: kampanyanın çalışıyor olması aranmaz ama günlük limit,
    gönderilmeyecekler listesi ve "daha önce yazıldı" denetimi aynen geçerlidir.
    """
    result = BatchResult()
    campaign = get_owned_or_404(Campaign, campaign_id, user_id)
    account = campaign.mail_account
    if account is None or account.user_id != user_id:
        _pause(campaign_id, "Kampanyanın posta hesabı yok; ayarlardan bir hesap seçin.")
        result.reason = "paused"
        return result
    try:
        transport = mail.get_transport(account)
    except crypto.CryptoError:
        _pause(
            campaign_id,
            "Posta hesabının kayıtlı parolası okunamıyor; hesabı düzenleyip parolayı yeniden girin.",
            notify_title="Gönderim duraklatıldı",
        )
        result.reason = "auth"
        return result

    tz = service.user_timezone(user_id)
    sender = rendering.sender_values(user_id)
    account_id, daily_limit = account.id, int(account.daily_limit)
    explicit = list(message_ids) if message_ids is not None else None
    tried: set[int] = set()
    temporary_streak = 0
    try:
        while result.handled < limit:
            if should_stop is not None and should_stop():
                result.reason = "cancelled"
                break
            now = utcnow()
            if explicit is not None:
                candidate = next((item for item in explicit if item not in tried), None)
            else:
                candidate = _next_candidate(user_id, campaign_id, tried, now)
            if candidate is None:
                result.reason = "empty"
                break
            tried.add(candidate)
            day_start, day_end = day_bounds(tz=tz)
            claimed = claim_message(
                candidate,
                user_id=user_id,
                account_id=account_id,
                daily_limit=daily_limit,
                day_start=day_start,
                day_end=day_end,
                require_running_campaign=None if manual else campaign_id,
                now=now,
            )
            if not claimed:
                why = _why_not_claimed(user_id, campaign_id, account, manual, tz)
                if why == "taken":
                    continue
                result.reason = why
                break
            outcome, detail = _send_one(user_id, campaign, account, transport, candidate, sender)
            _count_outcome(result, outcome)
            if outcome == "auth":
                _pause(
                    campaign_id,
                    f"Posta sunucusu girişi reddetti. {detail}",
                    notify_title="Gönderim duraklatıldı",
                )
                result.reason = "auth"
                break
            template, level = _OUTCOME_LOG[outcome]
            to_email = _fresh(candidate).to_email
            _log(campaign_id, template.format(to=to_email, detail=detail), level, log)
            if outcome == "attachment":
                _pause(campaign_id, detail, notify_title="Gönderim duraklatıldı")
                result.reason = "attachment"
                break
            temporary_streak = temporary_streak + 1 if outcome == "retry" else 0
            if temporary_streak >= MAX_CONSECUTIVE_TEMPORARY:
                # Art arda geçici hata büyük olasılıkla sunucu kaynaklıdır; bu turu bırak, sonraki tur dener.
                result.reason = "temporary"
                break
    finally:
        try:
            transport.close()
        except Exception:
            logger.warning("Posta bağlantısı kapatılamadı (campaign_id=%s)", campaign_id)
    return result


def _open_counts(user_id: int, campaign_id: int) -> tuple[int, int, datetime | None]:
    """(sıradaki, gönderilmekte olan, en erken yeniden deneme zamanı)."""
    base = (OutreachMessage.user_id == user_id, OutreachMessage.campaign_id == campaign_id)
    queued = db.session.execute(
        select(func.count(OutreachMessage.id), func.min(OutreachMessage.next_attempt_at)).where(
            *base, OutreachMessage.status == MessageStatus.QUEUED
        )
    ).one()
    sending = db.session.scalar(
        select(func.count(OutreachMessage.id)).where(*base, OutreachMessage.status == MessageStatus.SENDING)
    )
    due_now = db.session.scalar(
        select(func.count(OutreachMessage.id)).where(
            *base, OutreachMessage.status == MessageStatus.QUEUED, OutreachMessage.next_attempt_at.is_(None)
        )
    )
    earliest_retry = None if due_now else queued[1]
    return int(queued[0] or 0), int(sending or 0), earliest_retry


def finalize_campaign(user_id: int, campaign_id: int, result: BatchResult, log: LogFn | None = None) -> None:
    """Tur sonrası: kuyruk bittiyse kampanyayı tamamlar; limit dolduysa yarına, bekleyen varsa ona erteler."""
    campaign = db.session.get(Campaign, campaign_id, populate_existing=True)
    if campaign is None or campaign.user_id != user_id:
        return
    queued, sending, earliest_retry = _open_counts(user_id, campaign_id)
    now = utcnow()
    if queued == 0 and sending == 0:
        if campaign.status in (*campaigns.ACTIVE_STATUSES, CampaignStatus.DRAFT, CampaignStatus.PAUSED):
            campaign.status = CampaignStatus.DONE
            campaign.next_run_at = None
            campaign.stop_reason = None
            service.log_activity(campaign, "Kuyruk bitti; kampanya tamamlandı.")
            if log is not None:
                log("Kuyruk bitti; kampanya tamamlandı.", "info")
    elif campaign.status == CampaignStatus.RUNNING:
        if result.reason == "limit":
            _, day_end = day_bounds(tz=service.user_timezone(user_id))
            campaign.next_run_at = day_end
            account = campaign.mail_account
            limit_text = f" ({account.daily_limit}/{account.daily_limit})" if account else ""
            service.log_activity(
                campaign, f"Günlük limit doldu{limit_text}; gönderim yarın kendiliğinden sürecek.", "warn"
            )
        elif earliest_retry is not None and earliest_retry > (campaign.next_run_at or now):
            campaign.next_run_at = earliest_retry
    db.session.commit()


def run_tick(campaign_id: int, now: datetime | None = None) -> BatchResult | None:
    """Zamanı gelen kampanyanın bir turunu çalıştırır. Turu başka bir işçi aldıysa None döner."""
    now = now or utcnow()
    campaign = db.session.get(Campaign, campaign_id, populate_existing=True)
    if campaign is None:
        return None
    claimed = db.session.execute(
        update(Campaign)
        .where(
            Campaign.id == campaign_id,
            Campaign.status == CampaignStatus.RUNNING,
            Campaign.next_run_at <= now,
        )
        .values(last_run_at=now, next_run_at=now + timedelta(minutes=max(1, campaign.interval_minutes)))
        .execution_options(synchronize_session=False)
    )
    db.session.commit()
    if not claimed.rowcount:
        return None
    user_id = campaign.user_id
    result = send_batch(user_id, campaign_id, limit=max(1, campaign.batch_size))
    finalize_campaign(user_id, campaign_id, result)
    return result


def recover_stuck(now: datetime | None = None) -> int:
    """Uzun süredir "gönderiliyor" kalan iletileri (işçi çökmüş olabilir) elle karara düşürür.

    Körlemesine yeniden gönderilmez: ileti gitmiş olabilir.
    """
    now = now or utcnow()
    stuck = db.session.execute(
        select(OutreachMessage.id, OutreachMessage.user_id, OutreachMessage.campaign_id).where(
            OutreachMessage.status == MessageStatus.SENDING, OutreachMessage.claimed_at < now - STUCK_AFTER
        )
    ).all()
    per_user: dict[int, int] = {}
    for message_id, user_id, campaign_id in stuck:
        changed = db.session.execute(
            update(OutreachMessage)
            .where(OutreachMessage.id == message_id, OutreachMessage.status == MessageStatus.SENDING)
            .values(
                status=MessageStatus.FAILED, error_kind=service.ERROR_UNKNOWN, last_error=UNKNOWN_OUTCOME_TEXT
            )
            .execution_options(synchronize_session=False)
        )
        if not changed.rowcount:
            continue
        per_user[user_id] = per_user.get(user_id, 0) + 1
        campaign = db.session.get(Campaign, campaign_id) if campaign_id else None
        if campaign is not None:
            service.log_activity(
                campaign, "Yarıda kalan bir gönderim bulundu; sonucu bilinmiyor, karar bekliyor.", "error"
            )
    for user_id, amount in per_user.items():
        notify(
            user_id,
            "outreach.review",
            "Sonucu bilinmeyen ileti var",
            f"{amount} iletinin gidip gitmediği bilinmiyor; yeniden gönderilmedi. Karar vermeniz gerekiyor.",
            service.url_path("outreach.recipients", state="review"),
        )
    db.session.commit()
    db.session.expire_all()
    return sum(per_user.values())


def run_due(now: datetime | None = None) -> dict[str, int]:
    """Periyodik iş: tüm kullanıcıların zamanı gelen kampanyalarını çalıştırır.

    Durum veritabanındadır; süreç yeniden başlasa da kampanyalar kaldığı yerden sürer.
    """
    now = now or utcnow()
    recovered = recover_stuck(now)
    db.session.execute(
        update(Campaign)
        .where(Campaign.status == CampaignStatus.SCHEDULED, Campaign.next_run_at <= now)
        .values(status=CampaignStatus.RUNNING)
        .execution_options(synchronize_session=False)
    )
    db.session.commit()
    due = db.session.scalars(
        select(Campaign.id)
        .where(
            Campaign.status == CampaignStatus.RUNNING,
            Campaign.next_run_at <= now,
            # Hesabı kapatılan kullanıcı adına gönderim sürmez; hesap açılınca kaldığı yerden devam eder.
            Campaign.user_id.in_(select(User.id).where(User.is_active.is_(True))),
        )
        .order_by(Campaign.next_run_at, Campaign.id)
    ).all()
    totals = {"campaigns": 0, "sent": 0, "failed": 0, "recovered": recovered}
    for campaign_id in due:
        try:
            result = run_tick(campaign_id, now)
        except Exception:
            db.session.rollback()
            logger.exception("Kampanya turu hata verdi (campaign_id=%s)", campaign_id)
            continue
        if result is not None:
            totals["campaigns"] += 1
            totals["sent"] += result.sent
            totals["failed"] += result.failed
    return totals


# --- Elle gönderim --------------------------------------------------------------------------------


def _ensure_manual(user_id: int, campaign: Campaign) -> None:
    if campaign.status not in MANUAL_STATUSES:
        raise DomainError("Bitmiş ya da durdurulmuş kampanyadan gönderim yapılamaz.", code="campaign_state")
    problems = campaigns.preflight_problems(user_id, campaign)
    if problems:
        raise DomainError(" ".join(problems), code="campaign_preflight")


def send_now(
    user_id: int, campaign_id: int, *, log: LogFn | None = None, should_stop: Callable[[], bool] | None = None
) -> BatchResult:
    """Kampanyadan hemen bir tur (paket) gönderir; zamanlamayı beklemez."""
    campaign = get_owned_or_404(Campaign, campaign_id, user_id)
    _ensure_manual(user_id, campaign)
    result = send_batch(
        user_id, campaign_id, limit=max(1, campaign.batch_size), manual=True, log=log, should_stop=should_stop
    )
    finalize_campaign(user_id, campaign_id, result, log)
    return result


def send_selected(
    user_id: int,
    message_ids: Iterable[int],
    *,
    log: LogFn | None = None,
    should_stop: Callable[[], bool] | None = None,
) -> BatchResult:
    """Seçilen sıradaki iletileri hemen gönderir (kampanya kampanya). Sırada olmayanlar yok sayılır."""
    ids = owned_ids(OutreachMessage, list(message_ids), user_id)
    rows = (
        db.session.execute(
            select(OutreachMessage.id, OutreachMessage.campaign_id)
            .where(
                OutreachMessage.user_id == user_id,
                OutreachMessage.id.in_(ids),
                OutreachMessage.status == MessageStatus.QUEUED,
                OutreachMessage.campaign_id.is_not(None),
            )
            .order_by(OutreachMessage.id)
        ).all()
        if ids
        else []
    )
    by_campaign: dict[int, list[int]] = {}
    for message_id, campaign_id in rows:
        by_campaign.setdefault(int(campaign_id), []).append(int(message_id))
    total = BatchResult()
    for campaign_id, selected in by_campaign.items():
        campaign = get_owned_or_404(Campaign, campaign_id, user_id)
        _ensure_manual(user_id, campaign)
        result = send_batch(
            user_id,
            campaign_id,
            limit=len(selected),
            manual=True,
            message_ids=selected,
            log=log,
            should_stop=should_stop,
        )
        finalize_campaign(user_id, campaign_id, result, log)
        total.sent += result.sent
        total.failed += result.failed
        total.retried += result.retried
        total.skipped += result.skipped
        total.reason = result.reason if result.reason not in (None, "empty") else total.reason
        if result.reason in ("limit", "auth", "cancelled"):
            break
    return total


def batch_summary(result: BatchResult) -> dict[str, Any]:
    return {
        "sent": result.sent,
        "failed": result.failed,
        "retried": result.retried,
        "skipped": result.skipped,
        "reason": result.reason,
    }

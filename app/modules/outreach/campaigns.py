"""Kampanyalar: alıcı seçimi, kuyruğun baştan oluşturulması, başlat / duraklat / sürdür / durdur.

Gönderim geçmişi `OutreachMessage` satırlarındadır. Bir şirkete yanlışlıkla ikinci kez yazılmaması için
"daha önce yazıldı" denetimi kullanıcının TÜM kampanyalarına ve posta kutusundan bulunan eski yazışmalara
bakar; yalnız açıkça "yine de gönder" denirse atlanır.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy import Select, and_, case, false, func, or_, select, update
from sqlalchemy.orm import selectinload

from app.core import events
from app.core.enums import CampaignStatus, MessageStatus
from app.core.errors import DomainError
from app.core.search import LIKE_ESCAPE, like_pattern, text_match
from app.core.tenancy import get_owned_or_404, owned, owned_ids
from app.core.text import fold, is_valid_email, normalize_email, normalize_ws, tr_sort_key
from app.core.timeutil import utcnow
from app.extensions import db
from app.models.company import Company, Contact, Tag, company_tags
from app.models.outreach import Campaign, MailAccount, MailTemplate, OutreachMessage
from app.modules.companies import service as companies_service
from app.modules.outreach import service, template_service

MAX_INTERVAL_MINUTES = 1440
MAX_BATCH_SIZE = 100
MAX_RECIPIENTS = 20_000
#: Tek sorguda `IN (...)` içine konacak en çok kimlik (SQLite değişken sınırının epey altında).
MAX_IN_LIST = 500

#: Dışlama nedeni -> (etiket, birim). Sıra, arayüzdeki sıradır.
EXCLUSIONS: dict[str, tuple[str, str]] = {
    "company_disabled": ("Pasif şirket", "şirket"),
    "no_address": ("Adresi olmayan şirket", "şirket"),
    "already_contacted": ("Daha önce yazılmış", "şirket"),
    "replied": ("Yanıt vermiş şirket", "şirket"),
    "in_queue": ("Başka kampanyada sırada bekleyen", "adres"),
    "contact_disabled": ("Pasif adres", "adres"),
    "invalid": ("Geçersiz adres", "adres"),
    "suppressed": ("Gönderilmeyecekler listesinde", "adres"),
}

ACTIVE_STATUSES = (CampaignStatus.RUNNING, CampaignStatus.SCHEDULED)
EDITABLE_STATUSES = (CampaignStatus.DRAFT, CampaignStatus.PAUSED, CampaignStatus.SCHEDULED)
OPEN_MESSAGE_STATUSES = (MessageStatus.QUEUED, MessageStatus.SENDING)

#: Kuyruk / geçmiş sayfasındaki süzgeç anahtarları -> etiket.
MESSAGE_FILTERS: dict[str, str] = {
    "queued": "Bekliyor",
    "sent": "Gönderildi",
    "replied": "Yanıt geldi",
    "failed": "Başarısız",
    "review": "Karar bekliyor",
    "bounce": "Geri döndü",
    "skipped": "Atlandı",
    "cancelled": "İptal edildi",
}


@dataclass(frozen=True, slots=True)
class Selection:
    """Alıcı seçimi: ölçütlerin hepsi birlikte uygulanır; hiçbiri yoksa tüm şirketler seçilir."""

    company_ids: tuple[int, ...] = ()
    tag_ids: tuple[int, ...] = ()
    q: str = ""
    city: str = ""
    #: "Yine de gönder": daha önce yazılmış şirketleri dışlama.
    allow_recontact: bool = False
    #: Elle seçilen şirket ya da etiketlerin hiçbiri bulunamadı: seçim "herkes"e dönmez, boş kalır.
    unmatched: bool = False

    @property
    def is_everything(self) -> bool:
        return not (self.company_ids or self.tag_ids or self.q or self.city or self.unmatched)


@dataclass(frozen=True, slots=True)
class Recipient:
    company: Company
    contact: Contact


@dataclass(slots=True)
class RecipientPlan:
    recipients: list[Recipient] = field(default_factory=list)
    companies_total: int = 0
    excluded: dict[str, int] = field(default_factory=dict)

    def exclude(self, reason: str, amount: int = 1) -> None:
        self.excluded[reason] = self.excluded.get(reason, 0) + amount

    @property
    def company_count(self) -> int:
        return len({item.company.id for item in self.recipients})

    @property
    def excluded_rows(self) -> list[dict[str, Any]]:
        """Arayüz için: sıfır olmayan dışlama nedenleri, etiket ve birimiyle."""
        return [
            {"key": key, "label": label, "unit": unit, "count": self.excluded[key]}
            for key, (label, unit) in EXCLUSIONS.items()
            if self.excluded.get(key)
        ]

    @property
    def excluded_total(self) -> int:
        return sum(self.excluded.values())


@dataclass(frozen=True, slots=True)
class CampaignStats:
    queued: int = 0
    sending: int = 0
    sent: int = 0
    failed: int = 0
    cancelled: int = 0
    skipped: int = 0
    replied: int = 0
    review: int = 0

    @property
    def total(self) -> int:
        return self.queued + self.sending + self.sent + self.failed + self.cancelled + self.skipped

    @property
    def processed(self) -> int:
        """Sırası gelmiş ve sonuçlanmış iletiler (başarısızlar ayrıca gösterilir, "gönderildi" sayılmaz)."""
        return self.total - self.queued - self.sending


# --- Alıcı seçimi ---------------------------------------------------------------------------------


def _companies_query(user_id: int, selection: Selection) -> Select[tuple[Company]]:
    stmt = (
        owned(Company, user_id)
        .options(selectinload(Company.contacts), selectinload(Company.tags))
        .order_by(Company.priority.desc(), Company.name, Company.id)
    )
    if selection.unmatched:
        stmt = stmt.where(false())
    if selection.company_ids:
        stmt = stmt.where(Company.id.in_(selection.company_ids))
    if selection.tag_ids:
        tagged = select(company_tags.c.company_id).where(company_tags.c.tag_id.in_(selection.tag_ids))
        stmt = stmt.where(Company.id.in_(tagged))
    if selection.city:
        stmt = stmt.where(Company.city == selection.city)
    return stmt


def _matches_text(company: Company, needle: str) -> bool:
    return not needle or needle in fold(company.name) or needle in fold(company.domain or "")


def clean_selection(user_id: int, selection: Selection) -> Selection:
    """Seçimdeki yabancı şirket ve etiket kimliklerini ayıklar.

    Verilen kimliklerin hiçbiri kullanıcıya ait değilse (silinmiş ya da yabancı kayıt) seçim boş sayılır;
    ölçütsüz seçim "tüm şirketler" demek olduğu için aksi halde herkese gönderim hazırlanırdı.
    """
    company_ids = tuple(sorted(owned_ids(Company, list(selection.company_ids), user_id)))
    tag_ids = tuple(sorted(owned_ids(Tag, list(selection.tag_ids), user_id)))
    lost_companies = bool(selection.company_ids) and not company_ids
    lost_tags = bool(selection.tag_ids) and not tag_ids
    return Selection(
        company_ids=company_ids,
        tag_ids=tag_ids,
        q=normalize_ws(selection.q)[:100],
        city=normalize_ws(selection.city)[:100],
        allow_recontact=selection.allow_recontact,
        unmatched=selection.unmatched or lost_companies or lost_tags,
    )


def contacted_company_ids(user_id: int) -> set[int]:
    """Kullanıcının herhangi bir kampanyasında (ya da eski yazışmalarında) iletisi gitmiş şirketler."""
    stmt = select(OutreachMessage.company_id).where(
        OutreachMessage.user_id == user_id,
        OutreachMessage.status == MessageStatus.SENT,
        OutreachMessage.company_id.is_not(None),
    )
    return {int(value) for value in db.session.scalars(stmt.distinct())}


def contacted_emails(user_id: int) -> set[str]:
    """İleti gitmiş adresler (şirket silinip yeniden eklense de adres geçmişte kalır)."""
    stmt = select(OutreachMessage.to_email).where(
        OutreachMessage.user_id == user_id, OutreachMessage.status == MessageStatus.SENT
    )
    return {normalize_email(value) for value in db.session.scalars(stmt.distinct())}


def replied_company_ids(user_id: int) -> set[int]:
    stmt = select(OutreachMessage.company_id).where(
        OutreachMessage.user_id == user_id,
        OutreachMessage.replied_at.is_not(None),
        OutreachMessage.company_id.is_not(None),
    )
    return {int(value) for value in db.session.scalars(stmt.distinct())}


def queued_emails(user_id: int, exclude_campaign_id: int | None = None) -> set[str]:
    """Başka bir kampanyanın kuyruğunda bekleyen (ya da o an gönderilen) adresler."""
    stmt = select(OutreachMessage.to_email).where(
        OutreachMessage.user_id == user_id, OutreachMessage.status.in_(OPEN_MESSAGE_STATUSES)
    )
    if exclude_campaign_id is not None:
        stmt = stmt.where(
            or_(OutreachMessage.campaign_id.is_(None), OutreachMessage.campaign_id != exclude_campaign_id)
        )
    return {normalize_email(value) for value in db.session.scalars(stmt.distinct())}


def _sendable_contact_ids(user_id: int, company_ids: Sequence[int]) -> set[int]:
    """Şirketler modülünün "gönderime uygun" saydığı adreslerin kimlikleri (`sendable_contacts`).

    Çok şirketli seçimde `IN` listesi sürücü sınırını aşmasın diye süzgeçsiz sorulur; küme yalnız üyelik
    denetiminde kullanıldığı için fazladan kimlik zarar vermez.
    """
    scope = list(company_ids) if len(company_ids) <= MAX_IN_LIST else None
    stmt = companies_service.sendable_contacts(user_id, scope).with_only_columns(Contact.id).order_by(None)
    return {int(value) for value in db.session.scalars(stmt)}


def plan_recipients(user_id: int, selection: Selection) -> RecipientPlan:
    """Seçime giren alıcıları ve kaç kaydın neden dışarıda kaldığını hesaplar (yazma yapmaz)."""
    selection = clean_selection(user_id, selection)
    needle = fold(selection.q)
    companies = [
        company
        for company in db.session.scalars(_companies_query(user_id, selection))
        if _matches_text(company, needle)
    ]
    # Kuyruk sırası: öncelik, sonra Türk alfabesiyle ad (veritabanı sıralaması Ç, İ, Ş harflerini sona atar).
    companies.sort(key=lambda company: (-int(company.priority or 0), tr_sort_key(company.name), company.id))
    plan = RecipientPlan(companies_total=len(companies))
    suppressed = service.suppression_set(user_id)
    contacted = contacted_company_ids(user_id)
    contacted_addresses = contacted_emails(user_id)
    replied = replied_company_ids(user_id)
    waiting = queued_emails(user_id)
    seen: set[str] = set()

    # "Gönderime uygun adres" kuralı şirketler modülündedir (pasif şirket tüm adreslerini dışlar, pasif ve
    # geçersiz adres gönderilmez); burada yalnız dışarıda kalanın nedeni sayılır.
    sendable = _sendable_contact_ids(user_id, [company.id for company in companies])

    for company in companies:
        if not company.contacts:
            plan.exclude("company_disabled" if not company.is_enabled else "no_address")
            continue
        if not any(contact.id in sendable for contact in company.contacts) and not company.is_enabled:
            plan.exclude("company_disabled")
            continue
        if company.id in replied and not selection.allow_recontact:
            plan.exclude("replied")
            continue
        if company.id in contacted and not selection.allow_recontact:
            plan.exclude("already_contacted")
            continue
        for contact in company.contacts:
            address = contact.email_norm or normalize_email(contact.email)
            if contact.id not in sendable:
                plan.exclude("contact_disabled" if not contact.is_enabled else "invalid")
            elif not is_valid_email(address):
                plan.exclude("invalid")
            elif suppressed.blocks(address):
                plan.exclude("suppressed")
            elif address in waiting:
                plan.exclude("in_queue")
            elif address in contacted_addresses and not selection.allow_recontact:
                plan.exclude("already_contacted")
            elif address not in seen:
                seen.add(address)
                plan.recipients.append(Recipient(company=company, contact=contact))
    return plan


# --- Kampanya oluşturma ve düzenleme ---------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class CampaignInput:
    name: str
    mail_account_id: int | None
    template_id: int | None
    interval_minutes: int
    batch_size: int
    start_at: datetime | None = None


def _bounded(value: Any, low: int, high: int, message: str, code: str) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        number = low - 1
    if not low <= number <= high:
        raise DomainError(message, code=code)
    return number


def _campaign_values(user_id: int, data: CampaignInput) -> dict[str, Any]:
    name = normalize_ws(data.name)[:200]
    if not name:
        raise DomainError("Kampanya adı boş olamaz.", code="campaign_name")
    account_id = data.mail_account_id
    if not account_id or not owned_ids(MailAccount, [account_id], user_id):
        raise DomainError("Gönderimin yapılacağı posta hesabını seçin.", code="campaign_account")
    template_id = data.template_id
    if template_id and not owned_ids(MailTemplate, [template_id], user_id):
        raise DomainError("Seçilen şablon bulunamadı.", code="campaign_template")
    if not template_id and template_service.default_template(user_id) is None:
        raise DomainError("Önce bir e-posta şablonu oluşturun.", code="campaign_template")
    return {
        "name": name,
        "mail_account_id": int(account_id),
        "template_id": int(template_id) if template_id else None,
        "interval_minutes": _bounded(
            data.interval_minutes,
            1,
            MAX_INTERVAL_MINUTES,
            f"Aralık 1 ile {MAX_INTERVAL_MINUTES} dakika arasında olmalı.",
            "campaign_interval",
        ),
        "batch_size": _bounded(
            data.batch_size,
            1,
            MAX_BATCH_SIZE,
            f"Bir turda gönderilecek ileti sayısı 1 ile {MAX_BATCH_SIZE} arasında olmalı.",
            "campaign_batch",
        ),
        "start_at": data.start_at,
    }


def create_campaign(user_id: int, data: CampaignInput, selection: Selection) -> Campaign:
    """Kampanyayı taslak olarak oluşturur ve kuyruğunu baştan, şirket önceliği sırasıyla yazar."""
    values = _campaign_values(user_id, data)
    selection = clean_selection(user_id, selection)
    plan = plan_recipients(user_id, selection)
    if not plan.recipients:
        raise DomainError("Bu seçimde gönderilebilecek alıcı yok.", code="campaign_empty")
    if len(plan.recipients) > MAX_RECIPIENTS:
        raise DomainError(
            f"Bir kampanyada en fazla {MAX_RECIPIENTS} alıcı olabilir; seçimi daraltın.",
            code="campaign_too_large",
        )
    campaign = Campaign(
        user_id=user_id, status=CampaignStatus.DRAFT, allow_recontact=selection.allow_recontact, **values
    )
    db.session.add(campaign)
    db.session.flush()
    fallback = campaign.template_id or getattr(template_service.default_template(user_id), "id", None)
    tag_templates = _tag_template_ids(user_id, [item.company.id for item in plan.recipients])
    db.session.add_all(
        OutreachMessage(
            user_id=user_id,
            campaign_id=campaign.id,
            company_id=item.company.id,
            contact_id=item.contact.id,
            to_email=item.contact.email_norm or normalize_email(item.contact.email),
            template_id=tag_templates.get(item.company.id) or fallback,
            status=MessageStatus.QUEUED,
            mail_account_id=campaign.mail_account_id,
        )
        for item in plan.recipients
    )
    service.log_activity(
        campaign,
        f"Kampanya oluşturuldu: {len(plan.recipients)} alıcı sıraya alındı, "
        f"{plan.excluded_total} kayıt dışarıda kaldı.",
    )
    db.session.commit()
    return campaign


def get_campaign(user_id: int, campaign_id: int) -> Campaign:
    return get_owned_or_404(Campaign, campaign_id, user_id)


def update_campaign(user_id: int, campaign_id: int, data: CampaignInput) -> Campaign:
    """Ayarları değiştirir. Çalışan kampanya önce duraklatılmalıdır."""
    campaign = get_campaign(user_id, campaign_id)
    if campaign.status not in EDITABLE_STATUSES:
        raise DomainError(
            "Bu durumdaki kampanyanın ayarları değiştirilemez; önce duraklatın.", code="campaign_state"
        )
    values = _campaign_values(user_id, data)
    for name, value in values.items():
        setattr(campaign, name, value)
    if campaign.status == CampaignStatus.SCHEDULED:
        campaign.next_run_at = campaign.start_at or utcnow()
    db.session.execute(
        update(OutreachMessage)
        .where(
            OutreachMessage.user_id == user_id,
            OutreachMessage.campaign_id == campaign.id,
            OutreachMessage.status == MessageStatus.QUEUED,
        )
        .values(mail_account_id=campaign.mail_account_id)
    )
    service.log_activity(campaign, "Kampanya ayarları güncellendi.")
    db.session.commit()
    return campaign


def delete_campaign(user_id: int, campaign_id: int) -> None:
    """Kampanyayı siler. Bekleyen iletiler iptal edilir; gönderim geçmişi (gönderilenler, yanıtlar) kalır."""
    campaign = get_campaign(user_id, campaign_id)
    if campaign.status == CampaignStatus.RUNNING:
        raise DomainError("Çalışan kampanya silinemez; önce durdurun.", code="campaign_state")
    _cancel_queued(user_id, campaign.id, "Kampanya silindi.")
    db.session.delete(campaign)
    db.session.commit()


# --- Durum geçişleri --------------------------------------------------------------------------------


def queued_count(user_id: int, campaign_id: int) -> int:
    stmt = select(func.count(OutreachMessage.id)).where(
        OutreachMessage.user_id == user_id,
        OutreachMessage.campaign_id == campaign_id,
        OutreachMessage.status == MessageStatus.QUEUED,
    )
    return int(db.session.scalar(stmt) or 0)


def _tag_template_ids(user_id: int, company_ids: Iterable[int]) -> dict[int, int]:
    """Şirket -> etiket şablonu. Kural şirketler modülündedir; uzun listeler parça parça sorulur."""
    unique = list(dict.fromkeys(int(value) for value in company_ids))
    found: dict[int, int] = {}
    for start in range(0, len(unique), MAX_IN_LIST):
        chunk = unique[start : start + MAX_IN_LIST]
        found.update(companies_service.template_ids_for_companies(user_id, chunk))
    return found


def _templates_in_use(user_id: int, campaign: Campaign) -> list[MailTemplate]:
    """Kuyruğun gerçekten kullanacağı şablonlar: kampanyanınki ve sıradaki şirketlerin etiket şablonları.

    İletideki `template_id` bakılmaz: şablon gönderim anında yeniden seçilir, eski seçim bağlayıcı değildir.
    """
    queued_companies = select(OutreachMessage.company_id).where(
        OutreachMessage.user_id == user_id,
        OutreachMessage.campaign_id == campaign.id,
        OutreachMessage.status == MessageStatus.QUEUED,
        OutreachMessage.company_id.is_not(None),
    )
    company_ids = [int(value) for value in db.session.scalars(queued_companies.distinct())]
    wanted = set(_tag_template_ids(user_id, company_ids).values())
    if campaign.template_id:
        wanted.add(campaign.template_id)
    if not wanted:
        return []
    return list(db.session.scalars(owned(MailTemplate, user_id).where(MailTemplate.id.in_(wanted))))


def preflight_problems(user_id: int, campaign: Campaign) -> list[str]:
    """Gönderim başlamadan önce giderilmesi gereken sorunlar (boşsa başlatılabilir)."""
    problems: list[str] = []
    account = campaign.mail_account
    if account is None:
        problems.append("Kampanyanın posta hesabı yok; ayarlardan bir hesap seçin.")
    elif not service.password_usable(account):
        problems.append(
            "Posta hesabının kayıtlı parolası okunamıyor; hesabı düzenleyip parolayı yeniden girin."
        )
    templates = _templates_in_use(user_id, campaign)
    if not any(item.id == campaign.template_id for item in templates):
        default = template_service.default_template(user_id)
        if default is None:
            problems.append("Kullanılacak bir e-posta şablonu yok; önce şablon oluşturun.")
        elif all(item.id != default.id for item in templates):
            templates.append(default)
    for template in templates:
        problems.extend(template_service.template_problems(user_id, template))
    return problems


def _ensure_startable(user_id: int, campaign: Campaign) -> int:
    waiting = queued_count(user_id, campaign.id)
    if not waiting:
        raise DomainError("Kampanyada bekleyen ileti yok.", code="campaign_empty")
    problems = preflight_problems(user_id, campaign)
    if problems:
        raise DomainError(" ".join(problems), code="campaign_preflight")
    return waiting


def _activate(campaign: Campaign, now: datetime) -> None:
    campaign.stop_reason = None
    if campaign.start_at is not None and campaign.start_at > now:
        campaign.status = CampaignStatus.SCHEDULED
        campaign.next_run_at = campaign.start_at
    else:
        campaign.status = CampaignStatus.RUNNING
        campaign.next_run_at = now


def start_campaign(user_id: int, campaign_id: int) -> Campaign:
    campaign = get_campaign(user_id, campaign_id)
    if campaign.status != CampaignStatus.DRAFT:
        raise DomainError("Yalnız taslak kampanya başlatılabilir.", code="campaign_state")
    waiting = _ensure_startable(user_id, campaign)
    _activate(campaign, utcnow())
    if campaign.status == CampaignStatus.SCHEDULED:
        service.log_activity(campaign, f"Kampanya zamanlandı: {waiting} ileti bekliyor.")
    else:
        service.log_activity(campaign, f"Kampanya başlatıldı: {waiting} ileti bekliyor.")
    db.session.commit()
    return campaign


def pause_campaign(user_id: int, campaign_id: int, reason: str | None = None) -> Campaign:
    """Duraklatır. Çalışan tur, sıradaki iletiyi sahiplenemeyeceği için iki ileti arasında durur."""
    campaign = get_campaign(user_id, campaign_id)
    if campaign.status not in ACTIVE_STATUSES:
        raise DomainError("Kampanya çalışmıyor.", code="campaign_state")
    campaign.status = CampaignStatus.PAUSED
    campaign.stop_reason = reason
    campaign.next_run_at = None
    service.log_activity(campaign, "Kampanya duraklatıldı.", "warn")
    db.session.commit()
    return campaign


def resume_campaign(user_id: int, campaign_id: int) -> Campaign:
    campaign = get_campaign(user_id, campaign_id)
    if campaign.status != CampaignStatus.PAUSED:
        raise DomainError("Yalnız duraklatılmış kampanya sürdürülebilir.", code="campaign_state")
    waiting = _ensure_startable(user_id, campaign)
    _activate(campaign, utcnow())
    service.log_activity(campaign, f"Kampanya sürdürülüyor: {waiting} ileti bekliyor.")
    db.session.commit()
    return campaign


def _cancel_queued(user_id: int, campaign_id: int, reason: str) -> int:
    result = db.session.execute(
        update(OutreachMessage)
        .where(
            OutreachMessage.user_id == user_id,
            OutreachMessage.campaign_id == campaign_id,
            OutreachMessage.status == MessageStatus.QUEUED,
        )
        .values(status=MessageStatus.CANCELLED, last_error=reason, next_attempt_at=None)
    )
    return int(result.rowcount or 0)


def stop_campaign(user_id: int, campaign_id: int) -> int:
    """Kampanyayı kalıcı olarak durdurur ve bekleyen iletileri iptal eder; iptal edilen sayıyı döner."""
    campaign = get_campaign(user_id, campaign_id)
    if campaign.status in (CampaignStatus.STOPPED, CampaignStatus.DONE):
        raise DomainError("Kampanya zaten bitmiş.", code="campaign_state")
    campaign.status = CampaignStatus.STOPPED
    campaign.next_run_at = None
    campaign.stop_reason = "Elle durduruldu."
    cancelled = _cancel_queued(user_id, campaign.id, "Kampanya durduruldu.")
    service.log_activity(campaign, f"Kampanya durduruldu; bekleyen {cancelled} ileti iptal edildi.", "warn")
    db.session.commit()
    db.session.expire_all()
    return cancelled


# --- Listeler ve istatistik -----------------------------------------------------------------------


def campaigns_query(user_id: int, q: str | None = None, status: str | None = None) -> Select[tuple[Campaign]]:
    stmt = owned(Campaign, user_id).order_by(Campaign.id.desc())
    needle = (q or "").strip()
    if needle:
        stmt = stmt.where(text_match(Campaign.name, needle))
    if status in set(CampaignStatus):
        stmt = stmt.where(Campaign.status == status)
    return stmt


def campaign_stats(user_id: int, campaign_ids: Sequence[int]) -> dict[int, CampaignStats]:
    """Kampanya başına ileti sayıları (liste sayfası için tek sorguda)."""
    if not campaign_ids:
        return {}
    in_review = and_(
        OutreachMessage.status == MessageStatus.FAILED, OutreachMessage.error_kind == service.ERROR_UNKNOWN
    )
    review = func.sum(case((in_review, 1), else_=0))
    rows = db.session.execute(
        select(
            OutreachMessage.campaign_id,
            OutreachMessage.status,
            func.count(OutreachMessage.id),
            func.count(OutreachMessage.replied_at),
            review,
        )
        .where(OutreachMessage.user_id == user_id, OutreachMessage.campaign_id.in_(campaign_ids))
        .group_by(OutreachMessage.campaign_id, OutreachMessage.status)
    ).all()
    raw: dict[int, dict[str, int]] = {int(cid): {} for cid in campaign_ids}
    for campaign_id, status, total, replied, review_count in rows:
        bucket = raw[int(campaign_id)]
        bucket[str(status)] = int(total)
        bucket["replied"] = bucket.get("replied", 0) + int(replied or 0)
        bucket["review"] = bucket.get("review", 0) + int(review_count or 0)
    return {cid: CampaignStats(**bucket) for cid, bucket in raw.items()}


def stats_for(user_id: int, campaign_id: int) -> CampaignStats:
    return campaign_stats(user_id, [campaign_id])[campaign_id]


def estimate_minutes(campaign: Campaign, queued: int, remaining_today: int, daily_limit: int) -> int | None:
    """Kuyruğun biteceği yaklaşık süre (dakika). Günlük limit hesaba katılır; kuyruk boşsa None."""
    if queued <= 0:
        return None
    interval = max(1, campaign.interval_minutes)
    batch = max(1, campaign.batch_size)
    if queued <= remaining_today:
        return math.ceil(queued / batch) * interval
    per_day = max(1, min(daily_limit, batch * (1440 // interval)))
    days = math.ceil((queued - remaining_today) / per_day)
    return days * 1440


def messages_query(
    user_id: int,
    *,
    campaign_id: int | None = None,
    state: str | None = None,
    q: str | None = None,
) -> Select[tuple[OutreachMessage]]:
    """Kuyruk ve geçmiş: kampanya, durum ve metne göre süzülür; en yeni üstte."""
    stmt = (
        owned(OutreachMessage, user_id)
        .options(selectinload(OutreachMessage.company), selectinload(OutreachMessage.campaign))
        .order_by(OutreachMessage.id.desc())
    )
    if campaign_id is not None:
        stmt = stmt.where(OutreachMessage.campaign_id == campaign_id)
    if state == "replied":
        stmt = stmt.where(OutreachMessage.replied_at.is_not(None))
    elif state == "review":
        stmt = stmt.where(
            OutreachMessage.status == MessageStatus.FAILED,
            OutreachMessage.error_kind == service.ERROR_UNKNOWN,
        )
    elif state == "bounce":
        stmt = stmt.where(OutreachMessage.error_kind == service.ERROR_BOUNCE)
    elif state == "auto_reply":
        stmt = stmt.where(OutreachMessage.auto_reply_at.is_not(None), OutreachMessage.replied_at.is_(None))
    elif state in set(MessageStatus):
        stmt = stmt.where(OutreachMessage.status == state)
    needle = (q or "").strip()
    if needle:
        folded = like_pattern(fold(needle))
        company_match = select(Company.id).where(
            Company.user_id == user_id,
            or_(text_match(Company.name, needle), Company.name_norm.like(folded, escape=LIKE_ESCAPE)),
        )
        stmt = stmt.where(
            or_(
                OutreachMessage.to_email.like(like_pattern(needle.lower()), escape=LIKE_ESCAPE),
                text_match(OutreachMessage.subject, needle),
                OutreachMessage.company_id.in_(company_match),
            )
        )
    return stmt


def message_filter_counts(user_id: int, campaign_id: int | None = None) -> dict[str, int]:
    """Süzgeç çiplerindeki sayılar."""
    counts: dict[str, int] = {}
    for key in MESSAGE_FILTERS:
        counts[key] = service.count(
            messages_query(user_id, campaign_id=campaign_id, state=key).order_by(None)
        )
    counts["all"] = service.count(messages_query(user_id, campaign_id=campaign_id).order_by(None))
    return counts


# --- İleti üzerinde elle işlemler -----------------------------------------------------------------


def _owned_messages(user_id: int, ids: Iterable[int]) -> list[OutreachMessage]:
    clean = owned_ids(OutreachMessage, list(ids), user_id)
    if not clean:
        return []
    return list(
        db.session.scalars(
            owned(OutreachMessage, user_id).where(OutreachMessage.id.in_(clean)).order_by(OutreachMessage.id)
        )
    )


def _reopen_campaign(campaign: Campaign | None) -> None:
    """Bitmiş kampanyaya yeniden ileti eklendiyse duraklatılmış duruma alır; kullanıcı bilerek sürdürür."""
    if campaign is not None and campaign.status in (CampaignStatus.DONE, CampaignStatus.STOPPED):
        campaign.status = CampaignStatus.PAUSED
        campaign.stop_reason = "Yeniden denenecek ileti var; göndermek için sürdürün."
        campaign.next_run_at = None


def requeue_messages(user_id: int, ids: Iterable[int]) -> int:
    """Başarısız, atlanmış ya da iptal edilmiş iletileri yeniden sıraya alır (kullanıcının açık kararıyla)."""
    changed = 0
    for message in _owned_messages(user_id, ids):
        if message.status not in (MessageStatus.FAILED, MessageStatus.SKIPPED, MessageStatus.CANCELLED):
            continue
        if message.campaign_id is None or service.is_suppressed(user_id, message.to_email):
            continue
        message.status = MessageStatus.QUEUED
        message.attempts = 0
        message.last_error = None
        message.error_kind = None
        message.next_attempt_at = None
        message.claimed_at = None
        message.sent_at = None
        _reopen_campaign(message.campaign)
        changed += 1
    db.session.commit()
    return changed


def cancel_messages(user_id: int, ids: Iterable[int]) -> int:
    changed = 0
    for message in _owned_messages(user_id, ids):
        if message.status == MessageStatus.QUEUED:
            message.status = MessageStatus.CANCELLED
            message.last_error = "Elle iptal edildi."
            message.next_attempt_at = None
            changed += 1
    db.session.commit()
    return changed


def mark_messages_sent(user_id: int, ids: Iterable[int]) -> int:
    """Sonucu bilinmeyen iletiyi, kullanıcı gittiğini doğruladıysa "gönderildi" yapar."""
    confirmed: list[dict[str, Any]] = []
    for message in _owned_messages(user_id, ids):
        if message.status == MessageStatus.FAILED and message.error_kind == service.ERROR_UNKNOWN:
            message.status = MessageStatus.SENT
            message.sent_at = message.claimed_at or utcnow()
            message.last_error = None
            message.error_kind = None
            confirmed.append(
                {
                    "user_id": user_id,
                    "message_id": message.id,
                    "company_id": message.company_id,
                    "contact_id": message.contact_id,
                }
            )
    db.session.commit()
    # Gönderildiği sonradan doğrulanan ileti de aboneler (ör. başvuru kaydı) için "gönderildi"dir.
    for payload in confirmed:
        events.emit(events.outreach_message_sent, **payload)
    return len(confirmed)


def suppress_message_addresses(user_id: int, ids: Iterable[int], reason: str = "Elle eklendi") -> int:
    targets = {message.to_email for message in _owned_messages(user_id, ids)}
    return service.add_suppressions(user_id, sorted(targets), reason)


def delete_mailbox_records(user_id: int, ids: Iterable[int]) -> int:
    """Posta kutusu taramasının eklediği "daha önce yazıldı" kayıtlarını siler (yanlış eşleşme düzeltmesi)."""
    removed = 0
    for message in _owned_messages(user_id, ids):
        if message.source == "mailbox":
            db.session.delete(message)
            removed += 1
    db.session.commit()
    return removed

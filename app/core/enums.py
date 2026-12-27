"""Durum ve tür sabitleri ile tek durum haritası (STATUS_META).

Şablonlar renk ya da ikon seçmez; `status_meta(kind, value)` üzerinden okur.
Renk adları docs/DESIGN.md bölüm 3.3'teki token adlarıdır, ikonlar Lucide adlarıdır.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class Visibility(StrEnum):
    PRIVATE = "private"
    PUBLISHED = "published"


class RegistrationMode(StrEnum):
    INVITE = "invite"
    CLOSED = "closed"
    OPEN = "open"


class MailBackend(StrEnum):
    FAKE = "fake"
    SMTP = "smtp"


class Theme(StrEnum):
    DARK = "dark"
    LIGHT = "light"


class Density(StrEnum):
    COMFORTABLE = "comfortable"
    COMPACT = "compact"


class TaskStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"


class LogLevel(StrEnum):
    INFO = "info"
    WARN = "warn"
    ERROR = "error"


class LLMCallStatus(StrEnum):
    OK = "ok"
    CACHED = "cached"
    ERROR = "error"


class VerifyStatus(StrEnum):
    UNKNOWN = "unknown"
    VALID = "valid"
    RISKY = "risky"
    INVALID = "invalid"


class CampaignStatus(StrEnum):
    DRAFT = "draft"
    SCHEDULED = "scheduled"
    RUNNING = "running"
    PAUSED = "paused"
    STOPPED = "stopped"
    DONE = "done"


class MessageStatus(StrEnum):
    QUEUED = "queued"
    SENDING = "sending"
    SENT = "sent"
    FAILED = "failed"
    CANCELLED = "cancelled"
    SKIPPED = "skipped"


class WorkplaceType(StrEnum):
    ONSITE = "onsite"
    HYBRID = "hybrid"
    REMOTE = "remote"
    UNKNOWN = "unknown"


class TrEligible(StrEnum):
    YES = "yes"
    NO = "no"
    UNKNOWN = "unknown"


class JobStatus(StrEnum):
    OPEN = "open"
    CLOSED = "closed"


class SavedJobState(StrEnum):
    SAVED = "saved"
    HIDDEN = "hidden"
    APPLIED = "applied"


class EmploymentType(StrEnum):
    FULL_TIME = "full_time"
    PART_TIME = "part_time"
    CONTRACT = "contract"
    INTERNSHIP = "internship"
    FREELANCE = "freelance"
    TEMPORARY = "temporary"


class Seniority(StrEnum):
    INTERN = "intern"
    JUNIOR = "junior"
    MID = "mid"
    SENIOR = "senior"
    LEAD = "lead"
    MANAGER = "manager"
    EXECUTIVE = "executive"


class SalaryPeriod(StrEnum):
    YEAR = "year"
    MONTH = "month"
    DAY = "day"
    HOUR = "hour"


class ApplicationChannel(StrEnum):
    JOB_POSTING = "job_posting"
    COLD_EMAIL = "cold_email"
    REFERRAL = "referral"
    OTHER = "other"


class ApplicationStage(StrEnum):
    SAVED = "saved"
    PREPARING = "preparing"
    APPLIED = "applied"
    SCREENING = "screening"
    INTERVIEW = "interview"
    OFFER = "offer"
    ACCEPTED = "accepted"
    REJECTED = "rejected"
    WITHDRAWN = "withdrawn"
    NO_RESPONSE = "no_response"


#: Ana hat sırası (pipeline görseli); yan durumlar ayrı tutulur.
APPLICATION_PIPELINE: tuple[ApplicationStage, ...] = (
    ApplicationStage.SAVED,
    ApplicationStage.PREPARING,
    ApplicationStage.APPLIED,
    ApplicationStage.SCREENING,
    ApplicationStage.INTERVIEW,
    ApplicationStage.OFFER,
    ApplicationStage.ACCEPTED,
)
APPLICATION_SIDE_STAGES: tuple[ApplicationStage, ...] = (
    ApplicationStage.REJECTED,
    ApplicationStage.WITHDRAWN,
    ApplicationStage.NO_RESPONSE,
)
#: Sonuçlanmış sayılan aşamalar (hatırlatma ve "aktif başvuru" sayımları için).
APPLICATION_CLOSED_STAGES: frozenset[ApplicationStage] = frozenset(
    {ApplicationStage.ACCEPTED, ApplicationStage.REJECTED, ApplicationStage.WITHDRAWN}
)


class EventSource(StrEnum):
    MANUAL = "manual"
    OUTREACH = "outreach"
    GMAIL = "gmail"
    SYSTEM = "system"


class InterviewKind(StrEnum):
    PHONE = "phone"
    VIDEO = "video"
    ONSITE = "onsite"
    ASSESSMENT = "assessment"
    DOMAIN = "domain"
    CASE = "case"
    HR = "hr"
    OTHER = "other"


class InterviewOutcome(StrEnum):
    PENDING = "pending"
    PASSED = "passed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class ReminderKind(StrEnum):
    FOLLOW_UP = "follow_up"
    INTERVIEW = "interview"
    CUSTOM = "custom"


class Language(StrEnum):
    TR = "tr"
    EN = "en"


class GeneratedBy(StrEnum):
    MANUAL = "manual"
    TEMPLATE = "template"
    LLM = "llm"


class QuestionCategory(StrEnum):
    TECHNICAL = "technical"
    BEHAVIORAL = "behavioral"
    COMPANY = "company"


@dataclass(frozen=True, slots=True)
class StatusMeta:
    """Bir durumun arayüz karşılığı: Türkçe etiket + renk tokenı + Lucide ikonu."""

    label: str
    color: str
    icon: str


def _m(label: str, color: str, icon: str) -> StatusMeta:
    return StatusMeta(label=label, color=f"syn-{color}", icon=icon)


#: (tür, değer) -> StatusMeta. Türler: application_stage, message, campaign, task, verify, saved_job,
#: workplace, visibility, job, tr_eligible, channel, reminder_kind, question_category, log_level,
#: interview_kind, interview_outcome, employment_type, seniority, llm_call.
STATUS_META: dict[tuple[str, str], StatusMeta] = {
    # Başvuru aşamaları
    ("application_stage", "saved"): _m("Kaydedildi", "gray", "bookmark"),
    ("application_stage", "preparing"): _m("Hazırlanıyor", "cyan", "pencil-line"),
    ("application_stage", "applied"): _m("Başvuruldu", "blue", "send"),
    ("application_stage", "screening"): _m("Ön görüşme", "purple", "phone"),
    ("application_stage", "interview"): _m("Mülakat", "purple", "messages-square"),
    ("application_stage", "offer"): _m("Teklif", "green", "badge-check"),
    ("application_stage", "accepted"): _m("Kabul", "green", "party-popper"),
    ("application_stage", "rejected"): _m("Reddedildi", "red", "circle-x"),
    ("application_stage", "withdrawn"): _m("Çekildim", "gray", "undo-2"),
    ("application_stage", "no_response"): _m("Yanıt yok", "orange", "hourglass"),
    # Outreach iletileri ("replied" ve "disabled" türetilmiş gösterim durumlarıdır)
    ("message", "queued"): _m("Bekliyor", "yellow", "clock"),
    ("message", "sending"): _m("Gönderiliyor", "cyan", "loader"),
    ("message", "sent"): _m("Gönderildi", "blue", "check"),
    ("message", "failed"): _m("Başarısız", "red", "triangle-alert"),
    ("message", "cancelled"): _m("İptal edildi", "gray", "ban"),
    ("message", "skipped"): _m("Atlandı", "gray", "skip-forward"),
    ("message", "replied"): _m("Yanıt geldi", "green", "reply"),
    ("message", "disabled"): _m("Pasif", "gray", "circle-slash"),
    # Kampanyalar
    ("campaign", "draft"): _m("Taslak", "gray", "file-pen"),
    ("campaign", "scheduled"): _m("Zamanlandı", "cyan", "calendar-clock"),
    ("campaign", "running"): _m("Çalışıyor", "green", "play"),
    ("campaign", "paused"): _m("Duraklatıldı", "yellow", "pause"),
    ("campaign", "stopped"): _m("Durduruldu", "gray", "square"),
    ("campaign", "done"): _m("Tamamlandı", "blue", "check-check"),
    # Arka plan işleri
    ("task", "queued"): _m("Sırada", "yellow", "clock"),
    ("task", "running"): _m("Çalışıyor", "cyan", "loader"),
    ("task", "done"): _m("Tamamlandı", "green", "check"),
    ("task", "failed"): _m("Başarısız", "red", "triangle-alert"),
    ("task", "cancelled"): _m("İptal edildi", "gray", "ban"),
    # Adres doğrulama
    ("verify", "unknown"): _m("Doğrulanmadı", "gray", "circle-help"),
    ("verify", "valid"): _m("Geçerli", "green", "circle-check"),
    ("verify", "risky"): _m("Riskli", "yellow", "triangle-alert"),
    ("verify", "invalid"): _m("Geçersiz", "red", "circle-x"),
    # Kaydedilen ilanlar
    ("saved_job", "saved"): _m("Kaydedildi", "blue", "bookmark"),
    ("saved_job", "hidden"): _m("Gizlendi", "gray", "eye-off"),
    ("saved_job", "applied"): _m("Başvuruldu", "green", "send"),
    # Çalışma biçimi
    ("workplace", "onsite"): _m("İş yerinde", "orange", "building"),
    ("workplace", "hybrid"): _m("Hibrit", "purple", "arrow-left-right"),
    ("workplace", "remote"): _m("Uzaktan", "green", "globe"),
    ("workplace", "unknown"): _m("Belirtilmemiş", "gray", "circle-help"),
    # Görünürlük
    ("visibility", "private"): _m("Özel", "gray", "lock"),
    ("visibility", "published"): _m("Yayında", "green", "share-2"),
    # İlan durumu
    ("job", "open"): _m("Açık", "green", "circle-dot"),
    ("job", "closed"): _m("Kapandı", "gray", "circle-off"),
    ("tr_eligible", "yes"): _m("Türkiye'den başvurulabilir", "green", "map-pin-check"),
    ("tr_eligible", "no"): _m("Türkiye'ye kapalı", "red", "map-pin-off"),
    ("tr_eligible", "unknown"): _m("Konum koşulu belirsiz", "gray", "map-pin"),
    # Başvuru kanalı
    ("channel", "job_posting"): _m("İlan", "blue", "briefcase"),
    ("channel", "cold_email"): _m("Doğrudan e-posta", "cyan", "mail"),
    ("channel", "referral"): _m("Tavsiye", "purple", "users"),
    ("channel", "other"): _m("Diğer", "gray", "circle-ellipsis"),
    # Hatırlatmalar
    ("reminder_kind", "follow_up"): _m("Takip", "blue", "corner-up-right"),
    ("reminder_kind", "interview"): _m("Mülakat", "purple", "calendar"),
    ("reminder_kind", "custom"): _m("Hatırlatma", "gray", "bell"),
    # Mülakat
    ("question_category", "technical"): _m("Alan bilgisi", "blue", "graduation-cap"),
    ("question_category", "behavioral"): _m("Davranışsal", "purple", "users"),
    ("question_category", "company"): _m("Şirket", "cyan", "building-2"),
    ("interview_kind", "phone"): _m("Telefon", "cyan", "phone"),
    ("interview_kind", "video"): _m("Görüntülü", "blue", "video"),
    ("interview_kind", "onsite"): _m("Yüz yüze", "orange", "building"),
    ("interview_kind", "assessment"): _m("Değerlendirme", "purple", "clipboard-check"),
    ("interview_kind", "domain"): _m("Alan bilgisi", "blue", "graduation-cap"),
    ("interview_kind", "case"): _m("Vaka çalışması", "purple", "file-text"),
    ("interview_kind", "hr"): _m("İnsan kaynakları", "cyan", "users"),
    ("interview_kind", "other"): _m("Diğer", "gray", "circle-ellipsis"),
    ("interview_outcome", "pending"): _m("Sonuç bekleniyor", "yellow", "clock"),
    ("interview_outcome", "passed"): _m("Olumlu", "green", "circle-check"),
    ("interview_outcome", "failed"): _m("Olumsuz", "red", "circle-x"),
    ("interview_outcome", "cancelled"): _m("İptal edildi", "gray", "ban"),
    # Çalışma türü ve kıdem
    ("employment_type", "full_time"): _m("Tam zamanlı", "blue", "clock"),
    ("employment_type", "part_time"): _m("Yarı zamanlı", "cyan", "clock-4"),
    ("employment_type", "contract"): _m("Sözleşmeli", "purple", "file-signature"),
    ("employment_type", "internship"): _m("Staj", "green", "graduation-cap"),
    ("employment_type", "freelance"): _m("Serbest", "orange", "user"),
    ("employment_type", "temporary"): _m("Dönemsel", "gray", "calendar-range"),
    ("seniority", "intern"): _m("Stajyer", "gray", "signal-low"),
    ("seniority", "junior"): _m("Yeni başlayan", "cyan", "signal-low"),
    ("seniority", "mid"): _m("Deneyimli", "blue", "signal-medium"),
    ("seniority", "senior"): _m("Kıdemli", "purple", "signal-high"),
    ("seniority", "lead"): _m("Ekip lideri", "purple", "signal"),
    ("seniority", "manager"): _m("Yönetici", "orange", "signal"),
    ("seniority", "executive"): _m("Üst düzey yönetici", "orange", "signal"),
    # Günlük düzeyi ve LLM çağrıları
    ("log_level", "info"): _m("Bilgi", "cyan", "info"),
    ("log_level", "warn"): _m("Uyarı", "yellow", "triangle-alert"),
    ("log_level", "error"): _m("Hata", "red", "circle-x"),
    ("llm_call", "ok"): _m("Tamamlandı", "green", "check"),
    ("llm_call", "cached"): _m("Önbellekten", "gray", "database"),
    ("llm_call", "error"): _m("Hata", "red", "circle-x"),
    # İlan kaynağının son çekim durumu (jobs modülü)
    ("job_source", "ok"): _m("Çalışıyor", "green", "circle-check"),
    ("job_source", "error"): _m("Hata verdi", "red", "triangle-alert"),
    ("job_source", "missing_key"): _m("Anahtar eksik", "yellow", "key"),
    ("job_source", "skipped_audience"): _m("Profile göre beklemede", "gray", "pause"),
    ("job_source", "disabled"): _m("Kapalı", "gray", "circle-slash"),
    ("job_source", "never"): _m("Henüz çekilmedi", "gray", "clock"),
    ("job_source", "on_demand"): _m("Aramayla çalışır", "cyan", "search"),
}

_FALLBACK = StatusMeta(label="", color="syn-gray", icon="circle")


def status_meta(kind: str, value: object) -> StatusMeta:
    """Bir durumun etiket/renk/ikon karşılığı; bilinmeyen değer gri ve ham metinle döner."""
    key = str(value.value if hasattr(value, "value") else value) if value is not None else ""
    meta = STATUS_META.get((kind, key))
    if meta is not None:
        return meta
    return StatusMeta(label=key or "—", color=_FALLBACK.color, icon=_FALLBACK.icon)


def status_choices(kind: str) -> list[tuple[str, str]]:
    """Form seçim alanları için (değer, etiket) listesi; tanım sırasını korur."""
    return [(value, meta.label) for (k, value), meta in STATUS_META.items() if k == kind]

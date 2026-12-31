"""İlanlar: ortak katalog ve özel ilanlar, ATS panoları, kaydedilenler, kayıtlı aramalar."""

from __future__ import annotations

from datetime import date, datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import Boolean, Date, ForeignKey, Index, Integer, String, Text, UniqueConstraint, event, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.enums import (
    EmploymentType,
    JobStatus,
    SalaryPeriod,
    SavedJobState,
    Seniority,
    TrEligible,
    WorkplaceType,
)
from app.core.text import fold
from app.core.timeutil import utcnow
from app.db import (
    OwnedMixin,
    PublishableMixin,
    TimestampMixin,
    UTCDateTime,
    enum_column,
    json_dict,
    json_list,
    short_repr,
)
from app.extensions import db

if TYPE_CHECKING:
    from app.models.company import Company


class JobPosting(PublishableMixin, TimestampMixin, db.Model):
    """İlan. `owner_user_id` boşsa ortak katalogdadır (herkes görür); doluysa kullanıcının
    özel ilanıdır ve yalnız yayınlanırsa başkalarına görünür (`core.tenancy.visible`)."""

    __tablename__ = "job_postings"
    __table_args__ = (
        # Anahtar sahibe göre ayrılır: iki kullanıcı aynı ilanı özel olarak ekleyebilir, biri
        # diğerinin kaydına çarpmaz (çarpışma, başkasının kaydının varlığını da sızdırırdı).
        Index(
            "uq_job_shared",
            "source",
            "source_job_id",
            unique=True,
            sqlite_where=text("owner_user_id IS NULL"),
        ),
        Index(
            "uq_job_private",
            "owner_user_id",
            "source",
            "source_job_id",
            unique=True,
            sqlite_where=text("owner_user_id IS NOT NULL"),
        ),
        Index("ix_job_postings_status_posted", "status", "posted_at"),
        Index("ix_job_postings_company_title", "company_name_norm", "title_norm"),
        Index("ix_job_postings_first_seen", "first_seen_at"),
        Index("ix_job_postings_source_status", "source", "status"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    source: Mapped[str] = mapped_column(String(40), nullable=False)
    source_job_id: Mapped[str] = mapped_column(String(200), nullable=False)
    owner_user_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=True, index=True
    )
    url: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    apply_url: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    title_norm: Mapped[str] = mapped_column(String(300), default="", nullable=False)
    company_name: Mapped[str] = mapped_column(String(200), default="", nullable=False)
    company_name_norm: Mapped[str] = mapped_column(String(200), default="", nullable=False)
    company_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("companies.id", ondelete="SET NULL"), nullable=True, index=True
    )
    location_raw: Mapped[str] = mapped_column(String(300), default="", nullable=False)
    #: Katlanmış konum (ham metin + şehir); Türkçe duyarsız `LIKE` araması için. Kayıtta kendiliğinden dolar.
    location_norm: Mapped[str] = mapped_column(String(420), default="", nullable=False)
    #: ISO 3166-1 alpha-2 (ör. "TR"); bilinmiyorsa boş.
    country: Mapped[str | None] = mapped_column(String(2), nullable=True, index=True)
    city: Mapped[str | None] = mapped_column(String(100), nullable=True)
    workplace_type: Mapped[WorkplaceType] = enum_column(
        WorkplaceType, default=WorkplaceType.UNKNOWN, nullable=False, index=True
    )
    tr_eligible: Mapped[TrEligible] = enum_column(TrEligible, default=TrEligible.UNKNOWN, nullable=False)
    employment_type: Mapped[EmploymentType | None] = enum_column(EmploymentType, nullable=True)
    seniority: Mapped[Seniority | None] = enum_column(Seniority, nullable=True)
    salary_min: Mapped[int | None] = mapped_column(Integer, nullable=True)
    salary_max: Mapped[int | None] = mapped_column(Integer, nullable=True)
    salary_currency: Mapped[str | None] = mapped_column(String(3), nullable=True)
    salary_period: Mapped[SalaryPeriod | None] = enum_column(SalaryPeriod, nullable=True)
    #: Yalnız nh3 ile temizlenmiş HTML yazılır; şablonda `|safe` buna güvenir.
    description_html: Mapped[str] = mapped_column(Text, default="", nullable=False)
    description_text: Mapped[str] = mapped_column(Text, default="", nullable=False)
    #: Kaynak yalnız özet veriyorsa True (tam metin için ilana gidilmelidir).
    is_snippet: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    #: Kanonik beceri adları (`core.skills`).
    skills: Mapped[list[Any]] = json_list()
    tags: Mapped[list[Any]] = json_list()
    posted_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    first_seen_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow, nullable=False)
    last_seen_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow, nullable=False, index=True)
    status: Mapped[JobStatus] = enum_column(JobStatus, default=JobStatus.OPEN, nullable=False)
    #: Aynı ilanın farklı kaynaklardaki kopyalarını eşlemek için (şirket + unvan + konum özeti).
    dedupe_hash: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    #: Kaynağın istediği atıf metni (ör. "Adzuna").
    attribution: Mapped[str | None] = mapped_column(String(200), nullable=True)
    raw: Mapped[dict[str, Any]] = json_dict()
    #: İlanın geldiği şirket panosu; pano listesinde artık yoksa ilan kapatılır.
    board_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("ats_boards.id", ondelete="SET NULL"), nullable=True, index=True
    )

    company: Mapped[Company | None] = relationship()

    @property
    def is_shared(self) -> bool:
        return self.owner_user_id is None

    def __repr__(self) -> str:
        return short_repr(self, "source", "title")


class AtsBoard(TimestampMixin, db.Model):
    """Bir şirketin herkese açık ATS panosu (Greenhouse, Lever ...); ortak katalog için taranır."""

    __tablename__ = "ats_boards"
    __table_args__ = (UniqueConstraint("ats_type", "slug"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    ats_type: Mapped[str] = mapped_column(String(32), nullable=False)
    slug: Mapped[str] = mapped_column(String(200), nullable=False)
    company_name: Mapped[str] = mapped_column(String(200), default="", nullable=False)
    last_polled_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    last_status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    last_error: Mapped[str | None] = mapped_column(String(500), nullable=True)
    job_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    #: Panoyu ekleyen kullanıcı; pano ortaktır ama yalnız ekleyen (ve yönetici) değiştirebilir.
    added_by_user_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )

    def __repr__(self) -> str:
        return short_repr(self, "ats_type", "slug")


class SavedJob(OwnedMixin, TimestampMixin, db.Model):
    __tablename__ = "saved_jobs"
    __table_args__ = (
        UniqueConstraint("user_id", "job_id"),
        Index("ix_saved_jobs_user_state", "user_id", "state"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    job_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("job_postings.id", ondelete="CASCADE"), nullable=False, index=True
    )
    state: Mapped[SavedJobState] = enum_column(SavedJobState, default=SavedJobState.SAVED, nullable=False)
    note: Mapped[str] = mapped_column(Text, default="", nullable=False)
    #: Kariyer profiline göre hesaplanan eşleşme özeti (puan, eşleşen/eksik beceriler).
    match: Mapped[dict[str, Any]] = json_dict()

    job: Mapped[JobPosting] = relationship()

    def __repr__(self) -> str:
        return short_repr(self, "job_id", "state")


class SavedSearch(OwnedMixin, PublishableMixin, TimestampMixin, db.Model):
    __tablename__ = "saved_searches"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    query: Mapped[str] = mapped_column(String(500), default="", nullable=False)
    filters: Mapped[dict[str, Any]] = json_dict()
    notify: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    #: Bildirim işi en son ne zaman baktı; yalnız bundan sonra görülen ilanlar "yeni" sayılır.
    last_checked_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)

    def __repr__(self) -> str:
        return short_repr(self, "name", "user_id")


class PageWatch(OwnedMixin, TimestampMixin, db.Model):
    """Kullanıcının düzenli denetlenmesini istediği kariyer sayfası (`modules.jobs.watches`)."""

    __tablename__ = "page_watches"
    __table_args__ = (
        UniqueConstraint("user_id", "url", name="uq_page_watches_user_url"),
        Index("ix_page_watches_due", "enabled", "next_check_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    url: Mapped[str] = mapped_column(String(1000), nullable=False)
    interval_minutes: Mapped[int] = mapped_column(Integer, default=360, nullable=False)
    #: Virgülle ayrılmış sözcükler; doluysa yalnız başlığında bunlardan biri geçen yeni ilan bildirilir.
    keywords: Mapped[str] = mapped_column(String(300), default="", nullable=False)
    notify_email: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    #: İlk başarılı denetimde görülen bağlantılar "bilinen" sayılır; bildirim ondan sonra başlar.
    baseline_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    last_checked_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    next_check_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    #: "ok" | "error" | "unreadable"
    last_status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    last_error: Mapped[str | None] = mapped_column(String(300), nullable=True)
    #: "links" | "json" | "text" (bkz. `integrations.job_sources.page_watch`).
    page_kind: Mapped[str | None] = mapped_column(String(16), nullable=True)
    #: Sayfada şu an görülen bağlantı sayısı.
    item_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    text_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    last_found_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    #: Sayfada en son yeni bağlantı görülen denetim; o denetimin bağlantıları bir sonrakinde kaybolmuşsa
    #: adresler her açılışta değişiyordur (`churn_count` art arda kaç kez böyle olduğunu sayar).
    last_unseen_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    churn_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    #: Kullanıcıya gösterilen kalıcı not (ör. "bağlantılar her denetimde değişiyor"); hata değildir.
    notice: Mapped[str | None] = mapped_column(String(300), nullable=True)

    def __repr__(self) -> str:
        return short_repr(self, "name", "user_id")


class PageWatchItem(OwnedMixin, db.Model):
    """Takip edilen sayfada görülmüş bir bağlantı. `is_new` olanlar kullanıcıya bildirilenlerdir."""

    __tablename__ = "page_watch_items"
    __table_args__ = (
        UniqueConstraint("watch_id", "key", name="uq_page_watch_items_watch_key"),
        Index("ix_page_watch_items_new", "watch_id", "is_new", "found_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    watch_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("page_watches.id", ondelete="CASCADE"), nullable=False, index=True
    )
    key: Mapped[str] = mapped_column(String(40), nullable=False)
    title: Mapped[str] = mapped_column(String(300), default="", nullable=False)
    url: Mapped[str] = mapped_column(String(1000), default="", nullable=False)
    #: İlk denetimden sonra çıkan ve (varsa) anahtar sözcük süzgecinden geçen bağlantı.
    is_new: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    found_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow, nullable=False)
    last_seen_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow, nullable=False)

    def __repr__(self) -> str:
        return short_repr(self, "watch_id", "title")


class JobSourceState(TimestampMixin, db.Model):
    """Bir ilan kaynağının açık/kapalı durumu ve son çalışma bilgisi."""

    __tablename__ = "job_source_states"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    source: Mapped[str] = mapped_column(String(40), unique=True, nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    last_run_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    last_status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    last_error: Mapped[str | None] = mapped_column(String(500), nullable=True)
    fetched_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    def __repr__(self) -> str:
        return short_repr(self, "source", "enabled")


class SkillTrendSnapshot(OwnedMixin, db.Model):
    """Beceri boşluğu trendinin hesaplanmış özeti (periyodik iş yazar, sayfa yalnız okur).

    `period="week"` satırları: o hafta kullanıcının hedeflerine uyan ilanların kaçında `skill` geçti.
    `period="day"` satırları (`skill` boş): o gün ilk kez görülen uygun ilan sayısı (örneklem).
    """

    __tablename__ = "skill_trend_snapshots"
    __table_args__ = (UniqueConstraint("user_id", "period", "period_start", "skill"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    period: Mapped[str] = mapped_column(String(8), nullable=False)
    period_start: Mapped[date] = mapped_column(Date, nullable=False)
    skill: Mapped[str] = mapped_column(String(120), default="", nullable=False)
    count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    #: Dönemdeki uygun ilan sayısı (oranın paydası).
    sample_size: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    in_cv: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    computed_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utcnow, nullable=False)

    def __repr__(self) -> str:
        return short_repr(self, "user_id", "period_start", "skill")


@event.listens_for(JobPosting, "before_insert")
@event.listens_for(JobPosting, "before_update")
def _fill_search_columns(_mapper: Any, _connection: Any, job: JobPosting) -> None:
    """Arama sütunlarını tek yerden doldurur; kaydı kim yazarsa yazsın süzgeçler tutarlı çalışır."""
    job.location_norm = fold(" ".join(part for part in (job.location_raw, job.city) if part))[:420]
    if not job.title_norm:
        job.title_norm = fold(job.title)[:300]

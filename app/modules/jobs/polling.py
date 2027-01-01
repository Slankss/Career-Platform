"""İlan kaynaklarının çekimi: kaynak durumu, zamanlama, şirket panoları ve ATS algılama.

Her kaynak kendi `min_interval_minutes` süresinden sık çalıştırılmaz (elle tetiklemede de). Bir kaynağın
hatası diğerlerini durdurmaz; sonuç `JobSourceState` / `AtsBoard` satırına yazılır.
"""

from __future__ import annotations

import dataclasses
import re
import zlib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from flask import current_app
from sqlalchemy import Select, func, or_, select, update

from app.core import credentials, http
from app.core.enums import JobStatus
from app.core.errors import DomainError, NotFoundError
from app.core.profile import PREFERENCE_KEY as PROFILE_KEY
from app.core.search import any_text_match
from app.core.tenancy import get_owned_or_404
from app.core.text import fold, normalize_ws
from app.core.timeutil import utcnow
from app.extensions import db
from app.integrations import job_sources
from app.integrations.job_sources import detect, normalize
from app.integrations.job_sources.base import JobProvider, NormalizedJob
from app.integrations.job_sources.detect import AtsMatch
from app.models import Company, Preference, User
from app.models.job import AtsBoard, JobPosting, JobSourceState
from app.modules.jobs import bridge, ingest

#: Yalnız teknoloji ilanı veren kaynakların açılması için profilde aranacak alanlar.
TECH_DOMAINS: frozenset[str] = frozenset({"software", "cybersecurity", "data_ai", "cloud_infra"})
#: Tek periyodik turda çekilecek en çok pano (tur süresi sınırlı kalsın; kalanlar sonraki tura kalır).
MAX_BOARDS_PER_RUN = 30
#: Yönetici olmayan bir kullanıcının ortak listeye ekleyebileceği en çok pano.
MAX_BOARDS_PER_USER = 50
#: Toplu beslemede bu kadar gündür görülmeyen ilan kapanmış sayılır (en az; aralığı uzun kaynakta uzar).
STALE_MIN_DAYS = 3
STALE_INTERVALS = 6
MAX_ERROR_CHARS = 500
#: Listesi kesilen panoda bu kadar gündür görülmeyen ilan kapatılır.
TRUNCATED_STALE_DAYS = 7
#: Ayrıntısı kayıtlı ilanın metni bu kadar günde bir yeniden okunur.
DETAIL_REFRESH_DAYS = 14
#: `JobPosting.source_job_id` sütununun uzunluğu.
MAX_JOB_ID_CHARS = 200
_SLUG_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._\-]{0,99}")

STATUS_OK, STATUS_ERROR, STATUS_NEEDS_KEY, STATUS_NOT_FOUND = "ok", "error", "needs_key", "not_found"

SKIP_MESSAGES: dict[str, str] = {
    "disabled": "Kaynak kapalı.",
    "tech_idle": "Yalnız teknoloji ilanı verir; profilinde bu alanı seçen kullanıcı olmadığı için bekliyor.",
    "live": "Yalnız canlı aramada kullanılır; toplu çekilmez.",
    STATUS_NEEDS_KEY: "Anahtar girilmemiş. Yönetici, yönetim bölümünden ekleyebilir.",
    "no_boards": "Henüz şirket panosu eklenmedi.",
    "ready": "Hazır.",
}

Log = Callable[[str, str], None]


def _silent(_message: str, _level: str = "info") -> None:
    return None


@dataclass(frozen=True, slots=True)
class FetchResult:
    source: str
    status: str
    fetched: int = 0
    created: int = 0
    updated: int = 0
    closed: int = 0
    error: str | None = None
    #: Çekim yapılmadıysa nedeni (ör. "wait": aralık dolmadı).
    skipped: str | None = None

    @property
    def ok(self) -> bool:
        return self.status == STATUS_OK and self.skipped is None


@dataclass(slots=True)
class SourceView:
    """Kaynaklar sayfasındaki bir satır."""

    provider: JobProvider
    state: JobSourceState | None
    enabled: bool
    is_board: bool
    #: "ready" | "disabled" | "needs_key" | "live" | "tech_idle" | "no_boards"
    condition: str
    message: str
    next_run_at: datetime | None = None
    board_count: int = 0
    open_jobs: int = 0

    @property
    def name(self) -> str:
        return self.provider.name


# --- Kaynak özellikleri -----------------------------------------------------------------------------


def is_board_source(provider: JobProvider) -> bool:
    """Şirket panosu kaynağı mı? (Her şirket için ayrı hedefle çekilir.)"""
    return bool(getattr(provider, "requires_target", False)) or getattr(provider, "kind", "") == "ats"


def is_storable(provider: JobProvider) -> bool:
    return bool(getattr(provider, "storable", True))


def board_providers() -> list[JobProvider]:
    return [p for p in job_sources.list_providers(mode="poll") if is_board_source(p)]


def credential_service(provider: JobProvider) -> str | None:
    explicit = getattr(provider, "credential_service", None)
    return explicit or (f"jobs.{provider.name}" if provider.needs_key else None)


def credentials_for(provider: JobProvider) -> Mapping[str, Any] | None:
    """Kaynağın sistem düzeyi kimlik bilgisi (yönetici girer). Çözülemeyen kayıt yok sayılır."""
    service = credential_service(provider)
    if service is None:
        return None
    try:
        return credentials.get_system_setting(service)
    except credentials.CredentialError:
        current_app.logger.warning("İlan kaynağı anahtarı çözülemedi: %s", service)
        return None


def has_key(provider: JobProvider) -> bool:
    if not provider.needs_key:
        return True
    status = getattr(provider, "status", None)
    stored = credentials_for(provider)
    if status is None:
        return bool(stored)
    target = {"slug": "x"} if is_board_source(provider) else None
    return bool(status(stored, target).ready)


def tech_audience_exists() -> bool:
    """Etkin kullanıcılardan en az birinin kariyer profilinde teknoloji/güvenlik alanı var mı?"""
    stmt = (
        select(Preference.value)
        .join(User, User.id == Preference.user_id)
        .where(Preference.key == PROFILE_KEY, User.is_active.is_(True))
    )
    for value in db.session.scalars(stmt):
        domains = value.get("domains") if isinstance(value, dict) else None
        if isinstance(domains, list) and TECH_DOMAINS.intersection(str(item) for item in domains):
            return True
    return False


def get_state(provider: JobProvider) -> JobSourceState:
    """Kaynağın durum satırı; yoksa kaynağın varsayılan açık/kapalı değeriyle oluşturulur (commit etmez)."""
    state = db.session.scalars(select(JobSourceState).where(JobSourceState.source == provider.name)).first()
    if state is None:
        state = JobSourceState(
            source=provider.name, enabled=bool(getattr(provider, "enabled_by_default", True))
        )
        db.session.add(state)
        db.session.flush()
    return state


def set_source_enabled(name: str, enabled: bool) -> JobSourceState:
    provider = job_sources.get(name)
    if provider is None:
        raise NotFoundError("Kaynak bulunamadı.")
    state = get_state(provider)
    state.enabled = bool(enabled)
    db.session.commit()
    return state


def next_run(last: datetime | None, interval_minutes: int) -> datetime | None:
    return None if last is None else last + timedelta(minutes=max(1, int(interval_minutes)))


def interval_label(minutes: int) -> str:
    """Çekim aralığının okunur biçimi: "6 saatte bir", "günde bir", "45 dakikada bir"."""
    minutes = max(1, int(minutes))
    if minutes % 1440 == 0:
        days = minutes // 1440
        return "günde bir" if days == 1 else f"{days} günde bir"
    if minutes % 60 == 0:
        hours = minutes // 60
        return "saatte bir" if hours == 1 else f"{hours} saatte bir"
    return f"{minutes} dakikada bir"


def is_due(last: datetime | None, interval_minutes: int, now: datetime) -> bool:
    upcoming = next_run(last, interval_minutes)
    return upcoming is None or upcoming <= now


# --- Çekim ------------------------------------------------------------------------------------------


def _error_text(exc: Exception) -> str:
    """Kullanıcıya gösterilebilir hata metni. Adres ve anahtar içerebilecek ham ileti kullanılmaz."""
    message = getattr(exc, "message", None)
    if isinstance(exc, DomainError) or (isinstance(exc, http.HttpError) and isinstance(message, str)):
        return str(message)[:MAX_ERROR_CHARS]
    if isinstance(exc, http.HttpError):
        return "Kaynağa ulaşılamadı."
    return f"Beklenmeyen hata: {type(exc).__name__}"


def _error_status(exc: Exception) -> str:
    code = getattr(exc, "code", "")
    return code if code in (STATUS_NEEDS_KEY, STATUS_NOT_FOUND) else STATUS_ERROR


def _fetch(provider: JobProvider, target: Mapping[str, Any] | None) -> list[NormalizedJob]:
    jobs = provider.fetch(query=None, credentials=credentials_for(provider), target=target)
    return [job for job in jobs if isinstance(job, NormalizedJob)]


def _stale_cutoff(provider: JobProvider, now: datetime) -> datetime:
    grace = max(
        timedelta(days=STALE_MIN_DAYS), timedelta(minutes=provider.min_interval_minutes * STALE_INTERVALS)
    )
    return now - grace


def fetch_feed(provider: JobProvider, *, force: bool = False) -> FetchResult:
    """Toplu beslemeyi çeker, kataloğa yazar ve durum satırını günceller. Hata fırlatmaz."""
    now = utcnow()
    state = get_state(provider)
    if not force and not is_due(state.last_run_at, provider.min_interval_minutes, now):
        db.session.commit()
        return FetchResult(provider.name, state.last_status or STATUS_OK, skipped="wait")
    try:
        jobs = _fetch(provider, None)
        stats = ingest.upsert_jobs(jobs)
        closed = ingest.close_stale(provider.name, _stale_cutoff(provider, now))
        result = FetchResult(
            provider.name,
            STATUS_ERROR if stats.errors else STATUS_OK,
            fetched=len(jobs),
            created=stats.created + stats.duplicates,
            updated=stats.updated,
            closed=closed,
            error=stats.errors[0] if stats.errors else None,
        )
    except Exception as exc:
        db.session.rollback()
        if not isinstance(exc, (http.HttpError, DomainError)):
            current_app.logger.exception("İlan kaynağı beklenmeyen hata verdi: %s", provider.name)
        result = FetchResult(provider.name, _error_status(exc), error=_error_text(exc))
    state = get_state(provider)
    state.last_run_at = now
    state.last_status = result.status
    state.last_error = result.error
    if result.status == STATUS_OK:
        state.fetched_count = result.fetched
    db.session.commit()
    return result


def _board_prefix(board: AtsBoard, provider: JobProvider | None) -> str:
    """İlan kimliğinin pano öneki. Adı harfe duyarlı sistemlerde ad olduğu gibi kullanılır."""
    slug = board.slug if getattr(provider, "slug_case_sensitive", False) else board.slug.lower()
    return f"{slug}:"


def _detailed_job_ids(board: AtsBoard, provider: JobProvider | None, now: datetime) -> list[str]:
    """Panonun, ayrıntısı (tam açıklaması) kayıtlı açık ilanlarının kaynak kimlikleri (pano öneki olmadan).

    Her ilan `DETAIL_REFRESH_DAYS` günde bir listeden çıkarılır; böylece işverenin sonradan değiştirdiği
    ilan metni de yenilenir.
    """
    prefix = _board_prefix(board, provider)
    day = now.toordinal()
    stmt = select(JobPosting.source_job_id).where(
        JobPosting.board_id == board.id,
        JobPosting.owner_user_id.is_(None),
        JobPosting.status == JobStatus.OPEN,
        JobPosting.is_snippet.is_(False),
    )
    ids = [value[len(prefix) :] for value in db.session.scalars(stmt) if value.startswith(prefix)]
    return [job_id for job_id in ids if (zlib.crc32(job_id.encode()) + day) % DETAIL_REFRESH_DAYS]


def _board_scoped(
    jobs: list[NormalizedJob], board: AtsBoard, provider: JobProvider | None = None
) -> list[NormalizedJob]:
    """İlan kimliğini panoya bağlar: iki pano aynı kimliği verirse biri diğerinin ilanını ezmesin."""
    prefix = _board_prefix(board, provider)
    scoped_jobs: list[NormalizedJob] = []
    for job in jobs:
        scoped = f"{prefix}{normalize_ws(job.source_job_id)}"
        if len(scoped) > MAX_JOB_ID_CHARS:
            # Sütuna sığmayan kimlik kesilirse "listede yok" sayılıp her turda kapanırdı; özetle kısaltılır.
            scoped = f"{prefix}{normalize.stable_id(job.source_job_id)}"
        scoped_jobs.append(dataclasses.replace(job, source_job_id=scoped))
    return scoped_jobs


def fetch_board(board_id: int, *, force: bool = False) -> FetchResult:
    """Tek bir şirket panosunu çeker; listede artık olmayan ilanlarını kapatır. Hata fırlatmaz."""
    board = db.session.get(AtsBoard, board_id)
    if board is None:
        return FetchResult("", STATUS_NOT_FOUND, error="Pano bulunamadı.")
    label = f"{board.ats_type}/{board.slug}"
    provider = job_sources.get(board.ats_type)
    if provider is None:
        return FetchResult(label, STATUS_ERROR, error="Bu pano türü artık desteklenmiyor.")
    now = utcnow()
    if not force and not is_due(board.last_polled_at, provider.min_interval_minutes, now):
        return FetchResult(label, board.last_status or STATUS_OK, skipped="wait")
    try:
        target = {
            "slug": board.slug,
            "company_name": board.company_name,
            # Ayrıntısı kayıtlı ilanlar yeniden çekilmez; kaynak ayrıntı hakkını yeni ilanlara harcar.
            "known_ids": _detailed_job_ids(board, provider, now),
        }
        fetched = provider.fetch(query=None, credentials=credentials_for(provider), target=target)
        # Kaynak listeyi üst sınırda kestiyse liste tam değildir: listede olmayan ilan hemen kapatılmaz,
        # yalnız uzun süredir hiç görülmeyenler kapanır.
        truncated = bool(getattr(fetched, "truncated", False))
        jobs = _board_scoped([job for job in fetched if isinstance(job, NormalizedJob)], board, provider)
        stats = ingest.upsert_jobs(jobs, board_id=board_id)
        if truncated:
            closed = ingest.close_stale_on_board(board_id, now - timedelta(days=TRUNCATED_STALE_DAYS))
        else:
            closed = ingest.close_missing_from_board(board_id, [job.source_job_id for job in jobs])
        result = FetchResult(
            label,
            STATUS_ERROR if stats.errors else STATUS_OK,
            fetched=len(jobs),
            created=stats.created + stats.duplicates,
            updated=stats.updated,
            closed=closed,
            error=stats.errors[0] if stats.errors else None,
        )
    except Exception as exc:
        db.session.rollback()
        if not isinstance(exc, (http.HttpError, DomainError)):
            current_app.logger.exception("Şirket panosu beklenmeyen hata verdi: %s", label)
        result = FetchResult(label, _error_status(exc), error=_error_text(exc))
    board = db.session.get(AtsBoard, board_id)
    if board is None:
        return result
    board.last_polled_at = now
    board.last_status = result.status
    board.last_error = result.error
    if result.status == STATUS_OK:
        board.job_count = result.fetched
        if not board.company_name and jobs:
            board.company_name = jobs[0].company_name[:200]
    db.session.commit()
    return result


def _due_boards(provider: JobProvider, now: datetime, limit: int) -> list[int]:
    cutoff = now - timedelta(minutes=max(1, provider.min_interval_minutes))
    stmt = (
        select(AtsBoard.id)
        .where(
            AtsBoard.ats_type == provider.name,
            AtsBoard.enabled.is_(True),
            or_(AtsBoard.last_polled_at.is_(None), AtsBoard.last_polled_at <= cutoff),
        )
        .order_by(AtsBoard.last_polled_at.is_not(None), AtsBoard.last_polled_at, AtsBoard.id)
        .limit(limit)
    )
    return list(db.session.scalars(stmt))


def _skip_reason(provider: JobProvider, tech_ok: bool) -> str | None:
    """Kaynak bu turda neden çalıştırılmayacak? Çalıştırılacaksa None."""
    if not get_state(provider).enabled:
        return "disabled"
    if provider.audience == "tech" and not tech_ok:
        return "tech_idle"
    if not is_storable(provider):
        return "live"
    if not has_key(provider):
        return STATUS_NEEDS_KEY
    return None


def log_result(log: Log, label: str, result: FetchResult) -> None:
    if result.skipped == "wait":
        log(f"{label}: çekim aralığı dolmadı, atlandı.", "info")
    elif result.status == STATUS_OK:
        log(
            f"{label}: {result.fetched} ilan okundu, {result.created} yeni, {result.updated} güncellendi, "
            f"{result.closed} kapandı.",
            "info",
        )
    else:
        log(f"{label}: {result.error or 'çekilemedi'}", "error")


def poll_sources(
    *,
    only: str | None = None,
    log: Log = _silent,
    is_cancelled: Callable[[], bool] = lambda: False,
    max_boards: int = MAX_BOARDS_PER_RUN,
) -> list[FetchResult]:
    """Zamanı gelen tüm `poll` kaynaklarını (ve panolarını) çeker. `only` verilirse yalnız o kaynak.

    Kapalı, anahtarı eksik ya da (teknoloji kaynağıysa) ilgilenen kullanıcısı olmayan kaynak atlanır.
    """
    tech_ok = tech_audience_exists()
    results: list[FetchResult] = []
    boards_left = max_boards
    for provider in job_sources.list_providers(mode="poll"):
        if is_cancelled():
            break
        if only is not None and provider.name != only:
            continue
        reason = _skip_reason(provider, tech_ok)
        db.session.commit()
        if reason is not None:
            results.append(FetchResult(provider.name, STATUS_OK, skipped=reason))
            if only is not None:
                log(f"{provider.label}: {SKIP_MESSAGES[reason]}", "warn")
            continue
        if not is_board_source(provider):
            result = fetch_feed(provider)
            log_result(log, provider.label, result)
            results.append(result)
            continue
        for board_id in _due_boards(provider, utcnow(), boards_left):
            if is_cancelled():
                break
            result = fetch_board(board_id)
            log_result(log, result.source, result)
            results.append(result)
            boards_left -= 1
    ingest.close_expired()
    return results


# --- Kaynaklar sayfası ------------------------------------------------------------------------------


def _grouped_counts(stmt: Select[Any]) -> dict[str, int]:
    return {str(key): int(total) for key, total in db.session.execute(stmt)}


def _condition(provider: JobProvider, enabled: bool, tech_ok: bool, boards: int) -> str:
    if not enabled:
        return "disabled"
    if not has_key(provider):
        return STATUS_NEEDS_KEY
    if provider.mode == "live_search" or not is_storable(provider):
        return "live"
    if provider.audience == "tech" and not tech_ok:
        return "tech_idle"
    if is_board_source(provider) and not boards:
        return "no_boards"
    return "ready"


def source_views() -> list[SourceView]:
    """Tüm kaynakların durumu (birkaç toplu sorguyla; satır başına sorgu atılmaz)."""
    states = {state.source: state for state in db.session.scalars(select(JobSourceState))}
    boards = _grouped_counts(
        select(AtsBoard.ats_type, func.count()).where(AtsBoard.enabled.is_(True)).group_by(AtsBoard.ats_type)
    )
    open_jobs = _grouped_counts(
        select(JobPosting.source, func.count())
        .where(JobPosting.owner_user_id.is_(None), JobPosting.status == JobStatus.OPEN)
        .group_by(JobPosting.source)
    )
    tech_ok = tech_audience_exists()
    views: list[SourceView] = []
    for provider in job_sources.list_providers():
        state = states.get(provider.name)
        enabled = state.enabled if state is not None else bool(getattr(provider, "enabled_by_default", True))
        is_board = is_board_source(provider)
        condition = _condition(provider, enabled, tech_ok, boards.get(provider.name, 0))
        upcoming = None
        if condition == "ready" and not is_board and state is not None:
            upcoming = next_run(state.last_run_at, provider.min_interval_minutes)
        views.append(
            SourceView(
                provider=provider,
                state=state,
                enabled=enabled,
                is_board=is_board,
                condition=condition,
                message=SKIP_MESSAGES[condition],
                next_run_at=upcoming,
                board_count=boards.get(provider.name, 0),
                open_jobs=open_jobs.get(provider.name, 0),
            )
        )
    return sorted(
        views, key=lambda view: (view.provider.mode != "poll", view.is_board, fold(view.provider.label))
    )


# --- Şirket panoları --------------------------------------------------------------------------------


def boards_query(q: str | None = None, ats_type: str | None = None) -> Select[tuple[AtsBoard]]:
    stmt = select(AtsBoard)
    needle = normalize_ws(q)
    if needle:
        # Şirket adı Türkçe duyarlı aranır ("ışık" -> "IŞIK Holding"); `%` ve `_` joker sayılmaz.
        stmt = stmt.where(any_text_match((AtsBoard.slug, AtsBoard.company_name), needle))
    if ats_type:
        stmt = stmt.where(AtsBoard.ats_type == ats_type)
    return stmt.order_by(AtsBoard.company_name, AtsBoard.slug, AtsBoard.id)


def board_types() -> list[tuple[str, str]]:
    return [(provider.name, provider.label) for provider in board_providers()]


def parse_board_input(value: str | None, ats_type: str | None = None) -> AtsMatch | None:
    """Kariyer sayfası adresi ya da pano adından pano bulur; ağ isteği yapmaz. Bulunamazsa None."""
    text = normalize_ws(value)
    if not text:
        return None
    found = detect.detect_in_text(text)
    if found is not None:
        return found
    if ats_type and "/" not in text and " " not in text:
        return AtsMatch(ats_type, text)
    return None


def looks_like_url(value: str | None) -> bool:
    text = normalize_ws(value).lower()
    return text.startswith(("http://", "https://")) or ("." in text and "/" in text)


def is_admin(user_id: int) -> bool:
    return bool(db.session.scalar(select(User.is_admin).where(User.id == user_id)))


def _check_board_limit(user_id: int) -> None:
    """Panolar ortaktır ve her biri düzenli ağ isteği demektir: kullanıcı başına sayı sınırlıdır."""
    if is_admin(user_id):
        return
    total = db.session.scalar(
        select(func.count()).select_from(AtsBoard).where(AtsBoard.added_by_user_id == user_id)
    )
    if int(total or 0) >= MAX_BOARDS_PER_USER:
        raise DomainError(
            f"En çok {MAX_BOARDS_PER_USER} pano ekleyebilirsiniz. Kullanmadığınız panoları kaldırın.",
            code="board_limit",
        )


def add_board(
    user_id: int, ats_type: str, slug: str, company_name: str | None = None
) -> tuple[AtsBoard, bool]:
    """Panoyu ortak listeye ekler; zaten varsa onu döner (`created=False`)."""
    kind = normalize_ws(ats_type).lower()
    provider = job_sources.get(kind)
    if provider is None or provider.mode != "poll" or not is_board_source(provider):
        raise DomainError("Bu başvuru sisteminin ilanları henüz çekilemiyor.", code="board_unsupported")
    clean = normalize_ws(slug)
    if not _SLUG_RE.fullmatch(clean) or ".." in clean:
        raise DomainError(
            "Pano adı geçersiz. Kariyer sayfasının adresini yapıştırmayı deneyin.", code="board_slug"
        )
    canonical = getattr(provider, "canonical_slug", None)
    if callable(canonical):
        clean = canonical(clean)
    # Adı harfe duyarlı sistemlerde (Workday, Oracle) yanlış harfle eklenmiş bir pano doğrusunu engellemesin.
    same_slug = (
        AtsBoard.slug == clean
        if getattr(provider, "slug_case_sensitive", False)
        else func.lower(AtsBoard.slug) == clean.lower()
    )
    existing = db.session.scalars(select(AtsBoard).where(AtsBoard.ats_type == kind, same_slug)).first()
    if existing is not None:
        return existing, False
    _check_board_limit(user_id)
    board = AtsBoard(
        ats_type=kind,
        slug=clean,
        company_name=normalize_ws(company_name)[:200],
        added_by_user_id=user_id,
        enabled=True,
    )
    db.session.add(board)
    db.session.commit()
    return board, True


def add_board_from_match(
    user_id: int, match: AtsMatch, company_name: str | None = None
) -> tuple[AtsBoard, bool]:
    if not match.supported:
        raise DomainError(
            f"Pano bulundu ({match.ats_type}), ancak bu sistemin ilanları henüz çekilemiyor.",
            code="board_unsupported",
        )
    return add_board(user_id, match.ats_type, match.slug, company_name)


def manageable_board(user_id: int, board_id: int, is_admin: bool = False) -> AtsBoard:
    """Pano ortaktır; yalnız ekleyen kullanıcı ya da yönetici değiştirebilir. Değilse 404."""
    board = db.session.get(AtsBoard, board_id)
    if board is None or not (is_admin or board.added_by_user_id == user_id):
        raise NotFoundError("Pano bulunamadı.")
    return board


def set_board_enabled(user_id: int, board_id: int, enabled: bool, is_admin: bool = False) -> AtsBoard:
    board = manageable_board(user_id, board_id, is_admin)
    board.enabled = bool(enabled)
    db.session.commit()
    return board


def board_open_jobs(board_id: int) -> int:
    stmt = (
        select(func.count())
        .select_from(JobPosting)
        .where(JobPosting.board_id == board_id, JobPosting.status == JobStatus.OPEN)
    )
    return int(db.session.scalar(stmt) or 0)


def delete_board(user_id: int, board_id: int, is_admin: bool = False) -> int:
    """Panoyu kaldırır ve o panodan gelen açık ilanları kapatır; kapatılan ilan sayısını döner.

    İlanlar silinmez: kaydedenlerin listesinde ve başvurularda kalmaya devam eder.
    """
    board = manageable_board(user_id, board_id, is_admin)
    result = db.session.execute(
        update(JobPosting)
        .where(JobPosting.board_id == board.id, JobPosting.status == JobStatus.OPEN)
        .values(status=JobStatus.CLOSED)
        .execution_options(synchronize_session=False)
    )
    db.session.delete(board)
    db.session.commit()
    db.session.expire_all()
    return int(result.rowcount or 0)


def manageable_ids(user_id: int, boards: Sequence[AtsBoard], is_admin: bool = False) -> set[int]:
    return {board.id for board in boards if is_admin or board.added_by_user_id == user_id}


# --- ATS algılama -----------------------------------------------------------------------------------


def detect_board_url(url: str) -> AtsMatch | None:
    """Kariyer sayfasını çekerek panoyu arar. Ağ isteği yapar: yalnız arka plan görevinden çağrılır."""
    if not http.is_public_url(url if "//" in url else f"https://{url}"):
        raise DomainError("Adres geçerli bir web adresi olmalı.", code="board_url_invalid")
    return detect.detect_ats(url if "//" in url else f"https://{url}")


def quick_company_match(company: Company) -> AtsMatch | None:
    """Şirketin kayıtlı adreslerinde bilinen bir ATS adresi var mı? Ağ isteği yapmaz."""
    return detect.detect_in_text(company.careers_url) or detect.detect_in_text(company.website)


def discover_company_match(company: Company) -> AtsMatch | None:
    """Şirketin kariyer sayfasını ve sitesini tarar. Ağ isteği yapar: yalnız arka plan görevinden çağrılır."""
    found: AtsMatch | None = None
    if company.careers_url and http.is_public_url(company.careers_url):
        found = detect.detect_ats(company.careers_url)
    if found is None and company.website and http.is_public_url(company.website):
        found = detect.discover_ats(company.website)
    return found


@dataclass(frozen=True, slots=True)
class CompanyAtsResult:
    match: AtsMatch | None
    board: AtsBoard | None
    board_created: bool
    #: Bulunan pano şirket kaydına yazıldı mı (bulunamadıysa yalnız denetim zamanı yazılır: False).
    stored_on_company: bool


def apply_company_match(user_id: int, company_id: int, match: AtsMatch | None) -> CompanyAtsResult:
    """Bulunan panoyu şirkete işler ve çekilebiliyorsa pano listesine ekler.

    Pano listesi ortaktır ve pano adı çekilen ortak ilanlara da yazılır; şirketin adı ise kullanıcının
    özel kaydıdır. Bu yüzden ad panoya taşınmaz: boş bırakılır, ilk başarılı çekimde kaynağın kendi
    verdiği adla dolar (`fetch_board`).
    """
    company = get_owned_or_404(Company, company_id, user_id)
    stored = bridge.set_company_ats(
        user_id, company.id, match.ats_type if match else None, match.slug if match else None
    )
    if match is None or not match.supported:
        return CompanyAtsResult(match, None, False, stored)
    board, created = add_board(user_id, match.ats_type, match.slug)
    return CompanyAtsResult(match, board, created, stored)

"""İlanlar iş kuralları: kaydetme/gizleme, özel ilanlar, kayıtlı aramalar, özet ve palet araması.

`job_requirements` imzası modüller arası sözleşmedir (docs/ARCHITECTURE.md bölüm 8).
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import timedelta
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError

from app.core import events, http
from app.core import notify as core_notify
from app.core import skills as skill_dictionary
from app.core.enums import (
    EmploymentType,
    JobStatus,
    SavedJobState,
    Seniority,
    TaskStatus,
    WorkplaceType,
    status_meta,
)
from app.core.errors import DomainError
from app.core.tenancy import get_owned_or_404, get_visible_or_404, owned, visible
from app.core.text import fold, normalize_company_name, normalize_ws
from app.core.timeutil import utcnow
from app.extensions import db
from app.integrations.job_sources import email_alerts, normalize, text_import, url_import
from app.integrations.job_sources.base import NormalizedJob
from app.models import Application, Company, Notification, TaskRun, User
from app.models.job import JobPosting, SavedJob, SavedSearch
from app.modules.jobs import ingest, matching, search

MAX_NOTE_CHARS = 4000
MAX_SEARCH_NAME = 120
MAX_SAVED_SEARCHES = 50
SIMILAR_LIMIT = 6
APPLICATION_LINK_LIMIT = 10
SUMMARY_NEW_HOURS = 24
#: Kopyalanan ilanın kaynağı; özgün kaynağın adı atıf satırında korunur.
CLONE_SOURCE = "clone"
PRIVATE_SOURCES: frozenset[str] = frozenset({text_import.SOURCE, url_import.SOURCE, CLONE_SOURCE})


# --- Yardımcılar ------------------------------------------------------------------------------------


#: Uç için site içi yol; istek dışında (görev, abone) da çalışır.
url_path = core_notify.site_path


def notify(
    user_id: int, kind: str, title: str, body: str = "", url: str | None = None
) -> Notification | None:
    """Kullanıcıya bildirim ekler (commit etmez). Kullanıcı ilan bildirimlerini susturduysa None döner."""
    return core_notify.notify(user_id, kind, title, body, url)


def active_task(user_id: int, kind: str) -> TaskRun | None:
    """Kullanıcının bu türde sırada ya da çalışan işi (aynı işin ikinci kopyası başlatılmaz)."""
    stmt = owned(TaskRun, user_id).where(
        TaskRun.kind == kind, TaskRun.status.in_((TaskStatus.QUEUED, TaskStatus.RUNNING))
    )
    return db.session.scalars(stmt.order_by(TaskRun.id.desc())).first()


def active_user_ids() -> list[int]:
    return list(db.session.scalars(select(User.id).where(User.is_active.is_(True)).order_by(User.id)))


# --- Sözleşme ---------------------------------------------------------------------------------------


def job_requirements(job: JobPosting) -> dict[str, Any]:
    """İlanın aradıkları: `{"skills": [kanonik beceri adları], "text": düz ilan metni}`.

    ATS denetimi, ön yazı ve mülakat modülleri ilan içeriğine yalnız bu işlevle ulaşır.
    """
    text = "\n".join(part for part in (job.title, job.company_name, job.description_text) if part)
    names = [str(name) for name in job.skills or [] if name]
    if not names:
        names = skill_dictionary.skill_names(text)
    return {"skills": names, "text": text}


# --- Okuma ------------------------------------------------------------------------------------------


def get_job(user_id: int, job_id: int) -> JobPosting:
    """Kullanıcının görebildiği ilan (ortak, kendi özel ilanı ya da yayınlanmış); değilse 404."""
    return get_visible_or_404(JobPosting, job_id, user_id)


def visible_job_ids(user_id: int) -> Any:
    """Kullanıcının görebildiği ilanların kimlikleri (alt sorgu)."""
    return visible(JobPosting, user_id).with_only_columns(JobPosting.id)


def saved_states(user_id: int, job_ids: Iterable[int]) -> dict[int, SavedJob]:
    """Sayfadaki ilanların kayıt durumları tek sorguda (satır başına sorgu atılmasın diye)."""
    ids = list(job_ids)
    if not ids:
        return {}
    rows = db.session.scalars(owned(SavedJob, user_id).where(SavedJob.job_id.in_(ids)))
    return {row.job_id: row for row in rows}


def saved_counts(user_id: int) -> dict[str, int]:
    """Duruma göre kayıt sayıları. Artık görünmeyen (yayından kaldırılan) ilanlar sayılmaz."""
    stmt = (
        select(SavedJob.state, func.count())
        .where(SavedJob.user_id == user_id, SavedJob.job_id.in_(visible_job_ids(user_id)))
        .group_by(SavedJob.state)
    )
    counts = {state.value: 0 for state in SavedJobState}
    counts.update({SavedJobState(state).value: int(total) for state, total in db.session.execute(stmt)})
    return counts


def duplicates_of(user_id: int, job: JobPosting) -> list[JobPosting]:
    """Aynı ilanın başka kaynaklardaki kopyaları (`dedupe_hash`)."""
    if not job.dedupe_hash:
        return []
    stmt = visible(JobPosting, user_id).where(
        JobPosting.dedupe_hash == job.dedupe_hash, JobPosting.id != job.id
    )
    return list(db.session.scalars(search.newest_first(stmt).limit(SIMILAR_LIMIT)))


def similar_jobs(user_id: int, job: JobPosting, exclude_ids: Iterable[int] = ()) -> list[JobPosting]:
    """Aynı kurumun diğer açık ilanları."""
    if not job.company_name_norm:
        return []
    skip = {job.id, *exclude_ids}
    stmt = visible(JobPosting, user_id).where(
        JobPosting.company_name_norm == job.company_name_norm,
        JobPosting.status == JobStatus.OPEN,
        JobPosting.id.not_in(skip),
        ~search.duplicate_exists(),
    )
    return list(db.session.scalars(search.newest_first(stmt).limit(SIMILAR_LIMIT)))


def applications_for(user_id: int, job_id: int, limit: int = APPLICATION_LINK_LIMIT) -> list[Application]:
    """Kullanıcının bu ilana bağlı başvuruları, en yenisi başta (ilan sayfasındaki bağlantılar için)."""
    stmt = owned(Application, user_id).where(Application.job_id == job_id).order_by(Application.id.desc())
    return list(db.session.scalars(stmt.limit(limit)))


def company_for(user_id: int, job: JobPosting) -> Company | None:
    """İlanın kurumu kullanıcının şirket listesinde varsa o kayıt (bağlantı için)."""
    if job.company_id is not None and job.owner_user_id == user_id:
        return db.session.scalars(owned(Company, user_id).where(Company.id == job.company_id)).first()
    if not job.company_name_norm:
        return None
    stmt = owned(Company, user_id).where(Company.name_norm == job.company_name_norm)
    return db.session.scalars(stmt.order_by(Company.id)).first()


# --- Kaydet / gizle ---------------------------------------------------------------------------------


def _saved_row(user_id: int, job_id: int) -> SavedJob | None:
    return db.session.scalars(owned(SavedJob, user_id).where(SavedJob.job_id == job_id)).first()


def _set_state(user_id: int, job: JobPosting, state: SavedJobState) -> tuple[SavedJob, bool]:
    """Kayıt durumunu ayarlar; durum değiştiyse True. "Başvuruldu" durumu geri alınmaz."""
    row = _saved_row(user_id, job.id)
    if row is None:
        row = SavedJob(user_id=user_id, job_id=job.id, state=state)
        db.session.add(row)
        return row, True
    if row.state == state or (row.state == SavedJobState.APPLIED and state == SavedJobState.SAVED):
        return row, False
    row.state = state
    return row, True


def _commit_saved[T](write: Callable[[], T]) -> T:
    """`write` ile hazırlanan kayıt satırını yazar.

    Aynı ilan için iki istek aynı anda gelirse (çift tıklama) ikisi de "kayıt yok" görüp satır ekler;
    ikincisi benzersiz `(user_id, job_id)` kısıtına takılır. O durumda işlem geri alınır ve `write`
    bir kez daha çalıştırılır: bu kez ilk isteğin satırını bulur ve onu günceller.
    """
    try:
        result = write()
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        result = write()
        db.session.commit()
    return result


def save_job(user_id: int, job_id: int) -> SavedJob:
    """İlanı kaydeder, o anki eşleşme özetini saklar ve `job_saved` olayını yayar."""
    job_id = get_job(user_id, job_id).id

    def write() -> tuple[SavedJob, bool]:
        job = get_job(user_id, job_id)
        row, changed = _set_state(user_id, job, SavedJobState.SAVED)
        if changed or not row.match:
            row.match = matching.match_job(job, matching.build_context(user_id)).to_dict()
        return row, changed

    row, changed = _commit_saved(write)
    if changed:
        events.emit(events.job_saved, user_id=user_id, job_id=job_id)
    return row


def hide_job(user_id: int, job_id: int) -> SavedJob:
    job_id = get_job(user_id, job_id).id
    row, _ = _commit_saved(lambda: _set_state(user_id, get_job(user_id, job_id), SavedJobState.HIDDEN))
    return row


def clear_state(user_id: int, job_id: int) -> bool:
    """Kaydı ya da gizlemeyi kaldırır; not da silinir. Kayıt yoksa False."""
    row = _saved_row(user_id, job_id)
    if row is None:
        return False
    db.session.delete(row)
    db.session.commit()
    return True


def set_note(user_id: int, job_id: int, note: str | None) -> SavedJob:
    """İlana özel not; ilan henüz kaydedilmediyse kaydedilir."""
    job_id = get_job(user_id, job_id).id

    def write() -> tuple[SavedJob, bool]:
        row = _saved_row(user_id, job_id)
        created = row is None
        if row is None:
            row = SavedJob(user_id=user_id, job_id=job_id, state=SavedJobState.SAVED)
            db.session.add(row)
        row.note = (note or "").strip()[:MAX_NOTE_CHARS]
        return row, created

    row, created = _commit_saved(write)
    if created:
        events.emit(events.job_saved, user_id=user_id, job_id=job_id)
    return row


def mark_applied(user_id: int, job_id: int) -> None:
    """Başvuru oluşturulan ilanı "başvuruldu" olarak işaretler (ilan görünür değilse sessizce geçer)."""

    def write() -> None:
        job = db.session.scalars(visible(JobPosting, user_id).where(JobPosting.id == job_id)).first()
        if job is not None:
            _set_state(user_id, job, SavedJobState.APPLIED)

    _commit_saved(write)


def on_application_created(_sender: Any, *, user_id: int, application_id: int, **_: Any) -> None:
    job_id = db.session.scalar(
        select(Application.job_id).where(Application.id == application_id, Application.user_id == user_id)
    )
    if job_id is not None:
        mark_applied(user_id, int(job_id))


# --- Özel ilanlar -----------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class JobInput:
    """Düzenleme formundan gelen alanlar."""

    title: str
    company_name: str = ""
    location: str = ""
    url: str | None = None
    workplace_type: str | None = None
    employment_type: str | None = None
    seniority: str | None = None
    description: str = ""


def _public_url(value: str | None) -> str | None:
    link = normalize.strip_tracking(value)
    if not (value or "").strip():
        return None
    if not link or not http.is_public_url(link):
        raise DomainError("İlan adresi geçerli bir web adresi olmalı.", code="job_url_invalid")
    return link[:1000]


def store_private_job(user_id: int, job: NormalizedJob) -> JobPosting:
    """Tek bir ilanı kullanıcının özel ilanı olarak yazar ve kaydı döner."""
    stats = ingest.upsert_jobs([job], owner_user_id=user_id)
    stmt = select(JobPosting).where(
        JobPosting.owner_user_id == user_id,
        JobPosting.source == normalize_ws(job.source)[:40],
        JobPosting.source_job_id == normalize_ws(job.source_job_id)[:200],
    )
    row = db.session.scalars(stmt).first()
    if row is None:
        raise DomainError(stats.errors[0] if stats.errors else "İlan kaydedilemedi.", code="job_not_stored")
    return row


def create_from_text(
    user_id: int,
    text: str,
    *,
    title: str | None = None,
    company: str | None = None,
    location: str | None = None,
    url: str | None = None,
) -> JobPosting:
    """Yapıştırılan ilan metninden özel ilan oluşturur."""
    job = text_import.job_from_text(
        text, url=_public_url(url), title=title, company=company, location=location
    )
    return store_private_job(user_id, job)


def create_from_url(user_id: int, url: str) -> JobPosting:
    """İlan sayfasını çekip özel ilan oluşturur. Ağ isteği yapar: yalnız arka plan görevinden çağrılır."""
    return store_private_job(user_id, url_import.import_from_url(url))


def _enum_or_none(enum_cls: Any, value: str | None) -> Any:
    try:
        return enum_cls(value) if value else None
    except ValueError:
        return None


def update_private_job(user_id: int, job_id: int, data: JobInput) -> JobPosting:
    """Kullanıcının kendi ilanını günceller; unvan, konum ve beceri alanları yeniden türetilir."""
    job = get_owned_or_404(JobPosting, job_id, user_id)
    title = normalize_ws(data.title)[:300]
    if not title:
        raise DomainError("İlanın unvanı boş olamaz.", code="job_title_empty")
    text = normalize.squeeze_lines(data.description)[: normalize.MAX_DESCRIPTION_CHARS]
    place = normalize.parse_location(normalize_ws(data.location)[:300])
    workplace = _enum_or_none(WorkplaceType, data.workplace_type) or WorkplaceType.UNKNOWN
    job.title, job.title_norm = title, normalize.normalize_title(title)[:300]
    job.company_name = normalize_ws(data.company_name)[:200]
    job.company_name_norm = normalize_company_name(job.company_name)[:200]
    job.location_raw = normalize_ws(data.location)[:300]
    job.country, job.city = place.country, place.city
    job.url = _public_url(data.url)
    job.workplace_type = workplace
    job.tr_eligible = normalize.tr_eligible(place.country, workplace.value, [job.location_raw])
    job.employment_type = _enum_or_none(EmploymentType, data.employment_type)
    job.seniority = _enum_or_none(Seniority, data.seniority)
    job.description_text = text
    job.description_html = normalize.text_to_html(text)
    job.skills = normalize.skill_names(title, text)
    job.dedupe_hash = normalize.dedupe_hash(job.company_name, title, job.city, workplace.value)
    company = company_for(user_id, job)
    job.company_id = company.id if company is not None else None
    db.session.commit()
    return job


def input_from_job(job: JobPosting) -> JobInput:
    return JobInput(
        title=job.title,
        company_name=job.company_name,
        location=job.location_raw,
        url=job.url,
        workplace_type=job.workplace_type.value if job.workplace_type else None,
        employment_type=job.employment_type.value if job.employment_type else None,
        seniority=job.seniority.value if job.seniority else None,
        description=job.description_text,
    )


def delete_counts(user_id: int, job_id: int) -> dict[str, int]:
    """Silme onayında gösterilecek sayılar (ilan yayınlandıysa başkalarının kayıtları da etkilenir)."""
    job = get_owned_or_404(JobPosting, job_id, user_id)
    others = db.session.scalar(
        select(func.count())
        .select_from(SavedJob)
        .where(SavedJob.job_id == job.id, SavedJob.user_id != user_id)
    )
    return {"other_savers": int(others or 0)}


def delete_private_job(user_id: int, job_id: int) -> None:
    """Kullanıcının kendi ilanını siler. Ortak katalog kaydı silinemez (sahibi yoktur -> 404)."""
    job = get_owned_or_404(JobPosting, job_id, user_id)
    db.session.delete(job)
    db.session.commit()


def clone_job(source: JobPosting, user_id: int) -> JobPosting:
    """Yayınlanmış özel ilanı kullanıcının alanına kopyalar; sahibin notu ve durumu taşınmaz. Commit etmez.

    Yinelenen kopyalamayı `community.service.clone` karşılar (var olan kopyayı döner); buraya ikinci kez
    yalnız bilerek istenen kopya (`force=True`) için gelinir. O durumda kopya, sahip başına benzersiz
    `(source, source_job_id)` çiftiyle çakışmasın diye ayrı bir kimlik alır.
    """
    parts = (source.source, source.source_job_id, str(source.id))
    job_id = normalize.stable_id(*parts)
    taken = db.session.scalar(
        select(func.count())
        .select_from(JobPosting)
        .where(
            JobPosting.owner_user_id == user_id,
            JobPosting.source == CLONE_SOURCE,
            JobPosting.source_job_id == job_id,
        )
    )
    if taken:
        job_id = normalize.stable_id(*parts, uuid.uuid4().hex)
    copy = JobPosting(
        owner_user_id=user_id,
        source=CLONE_SOURCE,
        source_job_id=job_id,
        attribution=source.attribution,
        raw={},
        **{name: getattr(source, name) for name in ingest.CONTENT_FIELDS if name != "attribution"},
    )
    db.session.add(copy)
    db.session.flush()
    return copy


def _meta_label(kind: str, value: Any) -> str:
    key = getattr(value, "value", value)
    if not key or key == "unknown":
        return ""
    return status_meta(kind, key).label


def job_preview(job: JobPosting) -> list[tuple[str, str]]:
    """Topluluk önizlemesi: kopyalamadan önce görülecek, paylaşılması güvenli alanlar (düz metin).

    Yalnız ilanın kendi içeriği verilir. Sahibinin notu, kayıt durumu, eşleşme özeti, bağladığı şirket
    kaydı ve başvuruları ilan satırında tutulmaz; buraya da girmez. HTML açıklama değil düz metni verilir.
    """
    return [
        ("Kurum", job.company_name or ""),
        ("Konum", job.location_raw or job.city or ""),
        ("Çalışma biçimi", _meta_label("workplace", job.workplace_type)),
        ("Kıdem", _meta_label("seniority", job.seniority)),
        ("Çalışma türü", _meta_label("employment_type", job.employment_type)),
        ("Aranan beceriler", ", ".join(str(name) for name in (job.skills or [])[:20])),
        ("İlan metni", job.description_text or ""),
        ("Kaynak", job.attribution or ""),
    ]


def search_preview(row: SavedSearch) -> list[tuple[str, str]]:
    """Topluluk önizlemesi: aramanın sorgusu ve süzgeçleri. Bildirim tercihi paylaşılmaz."""
    conditions = search.parse_params(search_args(row)).conditions
    return [
        ("Arama", row.query or ""),
        ("Süzgeçler", "  ".join(condition.token for condition in conditions)),
    ]


# --- Kayıtlı aramalar -------------------------------------------------------------------------------


def searches_query(user_id: int) -> Any:
    return owned(SavedSearch, user_id).order_by(SavedSearch.name, SavedSearch.id)


def list_searches(user_id: int, limit: int) -> list[SavedSearch]:
    """Liste sayfasındaki hazır süzgeç çipleri için en son kaydedilen aramalar."""
    stmt = owned(SavedSearch, user_id).order_by(SavedSearch.id.desc()).limit(limit)
    return list(db.session.scalars(stmt))


def get_search(user_id: int, search_id: int) -> SavedSearch:
    return get_owned_or_404(SavedSearch, search_id, user_id)


def _search_name(name: str | None) -> str:
    clean = normalize_ws(name)[:MAX_SEARCH_NAME]
    if not clean:
        raise DomainError("Aramaya bir ad verin.", code="search_name_empty")
    return clean


def _search_filters(args: Mapping[str, Any]) -> tuple[str, dict[str, str]]:
    """Yalnız anlaşılan süzgeçler saklanır; arama metni ve görsel süzgeçler ayrı tutulur."""
    params = search.parse_params(args)
    filters = dict(params.selected)
    if params.sort != "date":
        filters["sort"] = params.sort
    return params.q, filters


def create_search(
    user_id: int, name: str | None, args: Mapping[str, Any], notify: bool = False
) -> SavedSearch:
    total = db.session.scalar(
        select(func.count()).select_from(SavedSearch).where(SavedSearch.user_id == user_id)
    )
    if int(total or 0) >= MAX_SAVED_SEARCHES:
        raise DomainError(
            f"En çok {MAX_SAVED_SEARCHES} kayıtlı arama tutabilirsiniz. Kullanmadıklarınızı silin.",
            code="search_limit",
        )
    query, filters = _search_filters(args)
    if not query and not filters:
        raise DomainError("Kaydetmek için önce bir arama yazın ya da süzgeç seçin.", code="search_empty")
    row = SavedSearch(
        user_id=user_id,
        name=_search_name(name),
        query=query,
        filters=filters,
        notify=bool(notify),
        last_checked_at=utcnow(),
    )
    db.session.add(row)
    db.session.commit()
    return row


def update_search(
    user_id: int, search_id: int, *, name: str | None, query: str | None, notify: bool
) -> SavedSearch:
    row = get_search(user_id, search_id)
    row.name = _search_name(name)
    row.query, _ = _search_filters({"q": query or ""})
    if notify and not row.notify:
        # Bildirim yeni açıldıysa geçmiş ilanlar "yeni" sayılmasın.
        row.last_checked_at = utcnow()
    row.notify = bool(notify)
    db.session.commit()
    return row


def set_search_notify(user_id: int, search_id: int, notify: bool) -> SavedSearch:
    row = get_search(user_id, search_id)
    if notify and not row.notify:
        row.last_checked_at = utcnow()
    row.notify = bool(notify)
    db.session.commit()
    return row


def delete_search(user_id: int, search_id: int) -> None:
    db.session.delete(get_search(user_id, search_id))
    db.session.commit()


_FILTER_KEYS: frozenset[str] = frozenset({"sort", *search.FILTER_ARGS})


def _known_filters(filters: Mapping[str, Any] | None) -> dict[str, str]:
    return {
        str(key): str(value)[: search.MAX_QUERY_CHARS]
        for key, value in (filters or {}).items()
        if value and key in _FILTER_KEYS
    }


def search_args(row: SavedSearch) -> dict[str, str]:
    """Kayıtlı aramayı liste sayfasının sorgu parametrelerine çevirir.

    Yalnız bilinen süzgeç anahtarları geçer: sözlük `url_for` parametresi olur ve başkasının yayınladığı
    arama da buradan açılır.
    """
    args = _known_filters(row.filters)
    if row.query:
        args["q"] = row.query
    return args


def clone_search(source: SavedSearch, user_id: int) -> SavedSearch:
    """Yalnız sorgu ve süzgeçler kopyalanır; bildirim tercihi kopyaya taşınmaz. Commit etmez."""
    copy = SavedSearch(
        user_id=user_id,
        name=source.name,
        query=source.query,
        filters=_known_filters(source.filters),
        notify=False,
        last_checked_at=utcnow(),
    )
    db.session.add(copy)
    db.session.flush()
    return copy


def _new_match_query(row: SavedSearch, index_base: int = 0) -> tuple[Any, int]:
    """Aramaya son bakıştan beri uyan ilanların sorgusu ve kullandığı süzgeç sayısı."""
    params = search.parse_params(search_args(row))
    stmt = search.browse_query(row.user_id, params, index_base=index_base).where(
        JobPosting.owner_user_id.is_distinct_from(row.user_id)
    )
    since = row.last_checked_at or row.created_at
    if since is not None:
        stmt = stmt.where(JobPosting.first_seen_at > since)
    return stmt, len(params.conditions)


def new_match_count(row: SavedSearch) -> int:
    """Son bakıştan beri görülen, aramaya uyan ilan sayısı. Kullanıcının kendi eklediği ilanlar sayılmaz."""
    return search.count(_new_match_query(row)[0])


def new_match_counts(rows: Iterable[SavedSearch]) -> dict[int, int]:
    """Birden çok aramanın yeni ilan sayıları tek sorguda (liste sayfasında arama başına sorgu atılmaz)."""
    wanted = list(rows)
    columns = []
    base = 0
    for row in wanted:
        stmt, used = _new_match_query(row, base)
        base += used + 1
        counted = select(func.count()).select_from(stmt.order_by(None).subquery())
        columns.append(counted.scalar_subquery().label(f"search_{row.id}"))
    if not columns:
        return {}
    values = db.session.execute(select(*columns)).one()
    return {row.id: int(value or 0) for row, value in zip(wanted, values, strict=True)}


def notify_saved_searches() -> int:
    """Bildirimi açık aramalar için yeni ilan varsa bildirim üretir; üretilen bildirim sayısını döner.

    Her arama için sayaç bildirimle aynı işlemde ilerler: iş yinelense de aynı ilanlar ikinci kez bildirilmez.
    """
    stmt = (
        select(SavedSearch)
        .join(User, User.id == SavedSearch.user_id)
        .where(SavedSearch.notify.is_(True), User.is_active.is_(True))
        .order_by(SavedSearch.id)
    )
    created = 0
    for row in list(db.session.scalars(stmt)):
        now = utcnow()
        total = new_match_count(row)
        row.last_checked_at = now
        if total:
            notify(
                row.user_id,
                "jobs.saved_search",
                f"“{row.name}” aramasına uyan {total} yeni ilan var",
                url=url_path("jobs.search_open", id=row.id),
            )
            created += 1
        db.session.commit()
    return created


# --- Özet ve palet ----------------------------------------------------------------------------------

RECOMMENDED_MAX = 50


def recommended(user_id: int, limit: int = 5) -> list[tuple[JobPosting, matching.MatchResult]]:
    """Kullanıcının kariyer profiline ve temel CV'sine en uygun açık ilanlar: `(ilan, eşleşme)` çiftleri.

    "Size uygun" sayfasıyla aynı kuralı kullanır (gizlenenler ve dışlanan sözcükleri içerenler gelmez);
    pano gibi başka modüller önerilere yalnız bu işlevle ulaşır. Profilde hedef yoksa boş liste döner.
    Sıralama en yeni `matching.CANDIDATE_LIMIT` aday içinden yapılır.
    """
    ctx = matching.build_context(user_id)
    target = matching.target_condition(ctx)
    if target is None:
        return []
    stmt = search.browse_query(user_id, search.ListParams()).where(target)
    ranked = matching.rank_jobs(matching.candidates(stmt), ctx, drop_excluded=True)
    top = ranked[: max(0, min(int(limit), RECOMMENDED_MAX))]
    return [(job, matching.match_job(job, ctx)) for job, _ in top]


def summary(user_id: int) -> dict[str, Any]:
    """Pano için özet: kayıt sayıları, son 24 saatte hedeflere uyan yeni ilanlar ve kayıtlı arama sayısı.

    Ucuzdur (birkaç sayım sorgusu); eşleşme hesabı yapmaz.
    """
    counts = saved_counts(user_id)
    ctx = matching.build_context(user_id)
    target = matching.target_condition(ctx)
    since = utcnow() - timedelta(hours=SUMMARY_NEW_HOURS)
    fresh = search.browse_query(user_id, search.ListParams()).where(JobPosting.first_seen_at >= since)
    new_total = search.count(fresh)
    new_for_you = search.count(fresh.where(target)) if target is not None else 0
    searches = db.session.scalar(
        select(func.count()).select_from(SavedSearch).where(SavedSearch.user_id == user_id)
    )
    return {
        "saved": counts[SavedJobState.SAVED.value],
        "applied": counts[SavedJobState.APPLIED.value],
        "hidden": counts[SavedJobState.HIDDEN.value],
        "new_total": new_total,
        "new_for_you": new_for_you,
        "saved_searches": int(searches or 0),
        "profile_ready": ctx.has_targets,
    }


def search_jobs(user_id: int, query: str, limit: int) -> Sequence[JobPosting]:
    """Komut paleti: unvan ya da kurum adına göre, kullanıcının görebildiği açık ilanlar."""
    folded = fold(query)
    if len(folded) < 2:
        return []
    stmt = visible(JobPosting, user_id).where(
        JobPosting.status == JobStatus.OPEN,
        or_(
            JobPosting.title_norm.contains(folded, autoescape=True),
            JobPosting.company_name_norm.contains(folded, autoescape=True),
        ),
        ~search.hidden_exists(user_id),
    )
    return list(db.session.scalars(search.newest_first(stmt).limit(max(1, min(limit, 20)))))


# --- Kaynak adı ve atıf -----------------------------------------------------------------------------

_SOURCE_LABELS: dict[str, str] = {
    text_import.SOURCE: "Elle eklenen",
    url_import.SOURCE: "Adresten içe aktarılan",
    CLONE_SOURCE: "Topluluktan kopyalanan",
}


def source_label(name: str | None) -> str:
    """Kaynağın arayüzde görünen adı."""
    from app.integrations import job_sources

    provider = job_sources.get(name or "")
    if provider is not None:
        return provider.label
    if name in email_alerts.ALERT_SOURCES.values():
        return "E-posta uyarısı"
    return _SOURCE_LABELS.get(name or "", name or "Bilinmiyor")


def attribution_for(job: JobPosting) -> tuple[str, str | None] | None:
    """Kaynağın kullanım koşulu gereği gösterilecek atıf: (metin, bağlantı). Atıf istenmiyorsa None."""
    from app.integrations import job_sources

    provider = job_sources.get(job.source)
    text = job.attribution or getattr(provider, "attribution", None)
    if not text:
        return None
    return str(text), getattr(provider, "attribution_url", None) or None


def link_host(job: JobPosting) -> str:
    """İlan bağlantısının açacağı site adı (`www.` olmadan). Kullanıcı tıklamadan önce görsün diye
    gösterilir: e-posta uyarısından gelen bağlantı, bilinen bir siteye benzeyen başka bir adres olabilir."""
    try:
        host = urlsplit(job.apply_url or job.url or "").hostname or ""
    except ValueError:
        return ""
    return host.lower().removeprefix("www.")


def source_choices() -> list[tuple[str, str]]:
    """Süzgeç listesi için katalogda ilanı olabilen kaynaklar."""
    from app.integrations import job_sources

    choices = [(p.name, p.label) for p in job_sources.list_providers() if getattr(p, "storable", True)]
    return sorted(choices, key=lambda item: fold(item[1]))

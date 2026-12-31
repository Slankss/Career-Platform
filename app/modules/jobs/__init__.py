"""İlanlar: ortak ilan kataloğu, özel ilanlar, eşleşme, kayıtlı aramalar, kaynaklar ve beceri trendi."""

from __future__ import annotations

from flask import Blueprint, Flask, url_for

from app.core import events, nav
from app.core.nav import Command, NavEntry, NavLink, SearchResult, StatusItem

bp = Blueprint("jobs", __name__, url_prefix="/jobs", template_folder="templates")

NAV = NavEntry(
    key="jobs",
    label="İlanlar",
    icon="briefcase",
    endpoint="jobs.index",
    group="discover",
    order=10,
    mobile_tab=2,
    shortcut="g i",
    links=(
        NavLink("Tüm ilanlar", "jobs.index", icon="briefcase", match=("jobs.detail",)),
        NavLink("Size uygun", "jobs.recommended", icon="sparkles"),
        NavLink("Kaydedilenler", "jobs.saved", icon="bookmark"),
        NavLink("Kayıtlı aramalar", "jobs.searches", icon="search", match=("jobs.search_edit",)),
        NavLink("Eklediklerim", "jobs.mine", icon="file-plus", match=("jobs.new", "jobs.edit")),
        NavLink("Canlı arama", "jobs.live_index", icon="radar"),
        NavLink("Beceri boşluğu trendi", "jobs.trend", icon="trending-up", match=("jobs.trend_skill",)),
        NavLink("Şirket panoları", "jobs.boards", icon="building-2"),
        NavLink("Sayfa takibi", "jobs.watches_index", icon="eye", match=("jobs.watch_detail",)),
        NavLink("E-posta uyarıları", "jobs.alerts_index", icon="mail-search"),
        NavLink("Kaynaklar", "jobs.sources", icon="rss"),
    ),
)

COMMANDS = (
    Command(
        id="jobs.index",
        label="Git: İlanlar",
        endpoint="jobs.index",
        group="Git",
        icon="briefcase",
        shortcut="g i",
        keywords=("iş ilanları", "pozisyonlar", "ilan ara"),
    ),
    Command(
        id="jobs.recommended",
        label="Git: Size uygun ilanlar",
        endpoint="jobs.recommended",
        group="Git",
        icon="sparkles",
        keywords=("öneriler", "eşleşme", "uygun ilanlar"),
    ),
    Command(
        id="jobs.saved",
        label="Git: Kaydedilen ilanlar",
        endpoint="jobs.saved",
        group="Git",
        icon="bookmark",
    ),
    Command(
        id="jobs.searches",
        label="Git: Kayıtlı aramalar",
        endpoint="jobs.searches",
        group="Git",
        icon="search",
        keywords=("ilan bildirimi", "arama uyarısı"),
    ),
    Command(
        id="jobs.trend",
        label="Git: Beceri boşluğu trendi",
        endpoint="jobs.trend",
        group="Git",
        icon="trending-up",
        keywords=("eksik beceriler", "aranan beceriler", "talep"),
    ),
    Command(
        id="jobs.sources",
        label="Git: İlan kaynakları",
        endpoint="jobs.sources",
        group="Git",
        icon="rss",
        keywords=("şimdi çek", "kaynak durumu"),
    ),
    Command(
        id="jobs.new",
        label="İlan ekle",
        endpoint="jobs.new",
        group="Oluştur",
        icon="plus",
        keywords=("ilan yapıştır", "özel ilan", "adresten ekle"),
    ),
    Command(
        id="jobs.live",
        label="Canlı ilan araması yap",
        endpoint="jobs.live_index",
        group="Oluştur",
        icon="radar",
        keywords=("jooble", "adzuna", "careerjet", "internette ara"),
    ),
    Command(
        id="jobs.watches",
        label="Git: Sayfa takibi",
        endpoint="jobs.watches_index",
        group="Git",
        icon="eye",
        keywords=("kariyer sayfası takip", "yeni ilan bildirimi", "sayfa izleme", "banka"),
    ),
    Command(
        id="jobs.boards",
        label="Şirket panosu ekle",
        endpoint="jobs.boards",
        group="Oluştur",
        icon="building-2",
        keywords=("kariyer sayfası", "ats", "greenhouse", "lever"),
    ),
)


def search_entities(user_id: int, query: str, limit: int) -> list[SearchResult]:
    """Komut paleti: kullanıcının görebildiği açık ilanlar."""
    from app.modules.jobs import service

    return [
        SearchResult(
            label=job.title,
            url=url_for("jobs.detail", id=job.id),
            kind="İlan",
            icon="briefcase",
            detail=" · ".join(part for part in (job.company_name, job.city or job.location_raw) if part),
        )
        for job in service.search_jobs(user_id, query, limit)
    ]


def saved_status(user_id: int) -> StatusItem | None:
    """Durum çubuğu: kaydedilip henüz başvurulmamış ilan sayısı (tek dizinli sayım)."""
    from app.modules.jobs import service

    waiting = service.saved_counts(user_id)["saved"]
    if not waiting:
        return None
    return StatusItem(
        key="jobs.saved",
        label="Kaydedilen ilan",
        value=str(waiting),
        icon="bookmark",
        tone="syn-blue",
        url=url_for("jobs.saved"),
        title="Kaydettiğiniz, henüz başvurmadığınız ilanlar",
    )


def init_app(app: Flask) -> None:
    """Yayınlanabilir türleri (`job`, `saved_search`), palet aramasını, durum çubuğunu ve aboneyi kaydeder."""
    from app.models.job import JobPosting, SavedSearch
    from app.modules.community.registry import register_publishable
    from app.modules.jobs import service

    register_publishable(
        kind="job",
        model=JobPosting,
        label="İlan",
        label_plural="İlanlar",
        icon="briefcase",
        title_attr="title",
        summary_fn=lambda job: " · ".join(part for part in (job.company_name, job.location_raw) if part),
        detail_endpoint="jobs.detail",
        detail_arg="id",
        clone_fn=service.clone_job,
        preview_fn=service.job_preview,
    )
    register_publishable(
        kind="saved_search",
        model=SavedSearch,
        label="Kayıtlı arama",
        label_plural="Kayıtlı aramalar",
        icon="search",
        title_attr="name",
        summary_fn=lambda row: row.query or "",
        detail_endpoint="jobs.search_open",
        detail_arg="id",
        clone_fn=service.clone_search,
        preview_fn=service.search_preview,
    )
    nav.register_search_provider("jobs", search_entities, label="İlanlar", prefix="#", icon="briefcase")
    nav.register_status_provider("jobs.saved", saved_status, order=30)
    events.subscribe(events.application_created, service.on_application_created)


from app.modules.jobs import routes, routes_sources, routes_watches  # noqa: E402, F401

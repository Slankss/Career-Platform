"""İlanlar arka plan görevleri: kaynak çekimi, içe aktarma, canlı arama, uyarı taraması, trend hesabı.

Görevler yalnız servis çağırır; kullanıcı kimliği her zaman `ctx.user_id` ile açıkça verilir.
"""

from __future__ import annotations

from app.core.errors import DomainError
from app.core.tasks import TaskContext, periodic
from app.core.tenancy import get_owned_or_404
from app.models import Company
from app.modules.jobs import alerts, live, polling, service, trends, watches


def _user_id(ctx: TaskContext) -> int:
    if ctx.user_id is None:
        raise DomainError("Bu iş bir kullanıcı adına çalıştırılmalı.", code="task_no_user")
    return ctx.user_id


# --- Periyodik işler --------------------------------------------------------------------------------


@periodic(minutes=30)
def poll_sources() -> None:
    """Zamanı gelen kaynakları ve şirket panolarını çeker (her kaynak kendi aralığından sık çalışmaz)."""
    polling.poll_sources()


@periodic(minutes=60)
def notify_saved_searches() -> None:
    service.notify_saved_searches()


@periodic(minutes=60)
def scan_email_alerts() -> None:
    alerts.scan_all()


@periodic(minutes=10)
def check_page_watches() -> None:
    """Zamanı gelen sayfa takiplerini denetler (her takip kendi aralığından sık denetlenmez)."""
    watches.check_due()


@periodic(minutes=1440)
def refresh_skill_trends() -> None:
    trends.refresh_all()


# --- Kullanıcının başlattığı işler ------------------------------------------------------------------


def fetch_now(ctx: TaskContext, source: str | None = None, board_id: int | None = None) -> None:
    """ "Şimdi çek": tek kaynak, tek pano ya da zamanı gelen tüm kaynaklar. Çekim aralığına uyulur."""
    if board_id is not None:
        user_id = _user_id(ctx)
        # Uç zaten denetler; görev başka yoldan başlatılsa da yabancı pano çekilmez.
        polling.manageable_board(user_id, board_id, polling.is_admin(user_id))
        result = polling.fetch_board(board_id)
        polling.log_result(ctx.log, result.source or "Pano", result)
        results = [result]
    else:
        results = polling.poll_sources(only=source, log=ctx.log, is_cancelled=lambda: ctx.cancelled)
    done = [item for item in results if item.skipped is None]
    ctx.result["fetched"] = sum(item.fetched for item in done)
    ctx.result["created"] = sum(item.created for item in done)
    ctx.result["failed"] = sum(1 for item in done if not item.ok)
    ctx.log(
        f"Bitti: {len(done)} kaynak çekildi, {ctx.result['created']} yeni ilan, "
        f"{ctx.result['failed']} kaynak hata verdi.",
        "warn" if ctx.result["failed"] else "info",
    )


def import_url(ctx: TaskContext, url: str) -> None:
    """İlan sayfasını çekip kullanıcının özel ilanı olarak ekler."""
    ctx.log("İlan sayfası okunuyor.")
    job = service.create_from_url(_user_id(ctx), url)
    ctx.result["job_id"] = job.id
    ctx.log(f"İlan eklendi: {job.title}")


def live_search(
    ctx: TaskContext,
    keywords: str,
    location: str | None = None,
    country: str | None = None,
    remote_only: bool = False,
    sources: list[str] | None = None,
) -> None:
    result = live.run_search(
        _user_id(ctx),
        keywords=keywords,
        location=location,
        country=country,
        remote_only=remote_only,
        sources=sources or (),
        log=ctx.log,
        is_cancelled=lambda: ctx.cancelled,
    )
    ctx.result.update(result)
    ctx.log(f"Toplam {len(result['jobs'])} sonuç. Sonuçlar saklanmadı; istediğiniz ilanı kaydedebilirsiniz.")


def scan_alerts(ctx: TaskContext) -> None:
    result = alerts.scan(_user_id(ctx), log=ctx.log)
    ctx.result.update({"mails": result.mails, "found": result.found, "created": result.created})


def detect_company_ats(ctx: TaskContext, company_id: int) -> None:
    """Şirketin kariyer sayfasını ve sitesini tarayıp ATS panosunu arar."""
    user_id = _user_id(ctx)
    company = get_owned_or_404(Company, company_id, user_id)
    ctx.log(f"{company.name}: kariyer sayfası taranıyor.")
    outcome = polling.apply_company_match(user_id, company.id, polling.discover_company_match(company))
    ctx.result["found"] = outcome.match is not None
    if outcome.match is None:
        ctx.log("Bilinen bir başvuru sistemi bulunamadı.", "warn")
        return
    ctx.log(f"Bulundu: {outcome.match.ats_type} / {outcome.match.slug}")
    if outcome.board is None:
        ctx.log("Bu sistemin ilanları henüz çekilemiyor.", "warn")
        return
    ctx.result["board_id"] = outcome.board.id
    ctx.log("Pano listeye eklendi." if outcome.board_created else "Pano zaten listede.")


def detect_board(ctx: TaskContext, url: str, company_name: str | None = None) -> None:
    """Kariyer sayfası adresinden panoyu bulup listeye ekler."""
    ctx.log("Kariyer sayfası taranıyor.")
    match = polling.detect_board_url(url)
    if match is None:
        raise DomainError(
            "Bu sayfada bilinen bir başvuru sistemi bulunamadı. Pano adını ve türünü elle girebilirsiniz.",
            code="board_not_found",
        )
    board, created = polling.add_board_from_match(_user_id(ctx), match, company_name)
    ctx.result["board_id"] = board.id
    ctx.log(f"{match.ats_type} / {match.slug}: " + ("pano eklendi." if created else "pano zaten listede."))


def check_watch(ctx: TaskContext, watch_id: int) -> None:
    """ "Şimdi denetle": tek bir sayfa takibini hemen denetler."""
    result = watches.check_watch(_user_id(ctx), watch_id, log=ctx.log)
    ctx.result.update(
        {
            "ok": result.ok,
            "new": len(result.new_items),
            "baseline": result.baseline,
            "message": result.message,
        }
    )
    if not result.ok:
        raise DomainError(result.message, code="watch_check_failed")


def refresh_trend(ctx: TaskContext) -> None:
    total = trends.compute(_user_id(ctx))
    ctx.result["sample"] = total
    ctx.log(f"Hedeflerinize uyan {total} ilan incelendi.")

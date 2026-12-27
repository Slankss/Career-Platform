"""İlanlar uçları: kaynaklar, şirket panoları, ATS algılama, canlı arama, e-posta uyarıları ve trend."""

from __future__ import annotations

from flask import abort, flash, redirect, render_template, request, url_for
from flask_login import current_user
from werkzeug.wrappers import Response

from app.core.enums import TaskStatus
from app.core.errors import DomainError
from app.core.pagination import page_args, paginate
from app.core.tenancy import get_owned_or_404, to_id
from app.integrations import job_sources
from app.models import Company
from app.modules.jobs import alerts, bp, live, matching, polling, service, tasks, trends
from app.modules.jobs.forms import AlertSettingsForm, BoardForm, LiveSearchForm
from app.modules.jobs.viewkit import (
    PER_PAGE,
    View,
    already_running,
    back,
    finished_message,
    flash_domain_errors,
    kept_args,
    launch,
)
from app.web import admin_required, endpoint_exists

FETCH_KIND = "jobs.fetch"
DETECT_KIND = "jobs.detect_ats"
BOARD_KIND = "jobs.detect_board"
ALERT_KIND = "jobs.scan_alerts"
TREND_KIND = "jobs.refresh_trend"
TREND_PERIODS: dict[str, str] = {"week": "Haftalık", "month": "Aylık"}


def _is_admin() -> bool:
    return bool(current_user.is_admin)


# --- Kaynaklar --------------------------------------------------------------------------------------


@bp.get("/sources")
def sources() -> str:
    return render_template(
        "jobs/sources.html",
        views=polling.source_views(),
        interval_label=polling.interval_label,
        running=service.active_task(current_user.id, FETCH_KIND),
        can_manage_keys=_is_admin() and endpoint_exists("admin.job_sources"),
    )


@bp.post("/sources/fetch")
@flash_domain_errors("jobs.sources")
def sources_fetch() -> Response:
    """ "Şimdi çek": tek kaynak ya da zamanı gelen tüm kaynaklar; günlüğü iş sayfasında izlenir."""
    name = request.form.get("source") or None
    if name is not None and job_sources.get(name) is None:
        abort(404)
    running = already_running(FETCH_KIND, "Bir çekim işi zaten çalışıyor")
    if running is not None:
        return running
    provider = job_sources.get(name) if name else None
    title = f"İlan çekimi: {provider.label}" if provider is not None else "İlan çekimi"
    run = launch(FETCH_KIND, title, tasks.fetch_now, source=name)
    return redirect(url_for("jobs.task", run_id=run.id, next=url_for("jobs.sources")))


@bp.post("/sources/<name>/toggle")
@admin_required
@flash_domain_errors("jobs.sources")
def source_toggle(name: str) -> Response:
    """Kaynağı tüm kullanıcılar için açar ya da kapatır (yalnız yönetici)."""
    enabled = request.form.get("enabled") == "1"
    state = polling.set_source_enabled(name, enabled)
    flash(f"{service.source_label(state.source)} {'açıldı' if enabled else 'kapatıldı'}.", "success")
    return redirect(url_for("jobs.sources"))


# --- Şirket panoları --------------------------------------------------------------------------------


def _board_form() -> BoardForm:
    form = BoardForm()
    form.ats_type.choices = [("", "Adresten bul"), *polling.board_types()]
    return form


@bp.get("/boards")
def boards() -> str:
    q = request.args.get("q", "")
    kind = request.args.get("type", "")
    page = paginate(polling.boards_query(q, kind or None), default_per_page=PER_PAGE)
    return render_template(
        "jobs/boards.html",
        page=page,
        q=q,
        kind=kind,
        form=_board_form(),
        types=polling.board_types(),
        manageable=polling.manageable_ids(current_user.id, page.items, _is_admin()),
        providers={provider.name: provider for provider in polling.board_providers()},
    )


@bp.post("/boards")
@flash_domain_errors("jobs.boards")
def board_add() -> Response:
    form = _board_form()
    if not form.validate_on_submit():
        raise DomainError(form.first_error() or "Pano eklenemedi.", code="board_invalid")
    target, company_name = form.target.data, form.company_name.data
    match = polling.parse_board_input(target, form.ats_type.data or None)
    if match is not None:
        board, created = polling.add_board_from_match(current_user.id, match, company_name)
        flash(
            f"{board.ats_type} / {board.slug} panosu {'eklendi' if created else 'zaten listede'}.",
            "success" if created else "info",
        )
        return redirect(url_for("jobs.boards"))
    if not polling.looks_like_url(target):
        raise DomainError(
            "Pano bulunamadı. Kariyer sayfasının adresini yapıştırın ya da başvuru sistemini seçin.",
            code="board_not_found",
        )
    run = launch(BOARD_KIND, "Şirket panosunu bul", tasks.detect_board, url=target, company_name=company_name)
    return finished_message(run, "Pano bulundu ve listeye eklendi.", url_for("jobs.boards"))


@bp.post("/boards/<int:id>/toggle")
@flash_domain_errors("jobs.boards")
def board_toggle(id: int) -> Response:
    enabled = request.form.get("enabled") == "1"
    board = polling.set_board_enabled(current_user.id, id, enabled, _is_admin())
    flash(f"{board.slug} panosu {'açıldı' if enabled else 'duraklatıldı'}.", "success")
    return redirect(back(url_for("jobs.boards")))


@bp.post("/boards/<int:id>/delete")
@flash_domain_errors("jobs.boards")
def board_delete(id: int) -> Response:
    closed = polling.delete_board(current_user.id, id, _is_admin())
    flash(f"Pano kaldırıldı; bu panodan gelen {closed} açık ilan kapatıldı.", "success")
    return redirect(back(url_for("jobs.boards")))


@bp.post("/boards/<int:id>/fetch")
@flash_domain_errors("jobs.boards")
def board_fetch(id: int) -> Response:
    board = polling.manageable_board(current_user.id, id, _is_admin())
    running = already_running(FETCH_KIND, "Bir çekim işi zaten çalışıyor")
    if running is not None:
        return running
    run = launch(FETCH_KIND, f"Pano çekimi: {board.slug}", tasks.fetch_now, board_id=board.id)
    return redirect(url_for("jobs.task", run_id=run.id, next=url_for("jobs.boards")))


@bp.post("/detect-ats")
@flash_domain_errors("jobs.boards")
def detect_ats() -> Response:
    """Şirketin başvuru sistemini (ATS) bulur. Kayıtlı adres yeterliyse hemen, değilse arka planda tarar."""
    company_id = to_id(request.form.get("company_id"))
    if company_id is None:
        abort(404)
    company = get_owned_or_404(Company, company_id)
    target = back(url_for("companies.detail", id=company.id))
    quick = polling.quick_company_match(company)
    if quick is not None:
        outcome = polling.apply_company_match(current_user.id, company.id, quick)
        if outcome.board is None:
            flash(f"Başvuru sistemi bulundu ({quick.ats_type}), ancak ilanları henüz çekilemiyor.", "info")
        else:
            flash(
                f"Pano bulundu: {quick.ats_type} / {quick.slug}. İlanları sıradaki çekimde gelecek.",
                "success",
            )
        return redirect(target)
    if not (company.careers_url or company.website):
        raise DomainError(
            "Pano aramak için önce şirketin web sitesini ya da kariyer sayfasını girin.", code="ats_no_url"
        )
    run = launch(
        DETECT_KIND, f"ATS panosunu bul: {company.name}", tasks.detect_company_ats, company_id=company.id
    )
    if run.status == TaskStatus.DONE and not run.result.get("found"):
        flash("Bilinen bir başvuru sistemi bulunamadı.", "warning")
        return redirect(target)
    if run.status == TaskStatus.DONE and not run.result.get("board_id"):
        flash("Başvuru sistemi bulundu, ancak ilanları henüz çekilemiyor.", "info")
        return redirect(target)
    return finished_message(run, "Pano bulundu. İlanları sıradaki çekimde gelecek.", target)


# --- Canlı arama ------------------------------------------------------------------------------------


def _live_form(sources_ready: list[live.LiveSource]) -> LiveSearchForm:
    form = LiveSearchForm()
    form.sources.choices = [(s.provider.name, s.provider.label) for s in sources_ready]
    return form


@bp.get("/live")
def live_index() -> View:
    """Canlı arama formu ve (varsa) seçili aramanın sonuçları."""
    user_id = current_user.id
    available = live.live_sources()
    ready = [source for source in available if source.ready]
    form = _live_form(ready)
    run_id = to_id(request.args.get("run"))
    run = live.get_run(user_id, run_id) if run_id is not None else None
    results = live.run_results(run) if run is not None else []
    if run is not None:
        query = (run.result or {}).get("query") or {}
        form.keywords.data = query.get("keywords", "")
        form.location.data = query.get("location", "")
    return render_template(
        "jobs/live.html",
        form=form,
        available=available,
        ready=ready,
        run=run,
        results=results,
        stored=live.stored_keys(user_id, results),
        errors=(run.result or {}).get("errors", []) if run is not None else [],
        source_label=service.source_label,
    )


@bp.post("/live")
@flash_domain_errors("jobs.live_index")
def live_search() -> Response:
    user_id = current_user.id
    form = _live_form([source for source in live.live_sources() if source.ready])
    if not form.validate_on_submit():
        raise DomainError(form.first_error() or "Arama başlatılamadı.", code="live_invalid")
    running = already_running(live.TASK_KIND, "Bir canlı arama zaten sürüyor")
    if running is not None:
        return running
    try:
        live.check_cooldown(user_id)
    except DomainError as exc:
        # Bekleme süresi bir hata sayfası değil, formun üstünde kısa bir uyarıdır (çift tıklamada da).
        flash(exc.message, "warning")
        return redirect(url_for("jobs.live_index"))
    run = launch(
        live.TASK_KIND,
        f"Canlı arama: {form.keywords.data}",
        tasks.live_search,
        keywords=form.keywords.data,
        location=form.location.data or None,
        country=form.country.data or None,
        remote_only=bool(form.remote_only.data),
        sources=list(form.sources.data or []),
    )
    if run.status == TaskStatus.FAILED:
        flash(run.error or "Arama tamamlanamadı.", "danger")
    return redirect(url_for("jobs.live_index", run=run.id))


@bp.post("/live/<int:run_id>/save")
@flash_domain_errors("jobs.live_index")
def live_save(run_id: int) -> Response:
    """Sonuçlardan tek bir ilanı kullanıcının özel ilanı olarak saklar."""
    raw = request.form.get("index", "")
    if not (raw.isascii() and raw.isdigit() and len(raw) <= 4):
        abort(404)
    job = live.save_result(current_user.id, run_id, int(raw))
    flash(f"“{job.title}” kaydedildi.", "success")
    return redirect(url_for("jobs.live_index", run=run_id))


# --- E-posta uyarıları ------------------------------------------------------------------------------


def _alert_form(settings: alerts.AlertSettings) -> AlertSettingsForm:
    form = AlertSettingsForm()
    accounts = alerts.mail_accounts(current_user.id)
    form.mail_account_id.choices = [
        ("", "Hesap seçin"),
        *((account.id, f"{account.label or account.email} ({account.email})") for account in accounts),
    ]
    if request.method == "GET":
        form.enabled.data = settings.enabled
        form.mail_account_id.data = settings.mail_account_id
        form.senders.data = "\n".join(settings.senders)
    return form


@bp.route("/alerts", methods=["GET", "POST"])
def alerts_index() -> View:
    user_id = current_user.id
    settings = alerts.get_settings(user_id)
    form = _alert_form(settings)
    if form.validate_on_submit():
        try:
            alerts.save_settings(
                user_id,
                enabled=bool(form.enabled.data),
                mail_account_id=form.mail_account_id.data,
                senders=form.sender_list(),
            )
        except DomainError as exc:
            form.mail_account_id.errors = [*form.mail_account_id.errors, exc.message]
        else:
            flash("Uyarı ayarları kaydedildi.", "success")
            return redirect(url_for("jobs.alerts_index"))
    status = 400 if form.is_submitted() else 200
    return (
        render_template(
            "jobs/alerts.html",
            form=form,
            settings=settings,
            has_accounts=len(form.mail_account_id.choices) > 1,
            running=service.active_task(user_id, ALERT_KIND),
        ),
        status,
    )


@bp.post("/alerts/scan")
@flash_domain_errors("jobs.alerts_index")
def alerts_scan() -> Response:
    if not alerts.get_settings(current_user.id).enabled:
        raise DomainError("E-posta uyarıları kapalı. Önce ayarlardan açın.", code="alerts_disabled")
    running = already_running(ALERT_KIND, "Posta kutusu zaten taranıyor")
    if running is not None:
        return running
    run = launch(ALERT_KIND, "E-posta uyarılarını tara", tasks.scan_alerts)
    created = int(run.result.get("created", 0)) if run.status == TaskStatus.DONE else 0
    return finished_message(run, f"Tarama bitti: {created} yeni ilan eklendi.", url_for("jobs.alerts_index"))


# --- Beceri boşluğu trendi --------------------------------------------------------------------------


@bp.get("/trends")
def trend() -> str:
    user_id = current_user.id
    period = request.args.get("period", "week")
    period = period if period in TREND_PERIODS else "week"
    view = trends.load(user_id, period)
    return render_template(
        "jobs/trends.html",
        view=view,
        period=period,
        periods=TREND_PERIODS,
        series=list(trends.series_rows(view)),
        small_sample=trends.SMALL_SAMPLE,
        weeks=trends.WEEKS,
        running=service.active_task(user_id, TREND_KIND),
        profile_ready=matching.build_context(user_id).has_targets,
    )


@bp.post("/trends/refresh")
@flash_domain_errors("jobs.trend")
def trend_refresh() -> Response:
    running = already_running(TREND_KIND, "Trend zaten hesaplanıyor")
    if running is not None:
        return running
    run = launch(TREND_KIND, "Beceri boşluğu trendini hesapla", tasks.refresh_trend)
    sample = int(run.result.get("sample", 0)) if run.status == TaskStatus.DONE else 0
    return finished_message(run, f"Trend güncellendi: {sample} ilan incelendi.", url_for("jobs.trend"))


@bp.get("/trends/skill")
def trend_skill() -> str:
    """Bir becerinin dökümü: trend kapsamında o beceriyi isteyen ilanlar."""
    user_id = current_user.id
    skill = (request.args.get("skill") or "").strip()[:120]
    if not skill:
        abort(404)
    page_number, per_page = page_args(default_per_page=PER_PAGE)
    page = trends.skill_jobs(user_id, skill, page_number, per_page, kept_args())
    return render_template(
        "jobs/trend_skill.html",
        skill=skill,
        page=page,
        weeks=trends.WEEKS,
        states=service.saved_states(user_id, [job.id for job in page.items]),
        matches={},
        source_label=service.source_label,
    )

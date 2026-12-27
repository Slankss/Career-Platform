"""İlanlar uçları: liste, öneriler, kaydedilenler, ilan sayfası, özel ilanlar ve kayıtlı aramalar."""

from __future__ import annotations

import dataclasses
from typing import Any

from flask import flash, redirect, render_template, request, url_for
from flask_login import current_user
from markupsafe import Markup
from werkzeug.wrappers import Response

from app.core.enums import SavedJobState, TaskStatus
from app.core.errors import DomainError
from app.core.pagination import Page, paginate
from app.core.tenancy import get_owned_or_404, get_visible_or_404, is_owner, to_id
from app.integrations.job_sources import normalize, url_import
from app.models import Company
from app.models.job import JobPosting, SavedSearch
from app.modules.jobs import bp, bridge, matching, search, service, tasks
from app.modules.jobs.forms import JobEditForm, JobTextForm, JobUrlForm, NoteForm, SavedSearchForm
from app.modules.jobs.viewkit import (
    PER_PAGE,
    View,
    back,
    finished_message,
    flash_domain_errors,
    launch,
    owned_run,
    page_of,
    render_task,
)

IMPORT_KIND = "jobs.import_url"
SAVED_TABS: dict[str, SavedJobState | None] = {
    "saved": None,
    "applied": SavedJobState.APPLIED,
    "hidden": SavedJobState.HIDDEN,
}
QUICK_SEARCHES = 8


# --- Yardımcılar ------------------------------------------------------------------------------------


def _int_arg(name: str) -> int | None:
    return to_id(request.args.get(name))


def _company_filter() -> Company | None:
    """`?company_id=`: yalnız kullanıcının kendi şirketi süzgeç olabilir (başkasınınki 404)."""
    company_id = _int_arg("company_id")
    return get_owned_or_404(Company, company_id) if company_id is not None else None


def _opened_search() -> SavedSearch | None:
    search_id = _int_arg("search_id")
    return get_visible_or_404(SavedSearch, search_id) if search_id is not None else None


def _ranked_page(
    stmt: Any, ctx: matching.UserContext, *, drop_excluded: bool = False
) -> tuple[Page, dict, bool]:
    """Uygunluğa göre sıralı sayfa, eşleşme sözlüğü ve aday havuzunun sınıra takılıp takılmadığı."""
    pool = matching.candidates(stmt)
    ranked = matching.rank_jobs(pool, ctx, drop_excluded=drop_excluded)
    page = page_of(ranked)
    page.items = [job for job, _ in page.items]
    matches = {job.id: matching.match_job(job, ctx) for job in page.items}
    return page, matches, len(pool) >= matching.CANDIDATE_LIMIT


def _list_context(page: Page, matches: dict[int, matching.MatchResult] | None = None) -> dict[str, Any]:
    user_id = current_user.id
    return {
        "page": page,
        "states": service.saved_states(user_id, [job.id for job in page.items]),
        "matches": matches or {},
        "source_label": service.source_label,
    }


def _job_text_form() -> JobTextForm:
    return JobTextForm(prefix="text")


def _job_url_form() -> JobUrlForm:
    return JobUrlForm(prefix="url")


# --- Liste ------------------------------------------------------------------------------------------


@bp.get("/")
def index() -> str:
    user_id = current_user.id
    params = search.parse_params(request.args)
    company = _company_filter()
    opened = _opened_search()
    stmt = search.browse_query(user_id, params, company)
    matches: dict[int, matching.MatchResult] = {}
    pool_limited = False
    if params.sort == "match":
        page, matches, pool_limited = _ranked_page(stmt, matching.build_context(user_id))
    else:
        page = paginate(search.newest_first(stmt), default_per_page=PER_PAGE)
    return render_template(
        "jobs/index.html",
        params=params,
        company=company,
        opened_search=opened,
        pool_limited=pool_limited,
        pool_size=matching.CANDIDATE_LIMIT,
        sources=service.source_choices(),
        day_choices=search.DAY_CHOICES,
        sorts=search.SORTS,
        syntax_hint=search.SYNTAX_HINT,
        quick_searches=service.list_searches(user_id, QUICK_SEARCHES),
        save_form=SavedSearchForm(),
        **_list_context(page, matches),
    )


@bp.get("/recommended")
def recommended() -> str:
    """ "Size uygun": kariyer profiline ve temel CV'ye göre sıralanmış açık ilanlar."""
    user_id = current_user.id
    ctx = matching.build_context(user_id)
    target = matching.target_condition(ctx)
    if target is None:
        return render_template("jobs/recommended.html", ctx=ctx, page=None)
    stmt = search.browse_query(user_id, search.ListParams()).where(target)
    page, matches, pool_limited = _ranked_page(stmt, ctx, drop_excluded=True)
    return render_template(
        "jobs/recommended.html",
        ctx=ctx,
        pool_limited=pool_limited,
        pool_size=matching.CANDIDATE_LIMIT,
        **_list_context(page, matches),
    )


@bp.get("/saved")
def saved() -> str:
    user_id = current_user.id
    tab = request.args.get("state", "saved")
    tab = tab if tab in SAVED_TABS else "saved"
    params = search.parse_params({"q": request.args.get("q", "")})
    stmt = search.saved_query(user_id, params, SAVED_TABS[tab])
    page = paginate(search.newest_first(stmt), default_per_page=PER_PAGE)
    return render_template(
        "jobs/saved.html", tab=tab, params=params, counts=service.saved_counts(user_id), **_list_context(page)
    )


@bp.get("/mine")
def mine() -> str:
    """Kullanıcının kendi eklediği (yapıştırdığı, içe aktardığı, uyarıdan gelen) özel ilanlar."""
    params = search.parse_params({"q": request.args.get("q", "")})
    stmt = search.mine_query(current_user.id, params)
    page = paginate(search.newest_first(stmt), default_per_page=PER_PAGE)
    return render_template("jobs/mine.html", params=params, **_list_context(page))


# --- İlan sayfası -----------------------------------------------------------------------------------


@bp.get("/<int:id>")
def detail(id: int) -> str:
    user_id = current_user.id
    job = service.get_job(user_id, id)
    saved_row = service.saved_states(user_id, [job.id]).get(job.id)
    ctx = matching.build_context(user_id)
    duplicates = service.duplicates_of(user_id, job)
    return render_template(
        "jobs/detail.html",
        job=job,
        saved=saved_row,
        is_mine=is_owner(job, user_id),
        ctx=ctx,
        match=matching.match_job(job, ctx),
        duplicates=duplicates,
        similar=service.similar_jobs(user_id, job, [item.id for item in duplicates]),
        company=service.company_for(user_id, job),
        applications=service.applications_for(user_id, job.id),
        tailor_resume_id=bridge.default_resume_id(user_id),
        attribution=service.attribution_for(job),
        link_host=service.link_host(job),
        # Saklanan HTML içe alınırken temizlenir; çizimden önce bir kez daha süzülür (eski satırlar için).
        description=Markup(normalize.clean_html(job.description_html)),  # noqa: S704
        delete_counts=service.delete_counts(user_id, job.id) if is_owner(job, user_id) else {},
        note_form=NoteForm(note=saved_row.note if saved_row else ""),
        source_label=service.source_label,
    )


@bp.post("/<int:id>/save")
@flash_domain_errors()
def save(id: int) -> Response:
    service.save_job(current_user.id, id)
    flash("İlan kaydedildi.", "success")
    return redirect(back(url_for("jobs.detail", id=id)))


@bp.post("/<int:id>/hide")
@flash_domain_errors()
def hide(id: int) -> Response:
    service.hide_job(current_user.id, id)
    flash("İlan gizlendi. Kaydedilenler bölümündeki “Gizlenenler” sekmesinden geri alabilirsiniz.", "info")
    return redirect(back(url_for("jobs.index")))


@bp.post("/<int:id>/clear")
@flash_domain_errors()
def clear(id: int) -> Response:
    """Kaydı ya da gizlemeyi kaldırır."""
    service.get_job(current_user.id, id)
    if service.clear_state(current_user.id, id):
        flash("İlan listenizden çıkarıldı.", "info")
    return redirect(back(url_for("jobs.detail", id=id)))


@bp.post("/<int:id>/note")
@flash_domain_errors()
def note(id: int) -> Response:
    service.get_job(current_user.id, id)
    form = NoteForm()
    if not form.validate_on_submit():
        raise DomainError(form.first_error() or "Not kaydedilemedi.", code="note_invalid")
    service.set_note(current_user.id, id, form.note.data)
    flash("Not kaydedildi.", "success")
    return redirect(url_for("jobs.detail", id=id))


# --- Özel ilanlar -----------------------------------------------------------------------------------


@bp.route("/new", methods=["GET", "POST"])
def new() -> View:
    """İlan ekle: metni yapıştır. (Adresten ekleme ayrı uçtadır: `jobs.new_url`.)"""
    form, url_form = _job_text_form(), _job_url_form()
    if request.method == "GET":
        form.url.data = request.args.get("url", "")
    if form.validate_on_submit():
        try:
            job = service.create_from_text(
                current_user.id,
                form.text.data,
                title=form.title.data,
                company=form.company.data,
                location=form.location.data,
                url=form.url.data,
            )
        except DomainError as exc:
            form.text.errors = [*form.text.errors, exc.message]
        else:
            flash("İlan eklendi. Yalnız siz görürsünüz.", "success")
            return redirect(url_for("jobs.detail", id=job.id))
    status = 400 if form.is_submitted() else 200
    return render_template("jobs/new.html", form=form, url_form=url_form, tab="text"), status


@bp.post("/new/url")
def new_url() -> View:
    """Adresten ekle: sayfa arka planda okunur. Otomatik okunamayan sitelerde yapıştırmaya yönlendirir."""
    form, url_form = _job_text_form(), _job_url_form()
    if not url_form.validate_on_submit():
        return render_template("jobs/new.html", form=form, url_form=url_form, tab="url"), 400
    url = url_form.url.data
    if url_import.is_blocked(url):
        flash(
            "Bu site sayfalarının otomatik okunmasına izin vermiyor. İlan metnini kopyalayıp yapıştırın.",
            "warning",
        )
        return redirect(url_for("jobs.new", url=url))
    run = launch(IMPORT_KIND, "İlanı adresten ekle", tasks.import_url, url=url)
    if run.status == TaskStatus.DONE and run.result.get("job_id"):
        flash("İlan eklendi. Yalnız siz görürsünüz.", "success")
        return redirect(url_for("jobs.detail", id=run.result["job_id"]))
    return finished_message(run, "İlan eklendi.", url_for("jobs.mine"), url_for("jobs.new", url=url))


@bp.get("/tasks/<int:run_id>")
def task(run_id: int) -> str:
    """İlanlar modülünün başlattığı bir işin günlüğü ve bitince gidilecek yer."""
    run = owned_run(run_id)
    target = back(url_for("jobs.index"))
    if run.kind == IMPORT_KIND and run.result.get("job_id"):
        target = url_for("jobs.detail", id=run.result["job_id"])
    return render_task(run, target)


@bp.route("/<int:id>/edit", methods=["GET", "POST"])
def edit(id: int) -> View:
    job = get_owned_or_404(JobPosting, id)
    current = dataclasses.asdict(service.input_from_job(job))
    form = JobEditForm(data=current) if request.method == "GET" else JobEditForm()
    if form.validate_on_submit():
        try:
            service.update_private_job(current_user.id, job.id, form.to_input())
        except DomainError as exc:
            form.url.errors = [*form.url.errors, exc.message]
        else:
            flash("İlan güncellendi.", "success")
            return redirect(url_for("jobs.detail", id=job.id))
    status = 400 if form.is_submitted() else 200
    return render_template("jobs/edit.html", form=form, job=job), status


@bp.post("/<int:id>/delete")
@flash_domain_errors()
def delete(id: int) -> Response:
    service.delete_private_job(current_user.id, id)
    flash("İlan silindi.", "success")
    return redirect(url_for("jobs.mine"))


# --- Kayıtlı aramalar -------------------------------------------------------------------------------


@bp.get("/searches")
def searches() -> str:
    page = paginate(service.searches_query(current_user.id), default_per_page=PER_PAGE)
    return render_template(
        "jobs/searches.html",
        page=page,
        new_counts=service.new_match_counts(row for row in page.items if row.notify),
        tokens={row.id: search.parse_params(service.search_args(row)).conditions for row in page.items},
    )


@bp.post("/searches")
@flash_domain_errors()
def search_create() -> Response:
    """Liste sayfasındaki geçerli aramayı kaydeder (sorgu ve süzgeçler gizli alanlarla gelir)."""
    form = SavedSearchForm()
    if not form.validate_on_submit():
        raise DomainError(form.first_error() or "Arama kaydedilemedi.", code="search_invalid")
    args = {key: request.form.get(key, "") for key in ("q", "sort", *search.FILTER_ARGS)}
    row = service.create_search(current_user.id, form.name.data, args, bool(form.notify.data))
    flash(f"“{row.name}” araması kaydedildi.", "success")
    return redirect(url_for("jobs.searches"))


@bp.get("/searches/<int:id>")
def search_open(id: int) -> Response:
    """Kayıtlı aramayı liste sayfasında açar (kendi araması ya da yayınlanmış arama)."""
    row = get_visible_or_404(SavedSearch, id)
    return redirect(url_for("jobs.index", search_id=row.id, **service.search_args(row)))


@bp.route("/searches/<int:id>/edit", methods=["GET", "POST"])
def search_edit(id: int) -> View:
    row = service.get_search(current_user.id, id)
    form = SavedSearchForm(obj=row) if request.method == "GET" else SavedSearchForm()
    if form.validate_on_submit():
        try:
            service.update_search(
                current_user.id,
                row.id,
                name=form.name.data,
                query=form.query.data,
                notify=bool(form.notify.data),
            )
        except DomainError as exc:
            form.name.errors = [*form.name.errors, exc.message]
        else:
            flash("Arama güncellendi.", "success")
            return redirect(url_for("jobs.searches"))
    status = 400 if form.is_submitted() else 200
    return render_template("jobs/search_form.html", form=form, row=row), status


@bp.post("/searches/<int:id>/notify")
@flash_domain_errors("jobs.searches")
def search_notify(id: int) -> Response:
    enabled = request.form.get("notify") == "1"
    service.set_search_notify(current_user.id, id, enabled)
    flash("Bildirim açıldı." if enabled else "Bildirim kapatıldı.", "success")
    return redirect(url_for("jobs.searches"))


@bp.post("/searches/<int:id>/delete")
@flash_domain_errors("jobs.searches")
def search_delete(id: int) -> Response:
    service.delete_search(current_user.id, id)
    flash("Kayıtlı arama silindi.", "success")
    return redirect(url_for("jobs.searches"))

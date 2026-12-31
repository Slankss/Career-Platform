"""İlanlar uçları: sayfa takibi (kariyer sayfalarını aralıklarla denetleme ve yeni ilan bildirimi)."""

from __future__ import annotations

from flask import flash, redirect, render_template, request, url_for
from flask_login import current_user
from werkzeug.wrappers import Response

from app.core.enums import TaskStatus
from app.core.errors import DomainError
from app.core.pagination import paginate
from app.modules.jobs import bp, tasks, watches
from app.modules.jobs.forms import WatchForm
from app.modules.jobs.viewkit import PER_PAGE, View, back, flash_domain_errors, launch

CHECK_KIND = "jobs.check_watch"


def _first_check(watch_id: int, name: str) -> Response:
    """Takibi hemen bir kez denetler; okunamayan sayfa kullanıcıya eklerken söylenir."""
    run = launch(CHECK_KIND, f"Sayfa denetimi: {name}", tasks.check_watch, watch_id=watch_id)
    target = url_for("jobs.watch_detail", id=watch_id)
    if run.status == TaskStatus.DONE:
        flash(str(run.result.get("message") or "Sayfa denetlendi."), "success")
        return redirect(target)
    if run.status == TaskStatus.FAILED:
        flash(run.error or "Sayfa denetlenemedi.", "warning")
        return redirect(target)
    return redirect(url_for("jobs.task", run_id=run.id, next=target))


@bp.get("/watches")
def watches_index() -> str:
    page = paginate(watches.watches_query(current_user.id), default_per_page=PER_PAGE)
    return render_template(
        "jobs/watches.html",
        page=page,
        form=WatchForm(),
        new_counts=watches.new_counts(current_user.id, [watch.id for watch in page.items]),
        interval_label=watches.interval_label,
        has_mail_account=watches.email_account(current_user.id) is not None,
        limit=watches.MAX_WATCHES_PER_USER,
    )


@bp.post("/watches")
@flash_domain_errors("jobs.watches_index")
def watch_add() -> Response:
    form = WatchForm()
    if not form.validate_on_submit():
        raise DomainError(form.first_error() or "Takip eklenemedi.", code="watch_invalid")
    watch = watches.create_watch(current_user.id, form.to_input())
    return _first_check(watch.id, watch.name)


@bp.route("/watches/<int:id>", methods=["GET", "POST"])
def watch_detail(id: int) -> View:
    watch = watches.get_watch(current_user.id, id)
    form = WatchForm(obj=watch) if request.method == "GET" else WatchForm()
    if form.validate_on_submit():
        try:
            url_changed = form.to_input().url.strip() != watch.url
            watch = watches.update_watch(current_user.id, watch.id, form.to_input())
        except DomainError as exc:
            form.url.errors = [*form.url.errors, exc.message]
        else:
            if url_changed and watch.baseline_at is None:
                return _first_check(watch.id, watch.name)
            flash("Takip güncellendi.", "success")
            return redirect(url_for("jobs.watch_detail", id=watch.id))
    page = paginate(watches.new_items_query(current_user.id, watch.id), default_per_page=PER_PAGE)
    status = 400 if form.is_submitted() else 200
    return (
        render_template(
            "jobs/watch.html",
            watch=watch,
            form=form,
            page=page,
            interval_label=watches.interval_label,
            has_mail_account=watches.email_account(current_user.id) is not None,
        ),
        status,
    )


@bp.post("/watches/<int:id>/check")
@flash_domain_errors("jobs.watches_index")
def watch_check(id: int) -> Response:
    watch = watches.get_watch(current_user.id, id)
    return _first_check(watch.id, watch.name)


@bp.post("/watches/<int:id>/toggle")
@flash_domain_errors("jobs.watches_index")
def watch_toggle(id: int) -> Response:
    enabled = request.form.get("enabled") == "1"
    watch = watches.set_enabled(current_user.id, id, enabled)
    flash(f"“{watch.name}” takibi {'sürdürülüyor' if enabled else 'duraklatıldı'}.", "success")
    return redirect(back(url_for("jobs.watches_index")))


@bp.post("/watches/<int:id>/delete")
@flash_domain_errors("jobs.watches_index")
def watch_delete(id: int) -> Response:
    name = watches.delete_watch(current_user.id, id)
    flash(f"“{name}” takibi kaldırıldı.", "success")
    return redirect(url_for("jobs.watches_index"))

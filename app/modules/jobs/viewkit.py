"""İlanlar uçlarının ortak yardımcıları: hata bildirimi, geri dönüş adresi, bellekte sayfalama, iş sayfası."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

from flask import abort, flash, redirect, render_template, request, url_for
from flask_login import current_user
from werkzeug.wrappers import Response

from app.core.enums import TaskStatus
from app.core.pagination import Page, page_args
from app.core.tasks import start_task
from app.core.tenancy import get_owned_or_404
from app.models import TaskRun
from app.modules.jobs import service
from app.web import flashes_domain_errors, safe_next_url

View = Response | str | tuple[str, int]
PER_PAGE = 25

# Veritabanı tamsayısına sığmayan yol kimlikleri çekirdekte 404 olur (`app.web.BoundedIntegerConverter`);
# sorgu ve form alanından gelen kimlikler `core.tenancy.to_id` ile okunur.


def back(default: str) -> str:
    return safe_next_url(request.form.get("next") or request.args.get("next"), default=default)


def flash_domain_errors(default_endpoint: str = "jobs.index") -> Callable[[Callable[..., Any]], Any]:
    """Form dışı POST uçlarında kural hatasını bildirim olarak gösterir ve forma geri döner.

    Çekirdekteki `app.web.flashes_domain_errors` bezeyicisinin, dönülecek sayfa bilinmediğinde
    (Referer ve `next` yok) `default_endpoint`e giden kısaltmasıdır. 403/404/429 ve HTMX/JSON
    isteklerinde hata olduğu gibi yükselir: başkasının kaydı 404 kalır.
    """
    return flashes_domain_errors(default_endpoint)


def kept_args(*drop: str) -> dict[str, Any]:
    """Sayfa bağlantılarında korunacak sorgu parametreleri."""
    skip = {"page", *drop}
    kept: dict[str, Any] = {}
    for key in request.args:
        if key in skip:
            continue
        values = request.args.getlist(key)
        kept[key] = values if len(values) > 1 else values[0]
    return kept


def page_of[T](items: Sequence[T]) -> Page[T]:
    """Bellekteki sıralı listeyi sayfalar (uygunluk sıralaması gibi SQL'de yapılamayan sıralar için)."""
    page, per_page = page_args(default_per_page=PER_PAGE)
    last_page = max(1, -(-len(items) // per_page))
    page = min(page, last_page)
    chunk = list(items[(page - 1) * per_page : page * per_page])
    return Page(items=chunk, page=page, per_page=per_page, total=len(items), args=kept_args())


def already_running(kind: str, message: str, endpoint: str = "jobs.task") -> Response | None:
    """Aynı türde iş sürüyorsa yenisi başlatılmaz; kullanıcı süren işe yönlendirilir."""
    run = service.active_task(current_user.id, kind)
    if run is None:
        return None
    flash(f"{message}; bitince yeniden başlatabilirsiniz.", "warning")
    return redirect(url_for(endpoint, run_id=run.id))


def launch(kind: str, title: str, fn: Callable[..., Any], **params: Any) -> TaskRun:
    return start_task(current_user.id, kind, title, fn, **params)


def finished_message(run: TaskRun, success: str, target: str, failure_target: str | None = None) -> Response:
    """İş çağrı dönmeden bittiyse (immediate kip) sonucu bildirir; sürüyorsa iş sayfasına yollar."""
    if run.status == TaskStatus.DONE:
        flash(success, "success")
        return redirect(target)
    if run.status == TaskStatus.FAILED:
        flash(run.error or "İş tamamlanamadı.", "danger")
        return redirect(failure_target or target)
    return redirect(url_for("jobs.task", run_id=run.id, next=target))


def owned_run(run_id: int, prefix: str = "jobs.") -> TaskRun:
    """Kullanıcının ilanlar modülüne ait işi; başkasının işi ya da başka modülün işi 404."""
    run = get_owned_or_404(TaskRun, run_id)
    if not run.kind.startswith(prefix):
        abort(404)
    return run


def render_task(run: TaskRun, next_url: str) -> str:
    return render_template("jobs/task.html", run=run, next_url=next_url)

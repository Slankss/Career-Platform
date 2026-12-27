"""Sistem uçları."""

from __future__ import annotations

from flask import abort, jsonify, redirect, render_template, request, url_for
from flask_login import current_user
from werkzeug.wrappers import Response

from app.core import nav, tasks
from app.core.pagination import paginate
from app.core.tenancy import get_owned_or_404
from app.models.system import TaskRun
from app.modules.system import bp, service
from app.modules.system import styleguide as styleguide_data
from app.web import developer_pages_visible, is_htmx, nav_url, public, safe_next_url, wants_json


@bp.get("/healthz")
@public
def healthz() -> tuple[Response, int]:
    """Yük dengeleyici ve Docker sağlık denetimi. Ayrıntı sızdırmaz."""
    ok = service.database_ok()
    return jsonify({"status": "ok" if ok else "error"}), 200 if ok else 503


@bp.get("/system/tasks", endpoint="tasks")
def tasks_list() -> str:
    page = paginate(service.user_task_runs_query(current_user.id), default_per_page=25)
    return render_template("system/tasks.html", page=page)


@bp.get("/system/tasks/<int:run_id>")
def task_detail(run_id: int) -> str:
    run = get_owned_or_404(TaskRun, run_id)
    return render_template("system/task_detail.html", run=run)


@bp.get("/system/tasks/<int:run_id>/log")
def task_log(run_id: int) -> str:
    """HTMX yoklaması için günlük parçası; iş bitince parça kendini yenilemeyi bırakır."""
    run = get_owned_or_404(TaskRun, run_id)
    return render_template("system/_task_log.html", run=run)


@bp.post("/system/tasks/<int:run_id>/cancel")
def task_cancel(run_id: int) -> Response | str:
    run = get_owned_or_404(TaskRun, run_id)
    tasks.request_cancel(run.id, current_user.id)
    if is_htmx():
        return render_template("system/_task_log.html", run=run)
    if wants_json():
        return jsonify({"ok": True, "status": str(run.status), "cancel_requested": run.cancel_requested})
    return redirect(url_for("system.task_detail", run_id=run.id))


@bp.get("/system/search")
def search() -> Response:
    """Komut paleti: `{mode, query, commands: [...], results: [...]}`."""
    mode, query = service.parse_query(request.args.get("q"))
    commands: list[dict] = []
    results: list[dict] = []
    if mode in ("all", "commands", "help"):
        commands = service.search_commands(
            query, is_admin=bool(current_user.is_admin), url_for_command=nav_url
        )
    if mode == "all":
        results = service.search_entities(current_user.id, query)
    elif mode not in ("commands", "help"):
        results = service.search_entities(current_user.id, query, prefix=mode)
    return jsonify(
        {
            "mode": mode,
            "query": query,
            "commands": commands,
            "results": results,
            "prefixes": sorted(nav.search_prefixes() | {">", "?"}),
        }
    )


@bp.get("/system/status")
def status() -> str:
    """Durum çubuğu parçası: modül sağlayıcıları + kullanıcının çalışan işleri."""
    return render_template(
        "system/_status.html",
        items=service.status_items(current_user.id),
        runs=tasks.active_runs(current_user.id),
    )


@bp.post("/system/prefs")
def set_pref() -> Response | tuple[str, int]:
    """Görünüm tercihini kaydeder: form alanları `key` (theme | density | shortcuts) ve `value`."""
    payload = request.get_json(silent=True) if request.is_json else request.form
    payload = payload or {}
    key = str(payload.get("key") or "")
    value = str(payload.get("value") or "")
    service.set_view_preference(current_user, key, value)
    if wants_json():
        return jsonify({"ok": True, "key": key, "value": value})
    if is_htmx():
        return "", 204
    return redirect(safe_next_url(request.form.get("next")))


@bp.get("/system/styleguide")
def styleguide() -> str:
    """Canlı bileşen kılavuzu: `components/ui.html` makrolarının tamamı örnek içerikle (`?tab=`).

    Geliştirici sayfasıdır: canlıda yalnız yönetici görür, başkası için uç yoktur (menü bağlantısının koşulu).
    """
    if not developer_pages_visible():
        abort(404)
    return render_template("system/styleguide.html", **styleguide_data.samples(current_user.id))

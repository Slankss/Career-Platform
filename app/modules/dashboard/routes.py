"""Pano uçları: genel bakış, HTMX kutuları, bildirim merkezi, etkinlik günlüğü, öneriler."""

from __future__ import annotations

from flask import flash, redirect, render_template, request, url_for
from flask_login import current_user
from werkzeug.wrappers import Response

from app.core.pagination import paginate
from app.modules.dashboard import bp, service, suggestions
from app.web import is_htmx, safe_next_url

NOTIFICATIONS_PER_PAGE = 30
ACTIVITY_PER_PAGE = 50
#: Genel bakışta HTMX ile sonradan yüklenen kutular, gösterim sırasıyla.
WIDGET_ORDER = ("pipeline", "jobs", "outreach", "interviews", "skill_gap", "activity")


@bp.get("/")
def index() -> str:
    user_id = current_user.id
    return render_template(
        "dashboard/index.html",
        onboarding=service.onboarding(user_id),
        today=service.today(user_id, current_user.timezone),
        suggestions=suggestions.evaluate(user_id),
        dismissed_count=len(suggestions.dismissed(user_id)),
        widgets=[(name, service.WIDGETS[name][0]) for name in WIDGET_ORDER],
    )


@bp.get("/widgets/<name>")
def widget(name: str) -> str:
    """Tek kutu. HTMX parçası olarak yüklenir; doğrudan açılırsa aynı parça tam sayfada gösterilir."""
    data = service.widget(current_user.id, name, current_user.timezone)
    template = "dashboard/_widget.html" if is_htmx() else "dashboard/widget_page.html"
    return render_template(template, w=data)


# --- Başlangıç adımları ve öneriler -----------------------------------------------------------------


@bp.post("/onboarding/hide")
def onboarding_hide() -> Response:
    service.set_onboarding_hidden(current_user.id, True)
    flash("Başlangıç adımları gizlendi.", "info")
    return redirect(url_for("dashboard.index"))


@bp.post("/onboarding/show")
def onboarding_show() -> Response:
    service.set_onboarding_hidden(current_user.id, False)
    return redirect(url_for("dashboard.index"))


@bp.post("/suggestions/<key>/dismiss")
def suggestion_dismiss(key: str) -> Response:
    suggestions.dismiss(current_user.id, key)
    flash(f"Öneri {suggestions.SNOOZE_DAYS} gün gizlendi.", "info")
    return redirect(url_for("dashboard.index"))


@bp.post("/suggestions/restore")
def suggestions_restore() -> Response:
    count = suggestions.restore_all(current_user.id)
    flash(f"{count} öneri yeniden gösteriliyor." if count else "Gizlenen öneri yoktu.", "info")
    return redirect(url_for("dashboard.index"))


# --- Bildirim merkezi -------------------------------------------------------------------------------


@bp.get("/notifications")
def notifications() -> str:
    user_id = current_user.id
    unread_only = request.args.get("filter") == "unread"
    page = paginate(
        service.notifications_query(user_id, unread_only=unread_only),
        default_per_page=NOTIFICATIONS_PER_PAGE,
    )
    return render_template(
        "dashboard/notifications.html",
        page=page,
        unread_only=unread_only,
        counts=service.notification_counts(user_id),
    )


@bp.post("/notifications/<int:id>/read")
def notification_read(id: int) -> Response:
    """Okundu işaretler; `open=1` ise bildirimin gösterdiği sayfaya (yalnız site içi yol) gider."""
    row = service.mark_notification_read(current_user.id, id)
    back = url_for("dashboard.notifications")
    if request.values.get("open") == "1":
        return redirect(safe_next_url(row.url, back))
    return redirect(safe_next_url(request.values.get("next"), back))


@bp.post("/notifications/read-all")
def notifications_read_all() -> Response:
    count = service.mark_all_notifications_read(current_user.id)
    flash(f"{count} bildirim okundu olarak işaretlendi." if count else "Okunmamış bildirim yoktu.", "success")
    return redirect(url_for("dashboard.notifications"))


# --- Etkinlik günlüğü -------------------------------------------------------------------------------


@bp.get("/activity")
def activity() -> str:
    page = paginate(
        service.activity_query(current_user.id), default_per_page=ACTIVITY_PER_PAGE, scalars=False
    )
    return render_template("dashboard/activity.html", page=page, lines=service.present_activity(page.items))

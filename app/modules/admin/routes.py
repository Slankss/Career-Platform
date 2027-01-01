"""Yönetim uçları. Blueprint'in `before_request` kapısı yönetici olmayan herkesi geri çevirir."""

from __future__ import annotations

from flask import flash, redirect, render_template, request, url_for
from flask_login import current_user
from werkzeug.wrappers import Response

from app.core.pagination import paginate
from app.modules.admin import bp, service
from app.modules.admin.forms import InviteForm
from app.web import safe_next_url


def _back(default_endpoint: str) -> Response:
    return redirect(safe_next_url(request.values.get("next"), default=url_for(default_endpoint)))


def _flag(name: str) -> bool:
    # Açılır menü öğeleri gövdesiz POST gönderir; değer adres sorgusunda da gelebilir.
    return request.values.get(name) == "1"


# --- Kullanıcılar -----------------------------------------------------------------------------------


@bp.get("/")
def index() -> str:
    query = service.clean_query(request.args.get("q"))
    page = paginate(service.users_query(query), default_per_page=25)
    return render_template(
        "admin/index.html",
        page=page,
        q=query,
        counts=service.user_counts(),
    )


@bp.post("/users/<int:id>/active")
def user_active(id: int) -> Response:
    active = _flag("value")
    user = service.set_active(current_user.id, id, active)
    flash(f"{user.email} hesabı {'açıldı' if active else 'kapatıldı'}.", "success")
    return _back("admin.index")


@bp.post("/users/<int:id>/admin")
def user_admin(id: int) -> Response:
    grant = _flag("value")
    user = service.set_admin(current_user.id, id, grant)
    flash(f"{user.email} {'artık yönetici' if grant else 'için yönetici yetkisi kaldırıldı'}.", "success")
    return _back("admin.index")


@bp.post("/users/<int:id>/sessions")
def user_sessions(id: int) -> Response:
    user = service.end_sessions(current_user.id, id)
    flash(f"{user.email} hesabının açık oturumları kapatıldı.", "success")
    return _back("admin.index")


@bp.post("/users/<int:id>/unlock")
def user_unlock(id: int) -> Response:
    user = service.unlock_account(current_user.id, id)
    flash(f"{user.email} hesabının kilidi kaldırıldı.", "success")
    return _back("admin.index")


@bp.post("/users/<int:id>/mfa-reset")
def user_mfa_reset(id: int) -> Response:
    user = service.reset_mfa(current_user.id, id)
    flash(f"{user.email} için iki adımlı doğrulama sıfırlandı. Sonraki girişinde yeniden kuracak.", "success")
    return _back("admin.index")


@bp.post("/users/<int:id>/ai")
def user_ai(id: int) -> Response:
    allowed = _flag("value")
    user = service.set_ai_terminal(current_user.id, id, allowed)
    outcome = "artık sunucudaki Claude oturumunu kullanabilir" if allowed else "için terminal izni kaldırıldı"
    flash(f"{user.email} {outcome}.", "success")
    return _back("admin.index")


@bp.post("/users/<int:id>/reset-link")
def user_reset_link(id: int) -> str:
    """Parola sıfırlama bağlantısını bir kez gösterir; yönetici bağlantıyı kullanıcıya kendisi iletir."""
    user = service.get_user(id)
    token = service.issue_password_reset(current_user.id, id)
    link = url_for(service.RESET_ENDPOINT, token=token, _external=True)
    return render_template(
        "admin/reset_link.html", user=user, link=link, hours=service.RESET_TOKEN_MAX_AGE // 3600
    )


# --- Davetler ---------------------------------------------------------------------------------------


@bp.route("/invites", methods=["GET", "POST"])
def invites() -> Response | tuple[str, int] | str:
    form = InviteForm()
    if form.validate_on_submit():
        invite = service.create_invite(current_user.id, email=form.email.data, days=form.days.data)
        flash("Davet oluşturuldu. Bağlantıyı kopyalayıp davet ettiğiniz kişiye iletin.", "success")
        return redirect(url_for("admin.invites", created=invite.id))
    page = paginate(service.invites_query(), default_per_page=25)
    created = request.args.get("created", type=int)
    return render_template(
        "admin/invites.html",
        form=form,
        page=page,
        rows=service.invite_rows(page.items),
        counts=service.invite_counts(),
        created=created,
    ), (400 if form.is_submitted() else 200)


@bp.post("/invites/<int:id>/revoke")
def invite_revoke(id: int) -> Response:
    service.revoke_invite(current_user.id, id)
    flash("Davet iptal edildi.", "success")
    return redirect(url_for("admin.invites"))


# --- İlan kaynakları --------------------------------------------------------------------------------


@bp.get("/job-sources")
def job_sources() -> str:
    return render_template(
        "admin/job_sources.html", keys=service.source_keys(), states=service.source_states()
    )


@bp.post("/job-sources/<name>/key")
def job_source_key(name: str) -> Response:
    values = {key[len("field-") :]: value for key, value in request.form.items() if key.startswith("field-")}
    service.save_source_key(current_user.id, name, values)
    flash("Anahtar kaydedildi.", "success")
    return redirect(url_for("admin.job_sources"))


@bp.post("/job-sources/<name>/key/delete")
def job_source_key_delete(name: str) -> Response:
    removed = service.delete_source_key(current_user.id, name)
    flash("Anahtar silindi." if removed else "Kayıtlı anahtar yoktu.", "success" if removed else "info")
    return redirect(url_for("admin.job_sources"))


# --- Salt-okunur genel bakışlar ---------------------------------------------------------------------


@bp.get("/settings")
def settings() -> str:
    return render_template(
        "admin/settings.html",
        rows=service.system_overview(),
        user_counts=service.user_counts(),
        invite_counts=service.invite_counts(),
    )


@bp.get("/tasks")
def tasks() -> str:
    status = request.args.get("status") or None
    page = paginate(service.task_runs_query(status), default_per_page=50, scalars=False)
    return render_template(
        "admin/tasks.html",
        page=page,
        status=status or "",
        counts=service.task_counts(),
        kind_label=service.task_kind_label,
    )


@bp.get("/audit")
def audit() -> str:
    action = service.clean_query(request.args.get("q"))
    email = service.clean_query(request.args.get("user"))
    page = paginate(service.audit_query(action, email), default_per_page=50, scalars=False)
    return render_template("admin/audit.html", page=page, q=action, user_q=email)

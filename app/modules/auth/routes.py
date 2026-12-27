"""Giriş, çıkış ve kayıt uçları."""

from __future__ import annotations

from flask import current_app, flash, redirect, render_template, request, session, url_for
from flask_login import current_user, login_user, logout_user
from werkzeug.wrappers import Response

from app.core import audit
from app.core.errors import DomainError
from app.extensions import db
from app.models.user import User
from app.modules.auth import bp, service
from app.modules.auth.forms import LoginForm, RegisterForm, ResetPasswordForm
from app.web import safe_next_url


def _start_session(user: User) -> None:
    """Oturumu sıfırdan kurar: giriş öncesi oturum verisi (ve CSRF belirteci) yeni oturuma taşınmaz."""
    session.clear()
    login_user(user)
    session.permanent = True


@bp.route("/login", methods=["GET", "POST"])
def login() -> Response | tuple[str, int] | tuple[str, int, dict[str, str]] | str:
    next_raw = request.values.get("next")
    if current_user.is_authenticated:
        return redirect(safe_next_url(next_raw))

    form = LoginForm()
    if request.method == "GET":
        form.next.data = next_raw or ""
    error: str | None = None
    status = 200
    headers: dict[str, str] = {}
    if form.validate_on_submit():
        try:
            user = service.authenticate(form.email.data, form.password.data, request.remote_addr)
        except service.LoginThrottled as exc:
            error, status = exc.message, 429
            headers["Retry-After"] = str(exc.retry_after)
        except service.InvalidCredentials as exc:
            error, status = exc.message, 401
        else:
            _start_session(user)
            return redirect(safe_next_url(form.next.data))
    elif form.is_submitted():
        status = 400
    form.password.data = ""
    return render_template("auth/login.html", form=form, error=error), status, headers


@bp.route("/logout", methods=["POST"])
def logout() -> Response:
    if current_user.is_authenticated:
        # Oturum imzalı bir istemci çerezidir; nonce dönmezse çıkıştan önce kopyalanan çerez geçerli kalır.
        # Sonuç olarak çıkış, kullanıcının tüm cihazlarındaki oturumları kapatır.
        current_user.rotate_session_nonce()
        audit.record("auth.logout", user_id=current_user.id, ip=request.remote_addr, commit=True)
        logout_user()
    session.clear()
    return redirect(url_for("auth.login"))


@bp.route("/register", methods=["GET", "POST"])
@bp.route("/register/<token>", methods=["GET", "POST"])
def register(token: str | None = None) -> Response | tuple[str, int] | tuple[str, int, dict[str, str]]:
    if current_user.is_authenticated:
        return redirect(url_for("dashboard.index"))

    mode = current_app.config["REGISTRATION_MODE"]
    invite = service.get_usable_invite(token)
    if not service.registration_open(mode, invite):
        if mode == "invite":
            reason = "invite_invalid" if token else "invite_required"
        else:
            reason = "closed"
        status = 404 if reason == "invite_invalid" else 403
        return render_template("auth/register_closed.html", reason=reason), status

    form = RegisterForm()
    if request.method == "GET" and invite is not None and invite.email:
        form.email.data = invite.email
    error: str | None = None
    status = 200
    headers: dict[str, str] = {}
    if form.validate_on_submit():
        try:
            user = service.register(
                mode,
                email=form.email.data,
                password=form.password.data,
                display_name=form.display_name.data,
                invite_token=token,
                ip=request.remote_addr,
            )
        except service.ActionThrottled as exc:
            db.session.rollback()
            error, status = exc.message, 429
            headers["Retry-After"] = str(exc.retry_after)
        except DomainError as exc:
            db.session.rollback()
            error, status = exc.message, 400
        else:
            _start_session(user)
            return redirect(url_for("dashboard.index"))
    elif form.is_submitted():
        status = 400
    form.password.data = ""
    form.password_confirm.data = ""
    page = render_template("auth/register.html", form=form, error=error, token=token, invite=invite)
    return page, status, headers


@bp.route("/reset/<token>", methods=["GET", "POST"])
def reset_password(token: str) -> Response | tuple[str, int, dict[str, str]]:
    """Yöneticinin ürettiği tek kullanımlık bağlantıyla yeni parola belirleme (girişsiz erişilir)."""
    ip = request.remote_addr
    try:
        account = service.check_password_reset(token, ip)
    except service.ActionThrottled as exc:
        page = render_template("auth/reset_invalid.html", message=exc.message, throttled=True)
        return page, 429, {"Retry-After": str(exc.retry_after)}
    except DomainError as exc:
        return render_template("auth/reset_invalid.html", message=exc.message, throttled=False), 404, {}

    form = ResetPasswordForm()
    error: str | None = None
    status = 200
    if form.validate_on_submit():
        try:
            service.reset_password(token, form.password.data, ip)
        except service.ActionThrottled as exc:
            db.session.rollback()
            page = render_template("auth/reset_invalid.html", message=exc.message, throttled=True)
            return page, 429, {"Retry-After": str(exc.retry_after)}
        except DomainError as exc:
            db.session.rollback()
            if exc.status_code == 404:
                page = render_template("auth/reset_invalid.html", message=exc.message, throttled=False)
                return page, 404, {}
            error, status = exc.message, 400
        else:
            # Parola değişince kullanıcının tüm oturumları kapanır; bu tarayıcıdaki oturum da temizlenir.
            if current_user.is_authenticated and current_user.id == account.id:
                logout_user()
                session.clear()
            flash("Parolanız değişti. Yeni parolanızla giriş yapın.", "success")
            return redirect(url_for("auth.login"))
    elif form.is_submitted():
        status = 400
    form.password.data = ""
    form.password_confirm.data = ""
    page = render_template("auth/reset.html", form=form, error=error, token=token, account=account)
    return page, status, {}

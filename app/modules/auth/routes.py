"""Giriş, çıkış ve kayıt uçları."""

from __future__ import annotations

from flask import current_app, flash, redirect, render_template, request, session, url_for
from flask_login import current_user, login_user, logout_user
from werkzeug.wrappers import Response

from app.core import audit
from app.core.errors import DomainError
from app.core.timeutil import utcnow
from app.extensions import db
from app.models.user import User
from app.modules.auth import bp, service
from app.modules.auth.forms import LoginForm, MfaCodeForm, RegisterForm, ResetPasswordForm
from app.security import crypto, mfa
from app.web import safe_next_url


def _start_session(user: User) -> None:
    """Oturumu sıfırdan kurar: giriş öncesi oturum verisi (ve CSRF belirteci) yeni oturuma taşınmaz."""
    session.clear()
    login_user(user)
    session.permanent = True


#: Parola adımı geçildi, kod adımı bekleniyor: bu sürede kullanıcı henüz giriş yapmış sayılmaz.
MFA_SESSION_KEY = "mfa_pending"
MFA_PENDING_SECONDS = 600
MAX_NEXT_LENGTH = 512
_SETUP_SECRET_PURPOSE = "mfa-setup"  # noqa: S105 - şifreleme amacı etiketi, parola değil


def _pend(user: User, next_url: str | None) -> None:
    session.clear()
    session[MFA_SESSION_KEY] = {
        "u": user.id,
        "n": user.session_nonce,
        "t": int(utcnow().timestamp()),
        # Oturum çerezde durur (yaklaşık 4 KB sınır); aşırı uzun dönüş adresi çerezi düşürtmesin.
        "next": next_url if next_url and len(next_url) <= MAX_NEXT_LENGTH else "",
    }


def _pending() -> tuple[User, dict[str, object]] | None:
    """Parola adımını geçmiş, kod adımını bekleyen kullanıcı; süre dolduysa ya da hesap değiştiyse None."""
    data = session.get(MFA_SESSION_KEY)
    if not isinstance(data, dict) or not isinstance(data.get("u"), int):
        return None
    age = utcnow().timestamp() - float(data.get("t") or 0)
    user = db.session.get(User, data["u"])
    if (
        not 0 <= age <= MFA_PENDING_SECONDS
        or user is None
        or not user.is_active
        or user.session_nonce != data.get("n")
    ):
        session.pop(MFA_SESSION_KEY, None)
        return None
    return user, data


def _after_password(user: User, next_url: str | None, *, record: bool = True) -> Response:
    """Parola doğrulandıktan sonraki adım: kod sorulur, kurulum istenir ya da oturum açılır."""
    if user.mfa_enabled:
        _pend(user, next_url)
        return redirect(url_for("auth.mfa_verify"))
    if current_app.config["MFA_REQUIRED"]:
        _pend(user, next_url)
        return redirect(url_for("auth.mfa_setup"))
    if record:
        service.finish_login(user, request.remote_addr)
    _start_session(user)
    return redirect(safe_next_url(next_url))


def _expired() -> Response:
    flash("Giriş adımının süresi doldu. Yeniden giriş yapın.", "warning")
    return redirect(url_for("auth.login"))


def _locked(error: DomainError) -> Response:
    session.clear()
    flash(error.message, "danger")
    return redirect(url_for("auth.login"))


_NO_STORE = {"Cache-Control": "no-store"}


@bp.route("/mfa/setup", methods=["GET", "POST"])
def mfa_setup() -> Response | tuple[str, int, dict[str, str]]:
    """İlk girişte zorunlu kurulum: karekod okutulur, uygulamanın ürettiği kodla doğrulanır."""
    if current_user.is_authenticated:
        return redirect(url_for("dashboard.index"))
    pending = _pending()
    if pending is None:
        return _expired()
    user, data = pending
    if user.mfa_enabled:
        return redirect(url_for("auth.mfa_verify"))
    if user.locked_at is not None:
        return _locked(service.AccountLocked())

    secret = ""
    try:
        secret = crypto.decrypt_text(str(data.get("s") or ""), _SETUP_SECRET_PURPOSE)
    except crypto.CryptoError:
        secret = ""
    if not secret:
        secret = mfa.new_secret()
        # Oturum çerezi imzalıdır ama şifreli değildir; kurulum anahtarı çereze şifrelenerek konur.
        session[MFA_SESSION_KEY] = {**data, "s": crypto.encrypt_text(secret, _SETUP_SECRET_PURPOSE)}

    form = MfaCodeForm()
    error: str | None = None
    status = 200
    if form.validate_on_submit():
        try:
            codes = service.mfa_enroll(user, secret, form.code.data, request.remote_addr)
        except service.MfaError as exc:
            db.session.rollback()
            error, status = exc.message, 400
        else:
            next_url = safe_next_url(str(data.get("next") or ""))
            service.finish_login(user, request.remote_addr)
            _start_session(user)
            page = render_template("auth/mfa_codes.html", codes=codes, next_url=next_url)
            return page, 200, _NO_STORE
    elif form.is_submitted():
        status = 400
    form.code.data = ""
    uri = mfa.provisioning_uri(secret, user.email, current_app.config["APP_NAME"])
    page = render_template(
        "auth/mfa_setup.html",
        form=form,
        error=error,
        qr=mfa.qr_data_uri(uri),
        secret=" ".join(secret[index : index + 4] for index in range(0, len(secret), 4)),
        account=user.email,
    )
    return page, status, _NO_STORE


@bp.route("/mfa/verify", methods=["GET", "POST"])
def mfa_verify() -> Response | tuple[str, int, dict[str, str]]:
    """Girişin ikinci adımı: doğrulama uygulamasındaki kod ya da bir kurtarma kodu."""
    if current_user.is_authenticated:
        return redirect(url_for("dashboard.index"))
    pending = _pending()
    if pending is None:
        return _expired()
    user, data = pending
    if not user.mfa_enabled:
        return redirect(url_for("auth.mfa_setup"))

    form = MfaCodeForm()
    error: str | None = None
    status = 200
    headers = dict(_NO_STORE)
    if form.validate_on_submit():
        try:
            service.mfa_check(user, form.code.data, request.remote_addr)
        except service.AccountLocked as exc:
            return _locked(exc)
        except service.LoginThrottled as exc:
            error, status = exc.message, 429
            headers["Retry-After"] = str(exc.retry_after)
        except service.MfaError as exc:
            db.session.rollback()
            error, status = exc.message, 401
        else:
            next_url = safe_next_url(str(data.get("next") or ""))
            service.finish_login(user, request.remote_addr)
            _start_session(user)
            return redirect(next_url)
    elif form.is_submitted():
        status = 400
    form.code.data = ""
    return (
        render_template("auth/mfa_verify.html", form=form, error=error, account=user.email),
        status,
        headers,
    )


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
            user = service.check_password_step(form.email.data, form.password.data, request.remote_addr)
        except service.LoginThrottled as exc:
            error, status = exc.message, 429
            headers["Retry-After"] = str(exc.retry_after)
        except service.AccountLocked as exc:
            error, status = exc.message, 403
        except service.InvalidCredentials as exc:
            error, status = exc.message, 401
        else:
            return _after_password(user, form.next.data)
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
            return _after_password(user, None, record=False)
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

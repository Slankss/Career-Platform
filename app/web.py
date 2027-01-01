"""Web katmanı yapıştırıcısı: giriş kapısı, hata işleyiciler, Jinja süzgeçleri ve genel değişkenler.

Her uç varsayılan olarak giriş ister. Açık uç tanımlamak için görünümü `@public` ile işaretleyin
ya da `register_public_endpoint("modul.uc")` çağırın.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import date, datetime
from functools import wraps
from typing import Any
from urllib.parse import urlsplit

from flask import (
    Flask,
    Response,
    abort,
    current_app,
    flash,
    jsonify,
    make_response,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from flask_login import current_user, logout_user
from flask_wtf.csrf import CSRFError
from werkzeug.exceptions import HTTPException
from werkzeug.routing import BuildError, IntegerConverter, Map

from app.core import nav, timeutil
from app.core.enums import STATUS_META, status_choices, status_meta
from app.core.errors import DomainError
from app.core.tenancy import MAX_ID
from app.core.text import initials, tr_capitalize, tr_lower, tr_title, tr_upper
from app.extensions import db
from app.version import __version__

logger = logging.getLogger(__name__)


#: Giriş istemeyen uçlar (`blueprint.uç`). `auth` blueprint'inin tamamı ayrıca açıktır.
_public_endpoints: set[str] = {"static"}
_public_blueprints: set[str] = {"auth"}

ERROR_MESSAGES: dict[int, tuple[str, str]] = {
    400: ("Geçersiz istek", "İstek işlenemedi. Sayfayı yenileyip yeniden deneyin."),
    401: ("Giriş gerekli", "Bu sayfayı görmek için giriş yapın."),
    403: ("Erişim yok", "Bu sayfayı görme yetkiniz yok."),
    404: ("Sayfa bulunamadı", "Aradığınız sayfa yok ya da taşınmış."),
    405: ("İzin verilmeyen yöntem", "Bu adres bu şekilde çağrılamaz."),
    413: ("Dosya çok büyük", "Yüklediğiniz dosya izin verilen boyutu aşıyor."),
    429: ("Çok fazla deneme", "Kısa sürede çok fazla istek yapıldı. Biraz sonra yeniden deneyin."),
    500: ("Beklenmeyen hata", "Bir şeyler ters gitti. Sorun kaydedildi; biraz sonra yeniden deneyin."),
}
_ERROR_TEMPLATES = {403, 404, 413, 500}


class BoundedIntegerConverter(IntegerConverter):
    """`<int:...>` dönüştürücüsü; SQLite INTEGER sınırını (`tenancy.MAX_ID`) aşan değer eşleşmez."""

    def __init__(self, map: Map, fixed_digits: int = 0, min: int | None = None, max: int | None = None):
        super().__init__(map, fixed_digits=fixed_digits, min=min, max=MAX_ID if max is None else max)


def public[F: Callable[..., Any]](view: F) -> F:
    """Görünümü giriş kapısından muaf tutar (ör. healthz, token'lı ICS beslemesi)."""
    view._public = True  # type: ignore[attr-defined]
    return view


def register_public_endpoint(endpoint: str) -> None:
    _public_endpoints.add(endpoint)


def is_public_endpoint(endpoint: str | None) -> bool:
    if not endpoint:
        return False
    if endpoint in _public_endpoints or endpoint.endswith(".static"):
        return True
    if endpoint.partition(".")[0] in _public_blueprints and "." in endpoint:
        return True
    view = current_app.view_functions.get(endpoint)
    return bool(getattr(view, "_public", False))


def admin_required[F: Callable[..., Any]](view: F) -> F:
    """Yalnız yöneticilerin erişebildiği görünüm (değilse 403)."""

    @wraps(view)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        if not (current_user.is_authenticated and current_user.is_admin):
            abort(403)
        return view(*args, **kwargs)

    return wrapper  # type: ignore[return-value]


def is_htmx() -> bool:
    return request.headers.get("HX-Request") == "true"


def wants_json() -> bool:
    """İstek JSON yanıt bekliyor mu? (fetch/`api.post` çağrıları)"""
    if request.is_json:
        return True
    best = request.accept_mimetypes.best_match(["application/json", "text/html"])
    return best == "application/json" and (
        request.accept_mimetypes["application/json"] > request.accept_mimetypes["text/html"]
    )


def safe_next_url(target: str | None, default: str | None = None) -> str:
    """Açık yönlendirmeyi önler: yalnız bu sitedeki yol kabul edilir, değilse `default` (Pano)."""
    fallback = default or url_for("dashboard.index")
    if not target:
        return fallback
    target = target.strip()
    # "//host", "/\host" ve denetim karakterleri tarayıcıda başka siteye gidebilir.
    if (
        not target.startswith("/")
        or target.startswith(("//", "/\\"))
        or any(ch in target for ch in "\r\n\t\\")
    ):
        return fallback
    parts = urlsplit(target)
    if parts.scheme or parts.netloc:
        return fallback
    return target


# --- Form gönderiminde kural hatası ---------------------------------------------------------------

#: Bildirime çevrilmeyen durumlar: yetki/varlık (kayıt sızdırılmasın) ve hız sınırı kendi sayfasını korur.
_NOT_FLASHABLE = frozenset({401, 403, 404, 405, 413, 429})


def is_plain_form_post() -> bool:
    """Tarayıcının düz form gönderimi mi? (HTMX ve JSON istekleri değil; onların hata biçimi ayrıdır.)"""
    return request.method == "POST" and not is_htmx() and not wants_json()


def _local_referrer() -> str | None:
    """Formun gönderildiği sayfa (aynı site ise) yerel yol olarak; yoksa None."""
    referrer = request.referrer
    if not referrer:
        return None
    parts = urlsplit(referrer)
    if parts.scheme not in ("http", "https") or parts.netloc != request.host:
        return None
    path = parts.path or "/"
    target = f"{path}?{parts.query}" if parts.query else path
    return target if safe_next_url(target, default="\x00") == target else None


def form_back_url(default: str | None = None) -> str | None:
    """Başarısız form gönderiminden sonra dönülecek yerel adres.

    Sıra: formun bulunduğu sayfa (aynı siteden `Referer`), formdaki/sorgudaki `next`, sonra `default`
    (yerel yol). Hiçbiri yoksa None.
    """
    back = _local_referrer()
    if back:
        return back
    for candidate in (request.form.get("next"), request.args.get("next"), default):
        if candidate and safe_next_url(candidate, default="\x00") == candidate.strip():
            return candidate.strip()
    return None


def domain_error_redirect(error: DomainError, default: str | None = None) -> Response | None:
    """Düz form gönderimindeki kural hatasını bildirime çevirip forma geri yönlendirir.

    Oturumu geri alır. Yönlendirme yapılamıyorsa (HTMX/JSON isteği, 403/404 gibi bildirime çevrilmeyen
    durum ya da dönülecek adres yok) None döner; çağıran hatayı yeniden fırlatır.
    """
    if not is_plain_form_post() or error.status_code in _NOT_FLASHABLE or error.status_code >= 500:
        return None
    target = form_back_url(default)
    if target is None:
        return None
    db.session.rollback()
    flash(error.message, "danger")
    return redirect(target, code=303)


def flashes_domain_errors[F: Callable[..., Any]](
    default_endpoint: str | None = None, **values: Any
) -> Callable[[F], F]:
    """Görünüm bezeyicisi: düz form gönderiminde `DomainError` bildirim olur ve forma geri dönülür.

        @bp.post("/<int:id>/archive")
        @flashes_domain_errors("companies.index")
        def archive(id): ...

    `default_endpoint`, dönülecek sayfa bilinmiyorsa (Referer ve `next` yok) kullanılır. HTMX ve JSON
    isteklerinde, 403/404/429'da hata olduğu gibi yükselir ve genel işleyici yanıtlar.
    """

    def decorator(view: F) -> F:
        @wraps(view)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            try:
                return view(*args, **kwargs)
            except DomainError as error:
                default = url_for(default_endpoint, **values) if default_endpoint else None
                response = domain_error_redirect(error, default)
                if response is None:
                    raise
                return response

        return wrapper  # type: ignore[return-value]

    return decorator


def form_error(form: Any, error: DomainError, field: str | None = None) -> int:
    """Kural hatasını forma işler; form aynı sayfada yeniden çizilir, yazılanlar kaybolmaz.

        except DomainError as error:
            status = form_error(form, error, "email")
        return render_template("x/form.html", form=form), status

    `field` verilirse ileti o alanın altında (`ui.field`), verilmezse formun genel hatalarında
    (`form.form_errors`) görünür; şablon bunları `ui.alert(form.form_errors|join(" "), tone="danger",
    role="alert")` ile basar. Oturumu geri alır ve yanıtın durum kodunu döner.
    """
    db.session.rollback()
    target = getattr(form, field, None) if field else None
    if target is not None and hasattr(target, "errors"):
        target.errors = [*target.errors, error.message]
    else:
        form.form_errors = [*getattr(form, "form_errors", ()), error.message]
    if hasattr(form, "_errors"):
        form._errors = None  # WTForms `form.errors` sonucunu önbelleğe alır; yeni ileti görünsün
    return error.status_code


def endpoint_exists(endpoint: str | None) -> bool:
    return bool(endpoint) and endpoint in current_app.view_functions


def developer_pages_visible() -> bool:
    """Geliştirici sayfaları (bileşen kılavuzu) bu isteğe gösterilir mi?

    Canlıda (`APP_ENV=production`) yalnız yöneticiye; geliştirme ve testte oturum açmış herkese.
    Son kullanıcının menüsünde geliştirici belgesi görünmesin diye bağlantı ve uç aynı koşulu kullanır.
    """
    if current_app.config["APP_ENV"] != "production":
        return True
    return bool(current_user.is_authenticated and current_user.is_admin)


def nav_url(item: Any) -> str | None:
    """`NavEntry` / `NavLink` / `Command` için adres; uç henüz yazılmamışsa None (bağlantı gizlenir)."""
    endpoint = getattr(item, "endpoint", None)
    if not endpoint_exists(endpoint):
        return None
    try:
        return url_for(endpoint, **dict(getattr(item, "kwargs", None) or {}))
    except BuildError:
        return None


# --- Biçimlendirme --------------------------------------------------------------------------------


def format_number(value: Any, decimals: int = 0) -> str:
    """Türkçe sayı biçimi: 1234567.5 -> "1.234.567,5" (decimals=1). Boş değer "—"."""
    if value is None or value == "":
        return "—"
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    text = f"{number:,.{max(0, int(decimals))}f}"
    return text.replace(",", "\x00").replace(".", ",").replace("\x00", ".")


def format_percent(value: Any, total: Any = None, decimals: int = 0) -> str:
    """Türkçe yüzde: `0.42|percent` -> "%42"; `21|percent(50)` -> "%42". Hesaplanamıyorsa "—"."""
    try:
        if total is not None:
            total_value = float(total)
            if total_value == 0:
                return "—"
            ratio = float(value) / total_value
        else:
            ratio = float(value)
    except (TypeError, ValueError):
        return "—"
    return f"%{format_number(ratio * 100, decimals)}"


def _user_timezone() -> str:
    if current_user and getattr(current_user, "is_authenticated", False):
        return current_user.timezone or current_app.config["DEFAULT_TIMEZONE"]
    return current_app.config["DEFAULT_TIMEZONE"]


def _dt_filter(value: datetime | date | None, fmt: str = "datetime") -> str:
    return timeutil.format_dt(value, _user_timezone(), fmt)


def _reltime_filter(value: datetime | None) -> str:
    return timeutil.reltime(value, tz=_user_timezone())


def _dt_iso_filter(value: datetime | None) -> str:
    """`<time datetime="...">` özniteliği için makinece okunur değer."""
    return value.isoformat() if value is not None else ""


def _log_time_filter(value: Any) -> str:
    """Görev günlüğü satırının ISO zamanını kullanıcının diliminde `14:02:11` olarak verir."""
    moment = value if isinstance(value, datetime) else timeutil.parse_iso(str(value or ""))
    if moment is None:
        return str(value or "")
    return timeutil.to_user_tz(moment, _user_timezone()).strftime("%H:%M:%S")


# --- Yanıt yardımcıları ---------------------------------------------------------------------------


def _error_response(status: int, message: str | None = None, *, code: str | None = None) -> Response:
    title, default_message = ERROR_MESSAGES.get(status, ERROR_MESSAGES[500 if status >= 500 else 400])
    message = message or default_message
    if wants_json() and not is_htmx():
        response = jsonify({"ok": False, "error": message, "code": code or str(status)})
        response.status_code = status
        return response
    if is_htmx():
        response = make_response(
            render_template("errors/_fragment.html", title=title, message=message), status
        )
        # HTMX hata yanıtını varsayılan olarak yerleştirmez; app.js bu başlıklara göre bildirim alanına koyar.
        response.headers["HX-Retarget"] = "#toast-region"
        response.headers["HX-Reswap"] = "beforeend"
        return response
    template = f"errors/{status}.html" if status in _ERROR_TEMPLATES else "errors/error.html"
    try:
        body = render_template(template, status=status, title=title, message=message)
    except Exception:
        # Hata sayfası da çizilemiyorsa (ör. veritabanı yok) düz metne düş.
        logger.exception("Hata sayfası çizilemedi (durum=%s)", status)
        response = make_response(f"{title}\n\n{message}\n", status)
        response.mimetype = "text/plain"
        return response
    return make_response(body, status)


def _login_redirect() -> Response:
    if is_htmx():
        response = make_response("", 401)
        response.headers["HX-Redirect"] = url_for("auth.login")
        return response
    if wants_json():
        return _error_response(401)
    next_url = request.full_path.rstrip("?") if request.method == "GET" else None
    if next_url == "/":
        next_url = None
    return redirect(url_for("auth.login", next=next_url))


def init_app(app: Flask) -> None:
    """Giriş kapısını, hata işleyicileri ve Jinja yardımcılarını uygulamaya bağlar."""

    @app.before_request
    def _login_gate() -> Response | None:
        endpoint = request.endpoint
        if endpoint is None or is_public_endpoint(endpoint):
            return None
        if current_user.is_authenticated:
            if not current_app.config["MFA_REQUIRED"] or current_user.mfa_enabled:
                return None
            # İki adımlı doğrulama zorunlu: kurulumu olmayan (ya da yöneticinin sıfırladığı) hesabın
            # açık oturumu kapatılır; kurulum girişin bir adımıdır.
            logout_user()
            session.clear()
            flash("İki adımlı doğrulama zorunlu. Yeniden giriş yapıp kurulumu tamamlayın.", "warning")
        return _login_redirect()

    @app.errorhandler(DomainError)
    def _domain_error(error: DomainError) -> Response:
        db.session.rollback()
        # Tarayıcının düz form gönderimi: çıplak hata sayfası yerine formun sayfasına bildirimle dön.
        # HTMX ve JSON yanıtları değişmez; dönülecek sayfa bilinmiyorsa hata sayfası çizilir.
        back = domain_error_redirect(error)
        if back is not None:
            return back
        return _error_response(error.status_code, error.message, code=error.code)

    @app.errorhandler(CSRFError)
    def _csrf_error(_error: CSRFError) -> Response:
        # CSRF denetimi giriş kapısından önce çalışır; oturumu düşmüş kullanıcı hata yerine girişe gitsin.
        if not current_user.is_authenticated and not is_public_endpoint(request.endpoint):
            return _login_redirect()
        if app.config["SESSION_COOKIE_SECURE"] and not request.is_secure:
            # Yalnız-HTTPS çerezi düz http'de tarayıcıya hiç yazılmaz; "sayfayı yenileyin" çözmez.
            return _error_response(
                400,
                "Bu adrese şifresiz (http) bağlandınız, oturum çerezi ise yalnız HTTPS üzerinden "
                "gönderiliyor. Siteyi HTTPS adresinden açın; ters vekil olmadan aynı makineden "
                "deniyorsanız .env içinde SESSION_COOKIE_SECURE=0 yazıp uygulamayı yeniden başlatın.",
                code="csrf_insecure",
            )
        return _error_response(
            400, "Oturum doğrulaması başarısız oldu. Sayfayı yenileyip yeniden deneyin.", code="csrf"
        )

    @app.errorhandler(HTTPException)
    def _http_error(error: HTTPException) -> Response | HTTPException:
        status = error.code or 500
        if 300 <= status < 400:
            return error
        if status >= 500:
            db.session.rollback()
        return _error_response(status)

    @app.errorhandler(Exception)
    def _unhandled(error: Exception) -> Response:
        db.session.rollback()
        logger.exception("İşlenmeyen hata: %s %s", request.method, request.path, exc_info=error)
        return _error_response(500)

    # `<int:id>` 64 bite sığmayan değeri eşleştirmez: uç hiç çağrılmaz, yanıt 404 olur (500 değil).
    app.url_map.converters["int"] = BoundedIntegerConverter

    app.jinja_env.filters.update(
        tr_capitalize=tr_capitalize,
        tr_upper=tr_upper,
        tr_lower=tr_lower,
        tr_title=tr_title,
        dt=_dt_filter,
        dt_iso=_dt_iso_filter,
        reltime=_reltime_filter,
        number=format_number,
        percent=format_percent,
        log_time=_log_time_filter,
        initials=initials,
    )
    app.jinja_env.globals.update(
        app_name=app.config["APP_NAME"],
        app_version=__version__,
        nav=nav,
        nav_url=nav_url,
        endpoint_exists=endpoint_exists,
        developer_pages_visible=developer_pages_visible,
        status_meta=status_meta,
        status_choices=status_choices,
        STATUS_META=STATUS_META,
        is_htmx=is_htmx,
        # İçe aktarılan makrolar bağlam işlemcisi değişkenlerini göremez; bu yüzden genel değişken.
        current_user=current_user,
    )
    app.jinja_env.trim_blocks = True
    app.jinja_env.lstrip_blocks = True

    @app.context_processor
    def _inject() -> dict[str, Any]:
        module = request.blueprint if request else None
        context: dict[str, Any] = {
            "current_module": module,
            "active_nav": nav.active_entry(module),
            "is_admin": False,
            "ui_theme": "dark",
            "ui_density": "comfortable",
            "registration_mode": current_app.config["REGISTRATION_MODE"],
        }
        try:
            if current_user.is_authenticated:
                context["is_admin"] = bool(current_user.is_admin)
                context["ui_theme"] = str(current_user.theme)
                context["ui_density"] = str(current_user.density)
            elif request and request.cookies.get("kw_theme") in ("dark", "light"):
                # Oturumsuz sayfalar (giriş, kayıt) son seçilen temayı çerezden alır.
                context["ui_theme"] = request.cookies["kw_theme"]
        except Exception:
            # Hata sayfası veritabanı yokken de çizilebilsin.
            logger.debug("Kullanıcı bağlamı okunamadı.", exc_info=True)
        return context

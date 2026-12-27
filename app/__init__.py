"""Uygulama fabrikası. İçe aktarma anında yan etki yoktur; her şey `create_app` içinde kurulur."""

from __future__ import annotations

import logging

from flask import Flask

from app.config import PROJECT_ROOT, Config

__all__ = ["create_app"]

logger = logging.getLogger(__name__)


def _load_config(app: Flask, config: Config | None) -> None:
    if config is None:
        config = Config()
    if not isinstance(config, Config):
        raise TypeError("create_app bir Config (ya da TestConfig) örneği bekler.")
    app.config.from_mapping(config.as_dict())


def _ensure_directories(app: Flask) -> None:
    for key in ("DATA_DIR", "LOG_DIR", "USERS_DIR"):
        app.config[key].mkdir(parents=True, exist_ok=True)
    try:
        app.config["DATA_DIR"].chmod(0o700)
    except OSError:  # bağlı birimlerde izin değiştirilemeyebilir
        logger.debug("DATA_DIR izinleri değiştirilemedi.")


def _init_login(app: Flask) -> None:
    from app.extensions import db, login_manager
    from app.models.user import User

    login_manager.init_app(app)
    login_manager.login_view = "auth.login"
    login_manager.login_message = None
    login_manager.session_protection = "basic"

    @login_manager.user_loader
    def _load_user(session_id: str) -> User | None:
        raw_id, _, nonce = (session_id or "").partition(":")
        if not raw_id.isdigit() or not nonce:
            return None
        user = db.session.get(User, int(raw_id))
        # Parola değişince nonce döner; eski oturum çerezleri böylece geçersiz olur.
        if user is None or not user.is_active or user.session_nonce != nonce:
            return None
        return user


def create_app(config: Config | None = None) -> Flask:
    """Uygulamayı kurar. `config` verilmezse ortam değişkenleri okunur (`Config()`)."""
    app = Flask(__name__, static_folder="static", template_folder="templates")
    _load_config(app, config)

    from app.logging_config import configure_logging

    _ensure_directories(app)
    configure_logging(app)

    if app.config["PROXY_FIX"]:
        from werkzeug.middleware.proxy_fix import ProxyFix

        hops = int(app.config["PROXY_FIX"])
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=hops, x_proto=hops, x_host=hops)  # type: ignore[method-assign]

    from app import models  # noqa: F401  (tüm tablolar metadata'ya kaydolsun)
    from app.extensions import csrf, db, migrate

    db.init_app(app)
    # Göç klasörü çalışma dizinine değil depo köküne göre bulunur (Docker'da /app/migrations).
    migrate.init_app(app, db, directory=str(PROJECT_ROOT / "migrations"), render_as_batch=True)
    csrf.init_app(app)
    _init_login(app)

    from app import cli, web
    from app import tasks as task_system
    from app.modules import load_modules
    from app.security import headers

    headers.init_app(app)
    web.init_app(app)
    module_names = load_modules(app)

    from app.integrations import job_sources
    from app.integrations.llm import service as llm_service

    llm_service.load_providers()
    job_sources.load_sources()
    task_system.init_app(app, module_names)
    cli.init_app(app)

    if app.config["MAIL_BACKEND_REQUESTED"] != app.config["MAIL_BACKEND"]:
        logger.warning(
            "MAIL_BACKEND=smtp yalnız APP_ENV=production iken geçerlidir; sahte posta kullanılacak."
        )
    _warn_weak_production(app)
    return app


def _warn_weak_production(app: Flask) -> None:
    """Üretimde güvenliği ya da işlevi sessizce düşüren ayarları açılışta görünür kılar."""
    if app.config["APP_ENV"] != "production":
        return
    if not app.config["SESSION_COOKIE_SECURE"]:
        logger.warning(
            "Üretimde SESSION_COOKIE_SECURE kapalı: oturum çerezi şifresiz bağlantıda da gönderilir, "
            "HSTS eklenmez."
        )
    if app.config["MAIL_BACKEND"] == "fake":
        logger.warning("Üretimde MAIL_BACKEND=fake: hiçbir e-posta gerçekten gönderilmez.")
    if not app.config["PROXY_FIX"]:
        logger.warning(
            "Üretimde PROXY_FIX=0: uygulama ters vekilin arkasındaysa bütün ziyaretçiler aynı IP adresiyle "
            "görünür ve bir kişinin hatalı giriş denemeleri herkesi kilitler. Vekil varsa PROXY_FIX=1 yapın; "
            "0 yalnız uygulamaya doğrudan erişilen kurulum içindir."
        )

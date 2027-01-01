"""Yapılandırma. Ortam değişkenleri YALNIZ bu dosyada okunur."""

from __future__ import annotations

import os
from collections.abc import Mapping
from datetime import timedelta
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent

_TRUE = {"1", "true", "yes", "on", "evet"}
_FALSE = {"0", "false", "no", "off", "hayir", "hayır", ""}

ENVIRONMENTS = ("development", "production", "testing")
REGISTRATION_MODES = ("invite", "closed", "open")
MAIL_BACKENDS = ("fake", "smtp")

DEFAULT_USER_AGENT = "KariyerWorkbench/0.1"
MIN_PRODUCTION_SECRET_LENGTH = 32


#: Claude Code alt sürecine aktarılan ortam değişkenleri (başka hiçbir şey aktarılmaz).
CLAUDE_CLI_ENV_NAMES = (
    "PATH",
    "HOME",
    "LANG",
    "LC_ALL",
    "TZ",
    "TMPDIR",
    "CLAUDE_CONFIG_DIR",
    "CLAUDE_CODE_OAUTH_TOKEN",
    "HTTPS_PROXY",
    "HTTP_PROXY",
    "NO_PROXY",
    "SSL_CERT_FILE",
)


class ConfigError(RuntimeError):
    """Eksik ya da geçersiz yapılandırma; uygulama açılmaz."""


def _flag(env: Mapping[str, str], name: str, default: bool) -> bool:
    raw = env.get(name)
    if raw is None:
        return default
    value = raw.strip().lower()
    if value in _TRUE:
        return True
    if value in _FALSE:
        return False
    raise ConfigError(f"{name} için geçersiz değer: 1 ya da 0 olmalı.")


def _integer(env: Mapping[str, str], name: str, default: int, minimum: int, maximum: int) -> int:
    raw = (env.get(name) or "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} tam sayı olmalı.") from exc
    if not minimum <= value <= maximum:
        raise ConfigError(f"{name} {minimum} ile {maximum} arasında olmalı.")
    return value


def _choice(env: Mapping[str, str], name: str, default: str, choices: tuple[str, ...]) -> str:
    value = (env.get(name) or "").strip().lower() or default
    if value not in choices:
        raise ConfigError(f"{name} şu değerlerden biri olmalı: {', '.join(choices)}.")
    return value


def _load_dotenv_file() -> None:
    """Depo kökündeki .env dosyasını ortama ekler (var olan değişkenleri ezmez)."""
    if os.environ.get("FLASK_SKIP_DOTENV", "").strip().lower() in _TRUE:
        return
    path = PROJECT_ROOT / ".env"
    if path.is_file():
        from dotenv import load_dotenv

        load_dotenv(path, override=False)


class Config:
    """Ortamdan bir kez okunan uygulama ayarları.

    `Config()` süreç ortamını (ve varsa .env dosyasını) okur; `Config(env={...})` yalnız verilen
    sözlüğü kullanır. Büyük harfli nitelikler Flask `app.config` içine kopyalanır.
    """

    TESTING = False
    SESSION_COOKIE_NAME = "kw_session"
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    SESSION_REFRESH_EACH_REQUEST = False
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    WTF_CSRF_ENABLED = True
    WTF_CSRF_TIME_LIMIT = None  # belirteç oturum boyunca geçerli; uzun açık kalan formlar bozulmasın
    WTF_CSRF_HEADERS = ("X-CSRFToken", "X-CSRF-Token")
    WTF_CSRF_SSL_STRICT = True
    # Babel kullanılmıyor; Türkçe doğrulama iletileri WTForms'un kendi çevirisinden gelir (core.forms).
    WTF_I18N_ENABLED = False
    #: İki adımlı doğrulama zorunludur: kurulumu olmayan hesap oturum açamaz. Ortam değişkeniyle
    #: kapatılamaz; yalnız testler (TestConfig) kurulumsuz kullanıcıyla çalışabilmek için kapatır.
    MFA_REQUIRED = True

    def __init__(self, env: Mapping[str, str] | None = None, **overrides: object) -> None:
        if env is None:
            _load_dotenv_file()
            env = os.environ

        self.APP_ENV = _choice(env, "APP_ENV", "development", ENVIRONMENTS)
        production = self.APP_ENV == "production"
        self.DEBUG = False
        self.APP_NAME = (env.get("APP_NAME") or "").strip() or "Kariyer Workbench"

        secret = (env.get("APP_SECRET_KEY") or "").strip()
        if not secret:
            raise ConfigError(
                "APP_SECRET_KEY tanımlı değil. .env-example dosyasındaki yönergeyle bir anahtar üretin."
            )
        if production and len(secret) < MIN_PRODUCTION_SECRET_LENGTH:
            raise ConfigError(
                f"Üretimde APP_SECRET_KEY en az {MIN_PRODUCTION_SECRET_LENGTH} karakter olmalı."
            )
        self.SECRET_KEY = secret

        data_dir = Path((env.get("DATA_DIR") or "").strip() or "./data").expanduser()
        if not data_dir.is_absolute():
            # Çalışma dizinine değil depo köküne göre: yerel ve Docker aynı klasörü görsün.
            data_dir = PROJECT_ROOT / data_dir
        self.DATA_DIR = data_dir.resolve()

        requested_backend = _choice(env, "MAIL_BACKEND", "smtp" if production else "fake", MAIL_BACKENDS)
        self.MAIL_BACKEND_REQUESTED = requested_backend
        # Gerçek gönderim yalnız üretimde; başka ortamda smtp istenirse sahteye düşülür.
        self.MAIL_BACKEND = requested_backend if production else "fake"

        self.TASKS_IMMEDIATE = _flag(env, "TASKS_IMMEDIATE", not production)
        self.REGISTRATION_MODE = _choice(env, "REGISTRATION_MODE", "invite", REGISTRATION_MODES)
        self.SESSION_COOKIE_SECURE = _flag(env, "SESSION_COOKIE_SECURE", production)
        self.PERMANENT_SESSION_LIFETIME = timedelta(days=_integer(env, "SESSION_DAYS", 14, 1, 365))
        self.PROXY_FIX = _integer(env, "PROXY_FIX", 0, 0, 5)
        self.MAX_CONTENT_LENGTH = _integer(env, "MAX_UPLOAD_MB", 20, 1, 200) * 1024 * 1024
        self.HTTP_USER_AGENT = (env.get("HTTP_USER_AGENT") or "").strip() or DEFAULT_USER_AGENT
        self.DEFAULT_TIMEZONE = (env.get("DEFAULT_TIMEZONE") or "").strip() or "Europe/Istanbul"
        self.LOG_LEVEL = _choice(
            env,
            "LOG_LEVEL",
            "INFO",
            ("debug", "info", "warning", "error", "DEBUG", "INFO", "WARNING", "ERROR"),
        ).upper()
        # Kapsayıcıda günlük stderr'e gider; birkaç sürecin aynı dosyaya yazması istenmiyorsa kapalı kalır.
        self.LOG_TO_FILE = _flag(env, "LOG_TO_FILE", not production)
        # Tarayıcı durağan dosyaları bu süre boyunca yeniden sormaz (saniye).
        self.SEND_FILE_MAX_AGE_DEFAULT = _integer(
            env, "STATIC_MAX_AGE", 3600 if production else 0, 0, 31536000
        )

        # Sunucuda oturumu açık Claude Code (abonelik) yapay zekâ sağlayıcısı olarak kullanılabilir.
        # Kapalıyken sağlayıcı hiç listelenmez; açıkken de yalnız yöneticinin izin verdiği kullanıcılar görür.
        self.CLAUDE_CLI_ENABLED = _flag(env, "CLAUDE_CLI_ENABLED", False)
        self.CLAUDE_CLI_PATH = (env.get("CLAUDE_CLI_PATH") or "").strip() or "claude"
        self.CLAUDE_CLI_TIMEOUT = _integer(env, "CLAUDE_CLI_TIMEOUT", 180, 30, 900)
        # Ortak aboneliği korur: bir kullanıcının 24 saatte yapabileceği istek sayısı.
        self.CLAUDE_CLI_DAILY_CALLS = _integer(env, "CLAUDE_CLI_DAILY_CALLS", 100, 1, 100000)
        # Alt sürece yalnız bu değişkenler geçer: ANTHROPIC_API_KEY gibi bir değer yanlışlıkla
        # aboneliğin yerine kullanılmasın, uygulamanın öteki sırları da araca sızmasın.
        self.CLAUDE_CLI_ENV = {
            name: value for name in CLAUDE_CLI_ENV_NAMES if (value := (env.get(name) or "").strip())
        }

        for key, value in overrides.items():
            setattr(self, key, value)
        self._finalize()

    def _finalize(self) -> None:
        self.DATA_DIR = Path(self.DATA_DIR)
        self.SQLALCHEMY_DATABASE_URI = f"sqlite:///{self.DATA_DIR / 'app.db'}"
        self.SQLALCHEMY_ENGINE_OPTIONS = {"connect_args": {"timeout": 15}}
        self.HUEY_DB_PATH = self.DATA_DIR / "huey.db"
        self.LOG_DIR = self.DATA_DIR / "logs"
        self.USERS_DIR = self.DATA_DIR / "users"

    def as_dict(self) -> dict[str, object]:
        return {key: getattr(self, key) for key in dir(self) if key.isupper()}


class TestConfig(Config):
    """Test ayarları: ortamı ve .env dosyasını hiç okumaz; veri klasörü açıkça verilir."""

    __test__ = False  # pytest bunu test sınıfı sanmasın

    TESTING = True
    WTF_CSRF_ENABLED = False
    MFA_REQUIRED = False

    def __init__(self, data_dir: str | os.PathLike[str], **overrides: object) -> None:
        env = {
            "APP_ENV": "testing",
            "APP_SECRET_KEY": "test-secret-key-not-for-production-use-0123456789",
            "DATA_DIR": str(data_dir),
            "MAIL_BACKEND": "fake",
            "TASKS_IMMEDIATE": "1",
            "REGISTRATION_MODE": "invite",
            "SESSION_COOKIE_SECURE": "0",
        }
        overrides.setdefault("LOG_TO_FILE", False)
        super().__init__(env=env, **overrides)

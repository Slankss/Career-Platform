"""Uygulamayı içe aktarmanın ve kurmanın yan etkisi olmamalı (eski uygulamanın en büyük sorunu buydu).

Denetimler ayrı süreçte yapılır: test sürecinin kendi iş parçacıkları ve kayıtları sonucu bozmasın.
Alt süreç ağa çıkmaz, `.env` okumaz ve yalnız geçici klasöre yazar.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _run(script: str, tmp_path: Path, **env: str) -> dict:
    environment = {
        "PATH": os.environ.get("PATH", ""),
        "PYTHONPATH": str(PROJECT_ROOT),
        "PYTHONDONTWRITEBYTECODE": "1",
        "FLASK_SKIP_DOTENV": "1",
        "HOME": str(tmp_path),
        **env,
    }
    completed = subprocess.run(  # noqa: S603 - sabit betik, kendi yorumlayıcımız
        [sys.executable, "-c", textwrap.dedent(script)],
        cwd=tmp_path,
        env=environment,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr[-2000:]
    return json.loads(completed.stdout.strip().splitlines()[-1])


#: Uygulamanın yanlış yere yazması hâlinde depoda belirebilecek adlar. Tüm ağacı karşılaştırmak yerine
#: yalnız bunlara bakılır: testler koşarken başka biri depoya dosya ekliyor olabilir.
RUNTIME_ARTIFACTS = (
    "instance",
    "data",
    "logs",
    "users",
    "app.db",
    "huey.db",
    "mailer.db",
    "app/instance",
    "app/data",
    "app/app.db",
)


def _snapshot(root: Path) -> set[str]:
    return {name for name in RUNTIME_ARTIFACTS if (root / name).exists()}


def test_importing_app_package_starts_nothing(tmp_path):
    result = _run(
        """
        import json, os, sys, threading
        OLD = {"legacy", "mailer", "scheduler", "gmail_client"}
        before = set(os.listdir("."))
        import app
        import app.models
        import app.modules
        import app.tasks
        import app.integrations.mail
        import app.integrations.llm.service
        import app.integrations.job_sources
        print(json.dumps({
            "threads": [t.name for t in threading.enumerate()],
            "new_files": sorted(set(os.listdir(".")) - before),
            "legacy": sorted(m for m in sys.modules if m.split(".")[0] in OLD),
            "smtp": "smtplib" in sys.modules,
            "imap": "imaplib" in sys.modules,
        }))
        """,
        tmp_path,
    )
    assert result["threads"] == ["MainThread"]
    assert result["new_files"] == []
    assert result["legacy"] == []
    assert result["smtp"] is False
    assert result["imap"] is False


def test_importing_needs_no_configuration(tmp_path):
    """Ortam değişkeni olmadan içe aktarma başarılı olmalı; yapılandırma yalnız `create_app` anında okunur."""
    result = _run(
        """
        import json
        import app
        from app.config import Config, ConfigError
        try:
            Config()
            outcome = "no error"
        except ConfigError as exc:
            outcome = "config error"
        print(json.dumps({"outcome": outcome}))
        """,
        tmp_path,
    )
    assert result["outcome"] == "config error"


def test_create_app_only_touches_data_dir(tmp_path):
    data_dir = tmp_path / "veri"
    before = _snapshot(PROJECT_ROOT)
    result = _run(
        """
        import json, os, threading
        from app import create_app
        application = create_app()
        client = application.test_client()
        status = client.get("/auth/login").status_code
        print(json.dumps({
            "threads": [t.name for t in threading.enumerate()],
            "cwd_files": sorted(os.listdir(".")),
            "status": status,
            "mail_backend": application.config["MAIL_BACKEND"],
            "immediate": application.config["TASKS_IMMEDIATE"],
            "huey_immediate": bool(application.extensions["huey"].immediate),
        }))
        """,
        tmp_path,
        APP_ENV="development",
        APP_SECRET_KEY="dev-only-not-secret",
        DATA_DIR=str(data_dir),
        MAIL_BACKEND="fake",
        TASKS_IMMEDIATE="1",
    )
    assert result["threads"] == ["MainThread"]
    assert result["status"] == 200
    assert result["mail_backend"] == "fake"
    assert result["immediate"] is True
    assert result["huey_immediate"] is True
    # Çalışma dizinine hiçbir şey yazılmadı; yalnız DATA_DIR oluştu.
    assert result["cwd_files"] == ["veri"]
    assert {path.name for path in data_dir.iterdir()} <= {
        "logs",
        "users",
        "app.db",
        "app.db-wal",
        "app.db-shm",
    }
    assert (data_dir.stat().st_mode & 0o077) == 0
    # Depo kökünde yeni dosya ya da klasör belirmedi (ör. yanlışlıkla ./data ya da ./instance).
    assert _snapshot(PROJECT_ROOT) == before


def test_create_app_does_not_create_tables_or_users(tmp_path):
    """Şema ve ilk kullanıcı açık komutlarla kurulur; uygulama açılırken sessizce veri oluşturulmaz."""
    data_dir = tmp_path / "veri"
    result = _run(
        """
        import json
        from sqlalchemy import inspect
        from app import create_app
        from app.extensions import db
        application = create_app()
        with application.app_context():
            tables = inspect(db.engine).get_table_names()
        print(json.dumps({"tables": tables}))
        """,
        tmp_path,
        APP_ENV="development",
        APP_SECRET_KEY="dev-only-not-secret",
        DATA_DIR=str(data_dir),
        MAIL_BACKEND="fake",
        TASKS_IMMEDIATE="1",
    )
    assert result["tables"] == []


def test_smtp_request_outside_production_falls_back_to_fake(tmp_path):
    result = _run(
        """
        import json
        from app import create_app
        application = create_app()
        print(json.dumps({"backend": application.config["MAIL_BACKEND"]}))
        """,
        tmp_path,
        APP_ENV="development",
        APP_SECRET_KEY="dev-only-not-secret",
        DATA_DIR=str(tmp_path / "veri"),
        MAIL_BACKEND="smtp",
        TASKS_IMMEDIATE="1",
    )
    assert result["backend"] == "fake"


def test_wsgi_module_exposes_app_and_huey(tmp_path):
    result = _run(
        """
        import json, threading
        import wsgi
        print(json.dumps({
            "app": type(wsgi.app).__name__,
            "huey": type(wsgi.huey).__name__,
            "threads": [t.name for t in threading.enumerate()],
        }))
        """,
        tmp_path,
        APP_ENV="development",
        APP_SECRET_KEY="dev-only-not-secret",
        DATA_DIR=str(tmp_path / "veri"),
        MAIL_BACKEND="fake",
        TASKS_IMMEDIATE="1",
    )
    assert result == {"app": "Flask", "huey": "SqliteHuey", "threads": ["MainThread"]}


def test_application_code_never_imports_legacy():
    offenders = []
    for path in (PROJECT_ROOT / "app").rglob("*.py"):
        source = path.read_text(encoding="utf-8")
        for line in source.splitlines():
            stripped = line.strip()
            if stripped.startswith(("import legacy", "from legacy")):
                offenders.append(str(path.relative_to(PROJECT_ROOT)))
    assert offenders == []


def test_environment_is_read_only_in_config():
    """`os.environ` / `os.getenv` yalnız app/config.py içinde kullanılır."""
    offenders = []
    for path in (PROJECT_ROOT / "app").rglob("*.py"):
        if path.name == "config.py" and path.parent.name == "app":
            continue
        source = path.read_text(encoding="utf-8")
        if "os.environ" in source or "getenv(" in source:
            offenders.append(str(path.relative_to(PROJECT_ROOT)))
    assert offenders == []


def test_application_code_uses_the_shared_clock():
    """`datetime.now()` / `utcnow()` doğrudan çağrılmaz; `core.timeutil.utcnow` kullanılır."""
    offenders = []
    for path in (PROJECT_ROOT / "app").rglob("*.py"):
        if path.name == "timeutil.py":
            continue
        source = path.read_text(encoding="utf-8")
        if "datetime.now(" in source or "datetime.utcnow(" in source or "date.today(" in source:
            offenders.append(str(path.relative_to(PROJECT_ROOT)))
    assert offenders == []

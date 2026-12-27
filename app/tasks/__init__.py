"""Tek Huey örneği, uygulama bağlamı sarmalayıcısı ve periyodik iş kaydı.

İşçi süreci: `huey_consumer wsgi.huey`. İçe aktarma anında dosya açılmaz: örnek bellek içi
(`immediate`) başlar, `init_app` üretim kipinde `DATA_DIR/huey.db` dosyasına geçirir.
"""

from __future__ import annotations

import importlib
import importlib.util
import logging
import threading
from collections.abc import Callable
from datetime import datetime
from functools import wraps
from typing import Any

from flask import Flask, current_app, g, has_app_context
from huey import SqliteHuey

from app.core import tasks as core_tasks

logger = logging.getLogger(__name__)

huey = SqliteHuey(name="kariyer-workbench", immediate=True, results=False)

_app: Flask | None = None
_periodic_registered: set[str] = set()
_startup_lock = threading.Lock()
_startup_done = False


def _get_app() -> Flask:
    if has_app_context():
        return current_app._get_current_object()  # type: ignore[attr-defined]
    if _app is None:
        raise RuntimeError("Görev sistemi başlatılmadı: önce create_app() çağrılmalı.")
    return _app


def with_app_context(fn: Callable[..., Any]) -> Callable[..., Any]:
    """İşlevi taze bir uygulama bağlamında (dolayısıyla ayrı bir veritabanı oturumunda) çalıştırır.

    `immediate` kipte de ayrı bağlam açılır; böylece görev, tıpkı işçi sürecindeki gibi yalnız
    commit edilmiş veriyi görür ve çağıranın oturumunu kirletmez. Bağlam "görev içi" olarak
    işaretlenir: `tenancy.current_user_id()` burada hata verir, çünkü işçi sürecinde oturum yoktur
    ve `user_id` vermeyi unutan kod yalnız üretimde bozulurdu.
    """

    @wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        with _get_app().app_context():
            g._in_task = True
            return fn(*args, **kwargs)

    return wrapper


def task(**huey_kwargs: Any) -> Callable[[Callable[..., Any]], Any]:
    """Uygulama bağlamlı Huey görevi tanımlar: `@task()` / `@task(retries=2, retry_delay=30)`.

    Çoğu iş için bunun yerine `core.tasks.start_task` kullanılır (günlük ve ilerleme kaydı tutar).
    """

    def decorator(fn: Callable[..., Any]) -> Any:
        huey_kwargs.setdefault("name", f"{fn.__module__}.{fn.__name__}")
        return huey.task(**huey_kwargs)(with_app_context(fn))

    return decorator


@task(name="core.run_task")
def run_task_job(run_id: int, fn_ref: str, params: dict[str, Any]) -> None:
    """`start_task` ile başlatılan her işin ortak taşıyıcısı."""
    core_tasks.execute_run(run_id, fn_ref, params)


@huey.on_startup(name="recover_interrupted")
def _recover_interrupted() -> None:
    """İşçi süreci açılırken önceki sürecin yarım bıraktığı kayıtları ve kilitleri temizler.

    Huey bu kancayı her işçi iş parçacığında çağırır; temizlik süreç başına bir kez ve hiçbir
    iş başlamadan yapılır (kilit, ikinci iş parçacığını temizlik bitene kadar bekletir).
    """
    global _startup_done
    with _startup_lock:
        if _startup_done:
            return
        _startup_done = True
        huey.flush_locks(*(core_tasks.periodic_lock_name(job.name) for job in core_tasks.periodic_jobs()))
        with _get_app().app_context():
            count = core_tasks.fail_interrupted_runs()
        if count:
            logger.warning("Yarıda kalmış %s görev kaydı başarısız olarak işaretlendi.", count)


def _every(minutes: int) -> Callable[[datetime], bool]:
    """Gece yarısından (UTC) itibaren her `minutes` dakikada bir doğru dönen Huey zaman denetimi."""

    def validate(moment: datetime) -> bool:
        return (moment.hour * 60 + moment.minute) % minutes == 0

    return validate


def _register_periodic() -> None:
    for job in core_tasks.periodic_jobs():
        if job.name in _periodic_registered:
            continue
        _periodic_registered.add(job.name)

        def runner(job: core_tasks.PeriodicJob = job) -> None:
            core_tasks.run_periodic_job(job)

        runner.__name__ = f"periodic_{job.name.replace('.', '_')}"
        huey.periodic_task(_every(job.minutes), name=f"periodic.{job.name}")(with_app_context(runner))


def import_module_tasks(module_names: list[str]) -> None:
    """Her modülün `tasks.py` dosyasını içe aktarır ki görevler ve periyodik işler kaydolsun."""
    for name in module_names:
        dotted = f"app.modules.{name}.tasks"
        if importlib.util.find_spec(dotted) is not None:
            importlib.import_module(dotted)


def init_app(app: Flask, module_names: list[str]) -> None:
    """Huey'i yapılandırır, modül görevlerini içe aktarır ve periyodik işleri kaydeder."""
    global _app
    _app = app
    if app.config["TASKS_IMMEDIATE"]:
        huey.immediate = True
    else:
        huey.storage_kwargs = {"filename": str(app.config["HUEY_DB_PATH"]), "timeout": 15}
        huey._immediate = False
        huey.storage = huey.create_storage()
    import_module_tasks(module_names)
    _register_periodic()
    app.extensions["huey"] = huey

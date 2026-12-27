"""Arka plan işleri: `start_task`, `TaskContext`, `TaskRun` yaşam döngüsü ve periyodik iş kaydı.

Uzun süren her iş (2 saniyeyi aşabilecek her şey) istek içinde değil burada çalışır. `TaskRun`
kaydı arayüzde terminal tarzı günlük olarak gösterilir (`ui.task_log(run)`).
"""

from __future__ import annotations

import importlib
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select, update

from app.core.enums import LogLevel, TaskStatus
from app.core.errors import DomainError
from app.core.timeutil import utcnow
from app.extensions import db
from app.models.system import TaskRun
from app.models.user import User

logger = logging.getLogger(__name__)

MAX_LOG_LINES = 500
_MAX_MESSAGE_LENGTH = 1000
_TERMINAL_STATUSES = frozenset({TaskStatus.DONE, TaskStatus.FAILED, TaskStatus.CANCELLED})
_INTERRUPTED_MESSAGE = "Görev yarıda kaldı (işçi süreci yeniden başlamış olabilir)."
_OWNER_INACTIVE_MESSAGE = "Hesap kapalı olduğu için iş çalıştırılmadı."


def _owner_is_active(user_id: int | None) -> bool:
    """İşin sahibi hâlâ etkin mi? Sahipsiz (sistem) işler her zaman çalışır."""
    if user_id is None:
        return True
    return bool(db.session.scalar(select(User.is_active).where(User.id == user_id)))


TaskFn = Callable[..., Any]

# Aynı süreçte başlatılan işlevler (immediate kipte iç içe/yerel işlevler de çalışabilsin diye).
_local_functions: dict[str, TaskFn] = {}


class TaskCancelled(Exception):
    """Görev gövdesi iptal isteğini fark edip çalışmayı bırakmak için fırlatır (`ctx.check_cancelled()`)."""


def _function_ref(fn: TaskFn) -> str:
    return f"{fn.__module__}:{fn.__qualname__}"


def _resolve_function(ref: str) -> TaskFn:
    fn = _local_functions.get(ref)
    if fn is not None:
        return fn
    module_name, _, qualname = ref.partition(":")
    if not module_name.startswith(("app.", "tests.")) or not qualname or "<locals>" in qualname:
        raise LookupError(f"Görev işlevi çözülemedi: {ref}")
    target: Any = importlib.import_module(module_name)
    for part in qualname.split("."):
        target = getattr(target, part)
    if not callable(target):
        raise LookupError(f"Görev işlevi çağrılabilir değil: {ref}")
    return target


@dataclass
class TaskContext:
    """Görev gövdesine verilen bağlam: günlük, ilerleme, iptal denetimi ve sonuç.

    `log` ve `progress` oturumu commit eder; gövde kendi değişikliklerini adım adım commit'e uygun yazmalıdır.
    """

    run_id: int
    user_id: int | None
    result: dict[str, Any] = field(default_factory=dict)
    _cancel_seen: bool = False

    def _run(self) -> TaskRun:
        run = db.session.get(TaskRun, self.run_id)
        if run is None:
            raise TaskCancelled("Görev kaydı silinmiş.")
        return run

    def log(self, message: str, level: str = "info") -> None:
        """Günlüğe satır ekler. `level`: info | warn | error."""
        try:
            level_value = LogLevel(level).value
        except ValueError:
            level_value = LogLevel.INFO.value
        run = self._run()
        lines = list(run.log or [])
        lines.append(
            {
                "t": utcnow().isoformat(timespec="seconds"),
                "level": level_value,
                "msg": str(message)[:_MAX_MESSAGE_LENGTH],
            }
        )
        if len(lines) > MAX_LOG_LINES:
            lines = lines[-MAX_LOG_LINES:]
        run.log = lines
        db.session.commit()

    def progress(self, current: int, total: int | None = None) -> None:
        """İlerlemeyi günceller (`current`/`total`)."""
        run = self._run()
        run.progress_current = max(0, int(current))
        if total is not None:
            run.progress_total = max(0, int(total))
        db.session.commit()

    @property
    def cancelled(self) -> bool:
        """Kullanıcı iptal istedi mi? Döngülerde her adımda denetlenir.

        İşin sahibi bu arada kapatıldıysa (ya da silindiyse) da True döner: kapatılan hesabın süren
        işi, ör. gönderim döngüsü, bir sonraki adımda durur.
        """
        if self._cancel_seen:
            return True
        db.session.commit()  # başka süreçteki güncellemeyi görebilmek için okuma işlemini yenile
        requested = db.session.scalar(select(TaskRun.cancel_requested).where(TaskRun.id == self.run_id))
        if requested is None or requested or not _owner_is_active(self.user_id):
            self._cancel_seen = True
        return self._cancel_seen

    def check_cancelled(self) -> None:
        """İptal istendiyse `TaskCancelled` fırlatır."""
        if self.cancelled:
            raise TaskCancelled()


def start_task(user_id: int | None, kind: str, title: str, fn: TaskFn, **params: Any) -> TaskRun:
    """Bir arka plan işi başlatır ve `TaskRun` kaydını döner.

    `fn(ctx: TaskContext, **params)` modül düzeyinde tanımlı bir işlev olmalı; parametreler
    serileştirilebilir (kimlik, metin, sayı, liste) olmalı, ORM nesnesi verilmemelidir.
    Açık oturumu commit eder. `immediate` kipte iş bu çağrı dönmeden çalışıp biter.
    """
    run = TaskRun(user_id=user_id, kind=kind, title=title, status=TaskStatus.QUEUED)
    db.session.add(run)
    db.session.commit()
    run_id = run.id

    ref = _function_ref(fn)
    _local_functions[ref] = fn

    from app.tasks import run_task_job

    try:
        run_task_job(run_id, ref, params)
    except Exception:
        logger.exception("Görev kuyruğa eklenemedi (run_id=%s, kind=%s)", run_id, kind)
        db.session.rollback()
        _finish(run_id, TaskStatus.FAILED, error="Görev başlatılamadı.")
    db.session.expire_all()
    return db.session.get(TaskRun, run_id) or run


def _finish(
    run_id: int, status: TaskStatus, *, result: dict[str, Any] | None = None, error: str | None = None
) -> None:
    run = db.session.get(TaskRun, run_id, populate_existing=True)
    # Bitmiş kayıt yeniden yazılmaz: yarıda kaldı sayılan iş sonradan "tamamlandı"ya dönmesin.
    if run is None or run.status in _TERMINAL_STATUSES:
        return
    run.status = status
    run.finished_at = utcnow()
    if result is not None:
        run.result = result
    if error:
        run.error = error[:2000]
        lines = list(run.log or [])
        lines.append(
            {
                "t": utcnow().isoformat(timespec="seconds"),
                "level": "error",
                "msg": error[:_MAX_MESSAGE_LENGTH],
            }
        )
        run.log = lines[-MAX_LOG_LINES:]
    db.session.commit()


def execute_run(run_id: int, fn_ref: str, params: dict[str, Any]) -> TaskStatus | None:
    """Kuyruktaki işi çalıştırır (Huey görevi çağırır; uygulama bağlamı içinde olmalıdır).

    İşi atomik olarak sahiplenir: aynı kayıt iki işçi tarafından alınırsa yalnız biri çalıştırır.
    """
    claimed = db.session.execute(
        update(TaskRun)
        .where(TaskRun.id == run_id, TaskRun.status == TaskStatus.QUEUED)
        .values(status=TaskStatus.RUNNING, started_at=utcnow(), updated_at=utcnow())
    )
    db.session.commit()
    if not claimed.rowcount:
        return None

    run = db.session.get(TaskRun, run_id)
    if run is None:
        return None
    if run.cancel_requested:
        _finish(run_id, TaskStatus.CANCELLED)
        return TaskStatus.CANCELLED
    # İş kuyrukta beklerken hesap kapatılmış olabilir (ör. kötüye kullanımı durdurmak için):
    # kapalı hesap adına hiçbir iş çalışmaz, e-posta gönderilmez.
    if not _owner_is_active(run.user_id):
        _finish(run_id, TaskStatus.CANCELLED, error=_OWNER_INACTIVE_MESSAGE)
        return TaskStatus.CANCELLED

    ctx = TaskContext(run_id=run_id, user_id=run.user_id)
    try:
        fn = _resolve_function(fn_ref)
        fn(ctx, **params)
    except TaskCancelled:
        db.session.rollback()
        _finish(run_id, TaskStatus.CANCELLED, result=ctx.result)
        return TaskStatus.CANCELLED
    except DomainError as exc:
        db.session.rollback()
        _finish(run_id, TaskStatus.FAILED, result=ctx.result, error=exc.message)
        return TaskStatus.FAILED
    except Exception as exc:
        db.session.rollback()
        logger.exception("Görev hata verdi (run_id=%s, fn=%s)", run_id, fn_ref)
        _finish(run_id, TaskStatus.FAILED, result=ctx.result, error=f"Beklenmeyen hata: {type(exc).__name__}")
        return TaskStatus.FAILED

    db.session.commit()
    status = TaskStatus.CANCELLED if ctx._cancel_seen else TaskStatus.DONE
    _finish(run_id, status, result=ctx.result)
    return status


def request_cancel(run_id: int, user_id: int | None) -> bool:
    """İptal ister. Sıradaki iş hemen iptal olur; çalışan iş `ctx.cancelled` denetiminde durur.

    Kayıt kullanıcıya ait değilse ya da iş zaten bittiyse False döner.
    """
    run = db.session.scalars(select(TaskRun).where(TaskRun.id == run_id, TaskRun.user_id == user_id)).first()
    if run is None or not run.is_active:
        return False
    run.cancel_requested = True
    if run.status == TaskStatus.QUEUED:
        run.status = TaskStatus.CANCELLED
        run.finished_at = utcnow()
    db.session.commit()
    return True


def cancel_user_runs(user_id: int, *, commit: bool = True) -> int:
    """Kullanıcının sırada ya da çalışan tüm işleri için iptal ister; etkilenen iş sayısını döner.

    Hesap kapatılırken çağrılır: sıradaki işler hemen iptal olur, çalışanlar bir sonraki
    `ctx.cancelled` denetiminde durur. `commit=False` ise çağıranın işlemine katılır.
    """
    now = utcnow()
    runs = db.session.scalars(
        select(TaskRun).where(
            TaskRun.user_id == user_id, TaskRun.status.in_((TaskStatus.QUEUED, TaskStatus.RUNNING))
        )
    ).all()
    for run in runs:
        run.cancel_requested = True
        if run.status == TaskStatus.QUEUED:
            run.status = TaskStatus.CANCELLED
            run.finished_at = now
    if commit:
        db.session.commit()
    return len(runs)


def active_runs(user_id: int, limit: int = 5) -> list[TaskRun]:
    """Kullanıcının sırada ya da çalışan işleri (durum çubuğu için)."""
    stmt = (
        select(TaskRun)
        .where(TaskRun.user_id == user_id, TaskRun.status.in_((TaskStatus.QUEUED, TaskStatus.RUNNING)))
        .order_by(TaskRun.id.desc())
        .limit(limit)
    )
    return list(db.session.scalars(stmt))


def fail_stale_runs(max_age_hours: int = 6) -> int:
    """Uzun süredir güncellenmeyen "çalışıyor" kayıtlarını başarısız sayar (işçi çökmüş olabilir).

    Ölçüt son güncellemedir (`ctx.log` / `ctx.progress` yeniler); uzun işler arada ilerleme yazmalıdır.
    `system.fail_stale_task_runs` periyodik işi 30 dakikada bir çağırır.
    """
    from datetime import timedelta

    cutoff = utcnow() - timedelta(hours=max_age_hours)
    stale = db.session.scalars(
        select(TaskRun.id).where(TaskRun.status == TaskStatus.RUNNING, TaskRun.updated_at < cutoff)
    ).all()
    for run_id in stale:
        _finish(run_id, TaskStatus.FAILED, error=_INTERRUPTED_MESSAGE)
    return len(stale)


def fail_interrupted_runs() -> int:
    """ "Çalışıyor" görünen tüm kayıtları başarısız sayar.

    Yalnız tek işçi süreci açılırken çağrılır: o anda hiçbir iş çalışmıyordur, kalan kayıtlar
    önceki sürecin yarım bıraktıklarıdır.
    """
    interrupted = db.session.scalars(select(TaskRun.id).where(TaskRun.status == TaskStatus.RUNNING)).all()
    for run_id in interrupted:
        _finish(run_id, TaskStatus.FAILED, error=_INTERRUPTED_MESSAGE)
    return len(interrupted)


# --- Periyodik işler --------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class PeriodicJob:
    name: str
    minutes: int
    fn: Callable[[], Any]


_periodic_jobs: dict[str, PeriodicJob] = {}


def periodic(minutes: int, name: str | None = None) -> Callable[[Callable[[], Any]], Callable[[], Any]]:
    """Modülün `tasks.py` dosyasında periyodik iş tanımlar: `@periodic(minutes=15)`.

    İşlev parametresizdir ve uygulama bağlamında çağrılır. Üretimde Huey tüketicisi zamanı gelince
    çalıştırır; `immediate` kipte yalnız `flask tick` ile tetiklenir.

    `minutes` 1440'ı (bir gün) tam bölmelidir: 1, 2, 3, 4, 5, 6, 8, 10, 12, 15, 20, 30, 60, 120, 180,
    240, 360, 480, 720, 1440 gibi. Zamanlama gece yarısından (UTC) sayıldığı için bölmeyen değerler
    gün dönümünde düzensiz aralık verir. Önceki tur sürerken zamanı gelen tur atlanır.
    """
    minutes = int(minutes)
    if not 1 <= minutes <= 1440:
        raise ValueError("minutes 1 ile 1440 arasında olmalı")
    if 1440 % minutes:
        raise ValueError("minutes 1440'ı tam bölmeli (ör. 5, 15, 30, 60, 720, 1440)")

    def decorator(fn: Callable[[], Any]) -> Callable[[], Any]:
        job_name = (
            name or f"{fn.__module__.removeprefix('app.modules.').removesuffix('.tasks')}.{fn.__name__}"
        )
        _periodic_jobs[job_name] = PeriodicJob(name=job_name, minutes=int(minutes), fn=fn)
        return fn

    return decorator


def periodic_jobs() -> list[PeriodicJob]:
    return sorted(_periodic_jobs.values(), key=lambda job: job.name)


def periodic_lock_name(job_name: str) -> str:
    return f"periodic:{job_name}"


def run_periodic_job(job: PeriodicJob) -> str:
    """Tek bir periyodik işi çalıştırır: "ok" | "skipped" | "error: ...".

    Aynı iş hâlâ çalışıyorsa (önceki tur aralığından uzun sürdüyse) bu tur atlanır; iki işçi aynı
    işi eşzamanlı yürütmez. Hata loglanır, fırlatılmaz.
    """
    from huey.exceptions import TaskLockedException

    from app.tasks import huey

    try:
        lock = huey.lock_task(periodic_lock_name(job.name))
        lock.acquire()
    except TaskLockedException:
        logger.info("Periyodik iş atlandı (önceki tur sürüyor): %s", job.name)
        return "skipped"
    try:
        job.fn()
        db.session.commit()
    except Exception as exc:
        db.session.rollback()
        logger.exception("Periyodik iş hata verdi: %s", job.name)
        return f"error: {type(exc).__name__}"
    finally:
        lock.clear()
    return "ok"


def run_periodic_once(names: list[str] | None = None) -> dict[str, str]:
    """Kayıtlı periyodik işleri bir kez, sırayla çalıştırır (`flask tick`).

    Dönen sözlük: ad -> "ok" | "skipped" | "error: ...".
    """
    results: dict[str, str] = {}
    for job in periodic_jobs():
        if names and job.name not in names:
            continue
        results[job.name] = run_periodic_job(job)
    return results

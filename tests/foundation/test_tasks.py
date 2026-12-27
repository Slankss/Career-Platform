"""Görev çalıştırıcı (`core.tasks`): yaşam döngüsü, günlük, ilerleme, iptal ve periyodik kayıt."""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import func, select

from app.core import tasks
from app.core.enums import TaskStatus
from app.core.errors import DomainError
from app.extensions import db
from app.models import Company
from app.models.user import User
from tests import factories

# --- Görev gövdeleri (modül düzeyinde: işçi süreci adla çözer) ---------------------------------


def task_ok(ctx: tasks.TaskContext, count: int = 3) -> None:
    ctx.log("Başladı")
    for index in range(count):
        ctx.progress(index + 1, count)
    ctx.log("Bir uyarı", "warn")
    ctx.result["processed"] = count


def task_boom(ctx: tasks.TaskContext) -> None:
    ctx.log("Yarıya kadar geldi")
    ctx.result["partial"] = 1
    raise ValueError("gizli-ic-ayrinti")


def task_domain_error(ctx: tasks.TaskContext) -> None:
    raise DomainError("Gönderim hesabı tanımlı değil.")


def task_cancel_itself(ctx: tasks.TaskContext) -> None:
    ctx.log("İlk adım")
    tasks.request_cancel(ctx.run_id, ctx.user_id)
    ctx.check_cancelled()
    ctx.log("Buraya gelinmemeli")


def task_polite_cancel(ctx: tasks.TaskContext) -> None:
    tasks.request_cancel(ctx.run_id, ctx.user_id)
    for index in range(10):
        if ctx.cancelled:
            ctx.result["stopped_at"] = index
            return
        ctx.progress(index + 1, 10)


def task_writes_then_fails(ctx: tasks.TaskContext, owner_id: int) -> None:
    db.session.add(Company(user_id=owner_id, name="Yarım kayıt", name_norm="yarim kayit"))
    db.session.flush()
    raise RuntimeError("geri alınmalı")


def task_counts_companies(ctx: tasks.TaskContext) -> None:
    ctx.result["companies"] = db.session.scalar(select(func.count()).select_from(Company))


def task_many_lines(ctx: tasks.TaskContext) -> None:
    for index in range(tasks.MAX_LOG_LINES + 20):
        ctx.log(f"satır {index}")


class TestLifecycle:
    def test_success(self, user, frozen_time):
        run = tasks.start_task(user.id, "demo", "Örnek iş", task_ok, count=4)
        assert run.status == TaskStatus.DONE
        assert run.user_id == user.id
        assert (run.kind, run.title) == ("demo", "Örnek iş")
        assert run.started_at is not None
        assert run.finished_at is not None
        assert (run.progress_current, run.progress_total) == (4, 4)
        assert run.result == {"processed": 4}
        assert [line["msg"] for line in run.log] == ["Başladı", "Bir uyarı"]
        assert [line["level"] for line in run.log] == ["info", "warn"]
        assert run.log[0]["t"].startswith("2026-01-15T09:00:00")
        assert run.error is None
        assert not run.is_active

    def test_failure_is_recorded_without_leaking_details(self, user):
        run = tasks.start_task(user.id, "demo", "Bozuk iş", task_boom)
        assert run.status == TaskStatus.FAILED
        assert run.finished_at is not None
        assert run.error == "Beklenmeyen hata: ValueError"
        assert "gizli-ic-ayrinti" not in str(run.log)
        assert run.log[-1]["level"] == "error"
        assert run.log[0]["msg"] == "Yarıya kadar geldi"
        assert run.result == {"partial": 1}

    def test_domain_error_message_is_shown_to_user(self, user):
        run = tasks.start_task(user.id, "demo", "İş", task_domain_error)
        assert run.status == TaskStatus.FAILED
        assert run.error == "Gönderim hesabı tanımlı değil."
        assert run.log[-1]["msg"] == "Gönderim hesabı tanımlı değil."

    def test_failure_rolls_back_task_writes(self, user):
        run = tasks.start_task(user.id, "demo", "İş", task_writes_then_fails, owner_id=user.id)
        assert run.status == TaskStatus.FAILED
        assert db.session.scalar(select(func.count()).select_from(Company)) == 0

    def test_reserved_parameter_names_are_rejected_by_python(self, user):
        """Görev parametreleri `user_id`, `kind`, `title`, `fn` adlarını kullanamaz."""
        with pytest.raises(TypeError):
            tasks.start_task(user.id, "demo", "İş", task_ok, user_id=user.id)

    def test_start_task_commits_callers_pending_work(self, user):
        """Görev ayrı oturumda çalışır; çağıranın commit edilmemiş verisi görev başlamadan yazılır."""
        db.session.add(Company(user_id=user.id, name="Bekleyen", name_norm="bekleyen"))
        run = tasks.start_task(user.id, "demo", "İş", task_counts_companies)
        assert run.result == {"companies": 1}

    def test_cancel_via_exception(self, user):
        run = tasks.start_task(user.id, "demo", "İş", task_cancel_itself)
        assert run.status == TaskStatus.CANCELLED
        assert run.cancel_requested is True
        assert [line["msg"] for line in run.log] == ["İlk adım"]

    def test_cancel_via_polling(self, user):
        run = tasks.start_task(user.id, "demo", "İş", task_polite_cancel)
        assert run.status == TaskStatus.CANCELLED
        assert run.result == {"stopped_at": 0}

    def test_log_is_capped(self, user):
        run = tasks.start_task(user.id, "demo", "İş", task_many_lines)
        assert len(run.log) == tasks.MAX_LOG_LINES
        assert run.log[-1]["msg"] == f"satır {tasks.MAX_LOG_LINES + 19}"

    def test_system_task_without_user(self, app):
        run = tasks.start_task(None, "system", "Sistem işi", task_ok)
        assert run.status == TaskStatus.DONE
        assert run.user_id is None

    def test_unknown_log_level_falls_back_to_info(self, user):
        run = factories.make_task_run(user, status="running")
        tasks.TaskContext(run_id=run.id, user_id=user.id).log("mesaj", "garip")
        db.session.refresh(run)
        assert run.log[-1]["level"] == "info"


class TestExecuteRun:
    def test_run_is_claimed_only_once(self, user):
        run = factories.make_task_run(user, status="queued")
        ref = tasks._function_ref(task_ok)
        assert tasks.execute_run(run.id, ref, {}) == TaskStatus.DONE
        assert tasks.execute_run(run.id, ref, {}) is None

    def test_cancelled_before_start_never_runs(self, user):
        run = factories.make_task_run(user, status="queued")
        assert tasks.request_cancel(run.id, user.id) is True
        db.session.refresh(run)
        assert run.status == TaskStatus.CANCELLED
        assert tasks.execute_run(run.id, tasks._function_ref(task_ok), {}) is None
        db.session.refresh(run)
        assert run.log in ([], None)

    def test_unresolvable_function_fails_the_run(self, user):
        run = factories.make_task_run(user, status="queued")
        assert tasks.execute_run(run.id, "os:system", {}) == TaskStatus.FAILED
        db.session.refresh(run)
        assert run.status == TaskStatus.FAILED

    def test_function_reference_must_live_in_app_or_tests(self):
        with pytest.raises(LookupError):
            tasks._resolve_function("subprocess:run")
        assert tasks._resolve_function("tests.foundation.test_tasks:task_ok") is task_ok


_calls: list[int] = []


def task_records_call(ctx: tasks.TaskContext) -> None:
    _calls.append(ctx.run_id)


def task_owner_closed_midway(ctx: tasks.TaskContext) -> None:
    """Gönderim döngüsü gibi: her adımda `ctx.cancelled` denetler; ikinci adımdan önce hesap kapatılır."""
    for index in range(5):
        if ctx.cancelled:
            ctx.result["stopped_at"] = index
            return
        _calls.append(index)
        if index == 1:
            db.session.get(User, ctx.user_id).is_active = False
            db.session.commit()


class TestOwnerMustBeActive:
    """Kapatılan hesabın işleri çalışmaz (kuyrukta bekleyen "şimdi gönder" dahil)."""

    @pytest.fixture(autouse=True)
    def _reset_calls(self):
        _calls.clear()

    def _ref(self, fn) -> str:
        return tasks._function_ref(fn)

    def test_queued_run_of_a_deactivated_user_is_cancelled_without_running(self, user):
        run = factories.make_task_run(user, status="queued")
        user.is_active = False
        db.session.commit()
        status = tasks.execute_run(run.id, self._ref(task_records_call), {})
        assert status == TaskStatus.CANCELLED
        assert _calls == []
        db.session.refresh(run)
        assert run.status == TaskStatus.CANCELLED
        assert run.finished_at is not None
        assert run.error == "Hesap kapalı olduğu için iş çalıştırılmadı."

    def test_queued_run_of_an_active_user_still_runs(self, user):
        run = factories.make_task_run(user, status="queued")
        assert tasks.execute_run(run.id, self._ref(task_records_call), {}) == TaskStatus.DONE
        assert _calls == [run.id]

    def test_system_run_without_owner_is_unaffected(self, app):
        run = factories.make_task_run(None, status="queued")
        assert tasks.execute_run(run.id, self._ref(task_records_call), {}) == TaskStatus.DONE
        assert _calls == [run.id]

    def test_running_task_stops_at_next_check_after_owner_is_deactivated(self, user):
        run = tasks.start_task(user.id, "demo", "Uzun iş", task_owner_closed_midway)
        assert _calls == [0, 1]
        assert run.status == TaskStatus.CANCELLED
        assert run.result == {"stopped_at": 2}

    def test_cancel_user_runs_marks_every_active_run_of_that_user(self, user, other_user):
        queued = factories.make_task_run(user, status="queued")
        running = factories.make_task_run(user, status="running")
        done = factories.make_task_run(user, status="done")
        foreign = factories.make_task_run(other_user, status="running")
        assert tasks.cancel_user_runs(user.id) == 2
        for row in (queued, running, done, foreign):
            db.session.refresh(row)
        assert queued.status == TaskStatus.CANCELLED
        assert queued.finished_at is not None
        assert (running.status, running.cancel_requested) == (TaskStatus.RUNNING, True)
        assert (done.status, done.cancel_requested) == (TaskStatus.DONE, False)
        assert (foreign.status, foreign.cancel_requested) == (TaskStatus.RUNNING, False)
        # Sıradan çıkarılan iş, işçi onu sonradan alsa da çalışmaz.
        assert tasks.execute_run(queued.id, self._ref(task_records_call), {}) is None
        assert _calls == []


class TestCancelAndHousekeeping:
    def test_only_owner_can_cancel(self, user, other_user):
        run = factories.make_task_run(user, status="running")
        assert tasks.request_cancel(run.id, other_user.id) is False
        db.session.refresh(run)
        assert run.cancel_requested is False
        assert tasks.request_cancel(run.id, user.id) is True

    def test_finished_run_cannot_be_cancelled(self, user):
        run = factories.make_task_run(user, status="done")
        assert tasks.request_cancel(run.id, user.id) is False

    def test_active_runs(self, user, other_user):
        queued = factories.make_task_run(user, status="queued")
        running = factories.make_task_run(user, status="running")
        factories.make_task_run(user, status="done")
        factories.make_task_run(other_user, status="running")
        assert [run.id for run in tasks.active_runs(user.id)] == [running.id, queued.id]

    def test_stale_runs_are_failed(self, user, frozen_time):
        stale = factories.make_task_run(user, status="running")
        frozen_time.tick(timedelta(hours=7))
        fresh = factories.make_task_run(user, status="running")
        assert tasks.fail_stale_runs(max_age_hours=6) == 1
        db.session.refresh(stale)
        db.session.refresh(fresh)
        assert stale.status == TaskStatus.FAILED
        assert "yarıda kaldı" in stale.error
        assert fresh.status == TaskStatus.RUNNING


class TestPeriodic:
    @pytest.fixture
    def registry(self, monkeypatch):
        """Kayıt süreç genelidir; testin eklediği işler sonrakine sızmasın."""
        jobs = dict(tasks._periodic_jobs)
        monkeypatch.setattr(tasks, "_periodic_jobs", jobs)
        return jobs

    def test_decorator_registers_with_derived_name(self, app, registry):
        calls = []

        @tasks.periodic(minutes=15)
        def refresh_feeds() -> None:
            calls.append("x")

        name = f"{refresh_feeds.__module__}.refresh_feeds"
        assert registry[name].minutes == 15
        assert tasks.run_periodic_once([name]) == {name: "ok"}
        assert calls == ["x"]

    def test_explicit_name_and_bounds(self, registry):
        @tasks.periodic(minutes=5, name="demo.sync")
        def sync() -> None:
            return None

        assert "demo.sync" in [job.name for job in tasks.periodic_jobs()]
        with pytest.raises(ValueError):
            tasks.periodic(minutes=0)
        with pytest.raises(ValueError):
            tasks.periodic(minutes=1441)

    def test_failing_job_does_not_stop_the_others(self, app, registry):
        calls = []

        @tasks.periodic(minutes=1, name="a.fails")
        def fails() -> None:
            raise RuntimeError("bozuk")

        @tasks.periodic(minutes=1, name="b.works")
        def works() -> None:
            calls.append("works")

        results = tasks.run_periodic_once(["a.fails", "b.works"])
        assert results == {"a.fails": "error: RuntimeError", "b.works": "ok"}
        assert calls == ["works"]

    def test_module_jobs_are_registered_by_create_app(self, app):
        names = [job.name for job in tasks.periodic_jobs()]
        assert "auth.purge_login_attempts" in names
        assert "auth.purge_expired_invites" in names

    def test_periodic_jobs_do_not_run_on_their_own_in_immediate_mode(self, app):
        """`TASKS_IMMEDIATE=1` iken zamanlayıcı yoktur; işler yalnız `flask tick` ile çalışır."""
        huey = app.extensions["huey"]
        assert huey.immediate is True
        assert app.config["TASKS_IMMEDIATE"] is True

    def test_huey_wrapper_runs_in_app_context(self, app):
        from flask import current_app

        from app.tasks import task

        seen = []

        @task(name="tests.context_probe")
        def probe(value: int) -> None:
            seen.append((current_app.name, value))

        probe(7)
        assert seen == [(app.name, 7)]

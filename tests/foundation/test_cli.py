"""Komut satırı: kullanıcı ve davet yönetimi, `tick`, `init-db`."""

from __future__ import annotations

from sqlalchemy import inspect, select

from app.core import tasks
from app.extensions import db
from app.models import Invite, LoginAttempt, User
from app.modules.auth import service
from app.security import ratelimit
from tests.factories import DEFAULT_PASSWORD

GOOD = "guclu-parola-2026"


class TestUsers:
    def test_create_user_prompts_for_password(self, app):
        runner = app.test_cli_runner()
        result = runner.invoke(
            args=["users", "create", "Yeni@Example.com", "--name", "Yeni Kişi"], input=f"{GOOD}\n{GOOD}\n"
        )
        assert result.exit_code == 0, result.output
        assert "Oluşturuldu: yeni@example.com (kullanıcı" in result.output
        assert GOOD not in result.output
        created = service.get_user_by_email("yeni@example.com")
        assert created.display_name == "Yeni Kişi"
        assert created.is_admin is False
        assert created.check_password(GOOD)

    def test_create_admin(self, app):
        result = app.test_cli_runner().invoke(
            args=["users", "create", "admin@example.com", "--admin"], input=f"{GOOD}\n{GOOD}\n"
        )
        assert result.exit_code == 0, result.output
        assert "yönetici" in result.output
        assert service.get_user_by_email("admin@example.com").is_admin is True

    def test_password_is_not_a_command_line_argument(self, app):
        """Parola kabuk geçmişine ve süreç listesine düşmesin diye seçenek olarak verilemez."""
        result = app.test_cli_runner().invoke(args=["users", "create", "a@example.com", "--password", GOOD])
        assert result.exit_code != 0
        assert db.session.scalar(select(User)) is None

    def test_weak_password_and_duplicates_are_refused(self, app, user):
        runner = app.test_cli_runner()
        weak = runner.invoke(args=["users", "create", "zayif@example.com"], input="kisa\nkisa\n")
        assert weak.exit_code != 0
        assert "en az 10 karakter" in weak.output
        duplicate = runner.invoke(args=["users", "create", user.email], input=f"{GOOD}\n{GOOD}\n")
        assert duplicate.exit_code != 0
        assert len(db.session.scalars(select(User)).all()) == 1

    def test_list(self, app, user, admin_user):
        result = app.test_cli_runner().invoke(args=["users", "list"])
        assert result.exit_code == 0
        assert user.email in result.output
        assert admin_user.email in result.output
        assert "yönetici" in result.output
        assert "scrypt" not in result.output

    def test_list_when_empty_explains_first_step(self, app):
        result = app.test_cli_runner().invoke(args=["users", "list"])
        assert "flask users create --admin" in result.output

    def test_set_password_invalidates_sessions(self, app, client, user, login):
        login(client, user)
        assert client.get("/").status_code == 200
        result = app.test_cli_runner().invoke(
            args=["users", "set-password", user.email], input=f"{GOOD}\n{GOOD}\n"
        )
        assert result.exit_code == 0, result.output
        db.session.refresh(user)
        assert user.check_password(GOOD)
        assert not user.check_password(DEFAULT_PASSWORD)
        assert client.get("/").status_code == 302

    def test_set_password_for_unknown_user(self, app):
        result = app.test_cli_runner().invoke(
            args=["users", "set-password", "yok@example.com"], input=f"{GOOD}\n{GOOD}\n"
        )
        assert result.exit_code != 0
        assert "kullanıcı yok" in result.output


class TestInvites:
    def test_create_prints_registration_path(self, app):
        result = app.test_cli_runner().invoke(
            args=["invites", "create", "--email", "Davetli@Example.com", "--days", "3"]
        )
        assert result.exit_code == 0, result.output
        invite = db.session.scalars(select(Invite)).one()
        assert f"/auth/register/{invite.token}" in result.output
        assert invite.email == "davetli@example.com"
        assert len(invite.token) >= 32

    def test_invalid_days(self, app):
        result = app.test_cli_runner().invoke(args=["invites", "create", "--days", "0"])
        assert result.exit_code != 0
        assert db.session.scalar(select(Invite)) is None


class TestTick:
    def test_list_shows_registered_jobs(self, app):
        result = app.test_cli_runner().invoke(args=["tick", "--list"])
        assert result.exit_code == 0
        assert "auth.purge_login_attempts" in result.output
        assert "dk" in result.output

    def test_tick_runs_periodic_jobs(self, app, frozen_time):
        ratelimit.record("10.0.0.1", "a@example.com", False)
        frozen_time.tick(ratelimit.RETENTION.total_seconds() + 3600)
        result = app.test_cli_runner().invoke(args=["tick"])
        assert result.exit_code == 0, result.output
        assert "auth.purge_login_attempts\tok" in result.output
        assert db.session.scalar(select(LoginAttempt)) is None

    def test_single_job_and_failure_exit_code(self, app, monkeypatch):
        jobs = dict(tasks._periodic_jobs)
        monkeypatch.setattr(tasks, "_periodic_jobs", jobs)

        @tasks.periodic(minutes=1, name="demo.fails")
        def fails() -> None:
            raise RuntimeError("bozuk")

        runner = app.test_cli_runner()
        only = runner.invoke(args=["tick", "--job", "auth.purge_expired_invites"])
        assert only.exit_code == 0
        assert only.output.strip() == "auth.purge_expired_invites\tok"
        failing = runner.invoke(args=["tick", "--job", "demo.fails"])
        assert failing.exit_code == 1
        assert "demo.fails\terror: RuntimeError" in failing.output
        assert "bozuk" not in failing.output

    def test_unknown_job_name(self, app):
        result = app.test_cli_runner().invoke(args=["tick", "--job", "olmayan.is"])
        assert "Çalıştırılacak periyodik iş yok." in result.output


class TestInitDb:
    def test_creates_tables_in_an_empty_data_dir(self, tmp_path):
        from app import create_app
        from app.config import TestConfig
        from tests.conftest import _reset_registries

        _reset_registries()
        application = create_app(TestConfig(tmp_path / "bos"))
        assert not (tmp_path / "bos" / "app.db").exists()
        result = application.test_cli_runner().invoke(args=["init-db"])
        assert result.exit_code == 0, result.output
        assert "Tablolar hazır." in result.output
        with application.app_context():
            assert "users" in inspect(db.engine).get_table_names()
            db.session.remove()
            db.engine.dispose()

    def test_is_idempotent_and_keeps_data(self, app, user):
        result = app.test_cli_runner().invoke(args=["init-db"])
        assert result.exit_code == 0
        assert service.get_user_by_email(user.email) is not None

    def test_legacy_import_group_is_reserved(self, app):
        result = app.test_cli_runner().invoke(args=["legacy-import", "--help"])
        assert result.exit_code == 0

"""Yönetici: hesap kilidini kaldırma, iki adımlı doğrulamayı sıfırlama, terminal yapay zekâ izni."""

from __future__ import annotations

from sqlalchemy import select

from app.extensions import db
from app.models.user import AuditLog
from app.modules.auth import service as auth_service
from app.security import mfa
from tests.factories import DEFAULT_PASSWORD

WRONG = "yanlis-parola-123"


def _lock(app, user) -> None:
    attacker = app.test_client()
    for _ in range(auth_service.MAX_FAILED_LOGINS):
        attacker.post("/auth/login", data={"email": user.email, "password": WRONG})
    db.session.refresh(user)
    assert user.is_locked


def _enroll(user) -> str:
    secret = mfa.new_secret()
    auth_service.mfa_enroll(user, secret, mfa.code_at(secret, mfa.current_step()), None)
    return secret


def _last_action(target_id: int) -> AuditLog:
    return db.session.scalars(
        select(AuditLog).where(AuditLog.target_id == target_id).order_by(AuditLog.id.desc())
    ).first()


class TestUnlock:
    def test_admin_unlocks_and_user_can_log_in_again(self, app, client, admin_user, user, login, frozen_time):
        _lock(app, user)
        login(client, admin_user)
        page = client.get("/admin/").get_data(as_text=True)
        assert "Kilitli" in page
        assert f"/admin/users/{user.id}/unlock" in page

        response = client.post(f"/admin/users/{user.id}/unlock")
        assert response.status_code == 302
        db.session.refresh(user)
        assert not user.is_locked
        assert user.failed_logins == 0
        entry = _last_action(user.id)
        assert (entry.action, entry.user_id) == ("admin.account_unlocked", admin_user.id)

        # Kilit kalkınca süreli deneme sınırı yüzünden beklemek gerekmemeli: başka bir adresten giriş.
        fresh = app.test_client()
        done = fresh.post(
            "/auth/login",
            data={"email": user.email, "password": DEFAULT_PASSWORD},
            environ_base={"REMOTE_ADDR": "10.7.7.7"},
        )
        assert done.status_code == 302

    def test_unlock_is_offered_only_for_locked_accounts(self, client, admin_user, user, login):
        login(client, admin_user)
        page = client.get("/admin/").get_data(as_text=True)
        assert f"/admin/users/{user.id}/unlock" not in page
        assert client.post(f"/admin/users/{user.id}/unlock").status_code == 302
        assert _last_action(user.id) is None

    def test_unknown_user_is_404(self, client, admin_user, login):
        login(client, admin_user)
        for action in ("unlock", "mfa-reset", "ai"):
            assert client.post(f"/admin/users/99999/{action}").status_code == 404

    def test_locked_admin_can_be_rescued_from_the_server(self, app, admin_user, frozen_time):
        _lock(app, admin_user)
        result = app.test_cli_runner().invoke(args=["users", "unlock", admin_user.email.upper()])
        assert result.exit_code == 0, result.output
        db.session.refresh(admin_user)
        assert not admin_user.is_locked
        assert admin_user.failed_logins == 0
        assert _last_action(admin_user.id).data == {"via": "cli"}

    def test_cli_refuses_unknown_email(self, app):
        runner = app.test_cli_runner()
        assert runner.invoke(args=["users", "unlock", "yok@example.com"]).exit_code != 0
        assert runner.invoke(args=["users", "reset-mfa", "yok@example.com"]).exit_code != 0

    def test_cli_list_shows_security_flags(self, app, user, other_user, frozen_time):
        _lock(app, user)
        _enroll(other_user)
        other_user.ai_terminal_allowed = True
        db.session.commit()
        lines = app.test_cli_runner().invoke(args=["users", "list"]).output.splitlines()
        mine = next(line for line in lines if user.email in line)
        theirs = next(line for line in lines if other_user.email in line)
        assert "kilitli" in mine
        assert "doğrulama yok" in mine
        assert "terminal yz" in theirs
        assert "doğrulama yok" not in theirs
        assert "kilitli" not in theirs


class TestMfaReset:
    def test_admin_reset_clears_mfa_and_ends_sessions(
        self, app, client, admin_user, user, login, frozen_time
    ):
        _enroll(user)
        theirs = login(app.test_client(), user)
        assert theirs.get("/").status_code == 200
        login(client, admin_user)
        assert f"/admin/users/{user.id}/mfa-reset" in client.get("/admin/").get_data(as_text=True)

        assert client.post(f"/admin/users/{user.id}/mfa-reset").status_code == 302
        db.session.refresh(user)
        assert not user.mfa_enabled
        assert user.mfa_secret_enc is None
        assert user.mfa_recovery_enc is None
        assert user.mfa_last_step is None
        assert theirs.get("/", follow_redirects=False).status_code == 302
        assert _last_action(user.id).action == "admin.mfa_reset"

    def test_reset_is_not_offered_without_mfa(self, client, admin_user, user, login):
        login(client, admin_user)
        page = client.get("/admin/").get_data(as_text=True)
        assert f"/admin/users/{user.id}/mfa-reset" not in page
        assert "Doğrulama kurulmamış" in page

    def test_cli_reset(self, app, user, frozen_time):
        _enroll(user)
        nonce = user.session_nonce
        result = app.test_cli_runner().invoke(args=["users", "reset-mfa", user.email])
        assert result.exit_code == 0, result.output
        db.session.refresh(user)
        assert not user.mfa_enabled
        assert user.session_nonce != nonce

    def test_admin_never_sees_secrets(self, client, admin_user, user, login, frozen_time):
        secret = _enroll(user)
        login(client, admin_user)
        for path in ("/admin/", "/admin/audit"):
            assert secret not in client.get(path).get_data(as_text=True)


class TestTerminalPermission:
    def test_grant_and_revoke(self, client, admin_user, user, login):
        login(client, admin_user)
        assert not user.ai_terminal_allowed
        assert client.post(f"/admin/users/{user.id}/ai", query_string={"value": "1"}).status_code == 302
        db.session.refresh(user)
        assert user.ai_terminal_allowed
        assert _last_action(user.id).action == "admin.ai_terminal_granted"
        page = client.get("/admin/").get_data(as_text=True)
        assert "Terminal YZ" in page

        assert client.post(f"/admin/users/{user.id}/ai", query_string={"value": "0"}).status_code == 302
        db.session.refresh(user)
        assert not user.ai_terminal_allowed
        assert _last_action(user.id).action == "admin.ai_terminal_revoked"

    def test_missing_value_means_revoke(self, client, admin_user, user, login):
        user.ai_terminal_allowed = True
        db.session.commit()
        login(client, admin_user)
        client.post(f"/admin/users/{user.id}/ai")
        db.session.refresh(user)
        assert not user.ai_terminal_allowed

    def test_new_accounts_start_without_permission(self, admin_user, user):
        assert not user.ai_terminal_allowed
        assert not admin_user.ai_terminal_allowed

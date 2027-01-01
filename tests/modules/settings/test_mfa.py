"""Ayarlar → Güvenlik: iki adımlı doğrulama durumu, kurtarma kodlarını yenileme, kurulumu sıfırlama."""

from __future__ import annotations

import re

from app.extensions import db
from app.modules.auth import service as auth_service
from app.security import mfa
from tests.factories import DEFAULT_PASSWORD


def _enroll(user) -> list[str]:
    secret = mfa.new_secret()
    return auth_service.mfa_enroll(user, secret, mfa.code_at(secret, mfa.current_step()), None)


def _codes(page: str) -> list[str]:
    """Kurtarma kodları satır başına bir tane basılır (CSS sınıf adlarıyla karışmasın)."""
    return re.findall(r"(?m)^\s*(?:<[^>]+>)?([a-z2-9]{5}-[a-z2-9]{5})(?:</[^>]+>)?\s*$", page)


class TestSecurityPage:
    def test_shows_status(self, client, user, login, frozen_time):
        login(client, user)
        assert "İki adımlı doğrulama" in client.get("/settings/security").get_data(as_text=True)
        _enroll(user)
        page = client.get("/settings/security").get_data(as_text=True)
        assert "/settings/security/mfa/codes" in page
        assert "/settings/security/mfa/reset" in page
        assert str(mfa.RECOVERY_CODE_COUNT) in page


class TestRenewCodes:
    def test_new_codes_replace_the_old_ones(self, client, user, login, frozen_time):
        old = _enroll(user)
        login(client, user)
        response = client.post("/settings/security/mfa/codes", data={"mfa_password": DEFAULT_PASSWORD})
        assert response.status_code == 200
        assert response.headers["Cache-Control"] == "no-store"
        new = _codes(response.get_data(as_text=True))
        assert len(set(new)) == mfa.RECOVERY_CODE_COUNT
        assert not set(new) & set(old)

        fresh = client.application.test_client()
        fresh.post("/auth/login", data={"email": user.email, "password": DEFAULT_PASSWORD})
        assert fresh.post("/auth/mfa/verify", data={"code": old[0]}).status_code == 401
        assert fresh.post("/auth/mfa/verify", data={"code": new[0]}).status_code == 302

    def test_wrong_password_changes_nothing(self, client, user, login, frozen_time):
        old = _enroll(user)
        stored = user.mfa_recovery_enc
        login(client, user)
        response = client.post("/settings/security/mfa/codes", data={"mfa_password": "yanlis-parola-123"})
        assert response.status_code >= 400
        assert not _codes(response.get_data(as_text=True))
        db.session.refresh(user)
        assert user.mfa_recovery_enc == stored
        assert auth_service.recovery_codes_left(user) == len(old)

    def test_without_mfa_there_is_nothing_to_renew(self, client, user, login):
        login(client, user)
        response = client.post("/settings/security/mfa/codes", data={"mfa_password": DEFAULT_PASSWORD})
        assert response.status_code >= 400
        db.session.refresh(user)
        assert user.mfa_recovery_enc is None

    def test_requires_login(self, client, user):
        response = client.post("/settings/security/mfa/codes", data={"mfa_password": DEFAULT_PASSWORD})
        assert response.status_code in (302, 401)


class TestResetOwn:
    def test_reset_removes_mfa_and_logs_out(self, client, user, login, frozen_time):
        _enroll(user)
        login(client, user)
        response = client.post("/settings/security/mfa/reset", data={"mfa_password": DEFAULT_PASSWORD})
        assert response.status_code == 302
        assert "/auth/login" in response.headers["Location"]
        db.session.refresh(user)
        assert not user.mfa_enabled
        assert user.mfa_secret_enc is None
        assert client.get("/", follow_redirects=False).status_code == 302

    def test_wrong_password_keeps_mfa(self, client, user, login, frozen_time):
        _enroll(user)
        login(client, user)
        response = client.post("/settings/security/mfa/reset", data={"mfa_password": "yanlis-parola-123"})
        assert response.status_code >= 400
        db.session.refresh(user)
        assert user.mfa_enabled
        assert client.get("/").status_code == 200

    def test_other_users_are_untouched(self, client, user, other_user, login, frozen_time):
        _enroll(user)
        _enroll(other_user)
        login(client, user)
        client.post("/settings/security/mfa/reset", data={"mfa_password": DEFAULT_PASSWORD})
        db.session.refresh(other_user)
        assert other_user.mfa_enabled

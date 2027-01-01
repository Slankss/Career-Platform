"""İki adımlı doğrulama ve hesap kilidi: kod üretimi, zorunlu kurulum, giriş adımları, kilit."""

from __future__ import annotations

import re
from datetime import timedelta
from urllib.parse import parse_qs, urlsplit

import pytest
from sqlalchemy import select

from app.extensions import db
from app.models.user import AuditLog, User
from app.modules.auth import service
from app.security import mfa, ratelimit
from tests import factories
from tests.factories import DEFAULT_PASSWORD

# RFC 6238 Ek B (SHA1): anahtar "12345678901234567890".
RFC_SECRET = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"
WRONG = "yanlis-parola-123"


def _actions(user_id: int) -> list[str]:
    mine = (AuditLog.target_id == user_id) | (AuditLog.user_id == user_id)
    rows = db.session.scalars(select(AuditLog).where(mine).order_by(AuditLog.id))
    return [row.action for row in rows]


def _login(client, email, password=DEFAULT_PASSWORD, **extra):
    return client.post("/auth/login", data={"email": email, "password": password, **extra})


def _setup_secret(page: str) -> str:
    match = re.search(r"(?<![A-Z2-7])([A-Z2-7]{4}(?: [A-Z2-7]{4}){7})(?![A-Z2-7])", page)
    assert match, "kurulum sayfasında anahtar yok"
    return match.group(1).replace(" ", "")


def _now_code(secret: str, offset: int = 0) -> str:
    return mfa.code_at(secret, mfa.current_step() + offset)


def _enroll(user: User) -> tuple[str, list[str]]:
    secret = mfa.new_secret()
    codes = service.mfa_enroll(user, secret, _now_code(secret), "127.0.0.1")
    return secret, codes


class TestTotp:
    @pytest.mark.parametrize(
        ("moment", "code"),
        [(59, "287082"), (1111111109, "081804"), (1234567890, "005924"), (2000000000, "279037")],
    )
    def test_rfc6238_vectors(self, moment, code):
        assert mfa.code_at(RFC_SECRET, moment // 30) == code
        assert mfa.verify(RFC_SECRET, code, at=moment) == moment // 30

    def test_accepts_one_step_of_drift_only(self):
        step = 1111111109 // 30
        code = mfa.code_at(RFC_SECRET, step)
        assert mfa.verify(RFC_SECRET, code, at=(step + 1) * 30) == step
        assert mfa.verify(RFC_SECRET, code, at=(step - 1) * 30) == step
        assert mfa.verify(RFC_SECRET, code, at=(step + 2) * 30) is None
        assert mfa.verify(RFC_SECRET, code, at=(step - 2) * 30) is None

    def test_used_step_is_not_accepted_again(self):
        step = 1111111109 // 30
        code = mfa.code_at(RFC_SECRET, step)
        assert mfa.verify(RFC_SECRET, code, at=step * 30, last_step=step) is None
        assert mfa.verify(RFC_SECRET, code, at=step * 30, last_step=step + 3) is None
        assert mfa.verify(RFC_SECRET, code, at=step * 30, last_step=step - 1) == step

    @pytest.mark.parametrize("code", ["", None, "12345", "1234567", "abcdef", "١٢٣٤٥٦", "12 34 5"])
    def test_malformed_codes_are_rejected(self, code):
        assert mfa.verify(RFC_SECRET, code, at=59) is None

    def test_spaces_and_dashes_are_ignored(self):
        assert mfa.verify(RFC_SECRET, "287 082", at=59) == 1
        assert mfa.verify(RFC_SECRET, "287-082", at=59) == 1

    def test_bad_secret_never_verifies(self):
        assert mfa.verify("!!!", "287082", at=59) is None
        assert mfa.verify("", "287082", at=59) is None

    def test_new_secret_is_160_bits_of_base32(self):
        first, second = mfa.new_secret(), mfa.new_secret()
        assert first != second
        assert re.fullmatch(r"[A-Z2-7]{32}", first)

    def test_provisioning_uri(self):
        uri = mfa.provisioning_uri(RFC_SECRET, "ayşe+iş@example.com", "Kariyer & Co")
        parts = urlsplit(uri)
        assert (parts.scheme, parts.netloc) == ("otpauth", "totp")
        query = parse_qs(parts.query)
        assert query["secret"] == [RFC_SECRET]
        assert query["issuer"] == ["Kariyer & Co"]
        assert (query["digits"], query["period"], query["algorithm"]) == (["6"], ["30"], ["SHA1"])
        assert " " not in uri
        assert "&Co" not in uri.replace("%26", "")

    def test_qr_is_an_inline_svg_image(self):
        data = mfa.qr_data_uri(mfa.provisioning_uri(RFC_SECRET, "a@example.com", "Kariyer"))
        assert data.startswith("data:image/svg+xml")
        assert "script" not in data.lower()

    def test_recovery_codes(self):
        codes = mfa.new_recovery_codes()
        assert len(codes) == len(set(codes)) == mfa.RECOVERY_CODE_COUNT
        assert all(re.fullmatch(r"[a-z2-9]{5}-[a-z2-9]{5}", code) for code in codes)
        assert not any(mfa.is_totp_shaped(code) for code in codes)
        assert mfa.hash_recovery_code(codes[0].upper().replace("-", " ")) == mfa.hash_recovery_code(codes[0])
        assert mfa.hash_recovery_code(codes[0]) != mfa.hash_recovery_code(codes[1])


class TestAccountLock:
    def test_fifth_wrong_password_locks_the_account(self, client, user, frozen_time):
        for _ in range(service.MAX_FAILED_LOGINS - 1):
            assert _login(client, user.email, WRONG).status_code == 401
        response = _login(client, user.email, WRONG)
        assert response.status_code == 403
        assert "kilitlendi" in response.get_data(as_text=True)
        db.session.refresh(user)
        assert user.is_locked
        assert user.failed_logins == service.MAX_FAILED_LOGINS
        assert "auth.account_locked" in _actions(user.id)

    def test_locked_account_refuses_the_correct_password_forever(self, client, user, frozen_time):
        for _ in range(service.MAX_FAILED_LOGINS):
            _login(client, user.email, WRONG)
        frozen_time.tick(timedelta(days=400))
        response = _login(client, user.email)
        assert response.status_code == 403
        assert "yönetici" in response.get_data(as_text=True)
        assert client.get("/").status_code == 302

    def test_lock_holds_from_another_address(self, client, user, frozen_time):
        for _ in range(service.MAX_FAILED_LOGINS):
            _login(client, user.email, WRONG)
        response = client.post(
            "/auth/login",
            data={"email": user.email, "password": DEFAULT_PASSWORD},
            environ_base={"REMOTE_ADDR": "10.9.9.9"},
        )
        assert response.status_code == 403

    def test_failures_from_different_addresses_add_up(self, app, user, frozen_time):
        for index in range(service.MAX_FAILED_LOGINS - 1):
            with pytest.raises(service.InvalidCredentials):
                service.authenticate(user.email, WRONG, f"10.0.0.{index + 1}")
        with pytest.raises(service.AccountLocked):
            service.authenticate(user.email, WRONG, "10.0.0.99")

    def test_successful_login_resets_the_counter(self, client, user, frozen_time):
        for _ in range(service.MAX_FAILED_LOGINS - 1):
            _login(client, user.email, WRONG)
        assert _login(client, user.email).status_code == 302
        db.session.refresh(user)
        assert user.failed_logins == 0
        client.post("/auth/logout")
        for _ in range(service.MAX_FAILED_LOGINS - 1):
            assert _login(client, user.email, WRONG).status_code == 401
        db.session.refresh(user)
        assert not user.is_locked

    def test_unknown_and_inactive_accounts_are_never_locked(self, client, app, frozen_time):
        passive = factories.make_user(email="pasif@example.com", is_active=False)
        for _ in range(service.MAX_FAILED_LOGINS + 2):
            assert _login(client, "yok@example.com", WRONG).status_code in (401, 429)
            _login(client, passive.email, WRONG)
        db.session.refresh(passive)
        assert passive.failed_logins == 0
        assert not passive.is_locked

    def test_lock_does_not_end_an_open_session(self, app, client, user, login, frozen_time):
        """Kilit girişi kapatır; içerideki oturumu kapatmaz (başkası kilitleyerek kullanıcıyı atamaz)."""
        login(client, user)
        attacker = app.test_client()
        for _ in range(service.MAX_FAILED_LOGINS):
            _login(attacker, user.email, WRONG)
        assert client.get("/").status_code == 200

    def test_unlock_clears_lock_and_counter(self, client, user, frozen_time):
        for _ in range(service.MAX_FAILED_LOGINS):
            _login(client, user.email, WRONG)
        service.unlock(user)
        db.session.commit()
        frozen_time.tick(ratelimit.MAX_LOCK + timedelta(seconds=1))
        assert _login(client, user.email).status_code == 302
        assert client.get("/").status_code == 200


class TestForcedSetup:
    @pytest.fixture
    def app(self, app_factory):
        """Canlıdaki gibi: iki adımlı doğrulama zorunlu."""
        return app_factory(MFA_REQUIRED=True)

    def test_login_without_mfa_leads_to_setup_and_no_session(self, client, user, frozen_time):
        response = _login(client, user.email)
        assert response.status_code == 302
        assert response.headers["Location"].endswith("/auth/mfa/setup")
        assert client.get("/", follow_redirects=False).headers["Location"].startswith("/auth/login")
        assert "auth.login" not in _actions(user.id)

    def test_setup_page_shows_qr_and_secret(self, client, user, frozen_time):
        _login(client, user.email)
        response = client.get("/auth/mfa/setup")
        page = response.get_data(as_text=True)
        assert response.status_code == 200
        assert response.headers["Cache-Control"] == "no-store"
        assert "data:image/svg+xml" in page
        assert "tamamlanmadan giriş yapılamaz" in page
        secret = _setup_secret(page)
        assert _setup_secret(client.get("/auth/mfa/setup").get_data(as_text=True)) == secret

    def test_wrong_code_does_not_enroll(self, client, user, frozen_time):
        _login(client, user.email)
        secret = _setup_secret(client.get("/auth/mfa/setup").get_data(as_text=True))
        wrong = "000000" if _now_code(secret) != "000000" else "111111"
        assert client.post("/auth/mfa/setup", data={"code": wrong}).status_code == 400
        db.session.refresh(user)
        assert not user.mfa_enabled
        assert client.get("/", follow_redirects=False).status_code == 302

    def test_right_code_enrolls_logs_in_and_shows_recovery_codes_once(self, client, user, frozen_time):
        _login(client, user.email, next="/settings/")
        secret = _setup_secret(client.get("/auth/mfa/setup").get_data(as_text=True))
        response = client.post("/auth/mfa/setup", data={"code": _now_code(secret)})
        page = response.get_data(as_text=True)
        assert response.status_code == 200
        assert response.headers["Cache-Control"] == "no-store"
        codes = [c for c in re.findall(r"\b[a-z2-9]{5}-[a-z2-9]{5}\b", page) if c != "inter-latin"]
        assert len(set(codes)) == mfa.RECOVERY_CODE_COUNT
        assert 'href="/settings/"' in page
        db.session.refresh(user)
        assert user.mfa_enabled
        assert user.mfa_secret_enc
        assert secret not in user.mfa_secret_enc
        assert codes[0] not in (user.mfa_recovery_enc or "")
        assert client.get("/").status_code == 200
        assert {"auth.mfa_enabled", "auth.login"} <= set(_actions(user.id))

    def test_setup_requires_the_password_step(self, client, user):
        response = client.get("/auth/mfa/setup")
        assert response.status_code == 302
        assert response.headers["Location"].endswith("/auth/login")
        assert client.post("/auth/mfa/setup", data={"code": "123456"}).status_code == 302
        db.session.refresh(user)
        assert not user.mfa_enabled

    def test_pending_step_expires(self, client, user, frozen_time):
        _login(client, user.email)
        secret = _setup_secret(client.get("/auth/mfa/setup").get_data(as_text=True))
        frozen_time.tick(timedelta(minutes=11))
        response = client.post("/auth/mfa/setup", data={"code": _now_code(secret)})
        assert response.status_code == 302
        assert response.headers["Location"].endswith("/auth/login")
        db.session.refresh(user)
        assert not user.mfa_enabled

    def test_pending_step_dies_when_sessions_are_ended(self, client, user, frozen_time):
        _login(client, user.email)
        user.rotate_session_nonce()
        db.session.commit()
        assert client.get("/auth/mfa/setup").status_code == 302

    def test_open_session_without_mfa_is_sent_back_to_login(self, client, user, login):
        """Zorunluluk açılmadan önce açılmış (ya da doğrulaması sıfırlanmış) oturum içeride kalamaz."""
        login(client, user)
        response = client.get("/", follow_redirects=False)
        assert response.status_code == 302
        assert "/auth/login" in response.headers["Location"]
        with client.session_transaction() as session:
            assert "_user_id" not in session

    def test_registration_ends_in_setup(self, app_factory, frozen_time):
        app = app_factory(MFA_REQUIRED=True, REGISTRATION_MODE="open")
        client = app.test_client()
        response = client.post(
            "/auth/register",
            data={
                "email": "yeni@example.com",
                "display_name": "Yeni Kişi",
                "password": "guclu-parola-2026",
                "password_confirm": "guclu-parola-2026",
            },
        )
        assert response.status_code == 302, response.get_data(as_text=True)[:2000]
        assert response.headers["Location"].endswith("/auth/mfa/setup")
        assert client.get("/", follow_redirects=False).status_code == 302
        assert client.get("/auth/mfa/setup").status_code == 200

    def test_clearing_mfa_ends_sessions_and_forces_setup_again(self, client, user, login, frozen_time):
        _enroll(user)
        login(client, user)
        assert client.get("/").status_code == 200
        service.mfa_clear(user)
        db.session.commit()
        assert client.get("/", follow_redirects=False).status_code == 302
        response = _login(client, user.email)
        assert response.headers["Location"].endswith("/auth/mfa/setup")


class TestSecondStep:
    def test_enrolled_user_is_asked_even_when_not_required(self, client, user, frozen_time):
        secret, _codes = _enroll(user)
        response = _login(client, user.email)
        assert response.headers["Location"].endswith("/auth/mfa/verify")
        assert client.get("/", follow_redirects=False).status_code == 302
        frozen_time.tick(timedelta(seconds=60))
        done = client.post("/auth/mfa/verify", data={"code": _now_code(secret)})
        assert done.status_code == 302
        assert client.get("/").status_code == 200

    def test_next_address_survives_both_steps_and_stays_local(self, client, user, frozen_time):
        secret, _codes = _enroll(user)
        frozen_time.tick(timedelta(seconds=60))
        _login(client, user.email, next="/settings/security")
        done = client.post("/auth/mfa/verify", data={"code": _now_code(secret)})
        assert done.headers["Location"] == "/settings/security"

        other = client.application.test_client()
        frozen_time.tick(timedelta(seconds=60))
        _login(other, user.email, next="https://kotu.example/")
        done = other.post("/auth/mfa/verify", data={"code": _now_code(secret)})
        assert "kotu.example" not in done.headers["Location"]

    def test_same_code_cannot_be_used_twice(self, client, user, frozen_time):
        secret, _codes = _enroll(user)
        frozen_time.tick(timedelta(seconds=60))
        code = _now_code(secret)
        _login(client, user.email)
        assert client.post("/auth/mfa/verify", data={"code": code}).status_code == 302
        second = client.application.test_client()
        _login(second, user.email)
        assert second.post("/auth/mfa/verify", data={"code": code}).status_code == 401
        assert second.get("/", follow_redirects=False).status_code == 302

    def test_enrollment_code_cannot_be_replayed_at_login(self, client, user, frozen_time):
        secret, _codes = _enroll(user)
        _login(client, user.email)
        assert client.post("/auth/mfa/verify", data={"code": _now_code(secret)}).status_code == 401

    def test_recovery_code_works_once(self, client, user, frozen_time):
        _secret, codes = _enroll(user)
        _login(client, user.email)
        assert client.post("/auth/mfa/verify", data={"code": codes[3].upper()}).status_code == 302
        assert service.recovery_codes_left(user) == mfa.RECOVERY_CODE_COUNT - 1
        assert "auth.mfa_recovery_used" in _actions(user.id)
        second = client.application.test_client()
        _login(second, user.email)
        assert second.post("/auth/mfa/verify", data={"code": codes[3]}).status_code == 401

    def test_five_wrong_codes_lock_the_account(self, client, user, frozen_time):
        secret, codes = _enroll(user)
        _login(client, user.email)
        wrong = "000000" if "000000" not in {_now_code(secret, o) for o in (-1, 0, 1)} else "111111"
        for _ in range(service.MAX_FAILED_LOGINS - 1):
            assert client.post("/auth/mfa/verify", data={"code": wrong}).status_code == 401
        last = client.post("/auth/mfa/verify", data={"code": wrong})
        assert last.status_code == 302
        assert last.headers["Location"].endswith("/auth/login")
        db.session.refresh(user)
        assert user.is_locked
        # Kilitten sonra bekleyen adım da, doğru kod da, kurtarma kodu da işe yaramaz.
        assert client.post("/auth/mfa/verify", data={"code": codes[0]}).status_code == 302
        assert client.get("/", follow_redirects=False).status_code == 302
        assert _login(client, user.email).status_code == 403

    def test_wrong_passwords_and_wrong_codes_share_one_counter(self, app, user, frozen_time):
        _enroll(user)
        for index in range(3):
            with pytest.raises(service.InvalidCredentials):
                service.check_password_step(user.email, WRONG, f"10.1.0.{index + 1}")
        service.check_password_step(user.email, DEFAULT_PASSWORD, "10.2.0.1")
        with pytest.raises(service.MfaError):
            service.mfa_check(user, "000000", "10.2.0.1")
        with pytest.raises(service.AccountLocked):
            service.mfa_check(user, "000001", "10.2.0.1")

    def test_verify_requires_the_password_step(self, client, user, frozen_time):
        secret, _codes = _enroll(user)
        frozen_time.tick(timedelta(seconds=60))
        response = client.post("/auth/mfa/verify", data={"code": _now_code(secret)})
        assert response.status_code == 302
        assert response.headers["Location"].endswith("/auth/login")
        assert client.get("/", follow_redirects=False).status_code == 302

    def test_pending_step_of_one_user_cannot_finish_another(self, client, user, other_user, frozen_time):
        secret, _codes = _enroll(user)
        _enroll(other_user)
        frozen_time.tick(timedelta(seconds=60))
        _login(client, other_user.email)
        assert client.post("/auth/mfa/verify", data={"code": _now_code(secret)}).status_code == 401

    def test_unreadable_secret_fails_closed(self, client, user, frozen_time):
        _enroll(user)
        user.mfa_secret_enc = "bozuk"
        db.session.commit()
        _login(client, user.email)
        response = client.post("/auth/mfa/verify", data={"code": "123456"})
        assert response.status_code == 401
        assert client.get("/", follow_redirects=False).status_code == 302

    def test_optional_mode_keeps_single_step_login(self, client, user):
        response = _login(client, user.email)
        assert response.status_code == 302
        assert "/auth/mfa" not in response.headers["Location"]
        assert client.get("/").status_code == 200


class TestConcurrency:
    """İki istek aynı kullanıcı satırını ayrı ayrı yüklemişken (eski kopya) aynı kodu gönderir."""

    def _stale_copy(self, user):
        from sqlalchemy.orm import Session

        other = Session(db.engine, expire_on_commit=False)
        return other, other.get(User, user.id)

    def test_totp_step_is_claimed_once(self, app, user, frozen_time):
        secret, _codes = _enroll(user)
        frozen_time.tick(timedelta(seconds=60))
        code = _now_code(secret)
        step = mfa.current_step()
        # Başka bir istek aynı zaman dilimini çoktan sahiplendi; bu istekteki kopya bunu bilmiyor.
        other, copy = self._stale_copy(user)
        copy.mfa_last_step = step
        other.commit()
        other.close()
        assert mfa.verify(secret, code, last_step=user.mfa_last_step) == step
        with pytest.raises(service.MfaError):
            service.mfa_check(user, code, "127.0.0.1")

    def test_recovery_code_is_claimed_once(self, app, user, frozen_time, monkeypatch):
        _secret, codes = _enroll(user)
        stale = user.mfa_recovery_enc
        service.mfa_check(user, codes[0], "127.0.0.1")
        assert service.recovery_codes_left(user) == mfa.RECOVERY_CODE_COUNT - 1
        # İkinci istek listeyi kod kullanılmadan önce okumuş gibi davranır.
        real_refresh = db.session.refresh

        def refresh_then_go_stale(instance, *args, **kwargs):
            real_refresh(instance, *args, **kwargs)
            from sqlalchemy.orm.attributes import set_committed_value

            set_committed_value(instance, "mfa_recovery_enc", stale)

        monkeypatch.setattr(db.session, "refresh", refresh_then_go_stale)
        with pytest.raises(service.MfaError):
            service.mfa_check(user, codes[0], "127.0.0.1")
        monkeypatch.undo()
        db.session.refresh(user)
        assert service.recovery_codes_left(user) == mfa.RECOVERY_CODE_COUNT - 1

    def test_lock_set_by_another_request_is_seen(self, app, user, frozen_time):
        secret, _codes = _enroll(user)
        frozen_time.tick(timedelta(seconds=60))
        other, copy = self._stale_copy(user)
        copy.locked_at = frozen_time.now
        other.commit()
        other.close()
        with pytest.raises(service.AccountLocked):
            service.mfa_check(user, _now_code(secret), "127.0.0.1")

    def test_oversized_next_is_dropped_not_stored(self, client, user, frozen_time):
        secret, _codes = _enroll(user)
        frozen_time.tick(timedelta(seconds=60))
        response = _login(client, user.email, next="/" + "a1b2" * 1200)
        assert response.status_code == 302
        assert len(response.headers.get("Set-Cookie", "")) < 2000
        done = client.post("/auth/mfa/verify", data={"code": _now_code(secret)})
        assert done.status_code == 302
        assert len(done.headers["Location"]) < 100

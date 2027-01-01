"""Giriş, çıkış, kayıt, parola politikası ve deneme sınırı."""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import func, select

from app.core.errors import DomainError
from app.extensions import db
from app.models.user import AuditLog, Invite, LoginAttempt, User
from app.modules.auth import service
from app.security import ratelimit
from tests import factories
from tests.factories import DEFAULT_PASSWORD


def _post_login(client, email, password, **extra):
    return client.post("/auth/login", data={"email": email, "password": password, **extra})


class TestLogin:
    def test_login_page_renders(self, client):
        response = client.get("/auth/login")
        assert response.status_code == 200
        html = response.get_data(as_text=True)
        assert "Giriş yap" in html
        assert 'autocomplete="current-password"' in html

    def test_successful_login_redirects_to_dashboard(self, client, user):
        response = _post_login(client, user.email, DEFAULT_PASSWORD)
        assert response.status_code == 302
        assert response.headers["Location"] == "/"
        assert client.get("/").status_code == 200
        db.session.refresh(user)
        assert user.last_login_at is not None
        assert (
            db.session.scalar(
                select(func.count()).select_from(AuditLog).where(AuditLog.action == "auth.login")
            )
            == 1
        )

    def test_email_is_case_insensitive(self, client, user):
        response = _post_login(client, "  AYSE@Example.com ", DEFAULT_PASSWORD)
        assert response.status_code == 302

    def test_wrong_password_is_rejected_with_generic_message(self, client, user):
        response = _post_login(client, user.email, "yanlis-parola-123")
        assert response.status_code == 401
        assert "E-posta ya da parola hatalı." in response.get_data(as_text=True)
        assert client.get("/").status_code == 302

    def test_unknown_email_gets_same_message(self, client, user):
        response = _post_login(client, "yok@example.com", DEFAULT_PASSWORD)
        assert response.status_code == 401
        assert "E-posta ya da parola hatalı." in response.get_data(as_text=True)

    def test_inactive_user_cannot_login(self, client, user):
        user.is_active = False
        db.session.commit()
        assert _post_login(client, user.email, DEFAULT_PASSWORD).status_code == 401

    def test_missing_fields_show_turkish_validation(self, client):
        response = client.post("/auth/login", data={"email": "", "password": ""})
        assert response.status_code == 400
        assert "Bu alan zorunludur." in response.get_data(as_text=True)

    def test_password_is_never_echoed_back(self, client, user):
        response = _post_login(client, user.email, "gizli-yanlis-parola")
        assert "gizli-yanlis-parola" not in response.get_data(as_text=True)

    @pytest.mark.parametrize(
        ("target", "expected"),
        [
            ("/companies/?q=a", "/companies/?q=a"),
            ("https://evil.example/", "/"),
            ("//evil.example/x", "/"),
            ("/\\evil.example", "/"),
            ("javascript:alert(1)", "/"),
            ("", "/"),
        ],
    )
    def test_next_is_only_followed_when_local(self, client, user, target, expected):
        response = _post_login(client, user.email, DEFAULT_PASSWORD, next=target)
        assert response.status_code == 302
        assert response.headers["Location"] == expected

    def test_next_from_query_string_survives_the_form(self, client, user):
        page = client.get("/auth/login?next=/jobs/")
        assert 'value="/jobs/"' in page.get_data(as_text=True)

    def test_logged_in_user_is_redirected_away_from_login(self, client, user, login):
        login(client, user)
        response = client.get("/auth/login")
        assert response.status_code == 302
        assert response.headers["Location"] == "/"

    def test_session_is_rebuilt_on_login(self, client, user):
        """Oturum sabitleme: giriş öncesi oturum verisi yeni oturuma taşınmaz."""
        with client.session_transaction() as session:
            session["planted"] = "saldırgan"
        _post_login(client, user.email, DEFAULT_PASSWORD)
        with client.session_transaction() as session:
            assert "planted" not in session
            assert session["_user_id"] == user.get_id()
            assert session.permanent is True

    def test_password_change_invalidates_existing_sessions(self, client, user):
        _post_login(client, user.email, DEFAULT_PASSWORD)
        assert client.get("/").status_code == 200
        service.set_password(user, "yepyeni-bir-parola-77")
        assert client.get("/").status_code == 302

    def test_deactivated_user_loses_session(self, client, user, login):
        login(client, user)
        user.is_active = False
        db.session.commit()
        assert client.get("/").status_code == 302


class TestLogout:
    def test_logout_requires_post(self, client, user, login):
        login(client, user)
        assert client.get("/auth/logout").status_code == 405
        assert client.get("/").status_code == 200

    def test_logout_ends_session(self, client, user, login):
        login(client, user)
        response = client.post("/auth/logout")
        assert response.status_code == 302
        assert response.headers["Location"] == "/auth/login"
        assert client.get("/").status_code == 302

    def test_logout_without_session_is_harmless(self, client):
        assert client.post("/auth/logout").status_code == 302


class TestCsrf:
    def test_post_without_token_is_rejected(self, app_factory):
        app = app_factory(WTF_CSRF_ENABLED=True)
        user = factories.make_user()
        client = app.test_client()
        response = client.post("/auth/login", data={"email": user.email, "password": DEFAULT_PASSWORD})
        assert response.status_code == 400
        assert client.get("/").status_code == 302

    def test_post_with_token_from_form_works(self, app_factory):
        app = app_factory(WTF_CSRF_ENABLED=True)
        user = factories.make_user()
        client = app.test_client()
        html = client.get("/auth/login").get_data(as_text=True)
        token = html.split('name="csrf_token"', 1)[1].split('value="', 1)[1].split('"', 1)[0]
        response = client.post(
            "/auth/login", data={"email": user.email, "password": DEFAULT_PASSWORD, "csrf_token": token}
        )
        assert response.status_code == 302

    def test_logout_needs_token_too(self, app_factory, login):
        app = app_factory(WTF_CSRF_ENABLED=True)
        user = factories.make_user()
        client = login(app.test_client(), user)
        assert client.post("/auth/logout").status_code == 400
        assert client.get("/").status_code == 200


class TestThrottling:
    def test_pair_is_locked_after_repeated_failures(self, client, frozen_time):
        # Kayıtlı olmayan adres: hesap kilidi devreye girmez, yalnız süreli deneme sınırı işler.
        for _ in range(ratelimit.PAIR_THRESHOLD):
            assert _post_login(client, "yok@example.com", "yanlis-parola-123").status_code == 401
        response = _post_login(client, "yok@example.com", "yanlis-parola-123")
        assert response.status_code == 429
        assert int(response.headers["Retry-After"]) > 0
        assert "Çok fazla hatalı deneme" in response.get_data(as_text=True)

    def test_lock_expires(self, client, frozen_time):
        for _ in range(ratelimit.PAIR_THRESHOLD):
            _post_login(client, "yok@example.com", "yanlis-parola-123")
        frozen_time.tick(ratelimit.BASE_LOCK + timedelta(seconds=1))
        assert _post_login(client, "yok@example.com", "yanlis-parola-123").status_code == 401

    def test_lock_grows_with_more_failures(self, app, frozen_time):
        for _ in range(ratelimit.PAIR_THRESHOLD):
            ratelimit.record("10.1.1.1", "a@example.com", False)
        first = ratelimit.check("10.1.1.1", "a@example.com").retry_after
        frozen_time.tick(first + 1)
        ratelimit.record("10.1.1.1", "a@example.com", False)
        second = ratelimit.check("10.1.1.1", "a@example.com").retry_after
        assert second > first
        for _ in range(30):
            frozen_time.tick(ratelimit.MAX_LOCK)
            ratelimit.record("10.1.1.1", "a@example.com", False)
        assert ratelimit.check("10.1.1.1", "a@example.com").retry_after <= ratelimit.MAX_LOCK.total_seconds()

    def test_attempts_during_lock_are_not_recorded(self, client, frozen_time):
        for _ in range(ratelimit.PAIR_THRESHOLD):
            _post_login(client, "yok@example.com", "yanlis-parola-123")
        before = db.session.scalar(select(func.count()).select_from(LoginAttempt))
        for _ in range(5):
            assert _post_login(client, "yok@example.com", "yanlis-parola-123").status_code == 429
        assert db.session.scalar(select(func.count()).select_from(LoginAttempt)) == before

    def test_other_ip_is_not_locked_by_pair_limit(self, app, frozen_time):
        for _ in range(ratelimit.PAIR_THRESHOLD):
            ratelimit.record("10.1.1.1", "a@example.com", False)
        assert not ratelimit.check("10.1.1.1", "a@example.com").allowed
        assert ratelimit.check("10.2.2.2", "a@example.com").allowed
        assert ratelimit.check("10.1.1.1", "b@example.com").allowed

    def test_ip_wide_limit_covers_many_emails(self, app, frozen_time):
        for index in range(ratelimit.IP_THRESHOLD):
            ratelimit.record("10.1.1.1", f"kisi{index}@example.com", False)
        assert not ratelimit.check("10.1.1.1", "yeni@example.com").allowed
        assert ratelimit.check("10.9.9.9", "yeni@example.com").allowed

    def test_email_wide_limit_covers_many_ips(self, app, frozen_time):
        for index in range(ratelimit.EMAIL_THRESHOLD):
            ratelimit.record(f"10.0.{index}.1", "hedef@example.com", False)
        assert not ratelimit.check("10.200.200.200", "hedef@example.com").allowed

    def test_success_resets_pair_counter(self, app, frozen_time):
        for _ in range(ratelimit.PAIR_THRESHOLD - 1):
            ratelimit.record("10.1.1.1", "a@example.com", False)
        frozen_time.tick(1)
        ratelimit.record("10.1.1.1", "a@example.com", True)
        frozen_time.tick(1)
        ratelimit.record("10.1.1.1", "a@example.com", False)
        assert ratelimit.check("10.1.1.1", "a@example.com").allowed

    def test_success_does_not_reset_ip_counter(self, app, frozen_time):
        for index in range(ratelimit.IP_THRESHOLD):
            ratelimit.record("10.1.1.1", f"kisi{index}@example.com", False)
        frozen_time.tick(1)
        ratelimit.record("10.1.1.1", "kendi@example.com", True)
        assert not ratelimit.check("10.1.1.1", "baska@example.com").allowed

    def test_old_failures_fall_out_of_window(self, app, frozen_time):
        for _ in range(ratelimit.PAIR_THRESHOLD):
            ratelimit.record("10.1.1.1", "a@example.com", False)
        frozen_time.tick(ratelimit.LOOKBACK + timedelta(minutes=1))
        ratelimit.record("10.1.1.1", "a@example.com", False)
        assert ratelimit.check("10.1.1.1", "a@example.com").allowed

    def test_purge_removes_old_rows(self, app, frozen_time):
        ratelimit.record("10.1.1.1", "a@example.com", False)
        frozen_time.tick(ratelimit.RETENTION + timedelta(days=1))
        ratelimit.record("10.1.1.1", "a@example.com", False)
        assert ratelimit.purge() == 1
        assert db.session.scalar(select(func.count()).select_from(LoginAttempt)) == 1


class TestPasswordPolicy:
    @pytest.mark.parametrize("password", ["kisa", "123456789", "aaaaaaaaaaaa", "abababababab"])
    def test_weak_passwords_are_rejected(self, app, password):
        with pytest.raises(DomainError):
            service.validate_password(password)

    def test_password_equal_to_email_is_rejected(self, app):
        with pytest.raises(DomainError):
            service.validate_password("ayse.yilmaz@example.com", email="ayse.yilmaz@example.com")

    def test_minimum_length_is_ten(self, app):
        service.validate_password("abcde12345")
        with pytest.raises(DomainError) as info:
            service.validate_password("abcde1234")
        assert "en az 10 karakter" in info.value.message

    def test_long_passphrase_is_accepted(self, app):
        service.validate_password("doğru at pil zımba çok güvenli")

    def test_hash_is_scrypt_and_not_plaintext(self, user):
        assert user.password_hash.startswith("scrypt:")
        assert DEFAULT_PASSWORD not in user.password_hash
        assert user.check_password(DEFAULT_PASSWORD)
        assert not user.check_password("x" * 5000)


class TestCreateUser:
    def test_email_is_normalised_and_unique(self, app):
        service.create_user("Yeni@Example.com", "guclu-parola-2026", display_name="  Yeni   Kişi ")
        created = service.get_user_by_email("yeni@example.com")
        assert created is not None
        assert created.display_name == "Yeni Kişi"
        with pytest.raises(DomainError) as info:
            service.create_user("YENI@example.com", "guclu-parola-2026")
        assert info.value.code == "email_taken"

    def test_invalid_email_is_rejected(self, app):
        with pytest.raises(DomainError):
            service.create_user("gecersiz", "guclu-parola-2026")


class TestRegistration:
    def test_default_mode_needs_invite(self, client):
        response = client.get("/auth/register")
        assert response.status_code == 403
        assert "davet" in response.get_data(as_text=True)

    def test_invalid_invite_is_refused(self, client):
        response = client.get("/auth/register/olmayan-belirtec")
        assert response.status_code == 404
        assert "geçersiz ya da süresi dolmuş" in response.get_data(as_text=True)

    def test_register_with_invite(self, client, admin_user):
        invite = service.create_invite(admin_user.id)
        assert client.get(f"/auth/register/{invite.token}").status_code == 200
        response = client.post(
            f"/auth/register/{invite.token}",
            data={
                "display_name": "Zeynep Kaya",
                "email": "zeynep@example.com",
                "password": "guclu-parola-2026",
                "password_confirm": "guclu-parola-2026",
            },
        )
        assert response.status_code == 302
        created = service.get_user_by_email("zeynep@example.com")
        assert created is not None
        assert created.is_admin is False
        db.session.refresh(invite)
        assert invite.used_by_id == created.id
        assert invite.used_at is not None
        # Kayıt sonrası oturum açıktır.
        assert client.get("/").status_code == 200

    def test_invite_is_single_use(self, client, app, admin_user):
        invite = service.create_invite(admin_user.id)
        service.register(
            "invite", email="bir@example.com", password="guclu-parola-2026", invite_token=invite.token
        )
        assert client.get(f"/auth/register/{invite.token}").status_code == 404
        with pytest.raises(DomainError):
            service.register(
                "invite", email="iki@example.com", password="guclu-parola-2026", invite_token=invite.token
            )
        assert service.get_user_by_email("iki@example.com") is None

    def test_expired_invite_is_refused(self, client, admin_user, frozen_time):
        invite = service.create_invite(admin_user.id, days=1)
        frozen_time.tick(timedelta(days=2))
        assert client.get(f"/auth/register/{invite.token}").status_code == 404

    def test_invite_bound_to_email(self, client, admin_user):
        invite = service.create_invite(admin_user.id, email="Davetli@Example.com")
        assert 'value="davetli@example.com"' in client.get(f"/auth/register/{invite.token}").get_data(
            as_text=True
        )
        response = client.post(
            f"/auth/register/{invite.token}",
            data={
                "display_name": "Başkası",
                "email": "baskasi@example.com",
                "password": "guclu-parola-2026",
                "password_confirm": "guclu-parola-2026",
            },
        )
        assert response.status_code == 400
        assert "başka bir e-posta" in response.get_data(as_text=True)
        assert service.get_user_by_email("baskasi@example.com") is None
        db.session.refresh(invite)
        assert invite.used_at is None

    def test_form_validation_messages(self, client, admin_user):
        invite = service.create_invite(admin_user.id)
        response = client.post(
            f"/auth/register/{invite.token}",
            data={
                "display_name": "A",
                "email": "a@example.com",
                "password": "kisa",
                "password_confirm": "baska",
            },
        )
        html = response.get_data(as_text=True)
        assert response.status_code == 400
        assert "Parola en az 10 karakter olmalı." in html
        assert "Parolalar aynı değil." in html
        assert db.session.scalar(select(func.count()).select_from(User)) == 1

    def test_duplicate_email_gets_neutral_message(self, client, admin_user, user):
        invite = service.create_invite(admin_user.id)
        response = client.post(
            f"/auth/register/{invite.token}",
            data={
                "display_name": "Kopya",
                "email": user.email,
                "password": "guclu-parola-2026",
                "password_confirm": "guclu-parola-2026",
            },
        )
        assert response.status_code == 400
        assert "Bu e-posta adresiyle kayıt yapılamıyor." in response.get_data(as_text=True)
        db.session.refresh(invite)
        assert invite.used_at is None

    def test_open_mode_registers_without_invite(self, app_factory):
        app = app_factory(REGISTRATION_MODE="open")
        client = app.test_client()
        assert client.get("/auth/register").status_code == 200
        response = client.post(
            "/auth/register",
            data={
                "display_name": "Açık Kayıt",
                "email": "acik@example.com",
                "password": "guclu-parola-2026",
                "password_confirm": "guclu-parola-2026",
            },
        )
        assert response.status_code == 302
        assert service.get_user_by_email("acik@example.com") is not None

    def test_closed_mode_refuses_even_with_invite(self, app_factory):
        app = app_factory(REGISTRATION_MODE="closed")
        invite = factories.make_invite()
        client = app.test_client()
        assert client.get(f"/auth/register/{invite.token}").status_code == 403
        with pytest.raises(DomainError):
            service.register(
                "closed", email="kapali@example.com", password="guclu-parola-2026", invite_token=invite.token
            )
        assert db.session.scalar(select(func.count()).select_from(User)) == 0

    def test_invite_days_are_bounded(self, app):
        with pytest.raises(DomainError):
            service.create_invite(None, days=0)
        with pytest.raises(DomainError):
            service.create_invite(None, days=1000)
        assert db.session.scalar(select(func.count()).select_from(Invite)) == 0


def _register_data(email: str) -> dict[str, str]:
    return {
        "display_name": "Açık Kayıt",
        "email": email,
        "password": "guclu-parola-2026",
        "password_confirm": "guclu-parola-2026",
    }


class TestOpenRegistrationThrottle:
    def test_open_registration_is_limited_per_address(self, app_factory, frozen_time):
        app = app_factory(REGISTRATION_MODE="open")
        for index in range(ratelimit.PAIR_THRESHOLD):
            client = app.test_client()
            response = client.post("/auth/register", data=_register_data(f"kisi{index}@example.com"))
            assert response.status_code == 302
        response = app.test_client().post("/auth/register", data=_register_data("fazla@example.com"))
        assert response.status_code == 429
        assert int(response.headers["Retry-After"]) > 0
        assert "çok kez denendi" in response.get_data(as_text=True)
        assert service.get_user_by_email("fazla@example.com") is None
        assert db.session.scalar(select(func.count()).select_from(User)) == ratelimit.PAIR_THRESHOLD

    def test_duplicate_email_probing_is_limited_too(self, app_factory, frozen_time):
        app = app_factory(REGISTRATION_MODE="open")
        factories.make_user(email="var@example.com")
        client = app.test_client()
        for _ in range(ratelimit.PAIR_THRESHOLD):
            assert client.post("/auth/register", data=_register_data("var@example.com")).status_code == 400
        assert client.post("/auth/register", data=_register_data("var@example.com")).status_code == 429

    def test_limit_expires_and_other_addresses_are_unaffected(self, app, frozen_time):
        for index in range(ratelimit.PAIR_THRESHOLD):
            service.register(
                "open", email=f"a{index}@example.com", password="guclu-parola-2026", ip="10.0.0.1"
            )
        with pytest.raises(service.ActionThrottled) as info:
            service.register("open", email="b@example.com", password="guclu-parola-2026", ip="10.0.0.1")
        assert info.value.status_code == 429
        service.register("open", email="c@example.com", password="guclu-parola-2026", ip="10.0.0.2")
        frozen_time.tick(info.value.retry_after + 1)
        service.register("open", email="b@example.com", password="guclu-parola-2026", ip="10.0.0.1")

    def test_invited_registration_is_not_throttled(self, app, admin_user, frozen_time):
        for _ in range(ratelimit.PAIR_THRESHOLD):
            ratelimit.record_action("10.0.0.1", service.REGISTER_ACTION)
        invite = service.create_invite(admin_user.id)
        user = service.register(
            "invite",
            email="davetli@example.com",
            password="guclu-parola-2026",
            invite_token=invite.token,
            ip="10.0.0.1",
        )
        assert user.id is not None

    def test_login_is_not_blocked_by_registration_counter(self, app, user, frozen_time):
        for _ in range(ratelimit.PAIR_THRESHOLD):
            ratelimit.record_action("10.0.0.1", service.REGISTER_ACTION)
        assert ratelimit.check_action("10.0.0.1", service.REGISTER_ACTION).allowed is False
        assert service.authenticate(user.email, DEFAULT_PASSWORD, "10.0.0.1").id == user.id

    def test_shared_action_key_never_locks_other_addresses(self, app, frozen_time):
        """Eylem anahtarı herkes için ortaktır; dağıtık deneme eylemi diğer adreslere kapatamaz."""
        for index in range(ratelimit.EMAIL_THRESHOLD + 5):
            ratelimit.record_action(f"10.9.{index}.1", service.REGISTER_ACTION)
        assert ratelimit.check_action("10.0.0.77", service.REGISTER_ACTION).allowed is True


NEW_PASSWORD = "yepyeni-uzun-bir-parola-77"


def _reset_token(admin_user: User, user: User) -> str:
    from app.modules.admin import service as admin_service

    return admin_service.issue_password_reset(admin_user.id, user.id)


def _post_reset(client, token: str, password: str = NEW_PASSWORD, confirm: str | None = None):
    return client.post(
        f"/auth/reset/{token}",
        data={"password": password, "password_confirm": password if confirm is None else confirm},
    )


class TestPasswordReset:
    def test_admin_link_points_to_this_endpoint(self, app, admin_user, user):
        from flask import url_for

        from app.modules.admin import service as admin_service

        token = _reset_token(admin_user, user)
        with app.test_request_context():
            assert url_for(admin_service.RESET_ENDPOINT, token=token) == f"/auth/reset/{token}"

    def test_form_renders_without_login(self, client, admin_user, user):
        response = client.get(f"/auth/reset/{_reset_token(admin_user, user)}")
        assert response.status_code == 200
        html = response.get_data(as_text=True)
        assert "Yeni parola belirle" in html
        assert user.email in html
        assert 'autocomplete="new-password"' in html

    def test_new_password_is_saved_and_link_is_single_use(self, client, admin_user, user):
        token = _reset_token(admin_user, user)
        response = _post_reset(client, token)
        assert response.status_code == 302
        assert response.headers["Location"] == "/auth/login"
        assert "Parolanız değişti" in client.get("/auth/login").get_data(as_text=True)
        assert _post_login(client, user.email, DEFAULT_PASSWORD).status_code == 401
        assert _post_login(client, user.email, NEW_PASSWORD).status_code == 302
        fresh = client.application.test_client()
        assert fresh.get(f"/auth/reset/{token}").status_code == 404
        assert _post_reset(fresh, token, "bambaska-bir-parola-88").status_code == 404
        assert _post_login(fresh, user.email, "bambaska-bir-parola-88").status_code == 401
        actions = db.session.scalars(select(AuditLog.action).where(AuditLog.user_id == user.id)).all()
        assert "auth.password_reset" in actions

    def test_reset_ends_existing_sessions(self, app, client, admin_user, user, login):
        token = _reset_token(admin_user, user)
        login(client, user)
        assert client.get("/").status_code == 200
        other = app.test_client()
        assert _post_reset(other, token).status_code == 302
        assert client.get("/").status_code == 302

    def test_invalid_token_is_404_with_turkish_page(self, client):
        response = client.get("/auth/reset/gecersiz-belirtec")
        assert response.status_code == 404
        assert "Sıfırlama bağlantısı geçersiz" in response.get_data(as_text=True)
        assert _post_reset(client, "gecersiz-belirtec").status_code == 404

    def test_expired_token_is_refused(self, client, admin_user, user, monkeypatch):
        from app.modules.admin import service as admin_service

        token = _reset_token(admin_user, user)
        monkeypatch.setattr(admin_service, "RESET_TOKEN_MAX_AGE", -1)
        assert client.get(f"/auth/reset/{token}").status_code == 404
        assert _post_reset(client, token).status_code == 404
        assert _post_login(client, user.email, DEFAULT_PASSWORD).status_code == 302

    def test_inactive_account_cannot_reset(self, client, admin_user, user):
        token = _reset_token(admin_user, user)
        user.is_active = False
        db.session.commit()
        assert _post_reset(client, token).status_code == 404

    def test_weak_or_mismatched_password_keeps_the_link_usable(self, client, admin_user, user):
        token = _reset_token(admin_user, user)
        response = _post_reset(client, token, "kisa")
        assert response.status_code == 400
        response = _post_reset(client, token, NEW_PASSWORD, confirm="baska-bir-parola-99")
        assert response.status_code == 400
        assert "Parolalar aynı değil." in response.get_data(as_text=True)
        response = _post_reset(client, token, user.email)
        assert response.status_code == 400
        assert NEW_PASSWORD not in response.get_data(as_text=True)
        assert _post_reset(client, token).status_code == 302

    def test_password_is_never_echoed_back(self, client, admin_user, user):
        token = _reset_token(admin_user, user)
        response = _post_reset(client, token, "kisa-ama-gizli", confirm="uyusmuyor-gizli")
        html = response.get_data(as_text=True)
        assert "kisa-ama-gizli" not in html
        assert "uyusmuyor-gizli" not in html

    def test_token_guessing_is_rate_limited(self, client, admin_user, user, frozen_time):
        token = _reset_token(admin_user, user)
        for index in range(ratelimit.PAIR_THRESHOLD):
            assert client.get(f"/auth/reset/tahmin-{index}").status_code == 404
        response = client.get("/auth/reset/tahmin-son")
        assert response.status_code == 429
        assert int(response.headers["Retry-After"]) > 0
        # Kilit sürerken geçerli bağlantı da bu adresten kullanılamaz; süre dolunca çalışır.
        assert _post_reset(client, token).status_code == 429
        assert _post_login(client, user.email, DEFAULT_PASSWORD).status_code == 302
        frozen_time.tick(ratelimit.MAX_LOCK)
        assert client.application.test_client().get(f"/auth/reset/{token}").status_code == 200

    def test_valid_visits_are_not_counted(self, client, admin_user, user, frozen_time):
        token = _reset_token(admin_user, user)
        for _ in range(ratelimit.PAIR_THRESHOLD * 2):
            assert client.get(f"/auth/reset/{token}").status_code == 200

    def test_post_needs_csrf_token(self, app_factory):
        app = app_factory(WTF_CSRF_ENABLED=True)
        admin = factories.make_user(email="yonetici@example.com", is_admin=True)
        target = factories.make_user(email="hedef@example.com")
        token = _reset_token(admin, target)
        response = _post_reset(app.test_client(), token)
        assert response.status_code == 400
        assert service.get_user_by_email("hedef@example.com").check_password(DEFAULT_PASSWORD)

"""Yönetim: erişim kapısı, kullanıcılar, son yönetici koruması, davetler, kaynak anahtarları, denetim."""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import func, select

from app.core import credentials
from app.core.errors import DomainError
from app.extensions import db
from app.models import AuditLog, Invite, User
from app.modules.admin import service
from tests import factories

SECRET_KEY_VALUE = "jooble-deneme-anahtari-9876"

ADMIN_PAGES = (
    "/admin/",
    "/admin/invites",
    "/admin/job-sources",
    "/admin/settings",
    "/admin/tasks",
    "/admin/audit",
)


def audit_actions() -> list[str]:
    return list(db.session.scalars(select(AuditLog.action).order_by(AuditLog.id)))


# --- Erişim -----------------------------------------------------------------------------------------


class TestGate:
    @pytest.mark.parametrize("path", ADMIN_PAGES)
    def test_pages_render_for_admin(self, client, admin_user, login, path):
        login(client, admin_user)
        assert client.get(path).status_code == 200

    @pytest.mark.parametrize("path", ADMIN_PAGES)
    def test_pages_are_forbidden_for_regular_user(self, client, user, login, path):
        login(client, user)
        response = client.get(path)
        assert response.status_code == 403
        assert "Erişim yok" in response.get_data(as_text=True)

    @pytest.mark.parametrize("path", ADMIN_PAGES)
    def test_pages_require_login(self, client, path):
        assert client.get(path).status_code in (302, 401)

    def test_regular_user_cannot_change_anything(self, client, user, other_user, admin_user, login):
        invite = factories.make_invite(admin_user)
        login(client, user)
        posts = (
            f"/admin/users/{other_user.id}/active",
            f"/admin/users/{user.id}/admin?value=1",
            f"/admin/users/{other_user.id}/sessions",
            f"/admin/users/{other_user.id}/reset-link",
            f"/admin/users/{other_user.id}/unlock",
            f"/admin/users/{other_user.id}/mfa-reset",
            f"/admin/users/{user.id}/ai?value=1",
            "/admin/invites",
            f"/admin/invites/{invite.id}/revoke",
            "/admin/job-sources/jooble/key",
            "/admin/job-sources/jooble/key/delete",
        )
        nonce = other_user.session_nonce
        for path in posts:
            assert client.post(path, data={"field-api_key": "x"}).status_code == 403, path
        db.session.expire_all()
        assert db.session.get(User, other_user.id).is_active
        assert db.session.get(User, other_user.id).session_nonce == nonce
        assert not db.session.get(User, user.id).is_admin
        assert not db.session.get(User, user.id).ai_terminal_allowed
        assert db.session.get(Invite, invite.id) is not None
        assert credentials.get_system_setting("jobs.jooble") is None

    def test_state_changes_reject_get(self, client, admin_user, user, login):
        login(client, admin_user)
        for path in (
            f"/admin/users/{user.id}/active",
            f"/admin/users/{user.id}/admin",
            f"/admin/users/{user.id}/sessions",
            f"/admin/users/{user.id}/reset-link",
            f"/admin/users/{user.id}/unlock",
            f"/admin/users/{user.id}/mfa-reset",
            f"/admin/users/{user.id}/ai",
            "/admin/invites/1/revoke",
            "/admin/job-sources/jooble/key",
        ):
            assert client.get(path).status_code == 405, path


# --- Kullanıcılar -----------------------------------------------------------------------------------


class TestUsers:
    def test_list_shows_users_and_searches(self, client, admin_user, user, other_user, login):
        login(client, admin_user)
        html = client.get("/admin/").get_data(as_text=True)
        assert user.email in html
        assert other_user.email in html
        html = client.get("/admin/?q=mehmet").get_data(as_text=True)
        assert other_user.email in html
        assert user.email not in html

    def test_list_never_shows_private_data(self, client, admin_user, user, login):
        factories.make_application(user, "Gizli başvuru başlığı")
        factories.make_company(user, "Gizli Şirket A.Ş.")
        login(client, admin_user)
        for path in ADMIN_PAGES:
            html = client.get(path).get_data(as_text=True)
            assert "Gizli başvuru başlığı" not in html
            assert "Gizli Şirket A.Ş." not in html

    def test_deactivate_and_reactivate(self, client, admin_user, user, login):
        nonce = user.session_nonce
        login(client, admin_user)
        assert client.post(f"/admin/users/{user.id}/active?value=0").status_code == 302
        db.session.refresh(user)
        assert not user.is_active
        assert user.session_nonce != nonce
        client.post(f"/admin/users/{user.id}/active?value=1")
        db.session.refresh(user)
        assert user.is_active
        assert audit_actions()[-2:] == ["admin.user_deactivated", "admin.user_activated"]

    def test_cannot_deactivate_self(self, admin_user):
        with pytest.raises(DomainError) as info:
            service.set_active(admin_user.id, admin_user.id, False)
        assert info.value.code == "self_deactivate"

    def test_last_admin_cannot_lose_role(self, admin_user):
        with pytest.raises(DomainError):
            service.set_admin(admin_user.id, admin_user.id, False)
        db.session.refresh(admin_user)
        assert admin_user.is_admin

    def test_last_active_admin_guard_ignores_inactive_admins(self, admin_user):
        sleeping = factories.make_user(is_admin=True, is_active=False)
        with pytest.raises(DomainError):
            service.set_admin(sleeping.id, admin_user.id, False)

    def test_grant_then_revoke_with_two_admins(self, client, admin_user, user, login):
        login(client, admin_user)
        client.post(f"/admin/users/{user.id}/admin?value=1")
        db.session.refresh(user)
        assert user.is_admin
        # Artık iki yönetici var: ilki yetkisini bırakabilir.
        service.set_admin(user.id, admin_user.id, False)
        db.session.refresh(admin_user)
        assert not admin_user.is_admin
        with pytest.raises(DomainError):
            service.set_active(admin_user.id, user.id, False)

    def test_end_sessions_rotates_nonce(self, client, admin_user, user, login):
        nonce = user.session_nonce
        login(client, admin_user)
        assert client.post(f"/admin/users/{user.id}/sessions").status_code == 302
        db.session.refresh(user)
        assert user.session_nonce != nonce

    def test_unknown_user_is_404(self, client, admin_user, login):
        login(client, admin_user)
        assert client.post("/admin/users/99999/active?value=0").status_code == 404
        assert client.post("/admin/users/99999/admin?value=1").status_code == 404
        assert client.post("/admin/users/99999/sessions").status_code == 404

    def test_counts(self, admin_user, user):
        factories.make_user(is_active=False)
        assert service.user_counts() == {"total": 3, "active": 2, "admins": 1}


class TestPasswordReset:
    def test_token_round_trip_and_single_use(self, app, admin_user, user):
        token = service.issue_password_reset(admin_user.id, user.id)
        assert service.verify_password_reset(token).id == user.id
        service.redeem_password_reset(token, "yepyeni-uzun-bir-parola-77")
        db.session.refresh(user)
        assert user.check_password("yepyeni-uzun-bir-parola-77")
        with pytest.raises(DomainError) as info:
            service.verify_password_reset(token)
        assert info.value.code == "reset_invalid"

    def test_token_expires(self, app, admin_user, user, frozen_time):
        token = service.issue_password_reset(admin_user.id, user.id)
        frozen_time.tick(timedelta(seconds=service.RESET_TOKEN_MAX_AGE + 60))
        # itsdangerous gerçek saati kullanır; süre denetimi için yaş sınırı sıfıra çekilir.
        original = service.RESET_TOKEN_MAX_AGE
        service.RESET_TOKEN_MAX_AGE = -1
        try:
            with pytest.raises(DomainError):
                service.verify_password_reset(token)
        finally:
            service.RESET_TOKEN_MAX_AGE = original

    def test_garbage_and_inactive(self, app, admin_user, user):
        for bad in (None, "", "bozuk.belirtec", "a" * 300):
            with pytest.raises(DomainError):
                service.verify_password_reset(bad)
        token = service.issue_password_reset(admin_user.id, user.id)
        service.set_active(admin_user.id, user.id, False)
        with pytest.raises(DomainError):
            service.verify_password_reset(token)
        with pytest.raises(DomainError) as info:
            service.issue_password_reset(admin_user.id, user.id)
        assert info.value.code == "user_inactive"

    def test_reset_endpoint_is_registered(self, app):
        from app.web import endpoint_exists

        assert endpoint_exists(service.RESET_ENDPOINT)

    def test_menu_offers_the_reset_link(self, client, admin_user, user, login):
        login(client, admin_user)
        html = client.get("/admin/").get_data(as_text=True)
        assert f"/admin/users/{user.id}/reset-link" in html

    def test_link_works_end_to_end_with_the_real_auth_page(self, app, client, admin_user, user, login):
        """Yönetici bağlantıyı üretir; kullanıcı girişsiz açar, yeni parolasını belirler ve onunla girer.

        Kimlik doğrulama modülünün gerçek `auth.reset_password` ucuna karşı çalışır (sahteleme yok).
        """
        import re
        from html import unescape

        new_password = "yepyeni-uzun-bir-parola-77"
        login(client, admin_user)
        page = client.post(f"/admin/users/{user.id}/reset-link")
        assert page.status_code == 200
        link = re.search(r'id="reset-link">([^<]+)<', page.get_data(as_text=True))
        assert link is not None
        path = "/" + unescape(link.group(1)).split("/", 3)[3]
        assert path.startswith("/auth/reset/")

        visitor = app.test_client()
        assert visitor.get(path).status_code == 200
        done = visitor.post(path, data={"password": new_password, "password_confirm": new_password})
        assert done.status_code == 302
        assert done.headers["Location"].endswith("/auth/login")
        # Bağlantı tek kullanımlıktır.
        assert visitor.get(path).status_code == 404
        db.session.expire_all()
        assert db.session.get(User, user.id).check_password(new_password)
        signed_in = visitor.post("/auth/login", data={"email": user.email, "password": new_password})
        assert signed_in.status_code == 302
        assert visitor.get("/settings/").status_code == 200


# --- Davetler ---------------------------------------------------------------------------------------


class TestInvites:
    def test_create_list_and_revoke(self, client, admin_user, login):
        login(client, admin_user)
        response = client.post("/admin/invites", data={"email": "yeni@example.com", "days": "5"})
        assert response.status_code == 302
        invite = db.session.scalars(select(Invite)).one()
        assert invite.email == "yeni@example.com"
        html = client.get("/admin/invites").get_data(as_text=True)
        assert "yeni@example.com" in html
        assert invite.token in html
        assert client.post(f"/admin/invites/{invite.id}/revoke").status_code == 302
        assert db.session.scalar(select(func.count()).select_from(Invite)) == 0
        assert "admin.invite_revoked" in audit_actions()

    def test_invalid_form_is_rejected(self, client, admin_user, login):
        login(client, admin_user)
        response = client.post("/admin/invites", data={"email": "adres-degil", "days": "0"})
        assert response.status_code in (200, 400)
        assert db.session.scalar(select(func.count()).select_from(Invite)) == 0

    def test_used_invite_cannot_be_revoked(self, admin_user, user):
        invite = factories.make_invite(admin_user)
        invite.used_by_id = user.id
        invite.used_at = invite.created_at
        db.session.commit()
        with pytest.raises(DomainError) as info:
            service.revoke_invite(admin_user.id, invite.id)
        assert info.value.code == "invite_used"

    def test_unknown_invite_is_404(self, client, admin_user, login):
        login(client, admin_user)
        assert client.post("/admin/invites/4242/revoke").status_code == 404

    def test_rows_and_counts(self, admin_user, user, frozen_time):
        factories.make_invite(admin_user, email="acik@example.com")
        factories.make_invite(admin_user, expires_at=frozen_time.now - timedelta(days=1))
        rows = service.invite_rows(list(db.session.scalars(service.invites_query())))
        assert {row.state for row in rows} == {"usable", "expired"}
        assert all(row.created_by == admin_user.email for row in rows)
        assert service.invite_counts() == {"usable": 1, "used": 0}


# --- İlan kaynağı anahtarları -----------------------------------------------------------------------


class TestSourceKeys:
    def test_save_masks_and_never_echoes(self, client, admin_user, login):
        login(client, admin_user)
        response = client.post("/admin/job-sources/jooble/key", data={"field-api_key": SECRET_KEY_VALUE})
        assert response.status_code == 302
        assert credentials.get_system_setting("jobs.jooble")["api_key"] == SECRET_KEY_VALUE
        html = client.get("/admin/job-sources").get_data(as_text=True)
        assert SECRET_KEY_VALUE not in html
        assert SECRET_KEY_VALUE[-4:] in html
        assert "admin.source_key_saved" in audit_actions()
        logged = db.session.scalars(select(AuditLog).where(AuditLog.action == "admin.source_key_saved")).one()
        assert SECRET_KEY_VALUE not in str(logged.data)

    def test_blank_secret_keeps_stored_value(self, admin_user):
        service.save_source_key(admin_user.id, "jooble", {"api_key": SECRET_KEY_VALUE})
        service.save_source_key(admin_user.id, "jooble", {"api_key": ""})
        assert credentials.get_system_setting("jobs.jooble")["api_key"] == SECRET_KEY_VALUE

    def test_required_field_missing(self, admin_user):
        with pytest.raises(DomainError) as info:
            service.save_source_key(admin_user.id, "jooble", {"api_key": "  "})
        assert info.value.code == "source_key_missing"

    def test_delete(self, client, admin_user, login):
        service.save_source_key(admin_user.id, "reed", {"api_key": SECRET_KEY_VALUE})
        login(client, admin_user)
        assert client.post("/admin/job-sources/reed/key/delete").status_code == 302
        assert credentials.get_system_setting("jobs.reed") is None

    def test_unknown_source_is_404(self, client, admin_user, login):
        login(client, admin_user)
        assert client.post("/admin/job-sources/yok/key", data={"field-api_key": "x"}).status_code == 404

    def test_listing_covers_keyed_sources(self, admin_user):
        names = {key.name for key in service.source_keys()}
        assert {"jooble", "adzuna", "careerjet", "reed"} <= names
        assert all(not key.configured for key in service.source_keys())
        assert service.source_states()


# --- Görevler ve denetim ----------------------------------------------------------------------------


class TestTasksAndAudit:
    def test_tasks_show_kind_label_but_no_title_or_payload(self, client, admin_user, user, login):
        """İş başlığı sahibinin verisinden kurulur (şirket adı, posta adresi, arama sözcüğü); gösterilmez."""
        factories.make_task_run(
            user,
            kind="jobs.detect_ats",
            title="ATS panosunu bul: GİZLİ ŞİRKET ADI",
            status="failed",
            log=[{"t": "2026-01-01T10:00:00", "level": "info", "msg": "GİZLİ GÜNLÜK SATIRI"}],
            result={"ozel": "GİZLİ SONUÇ"},
            error="GİZLİ HATA METNİ",
        )
        factories.make_task_run(user, kind="yeni.bilinmeyen_tur", title="Canlı arama: GİZLİ SÖZCÜK")
        login(client, admin_user)
        html = client.get("/admin/tasks").get_data(as_text=True)
        assert "Şirketin başvuru sistemini bulma" in html
        assert "jobs.detect_ats" in html
        # Etiketi olmayan tür, tür adının kendisiyle görünür.
        assert "yeni.bilinmeyen_tur" in html
        assert user.email in html
        assert "Başarısız" in html
        for secret in (
            "GİZLİ ŞİRKET ADI",
            "GİZLİ SÖZCÜK",
            "GİZLİ GÜNLÜK SATIRI",
            "GİZLİ SONUÇ",
            "GİZLİ HATA METNİ",
        ):
            assert secret not in html
        assert "jobs.detect_ats" in client.get("/admin/tasks?status=failed").get_data(as_text=True)
        assert "jobs.detect_ats" not in client.get("/admin/tasks?status=done").get_data(as_text=True)
        assert client.get("/admin/tasks?status=uydurma").status_code == 200

    def test_task_query_selects_no_title_or_payload_columns(self, admin_user):
        columns = {column["name"] for column in service.task_runs_query().column_descriptions}
        assert not columns & {"title", "log", "result", "error", "params"}

    def test_task_kind_label_falls_back_to_the_kind(self):
        assert service.task_kind_label("outreach.send_now") == "E-posta gönderimi"
        assert service.task_kind_label("uydurma.tur") == "uydurma.tur"
        assert service.task_kind_label("") == "İş"

    def test_every_task_kind_started_by_the_app_has_a_label(self):
        """Yeni bir iş türü eklenince yönetim listesinde ham tür adıyla kalmasın."""
        import re
        from pathlib import Path

        import app as app_package

        root = Path(app_package.__file__).parent
        source = "\n".join(path.read_text(encoding="utf-8") for path in root.rglob("*.py"))
        kinds = set(re.findall(r"(?:start_task|launch)\(\s*(?:[\w.]+,\s*)?\"([a-z_]+\.[a-z_]+)\"", source))
        kinds |= set(re.findall(r"\b[A-Z_]*KIND\s*=\s*\"([a-z_]+\.[a-z_]+)\"", source))
        assert len(kinds) >= 15
        assert not sorted(kinds - set(service.TASK_KIND_LABELS))

    def test_audit_lists_and_filters(self, client, admin_user, user, login):
        service.set_active(admin_user.id, user.id, False)
        login(client, admin_user)
        html = client.get("/admin/audit").get_data(as_text=True)
        assert "admin.user_deactivated" in html
        assert admin_user.email in html
        empty = "Süzgece uyan kayıt yok"
        assert empty not in html
        assert empty not in client.get("/admin/audit?q=admin.user").get_data(as_text=True)
        assert empty in client.get("/admin/audit?q=yok.boyle").get_data(as_text=True)
        assert empty in client.get(f"/admin/audit?user={user.email}").get_data(as_text=True)
        assert empty not in client.get(f"/admin/audit?user={admin_user.email}").get_data(as_text=True)

    def test_overview_has_registration_mode(self, app, admin_user):
        keys = {row["key"] for row in service.system_overview()}
        assert any("KAYIT" in key for key in keys)

"""Ayarlar uçları: duman testleri, formlar, gizli değerlerin maskelenmesi, kiracı yalıtımı."""

from __future__ import annotations

import io
import zipfile

import pytest
from sqlalchemy import func, select

from app.core import credentials, prefs
from app.core.notify import notify
from app.core.profile import get_career_profile
from app.extensions import db
from app.models import TaskRun, User
from app.models.system import Notification
from app.modules.settings import data, service, tasks
from tests import factories
from tests.factories import DEFAULT_PASSWORD

API_KEY = "sk-deneme-anahtar-1234567890-ZYXW"
NEW_PASSWORD = "yepyeni-uzun-bir-parola-77"

PAGES = (
    ("/settings/", "Profil"),
    ("/settings/career-profile", "Kariyer profili"),
    ("/settings/skills", "Beceri terimleri"),
    ("/settings/appearance", "Görünüm"),
    ("/settings/notifications", "Bildirim türleri"),
    ("/settings/ai", "Anahtar sizindir"),
    ("/settings/integrations", "Zeruh"),
    ("/settings/security", "Parolayı değiştir"),
    ("/settings/data", "Verilerimi dışa aktar"),
)


class TestPages:
    @pytest.mark.parametrize(("path", "text"), PAGES)
    def test_page_renders(self, client, user, login, path, text):
        login(client, user)
        response = client.get(path)
        assert response.status_code == 200
        assert text in response.get_data(as_text=True)

    @pytest.mark.parametrize(("path", "_text"), PAGES)
    def test_page_requires_login(self, client, path, _text):
        assert client.get(path).status_code in (302, 401)

    def test_state_changes_reject_get(self, client, user, login):
        login(client, user)
        for path in (
            "/settings/email",
            "/settings/skills/delete",
            "/settings/ai/delete",
            "/settings/ai/test",
            "/settings/integrations/zeruh",
            "/settings/integrations/zeruh/delete",
            "/settings/security/sessions",
            "/settings/data/export",
            "/settings/data/exports/1/delete",
            "/settings/data/delete-account",
        ):
            assert client.get(path).status_code == 405, path

    def test_mail_accounts_redirects_to_owner_module(self, client, user, login):
        login(client, user)
        response = client.get("/settings/mail-accounts")
        assert response.status_code == 302
        assert response.headers["Location"].endswith("/outreach/accounts")
        # Hedef gerçekten açılır (Outreach modülünün gerçek sayfası).
        assert client.get(response.headers["Location"]).status_code == 200


class TestProfile:
    def test_update_profile(self, client, user, login):
        login(client, user)
        response = client.post(
            "/settings/",
            data={"display_name": "  Ayşe   Yılmaz ", "timezone": "Europe/Berlin", "language": "en"},
        )
        assert response.status_code == 302
        db.session.refresh(user)
        assert user.display_name == "Ayşe Yılmaz"
        assert user.timezone == "Europe/Berlin"
        assert service.document_language(user.id) == "en"

    def test_invalid_timezone_is_rejected(self, client, user, login):
        login(client, user)
        response = client.post(
            "/settings/", data={"display_name": "Ayşe", "timezone": "Mars/Olympus", "language": "tr"}
        )
        assert response.status_code == 400
        db.session.refresh(user)
        assert user.timezone != "Mars/Olympus"

    def test_change_email_needs_password(self, client, user, login):
        login(client, user)
        response = client.post(
            "/settings/email", data={"new_email": "yeni@example.com", "password": "yanlis"}
        )
        assert response.status_code == 403
        db.session.refresh(user)
        assert user.email == "ayse@example.com"
        response = client.post(
            "/settings/email", data={"new_email": "Yeni@Example.com", "password": DEFAULT_PASSWORD}
        )
        assert response.status_code == 302
        db.session.refresh(user)
        assert user.email == "yeni@example.com"

    def test_change_email_to_taken_address(self, client, user, other_user, login):
        login(client, user)
        response = client.post(
            "/settings/email", data={"new_email": other_user.email, "password": DEFAULT_PASSWORD}
        )
        assert response.status_code == 409
        db.session.refresh(user)
        assert user.email == "ayse@example.com"


class TestCareerProfile:
    def test_save_for_non_software_profession(self, client, user, login):
        login(client, user)
        response = client.post(
            "/settings/career-profile",
            data={
                "domains": ["healthcare"],
                "target_titles": "Yoğun bakım hemşiresi\nKlinik eğitim hemşiresi",
                "seniority": "mid",
                "skills": "Triyaj, Hasta bakımı, Kendi uydurduğum beceri",
                "locations": "İzmir, Manisa",
                "countries": "tr, de",
                "workplace_types": ["onsite"],
                "employment_types": ["full_time"],
                "languages": "Türkçe, İngilizce",
                "salary_min": "45000",
                "salary_currency": "TRY",
                "exclude_keywords": "gece vardiyası",
            },
        )
        assert response.status_code == 302
        profile = get_career_profile(user.id)
        assert profile.target_titles == ["Yoğun bakım hemşiresi", "Klinik eğitim hemşiresi"]
        assert "Kendi uydurduğum beceri" in profile.skills
        assert profile.locations == ["İzmir", "Manisa"]
        assert profile.salary_min == 45000
        assert profile.is_complete
        html = client.get("/settings/career-profile").get_data(as_text=True)
        assert "Yoğun bakım hemşiresi" in html
        assert "Profil hazır" in html

    def test_empty_profile_is_accepted_but_incomplete(self, client, user, login):
        login(client, user)
        assert client.post("/settings/career-profile", data={}).status_code == 302
        assert not get_career_profile(user.id).is_complete

    def test_profiles_are_isolated(self, client, user, other_user, login):
        factories.make_career_profile(other_user, target_titles=["Gizli hedef unvan"])
        login(client, user)
        assert "Gizli hedef unvan" not in client.get("/settings/career-profile").get_data(as_text=True)

    def test_skill_suggest_fragment(self, client, user, login):
        service.save_custom_skill(user.id, "Mizanpaj ustalığı")
        login(client, user)
        html = client.get("/settings/career-profile/skill-suggest?skill_q=mizanp").get_data(as_text=True)
        assert "Mizanpaj ustalığı" in html
        assert "data-insert-text" in html
        assert "<html" not in html
        empty = client.get("/settings/career-profile/skill-suggest?skill_q=qqqzzzxxx")
        assert "öneri yok" in empty.get_data(as_text=True)
        assert client.get("/settings/career-profile/skill-suggest").status_code == 200


class TestCustomSkills:
    def test_add_list_delete(self, client, user, other_user, login):
        login(client, user)
        response = client.post(
            "/settings/skills",
            data={
                "name": "Vardiya çizelgeleme",
                "aliases": "nöbet planı, vardiya planı",
                "domain": "healthcare",
            },
        )
        assert response.status_code == 302
        html = client.get("/settings/skills").get_data(as_text=True)
        assert "Vardiya çizelgeleme" in html
        assert "nöbet planı" in html
        assert service.custom_skills(other_user.id) == []
        assert client.post("/settings/skills/delete", data={"name": "Vardiya çizelgeleme"}).status_code == 302
        assert service.custom_skills(user.id) == []

    def test_escapes_terms(self, client, user, login):
        service.save_custom_skill(user.id, "<b>kalın</b> terim")
        login(client, user)
        html = client.get("/settings/skills").get_data(as_text=True)
        assert "<b>kalın</b>" not in html
        assert "&lt;b&gt;kalın&lt;/b&gt;" in html

    def test_too_short_term(self, client, user, login):
        login(client, user)
        assert client.post("/settings/skills", data={"name": "x"}).status_code == 400


class TestNotifications:
    def test_toggle_groups(self, client, user, login):
        login(client, user)
        response = client.post("/settings/notifications", data={"enabled": ["applications", "reminders"]})
        assert response.status_code == 302
        assert service.muted_notification_groups(user.id) == {"jobs", "outreach"}
        # Modüllerin bildirim yazdığı tek yol çekirdek yardımcıdır; tercih orada uygulanır.
        assert notify(user.id, "jobs.saved_search", "Susturulmuş", commit=True) is None
        assert notify(user.id, "reminders.due", "İletilir", commit=True) is not None
        titles = list(db.session.scalars(select(Notification.title).where(Notification.user_id == user.id)))
        assert titles == ["İletilir"]


class TestAI:
    def test_save_masks_key(self, client, user, login):
        login(client, user)
        response = client.post(
            "/settings/ai",
            data={"provider": "anthropic", "api_key": API_KEY, "monthly_budget_usd": "12.5"},
        )
        assert response.status_code == 302
        stored = credentials.get_credential(user.id, "llm")
        assert stored["api_key"] == API_KEY
        assert stored["monthly_budget_usd"] == 12.5
        assert stored["model_fast"]
        html = client.get("/settings/ai").get_data(as_text=True)
        assert API_KEY not in html
        assert API_KEY[-4:] in html

    def test_blank_key_keeps_stored_key(self, client, user, login):
        service.save_llm_settings(user.id, provider="anthropic", api_key=API_KEY)
        login(client, user)
        client.post("/settings/ai", data={"provider": "anthropic", "api_key": "", "model_fast": "ozel-model"})
        stored = credentials.get_credential(user.id, "llm")
        assert stored["api_key"] == API_KEY
        assert stored["model_fast"] == "ozel-model"

    def test_compatible_provider_without_models_keeps_the_form(self, client, user, login, dns):
        login(client, user)
        data = {"provider": "openai_compat", "api_key": API_KEY, "base_url": "https://llm.example.com/v1"}
        response = client.post("/settings/ai", data=data)
        assert response.status_code == 400
        html = response.get_data(as_text=True)
        assert "Hızlı model adını yazın" in html
        assert "https://llm.example.com/v1" in html
        assert API_KEY not in html
        assert credentials.get_credential(user.id, "llm") is None
        data.update(model_fast="hizli-model", model_smart="guclu-model")
        assert client.post("/settings/ai", data=data).status_code == 302
        assert credentials.get_credential(user.id, "llm")["model_smart"] == "guclu-model"

    def test_settings_form_has_a_stable_anchor(self, client, user, login):
        """Başka modüller "yapay zekâyı aç" bağlantısını `settings.ai#ayarlar` adresine verir."""
        from flask import url_for

        login(client, user)
        with client.application.test_request_context():
            target = url_for(service.AI_SETTINGS_ENDPOINT, _anchor=service.AI_SETTINGS_ANCHOR)
        assert target == "/settings/ai#ayarlar"
        assert 'id="ayarlar"' in client.get("/settings/ai").get_data(as_text=True)

    def test_missing_key_is_rejected(self, client, user, login):
        login(client, user)
        assert client.post("/settings/ai", data={"provider": "anthropic"}).status_code == 400
        assert credentials.get_credential(user.id, "llm") is None

    def test_private_base_url_is_rejected(self, client, user, login):
        login(client, user)
        response = client.post(
            "/settings/ai",
            data={"provider": "openai_compat", "api_key": API_KEY, "base_url": "http://127.0.0.1:8080/v1"},
        )
        assert response.status_code == 400
        assert credentials.get_credential(user.id, "llm") is None

    def test_settings_are_isolated(self, client, user, other_user, login):
        service.save_llm_settings(other_user.id, provider="anthropic", api_key=API_KEY)
        login(client, user)
        html = client.get("/settings/ai").get_data(as_text=True)
        assert API_KEY[-4:] not in html
        client.post("/settings/ai/delete")
        assert credentials.get_credential(other_user.id, "llm")["api_key"] == API_KEY

    def test_delete(self, client, user, login):
        service.save_llm_settings(user.id, provider="anthropic", api_key=API_KEY)
        login(client, user)
        assert client.post("/settings/ai/delete").status_code == 302
        assert credentials.get_credential(user.id, "llm") is None

    def test_connection_test_runs_as_task(self, client, user, login, fake_llm):
        fake_llm.queue("hazır")
        login(client, user)
        response = client.post("/settings/ai/test")
        assert response.status_code == 302
        run = db.session.scalars(select(TaskRun).where(TaskRun.kind == tasks.LLM_TEST_KIND)).one()
        assert run.user_id == user.id
        assert run.status == "done"
        assert len(fake_llm.calls) == 1
        html = client.get(f"/settings/ai?run={run.id}").get_data(as_text=True)
        assert "Bağlantı çalışıyor." in html

    def test_connection_test_without_settings_fails_calmly(self, client, user, login):
        login(client, user)
        client.post("/settings/ai/test")
        run = db.session.scalars(select(TaskRun).where(TaskRun.kind == tasks.LLM_TEST_KIND)).one()
        assert run.status == "failed"
        assert "Yapay zekâ ayarı eksik" in (run.error or "")

    def test_other_users_test_run_is_not_shown(self, client, user, other_user, login):
        theirs = factories.make_task_run(
            other_user,
            kind=tasks.LLM_TEST_KIND,
            title="Başkasının sınaması",
            status="done",
            log=[{"t": "2026-01-01T10:00:00", "level": "info", "msg": "GİZLİ SATIR"}],
        )
        login(client, user)
        html = client.get(f"/settings/ai?run={theirs.id}").get_data(as_text=True)
        assert "GİZLİ SATIR" not in html
        assert "Başkasının sınaması" not in html


class TestIntegrations:
    def test_zeruh_key_save_mask_delete(self, client, user, other_user, login):
        login(client, user)
        assert client.post("/settings/integrations/zeruh", data={"api_key": API_KEY}).status_code == 302
        assert credentials.get_credential(user.id, service.ZERUH_SERVICE)["api_key"] == API_KEY
        assert credentials.get_credential(other_user.id, service.ZERUH_SERVICE) is None
        html = client.get("/settings/integrations").get_data(as_text=True)
        assert API_KEY not in html
        assert API_KEY[-4:] in html
        assert client.post("/settings/integrations/zeruh/delete").status_code == 302
        assert credentials.get_credential(user.id, service.ZERUH_SERVICE) is None

    def test_empty_key_is_rejected(self, client, user, login):
        login(client, user)
        assert client.post("/settings/integrations/zeruh", data={"api_key": ""}).status_code == 400


class TestSecurity:
    def test_change_password_keeps_this_session(self, client, user, login):
        nonce = user.session_nonce
        login(client, user)
        response = client.post(
            "/settings/security",
            data={
                "current_password": DEFAULT_PASSWORD,
                "new_password": NEW_PASSWORD,
                "confirm": NEW_PASSWORD,
            },
        )
        assert response.status_code == 302
        db.session.refresh(user)
        assert user.check_password(NEW_PASSWORD)
        assert user.session_nonce != nonce
        assert client.get("/settings/security").status_code == 200

    def test_wrong_current_password(self, client, user, login):
        login(client, user)
        response = client.post(
            "/settings/security",
            data={"current_password": "yanlis-parola", "new_password": NEW_PASSWORD, "confirm": NEW_PASSWORD},
        )
        assert response.status_code == 403
        db.session.refresh(user)
        assert user.check_password(DEFAULT_PASSWORD)

    def test_mismatched_confirmation(self, client, user, login):
        login(client, user)
        response = client.post(
            "/settings/security",
            data={
                "current_password": DEFAULT_PASSWORD,
                "new_password": NEW_PASSWORD,
                "confirm": "baska-bir-sey-123",
            },
        )
        assert response.status_code == 400
        db.session.refresh(user)
        assert user.check_password(DEFAULT_PASSWORD)

    def test_sign_out_other_sessions(self, app, client, user, login):
        other_browser = app.test_client()
        client.post("/auth/login", data={"email": user.email, "password": DEFAULT_PASSWORD})
        other_browser.post("/auth/login", data={"email": user.email, "password": DEFAULT_PASSWORD})
        assert other_browser.get("/settings/security").status_code == 200
        assert client.post("/settings/security/sessions").status_code == 302
        assert client.get("/settings/security").status_code == 200
        assert other_browser.get("/settings/security").status_code in (302, 401)

    def test_recent_sign_ins_are_listed_for_own_email_only(self, app, client, user, other_user, login):
        app.test_client().post("/auth/login", data={"email": user.email, "password": "yanlis"})
        app.test_client().post("/auth/login", data={"email": other_user.email, "password": "yanlis"})
        attempts = service.recent_sign_ins(user.id)
        assert attempts
        assert {attempt.email for attempt in attempts} == {user.email}
        login(client, user)
        assert "Başarısız" in client.get("/settings/security").get_data(as_text=True)


class TestData:
    def test_export_runs_in_background_and_downloads(self, client, user, login):
        factories.make_company(user, "Benim Şirketim A.Ş.")
        login(client, user)
        assert client.post("/settings/data/export").status_code == 302
        run = db.session.scalars(select(TaskRun).where(TaskRun.kind == data.EXPORT_KIND)).one()
        assert run.status == "done"
        assert "İndir" in client.get("/settings/data").get_data(as_text=True)
        response = client.get(f"/settings/data/exports/{run.id}")
        assert response.status_code == 200
        assert response.headers["Content-Disposition"].startswith("attachment")
        archive = zipfile.ZipFile(io.BytesIO(response.data))
        assert "veri/companies.json" in archive.namelist()
        assert "Benim Şirketim A.Ş." in archive.read("veri/companies.json").decode()

    def test_other_users_export_is_404(self, client, user, other_user, login):
        login(client, other_user)
        client.post("/settings/data/export")
        run = db.session.scalars(select(TaskRun).where(TaskRun.kind == data.EXPORT_KIND)).one()
        stored_name = run.result["stored_name"]
        login(client, user)
        assert client.get(f"/settings/data/exports/{run.id}").status_code == 404
        assert client.post(f"/settings/data/exports/{run.id}/delete").status_code == 404
        db.session.refresh(run)
        assert run.result["stored_name"] == stored_name
        assert data.export_file(other_user.id, run.id)[0].exists()

    def test_delete_export_file(self, client, user, login):
        login(client, user)
        client.post("/settings/data/export")
        run = db.session.scalars(select(TaskRun).where(TaskRun.kind == data.EXPORT_KIND)).one()
        path = data.export_file(user.id, run.id)[0]
        assert client.post(f"/settings/data/exports/{run.id}/delete").status_code == 302
        assert not path.exists()
        assert client.get(f"/settings/data/exports/{run.id}").status_code == 404

    def test_unfinished_or_foreign_kind_run_is_not_downloadable(self, client, user, login):
        other_kind = factories.make_task_run(user, status="done", result={"stored_name": "x.zip"})
        login(client, user)
        assert client.get(f"/settings/data/exports/{other_kind.id}").status_code == 404
        assert client.get("/settings/data/exports/99999").status_code == 404

    def test_delete_account_needs_password_and_confirmation(self, client, user, login):
        login(client, user)
        response = client.post(
            "/settings/data/delete-account", data={"password": "yanlis", "confirmation": user.email}
        )
        assert response.status_code == 403
        response = client.post(
            "/settings/data/delete-account",
            data={"password": DEFAULT_PASSWORD, "confirmation": "baskasi@example.com"},
        )
        assert response.status_code == 400
        assert db.session.get(User, user.id) is not None

    def test_delete_account_removes_user_and_signs_out(self, client, user, other_user, login):
        user_id = user.id
        factories.make_company(user, "Silinecek Şirket")
        factories.make_company(other_user, "Kalacak Şirket")
        prefs.set_pref(user_id, "deneme", {"a": 1})
        login(client, user)
        response = client.post(
            "/settings/data/delete-account",
            data={"password": DEFAULT_PASSWORD, "confirmation": "ayse@example.com"},
        )
        assert response.status_code == 302
        assert "/auth/login" in response.headers["Location"]
        db.session.expire_all()
        assert db.session.get(User, user_id) is None
        assert db.session.scalar(select(func.count()).select_from(User)) == 1
        assert client.get("/settings/").status_code in (302, 401)

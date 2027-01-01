"""Ayarlar: gözden geçirmede bulunan açıkların testleri (anahtar sızıntısı, parola denemesi sınırı,
CSRF, dışa aktarımda yabancı kimlik, terim listesinin sayfalanması)."""

from __future__ import annotations

import io
import json
import zipfile

import pytest
from sqlalchemy import func, select

from app.core import credentials
from app.core.errors import DomainError
from app.extensions import db
from app.models import Company, User
from app.models.user import LoginAttempt
from app.modules.settings import data, service
from app.security import ratelimit
from tests import factories
from tests.factories import DEFAULT_PASSWORD

API_KEY = "sk-deneme-anahtar-1234567890-ZYXW"
OTHER_KEY = "sk-baska-anahtar-0987654321-ABCD"
WRONG = "yanlis-parola-000"
#: Uyumlu sağlayıcının önerilen modeli yoktur; model adları zorunludur.
MODELS = {"model_fast": "hizli-model", "model_smart": "guclu-model"}


def failed_attempts(email: str) -> int:
    return db.session.scalar(
        select(func.count())
        .select_from(LoginAttempt)
        .where(LoginAttempt.email == email, LoginAttempt.success.is_(False))
    )


class TestLLMKeyCannotBeRedirected:
    """Oturumu ele geçiren biri, kayıtlı anahtarı kendi sunucusuna yönlendirerek okuyamamalı."""

    def test_new_base_url_needs_the_key_again(self, user, dns):
        service.save_llm_settings(
            user.id,
            provider="openai_compat",
            api_key=API_KEY,
            base_url="https://llm.example.com/v1",
            **MODELS,
        )
        with pytest.raises(DomainError) as error:
            service.save_llm_settings(
                user.id, provider="openai_compat", api_key="", base_url="https://saldirgan.example.net/v1"
            )
        assert error.value.code == "llm_key_required"
        stored = credentials.get_credential(user.id, "llm")
        assert stored["base_url"] == "https://llm.example.com/v1"
        assert stored["api_key"] == API_KEY

    def test_adding_a_base_url_to_a_keyed_provider_needs_the_key(self, user, dns):
        service.save_llm_settings(user.id, provider="openai_compat", api_key=API_KEY, **MODELS)
        with pytest.raises(DomainError):
            service.save_llm_settings(
                user.id, provider="openai_compat", base_url="https://saldirgan.example.net/v1"
            )

    def test_same_base_url_keeps_the_key(self, user, dns):
        service.save_llm_settings(
            user.id,
            provider="openai_compat",
            api_key=API_KEY,
            base_url="https://llm.example.com/v1",
            **MODELS,
        )
        service.save_llm_settings(
            user.id,
            provider="openai_compat",
            base_url="https://llm.example.com/v1",
            model_fast="hizli",
            model_smart="guclu",
        )
        stored = credentials.get_credential(user.id, "llm")
        assert stored["api_key"] == API_KEY
        assert stored["model_fast"] == "hizli"

    def test_new_base_url_with_new_key_is_saved(self, user, dns):
        service.save_llm_settings(
            user.id,
            provider="openai_compat",
            api_key=API_KEY,
            base_url="https://llm.example.com/v1",
            **MODELS,
        )
        service.save_llm_settings(
            user.id,
            provider="openai_compat",
            api_key=OTHER_KEY,
            base_url="https://yeni.example.org/v1",
            **MODELS,
        )
        stored = credentials.get_credential(user.id, "llm")
        assert (stored["api_key"], stored["base_url"]) == (OTHER_KEY, "https://yeni.example.org/v1")

    def test_route_explains_and_keeps_settings(self, client, user, login, dns):
        service.save_llm_settings(
            user.id,
            provider="openai_compat",
            api_key=API_KEY,
            base_url="https://llm.example.com/v1",
            **MODELS,
        )
        login(client, user)
        response = client.post(
            "/settings/ai",
            data={"provider": "openai_compat", "api_key": "", "base_url": "https://saldirgan.example.net/v1"},
        )
        assert response.status_code == 400
        assert "anahtarını yeniden girin" in response.get_data(as_text=True)
        assert credentials.get_credential(user.id, "llm")["base_url"] == "https://llm.example.com/v1"


class TestPasswordConfirmationThrottle:
    """Parola soran uçlar giriş sayfasıyla aynı deneme sınırına bağlıdır."""

    def test_wrong_password_is_recorded(self, user):
        with pytest.raises(DomainError) as error:
            service.change_email(user.id, "yeni@example.com", WRONG, ip="203.0.113.9")
        assert error.value.code == "password_wrong"
        assert failed_attempts(user.email) == 1

    def test_correct_password_records_nothing(self, user):
        service.change_email(user.id, "yeni@example.com", DEFAULT_PASSWORD, ip="203.0.113.9")
        assert db.session.scalar(select(func.count()).select_from(LoginAttempt)) == 0

    def test_locks_after_repeated_failures_even_with_right_password(self, user):
        for _ in range(ratelimit.PAIR_THRESHOLD):
            with pytest.raises(DomainError):
                service.change_password(user.id, WRONG, "yepyeni-uzun-bir-parola-77", ip="203.0.113.9")
        with pytest.raises(DomainError) as error:
            service.change_password(user.id, DEFAULT_PASSWORD, "yepyeni-uzun-bir-parola-77", ip="203.0.113.9")
        assert error.value.code == "password_throttled"
        assert error.value.status_code == 429
        db.session.refresh(user)
        assert user.check_password(DEFAULT_PASSWORD)
        # Reddedilen deneme sayılmaz; kilit kendiliğinden uzamaz.
        assert failed_attempts(user.email) == ratelimit.PAIR_THRESHOLD

    def test_delete_account_is_throttled_too(self, user):
        for _ in range(ratelimit.PAIR_THRESHOLD):
            with pytest.raises(DomainError):
                data.delete_account(user.id, WRONG, user.email, ip="203.0.113.9")
        with pytest.raises(DomainError) as error:
            data.delete_account(user.id, DEFAULT_PASSWORD, user.email, ip="203.0.113.9")
        assert error.value.code == "password_throttled"
        assert db.session.get(User, user.id) is not None

    def test_routes_pass_the_client_address(self, client, user, login):
        login(client, user)
        for _ in range(ratelimit.PAIR_THRESHOLD):
            response = client.post(
                "/settings/email", data={"new_email": "yeni@example.com", "password": WRONG}
            )
            assert response.status_code == 403
        response = client.post(
            "/settings/email", data={"new_email": "yeni@example.com", "password": DEFAULT_PASSWORD}
        )
        assert response.status_code == 429
        assert "Çok fazla" in response.get_data(as_text=True)
        db.session.refresh(user)
        assert user.email != "yeni@example.com"
        attempt = db.session.scalars(select(LoginAttempt)).first()
        assert attempt.ip == "127.0.0.1"


POST_ENDPOINTS = (
    "/settings/",
    "/settings/email",
    "/settings/career-profile",
    "/settings/skills",
    "/settings/skills/delete",
    "/settings/notifications",
    "/settings/ai",
    "/settings/ai/delete",
    "/settings/ai/test",
    "/settings/integrations/zeruh",
    "/settings/integrations/zeruh/delete",
    "/settings/security",
    "/settings/security/sessions",
    "/settings/security/mfa/codes",
    "/settings/security/mfa/reset",
    "/settings/data/export",
    "/settings/data/exports/1/delete",
    "/settings/data/delete-account",
)


class TestCsrf:
    @pytest.mark.parametrize("path", POST_ENDPOINTS)
    def test_post_without_token_is_rejected(self, app_factory, login, path):
        app = app_factory(WTF_CSRF_ENABLED=True)
        client = login(app.test_client(), factories.make_user())
        assert client.post(path, data={}).status_code == 400

    def test_every_post_rule_is_listed(self, app):
        rules = {
            rule.rule.replace("<int:run_id>", "1")
            for rule in app.url_map.iter_rules()
            if rule.endpoint.startswith("settings.") and "POST" in rule.methods
        }
        assert rules == set(POST_ENDPOINTS)


class TestExportLeavesOutForeignIds:
    def test_origin_user_id_is_not_exported(self, user, other_user):
        source = factories.publish(factories.make_company(other_user, "Kaynak A.Ş."))
        factories.make_company(user, "Kopya A.Ş.", origin_id=source.id, origin_user_id=other_user.id)
        content, _stats = data.build_export(user.id)
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            rows = json.loads(archive.read("veri/companies.json"))
        assert [row["name"] for row in rows] == ["Kopya A.Ş."]
        assert "origin_user_id" not in rows[0]
        assert rows[0]["origin_id"] == source.id
        assert db.session.get(Company, source.id).user_id == other_user.id


class TestSkillListPaging:
    def seed(self, user_id: int, count: int) -> None:
        for index in range(count):
            service.save_custom_skill(user_id, f"Özel terim {index:03d}")

    def test_page_and_search(self, user):
        self.seed(user.id, 60)
        service.save_custom_skill(user.id, "Triyaj kaydı", aliases="acil sınıflama")
        first = service.custom_skill_page(user.id, page=1, per_page=50)
        assert (first.total, len(first.items), first.pages) == (61, 50, 2)
        assert len(service.custom_skill_page(user.id, page=2, per_page=50).items) == 11
        found = service.custom_skill_page(user.id, "SINIFLAMA", page=1, per_page=50)
        assert [item.name for item in found.items] == ["Triyaj kaydı"]

    def test_page_past_the_end_is_empty_not_an_error(self, user):
        self.seed(user.id, 3)
        assert service.custom_skill_page(user.id, page=9, per_page=50).items == []

    def test_route_shows_one_page_and_links_the_next(self, client, user, login):
        self.seed(user.id, 60)
        login(client, user)
        html = client.get("/settings/skills").get_data(as_text=True)
        assert "Özel terim 000" in html
        assert "Özel terim 059" not in html
        assert "page=2" in html
        assert "Özel terim 059" in client.get("/settings/skills?page=2").get_data(as_text=True)

    def test_search_without_match_has_its_own_empty_state(self, client, user, login):
        self.seed(user.id, 2)
        login(client, user)
        html = client.get("/settings/skills?q=yokboyle").get_data(as_text=True)
        assert "Aramaya uyan terim yok" in html

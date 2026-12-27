"""Anthropic sağlayıcısı: SDK sahte istemciyle değiştirilir; gerçek API hiç çağrılmaz."""

from __future__ import annotations

import logging
from types import SimpleNamespace
from typing import Any

import anthropic
import httpx2
import pytest
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.core import credentials
from app.core.enums import LLMCallStatus
from app.extensions import db
from app.integrations.llm import LLMError, anthropic_provider
from app.integrations.llm import service as llm
from app.models.system import LLMCall

API_KEY = "sk-ant-test-gizli-anahtar"
REQUEST = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")


def message(
    text: str = "Merhaba", *, stop_reason: str = "end_turn", model: str = "claude-haiku-5-5", **usage: int
):
    usage.setdefault("input_tokens", 1000)
    usage.setdefault("output_tokens", 500)
    blocks = [SimpleNamespace(type="thinking", thinking=""), SimpleNamespace(type="text", text=text)]
    return SimpleNamespace(
        content=blocks, stop_reason=stop_reason, model=model, usage=SimpleNamespace(**usage)
    )


class FakeClient:
    def __init__(self, *responses: Any):
        self.responses = list(responses)
        self.requests: list[dict[str, Any]] = []
        self.messages = SimpleNamespace(create=self._create)

    def _create(self, **request: Any) -> Any:
        self.requests.append(request)
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


@pytest.fixture
def client(monkeypatch):
    fake = FakeClient()
    seen: list[str] = []

    def build(api_key: str) -> FakeClient:
        seen.append(api_key)
        return fake

    monkeypatch.setattr(anthropic_provider, "_build_client", build)
    fake.keys = seen  # type: ignore[attr-defined]
    return fake


def provider() -> anthropic_provider.AnthropicProvider:
    return anthropic_provider.AnthropicProvider({"api_key": API_KEY, "base_url": "https://kotu.example.com"})


def status_error(cls: type[anthropic.APIStatusError], status: int) -> anthropic.APIStatusError:
    return cls(f"hata {API_KEY}", response=httpx2.Response(status, request=REQUEST), body=None)


class Verdict(BaseModel):
    score: int = Field(ge=0, le=100)
    reasons: list[str] = Field(default_factory=list, max_length=5)


class TestRegistration:
    def test_registered_with_contract_defaults(self, app):
        spec = {item.name: item for item in llm.providers()}["anthropic"]
        assert (spec.default_fast, spec.default_smart) == ("claude-haiku-5-5", "claude-sonnet-5-6")
        assert spec.needs_key is True
        assert spec.label

    def test_real_client_is_pinned_to_the_official_address(self):
        real = anthropic_provider._build_client(API_KEY)
        assert str(real.base_url).rstrip("/") == "https://api.anthropic.com"
        assert real.max_retries == anthropic_provider.MAX_RETRIES
        assert real.timeout.read == anthropic_provider.REQUEST_TIMEOUT_SECONDS
        assert real.timeout.connect == anthropic_provider.CONNECT_TIMEOUT_SECONDS

    def test_enabled_only_with_a_key(self, user):
        credentials.set_credential(user.id, "llm", {"provider": "anthropic", "api_key": ""})
        assert llm.is_enabled(user.id) is False
        credentials.set_credential(user.id, "llm", {"provider": "anthropic", "api_key": API_KEY})
        assert llm.is_enabled(user.id) is True


class TestGenerate:
    def test_text_request_shape_and_result(self, client):
        client.responses.append(message("Ön yazı taslağı"))
        result = provider().generate(
            system="Sistem", prompt="İstem", model="claude-haiku-5-5", max_tokens=2000
        )
        assert result.text == "Ön yazı taslağı"
        assert (result.provider, result.model) == ("anthropic", "claude-haiku-5-5")
        request = client.requests[0]
        assert request["model"] == "claude-haiku-5-5"
        assert request["system"] == "Sistem"
        assert request["messages"] == [{"role": "user", "content": "İstem"}]
        assert request["max_tokens"] >= 4000
        # Güncel modellerde 400 döndüren parametreler gönderilmez.
        assert not {"temperature", "top_p", "top_k", "thinking", "output_config"} & set(request)
        assert client.keys == [API_KEY]

    def test_empty_system_is_omitted(self, client):
        client.responses.append(message())
        provider().generate(system="", prompt="İstem", model="claude-haiku-5-5")
        assert "system" not in client.requests[0]

    def test_last_text_block_wins_over_thinking(self, client):
        response = message("son")
        response.content.insert(1, SimpleNamespace(type="text", text="ilk"))
        client.responses.append(response)
        assert provider().generate(system="s", prompt="p", model="m").text == "son"

    def test_structured_output_uses_json_schema_format(self, client):
        client.responses.append(message('{"score": 80, "reasons": []}'))
        provider().generate(
            system="s", prompt="p", model="claude-sonnet-5-6", json_schema=Verdict.model_json_schema()
        )
        output_format = client.requests[0]["output_config"]["format"]
        assert output_format["type"] == "json_schema"
        schema = output_format["schema"]
        assert schema["additionalProperties"] is False
        # Desteklenmeyen sayısal ve dizi kısıtları şemadan ayıklanır (doğrulamayı servis yapar).
        assert "minimum" not in schema["properties"]["score"]
        assert "maxItems" not in schema["properties"]["reasons"]

    def test_missing_key_fails_before_any_request(self, client):
        with pytest.raises(LLMError, match="anahtarı girilmemiş"):
            anthropic_provider.AnthropicProvider({}).generate(system="s", prompt="p", model="m")
        assert client.requests == []

    @pytest.mark.parametrize(
        ("stop_reason", "needle"),
        [
            ("refusal", "güvenlik"),
            ("max_tokens", "yarıda kesildi"),
            ("schema_enforcement_failed", "istenen biçimde"),
        ],
    )
    def test_unusable_stop_reasons_raise(self, client, stop_reason, needle):
        client.responses.append(message("yarım", stop_reason=stop_reason))
        with pytest.raises(LLMError, match=needle):
            provider().generate(system="s", prompt="p", model="m")

    def test_empty_reply_raises(self, client):
        client.responses.append(message("   "))
        with pytest.raises(LLMError, match="boş yanıt"):
            provider().generate(system="s", prompt="p", model="m")


class TestErrors:
    @pytest.mark.parametrize(
        ("error", "needle"),
        [
            (status_error(anthropic.AuthenticationError, 401), "anahtarı geçersiz"),
            (status_error(anthropic.PermissionDeniedError, 403), "izni yok"),
            (status_error(anthropic.NotFoundError, 404), "Model bulunamadı"),
            (status_error(anthropic.RateLimitError, 429), "istek sınırı"),
            (status_error(anthropic.BadRequestError, 400), "reddetti"),
            (status_error(anthropic.InternalServerError, 529), "HTTP 529"),
            (anthropic.APITimeoutError(request=REQUEST), "zamanında yanıt vermedi"),
            (anthropic.APIConnectionError(request=REQUEST), "bağlanılamadı"),
        ],
    )
    def test_sdk_errors_become_turkish_llm_errors(self, client, caplog, error, needle):
        client.responses.append(error)
        with caplog.at_level(logging.DEBUG), pytest.raises(LLMError, match=needle) as raised:
            provider().generate(system="gizli sistem", prompt="gizli istem", model="m")
        assert API_KEY not in str(raised.value)
        assert raised.value.__cause__ is None
        assert API_KEY not in caplog.text
        assert "gizli istem" not in caplog.text
        assert "gizli sistem" not in caplog.text


class TestCost:
    @pytest.mark.parametrize(
        ("model", "expected"),
        [
            ("claude-haiku-5-5", 0.00035),
            ("claude-sonnet-5-6", 0.007),
            ("claude-opus-5-6", 0.014),
            ("bilinmeyen-model", 0.0),
        ],
    )
    def test_price_table(self, model, expected):
        usage = SimpleNamespace(input_tokens=1000, output_tokens=500)
        result = anthropic_provider.estimate_cost(model, usage)
        assert (result.input_tokens, result.output_tokens) == (1000, 500)
        assert result.cost_usd == pytest.approx(expected)

    def test_cache_rows_and_long_haiku_prompts(self):
        cached = SimpleNamespace(
            input_tokens=1000,
            output_tokens=0,
            cache_read_input_tokens=10_000,
            cache_creation_input_tokens=2000,
        )
        result = anthropic_provider.estimate_cost("claude-sonnet-5-6", cached)
        assert result.input_tokens == 13_000
        assert result.cost_usd == pytest.approx((1000 + 1000 + 2500) * 2 / 1_000_000)
        long_prompt = SimpleNamespace(input_tokens=200_000, output_tokens=1000)
        assert anthropic_provider.estimate_cost("claude-haiku-5-5", long_prompt).cost_usd == pytest.approx(
            (200_000 * 0.5 + 1000 * 2.5) / 1_000_000
        )

    def test_missing_usage_is_zero(self):
        assert anthropic_provider.estimate_cost("claude-haiku-5-5", None).cost_usd == 0.0


class TestThroughService:
    @pytest.fixture
    def enabled(self, user):
        credentials.set_credential(
            user.id, "llm", {"provider": "anthropic", "api_key": API_KEY, "monthly_budget_usd": 1}
        )

    def test_usage_and_cost_are_recorded(self, user, enabled, client):
        client.responses.append(message("Yanıt", model="claude-haiku-5-5"))
        result = llm.generate_text(user.id, "cover_letter", "sistem", "istem")
        assert result.text == "Yanıt"
        assert client.requests[0]["model"] == "claude-haiku-5-5"
        row = db.session.scalars(select(LLMCall)).one()
        assert (row.provider, row.model, row.status) == ("anthropic", "claude-haiku-5-5", LLMCallStatus.OK)
        assert (row.input_tokens, row.output_tokens) == (1000, 500)
        assert row.cost_usd == pytest.approx(0.00035)
        assert llm.month_spend(user.id) == pytest.approx(0.00035)

    def test_smart_model_and_user_override(self, user, client):
        credentials.set_credential(
            user.id, "llm", {"provider": "anthropic", "api_key": API_KEY, "model_smart": "claude-opus-5-6"}
        )
        client.responses.extend([message(model="claude-opus-5-6"), message()])
        llm.generate_text(user.id, "t", "s", "akıllı", smart=True)
        llm.generate_text(user.id, "t", "s", "hızlı")
        assert [request["model"] for request in client.requests] == ["claude-opus-5-6", "claude-haiku-5-5"]

    def test_structured_output_is_validated(self, user, enabled, client):
        client.responses.append(message('{"score": 72, "reasons": ["uygun"]}', model="claude-sonnet-5-6"))
        verdict = llm.generate_structured(user.id, "ats", "sistem", "istem", Verdict, smart=True)
        assert verdict == Verdict(score=72, reasons=["uygun"])
        assert client.requests[0]["model"] == "claude-sonnet-5-6"

    def test_provider_error_is_recorded_without_secrets(self, user, enabled, client):
        client.responses.append(status_error(anthropic.AuthenticationError, 401))
        with pytest.raises(LLMError):
            llm.generate_text(user.id, "cover_letter", "sistem", "istem")
        row = db.session.scalars(select(LLMCall)).one()
        assert row.status == LLMCallStatus.ERROR
        assert API_KEY not in (row.error or "")
        assert row.cost_usd == 0

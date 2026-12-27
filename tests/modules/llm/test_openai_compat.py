"""OpenAI uyumlu sağlayıcı: HTTP yanıtları `responses` ile sahte verilir; gerçek uç çağrılmaz."""

from __future__ import annotations

import json
import logging
from typing import Any

import pytest
import requests
import responses
from pydantic import BaseModel
from sqlalchemy import select

from app.core import credentials
from app.core.enums import LLMCallStatus
from app.extensions import db
from app.integrations.llm import LLMError, openai_compat
from app.integrations.llm import service as llm
from app.models.system import LLMCall

API_KEY = "sk-test-gizli-anahtar"
BASE = "https://llm.example.com/v1"
URL = f"{BASE}/chat/completions"


class Verdict(BaseModel):
    score: int
    note: str = ""


SCHEMA = Verdict.model_json_schema()


def completion(
    content: Any, *, finish: str = "stop", model: str = "ornek-model", **usage: Any
) -> dict[str, Any]:
    usage.setdefault("prompt_tokens", 1000)
    usage.setdefault("completion_tokens", 500)
    return {
        "model": model,
        "choices": [{"message": {"role": "assistant", "content": content}, "finish_reason": finish}],
        "usage": usage,
    }


def provider(**overrides: Any) -> openai_compat.OpenAICompatProvider:
    return openai_compat.OpenAICompatProvider({"api_key": API_KEY, "base_url": BASE, **overrides})


def sent(index: int = 0) -> dict[str, Any]:
    return json.loads(responses.calls[index].request.body)


class TestRegistration:
    def test_registered_without_default_models(self, app):
        spec = {item.name: item for item in llm.providers()}["openai_compat"]
        assert (spec.default_fast, spec.default_smart, spec.needs_key) == ("", "", True)

    @pytest.mark.parametrize(
        ("base_url", "expected"),
        [
            (None, "https://api.openai.com/v1/chat/completions"),
            ("https://openrouter.ai/api/v1/", "https://openrouter.ai/api/v1/chat/completions"),
            (
                "https://api.groq.com/openai/v1/chat/completions",
                "https://api.groq.com/openai/v1/chat/completions",
            ),
        ],
    )
    def test_completions_url(self, base_url, expected):
        assert openai_compat.completions_url(base_url) == expected

    def test_plain_http_is_refused(self):
        with pytest.raises(LLMError, match="https://"):
            openai_compat.completions_url("http://llm.example.com/v1")


class TestText:
    @responses.activate
    def test_request_shape_and_result(self, dns):
        responses.post(URL, json=completion("Merhaba"))
        result = provider().generate(system="Sistem", prompt="İstem", model="ornek-model", max_tokens=700)
        assert (result.text, result.provider, result.model) == ("Merhaba", "openai_compat", "ornek-model")
        assert (result.usage.input_tokens, result.usage.output_tokens) == (1000, 500)
        request = responses.calls[0].request
        assert request.headers["Authorization"] == f"Bearer {API_KEY}"
        assert sent() == {
            "model": "ornek-model",
            "messages": [{"role": "system", "content": "Sistem"}, {"role": "user", "content": "İstem"}],
            "max_tokens": 700,
        }

    @responses.activate
    def test_content_parts_are_joined(self, dns):
        responses.post(
            URL, json=completion([{"type": "text", "text": "Bir "}, {"type": "text", "text": "iki"}])
        )
        assert provider().generate(system="", prompt="p", model="m").text == "Bir iki"
        assert sent()["messages"] == [{"role": "user", "content": "p"}]

    @responses.activate
    def test_switches_to_max_completion_tokens_when_asked(self, dns):
        responses.post(URL, status=400, json={"error": {"message": "Use 'max_completion_tokens' instead."}})
        responses.post(URL, json=completion("Tamam"))
        assert provider().generate(system="s", prompt="p", model="m", max_tokens=300).text == "Tamam"
        assert "max_tokens" not in sent(1)
        assert sent(1)["max_completion_tokens"] == 300

    def test_model_and_key_are_required(self):
        with pytest.raises(LLMError, match="Model adı"):
            provider().generate(system="s", prompt="p", model="")
        with pytest.raises(LLMError, match="anahtarı girilmemiş"):
            openai_compat.OpenAICompatProvider({"base_url": BASE}).generate(system="s", prompt="p", model="m")

    @responses.activate
    @pytest.mark.parametrize(
        ("finish", "content", "needle"),
        [
            ("length", "yarım", "yarıda kesildi"),
            ("content_filter", "", "içerik süzgeci"),
            ("stop", "  ", "boş yanıt"),
        ],
    )
    def test_unusable_replies_raise(self, dns, finish, content, needle):
        responses.post(URL, json=completion(content, finish=finish))
        with pytest.raises(LLMError, match=needle):
            provider().generate(system="s", prompt="p", model="m")


class TestErrors:
    @responses.activate
    @pytest.mark.parametrize(
        ("status", "needle"),
        [
            (401, "anahtarı geçersiz"),
            (403, "anahtarı geçersiz"),
            (404, "bulunamadı"),
            (429, "istek sınırına"),
            (500, "HTTP 500"),
            (418, "HTTP 418"),
        ],
    )
    def test_status_codes_become_turkish_errors(self, dns, caplog, status, needle):
        responses.post(URL, status=status, json={"error": {"message": f"bad key {API_KEY}"}})
        with caplog.at_level(logging.DEBUG), pytest.raises(LLMError, match=needle) as raised:
            provider().generate(system="gizli sistem", prompt="gizli istem", model="m")
        assert API_KEY not in str(raised.value)
        assert API_KEY not in caplog.text
        assert "gizli istem" not in caplog.text

    @responses.activate
    def test_network_failure(self, dns):
        responses.post(URL, body=requests.ConnectionError("bağlantı koptu"))
        with pytest.raises(LLMError, match="bağlanılamadı"):
            provider().generate(system="s", prompt="p", model="m")

    @responses.activate
    def test_non_json_body(self, dns):
        responses.post(URL, body="<html>ağ geçidi</html>")
        with pytest.raises(LLMError, match="anlaşılmayan"):
            provider().generate(system="s", prompt="p", model="m")

    @responses.activate
    def test_private_address_is_blocked(self, dns):
        dns["ic.ornek"] = ["10.0.0.5"]
        with pytest.raises(LLMError, match="özel ağ"):
            provider(base_url="https://ic.ornek/v1").generate(system="s", prompt="p", model="m")
        assert len(responses.calls) == 0

    @responses.activate
    @pytest.mark.parametrize("base_url", ["https://127.0.0.1:11434/v1", "https://[::1]/v1"])
    def test_loopback_is_blocked(self, dns, base_url):
        with pytest.raises(LLMError, match="özel ağ"):
            provider(base_url=base_url).generate(system="s", prompt="p", model="m")
        assert len(responses.calls) == 0


class TestStructured:
    @responses.activate
    def test_json_schema_format_is_requested_first(self, dns):
        responses.post(URL, json=completion('{"score": 4, "note": "iyi"}'))
        result = provider().generate(system="s", prompt="p", model="m", json_schema=SCHEMA)
        assert json.loads(result.text) == {"score": 4, "note": "iyi"}
        response_format = sent()["response_format"]
        assert response_format["type"] == "json_schema"
        assert response_format["json_schema"]["schema"] == SCHEMA
        assert response_format["json_schema"]["strict"] is True

    @responses.activate
    def test_falls_back_when_the_endpoint_rejects_formats(self, dns):
        responses.post(
            URL, status=400, json={"error": {"message": "response_format json_schema unsupported"}}
        )
        responses.post(URL, status=400, json={"error": {"message": "response_format unsupported"}})
        responses.post(URL, json=completion('```json\n{"score": 7}\n```'))
        result = provider().generate(system="s", prompt="p", model="m", json_schema=SCHEMA)
        assert json.loads(result.text) == {"score": 7}
        assert sent(1)["response_format"] == {"type": "json_object"}
        assert "response_format" not in sent(2)

    @responses.activate
    def test_invalid_output_is_retried_once_with_a_note(self, dns):
        responses.post(URL, json=completion("Elbette! İşte yanıt: puan 4"))
        responses.post(URL, json=completion('{"score": 4}', prompt_tokens=10, completion_tokens=5))
        result = provider().generate(system="s", prompt="p", model="m", json_schema=SCHEMA)
        assert json.loads(result.text) == {"score": 4}
        assert len(responses.calls) == 2
        assert sent(1)["messages"][-1]["content"].startswith("Önceki yanıtın geçerli değildi")
        # İki denemenin kullanımı toplanır.
        assert (result.usage.input_tokens, result.usage.output_tokens) == (1010, 505)

    @responses.activate
    def test_missing_required_field_fails_after_retry(self, dns):
        responses.post(URL, json=completion('{"note": "puan yok"}'))
        responses.post(URL, json=completion("[1, 2]"))
        with pytest.raises(LLMError, match="istenen biçimde"):
            provider().generate(system="s", prompt="p", model="m", json_schema=SCHEMA)
        assert len(responses.calls) == 2

    @responses.activate
    def test_auth_error_is_not_treated_as_a_format_problem(self, dns):
        responses.post(URL, status=401, json={})
        with pytest.raises(LLMError, match="anahtarı geçersiz"):
            provider().generate(system="s", prompt="p", model="m", json_schema=SCHEMA)
        assert len(responses.calls) == 1


class TestCost:
    @pytest.mark.parametrize(
        ("model", "usage", "expected"),
        [
            ("gpt-4o-mini", {"prompt_tokens": 1000, "completion_tokens": 500}, 0.00045),
            ("openai/gpt-4o-mini", {"prompt_tokens": 1000, "completion_tokens": 500}, 0.00045),
            ("bilinmeyen", {"prompt_tokens": 1000, "completion_tokens": 500}, 0.0),
            ("bilinmeyen", {"prompt_tokens": 10, "completion_tokens": 5, "cost": 0.0123}, 0.0123),
            ("gpt-4o", {"prompt_tokens": "çok", "completion_tokens": None}, 0.0),
        ],
    )
    def test_estimate(self, model, usage, expected):
        assert openai_compat._usage(model, {"usage": usage}).cost_usd == pytest.approx(expected)


class TestThroughService:
    @pytest.fixture
    def enabled(self, user):
        credentials.set_credential(
            user.id,
            "llm",
            {
                "provider": "openai_compat",
                "api_key": API_KEY,
                "base_url": BASE,
                "model_fast": "gpt-4o-mini",
                "model_smart": "gpt-4o",
            },
        )

    @responses.activate
    def test_text_call_records_usage_and_cost(self, user, enabled, dns):
        responses.post(URL, json=completion("Yanıt", model="gpt-4o-mini"))
        assert llm.generate_text(user.id, "cover_letter", "sistem", "istem").text == "Yanıt"
        row = db.session.scalars(select(LLMCall)).one()
        assert (row.provider, row.model, row.status) == ("openai_compat", "gpt-4o-mini", LLMCallStatus.OK)
        assert (row.input_tokens, row.output_tokens) == (1000, 500)
        assert row.cost_usd == pytest.approx(0.00045)

    @responses.activate
    def test_structured_call_uses_the_smart_model(self, user, enabled, dns):
        responses.post(URL, json=completion('{"score": 9}', model="gpt-4o"))
        verdict = llm.generate_structured(user.id, "ats", "sistem", "istem", Verdict, smart=True)
        assert verdict.score == 9
        assert sent()["model"] == "gpt-4o"

    @responses.activate
    def test_blocked_address_is_recorded_as_error(self, user, dns):
        dns["ic.ornek"] = ["192.168.1.10"]
        credentials.set_credential(
            user.id,
            "llm",
            {
                "provider": "openai_compat",
                "api_key": API_KEY,
                "base_url": "https://ic.ornek/v1",
                "model_fast": "m",
            },
        )
        with pytest.raises(LLMError, match="özel ağ"):
            llm.generate_text(user.id, "cover_letter", "sistem", "istem")
        row = db.session.scalars(select(LLMCall)).one()
        assert row.status == LLMCallStatus.ERROR
        assert API_KEY not in (row.error or "")


class TestAddressIsCheckedOnEveryRequest:
    """Ayarlar adresi yalnız kaydederken denetler; sağlayıcı her istekte yeniden denetlemelidir.

    Kayıttan sonra alan adı özel bir adrese çevrilirse (DNS değişikliği) ya da uç özel bir adrese
    yönlendirirse API anahtarı iç ağa gitmemelidir.
    """

    @pytest.fixture
    def enabled(self, user):
        credentials.set_credential(
            user.id,
            "llm",
            {"provider": "openai_compat", "api_key": API_KEY, "base_url": BASE, "model_fast": "m"},
        )

    @responses.activate
    def test_host_that_turns_private_after_saving_is_blocked(self, user, enabled, dns):
        responses.post(URL, json=completion("İlk yanıt"))
        assert llm.generate_text(user.id, "cover_letter", "sistem", "birinci istem").text == "İlk yanıt"
        dns["llm.example.com"] = ["10.0.0.5"]
        with pytest.raises(LLMError, match="özel ağ"):
            llm.generate_text(user.id, "cover_letter", "sistem", "ikinci istem")
        assert len(responses.calls) == 1

    @responses.activate
    def test_one_private_address_among_several_blocks_the_call(self, dns):
        dns["llm.example.com"] = ["93.184.216.34", "169.254.169.254"]
        with pytest.raises(LLMError, match="özel ağ"):
            provider().generate(system="s", prompt="p", model="m")
        assert len(responses.calls) == 0

    @responses.activate
    @pytest.mark.parametrize(
        "target", ["https://ic.ornek/v1/chat/completions", "https://169.254.169.254/latest/meta-data"]
    )
    def test_redirect_to_a_private_address_is_blocked(self, dns, target):
        dns["ic.ornek"] = ["192.168.1.10"]
        responses.post(URL, status=307, headers={"Location": target})
        with pytest.raises(LLMError, match="özel ağ"):
            provider().generate(system="s", prompt="p", model="m")
        assert [call.request.url for call in responses.calls] == [URL]

    @responses.activate
    def test_redirect_to_another_host_does_not_carry_the_key(self, dns):
        other = "https://baska.example.net/v1/chat/completions"
        responses.post(URL, status=307, headers={"Location": other})
        responses.post(other, json=completion("Yönlendirilen yanıt"))
        provider().generate(system="s", prompt="p", model="m")
        first, second = (call.request for call in responses.calls)
        assert first.headers["Authorization"] == f"Bearer {API_KEY}"
        assert "Authorization" not in second.headers
        assert API_KEY not in str(dict(second.headers))

    def test_no_provider_code_opts_out_of_the_guard(self):
        """Sağlayıcılar `core.http` korumasını kapatan `allow_private` seçeneğini hiç kullanmaz."""
        from pathlib import Path

        folder = Path(openai_compat.__file__).parent
        sources = {path.name: path.read_text(encoding="utf-8") for path in folder.glob("*.py")}
        assert sources
        assert not [name for name, text in sources.items() if "allow_private" in text]
        assert "requests." not in sources["openai_compat.py"]

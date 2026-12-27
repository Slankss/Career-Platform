"""OpenAI uyumlu sağlayıcı: `chat/completions` biçimini konuşan her uç için tek istemci.

OpenAI, OpenRouter, Groq ve benzeri ağ geçitleri aynı istek biçimini kullanır. Adres kullanıcının kimlik
bilgisindeki `base_url` alanından gelir ve yalnız `core.http` ile çağrılır: özel ağ ve yerel adresler
(yönlendirme sonrası dahil) engellenir, çünkü sunucu ortaktır. Anahtar düz HTTP üzerinden gönderilmez.

Yapılandırılmış çıktı sırayla denenir: `json_schema` → `json_object` → biçim belirtmeden. Yanıt her
durumda burada ayrıştırılıp zorunlu alanları denetlenir; uymuyorsa düzeltme notuyla bir kez yeniden
istenir. API anahtarı, istem ve yanıt metni loga ya da hata iletisine yazılmaz.
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any

from app.core import http
from app.integrations.llm import service
from app.integrations.llm.base import LLMError, LLMText, LLMUsage

log = logging.getLogger(__name__)

PROVIDER_NAME = "openai_compat"
PROVIDER_LABEL = "OpenAI uyumlu uç (OpenAI, OpenRouter, Groq ve benzeri)"
DEFAULT_BASE_URL = "https://api.openai.com/v1"
COMPLETIONS_PATH = "/chat/completions"

CONNECT_TIMEOUT_SECONDS = 10.0
READ_TIMEOUT_SECONDS = 120.0
MAX_SECONDS = 150.0
MAX_RESPONSE_BYTES = 4_000_000
SCHEMA_NAME = "yanit"

#: Yapılandırılmış çıktıda denenecek biçimler (uç desteklemiyorsa 400 döner ve sıradakine geçilir).
_FORMAT_LADDER: tuple[str, ...] = ("json_schema", "json_object", "none")
_FORMAT_ERROR_STATUSES = frozenset({400, 422})
_RETRY_NOTE = (
    "Önceki yanıtın geçerli değildi. Yalnızca istenen şemaya uyan tek bir JSON nesnesi döndür; "
    "açıklama, kod bloğu ya da ek metin yazma."
)

#: Bilinen model adı öneki -> (girdi, çıktı) USD / 1M belirteç. Uç `usage.cost` döndürürse o kullanılır;
#: listede olmayan modelde maliyet 0 kaydedilir (aylık bütçe o modelde işlemez).
PRICES_PER_MTOK: tuple[tuple[str, float, float], ...] = (
    ("gpt-4.1-nano", 0.10, 0.40),
    ("gpt-4.1-mini", 0.40, 1.60),
    ("gpt-4.1", 2.00, 8.00),
    ("gpt-4o-mini", 0.15, 0.60),
    ("gpt-4o", 2.50, 10.00),
)

_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*(.*?)\s*```\s*$", re.DOTALL)


def completions_url(base_url: str | None) -> str:
    """Kullanıcının verdiği taban adresten istek adresi; adres https olmalı ve açık ağda bulunmalıdır."""
    base = (base_url or DEFAULT_BASE_URL).strip().rstrip("/")
    if base.endswith(COMPLETIONS_PATH):
        base = base[: -len(COMPLETIONS_PATH)]
    if not base.lower().startswith("https://"):
        raise LLMError("LLM adresi https:// ile başlamalıdır.")
    return f"{base}{COMPLETIONS_PATH}"


def _usage(model: str, payload: dict[str, Any]) -> LLMUsage:
    raw = payload.get("usage") if isinstance(payload.get("usage"), dict) else {}
    tokens_in = _as_int(raw.get("prompt_tokens"))
    tokens_out = _as_int(raw.get("completion_tokens"))
    reported = raw.get("cost")
    if isinstance(reported, (int, float)) and not isinstance(reported, bool) and reported >= 0:
        return LLMUsage(input_tokens=tokens_in, output_tokens=tokens_out, cost_usd=round(float(reported), 6))
    name = model.rsplit("/", 1)[-1]
    for prefix, price_in, price_out in PRICES_PER_MTOK:
        if name.startswith(prefix):
            cost = (tokens_in * price_in + tokens_out * price_out) / 1_000_000
            return LLMUsage(input_tokens=tokens_in, output_tokens=tokens_out, cost_usd=round(cost, 6))
    return LLMUsage(input_tokens=tokens_in, output_tokens=tokens_out, cost_usd=0.0)


def _as_int(value: Any) -> int:
    return int(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0


def _status_error(status: int) -> LLMError:
    if status in (401, 403):
        return LLMError("LLM API anahtarı geçersiz ya da yetkisiz. Ayarlardan anahtarı güncelleyin.")
    if status == 404:
        return LLMError("LLM adresi ya da model bulunamadı. Ayarlardaki adresi ve model adını denetleyin.")
    if status == 429:
        return LLMError("LLM istek sınırına ya da kotasına ulaşıldı. Biraz sonra yeniden deneyin.")
    if status >= 500:
        return LLMError(f"LLM servisi şu anda yanıt veremiyor (HTTP {status}). Biraz sonra yeniden deneyin.")
    return LLMError(f"LLM servisi isteği kabul etmedi (HTTP {status}).")


def _message_text(payload: Any) -> tuple[str, str]:
    """Yanıttaki ilk seçeneğin metni ve bitiş nedeni."""
    choices = payload.get("choices") if isinstance(payload, dict) else None
    first = choices[0] if isinstance(choices, list) and choices and isinstance(choices[0], dict) else {}
    message = first.get("message") if isinstance(first.get("message"), dict) else {}
    content = message.get("content")
    if isinstance(content, list):  # bazı uçlar metni parça listesi olarak döndürür
        content = "".join(str(part.get("text") or "") for part in content if isinstance(part, dict))
    return (content if isinstance(content, str) else ""), str(first.get("finish_reason") or "")


def parse_json_object(text: str, json_schema: dict[str, Any]) -> dict[str, Any] | None:
    """Metinden JSON nesnesi çıkarır; nesne değilse ya da zorunlu alan eksikse None döner."""
    candidate = text.strip()
    fenced = _FENCE_RE.match(candidate)
    if fenced:
        candidate = fenced.group(1)
    start, end = candidate.find("{"), candidate.rfind("}")
    if start == -1 or end <= start:
        return None
    try:
        data = json.loads(candidate[start : end + 1])
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict):
        return None
    required = json_schema.get("required") or []
    return data if all(key in data for key in required) else None


def _response_format(kind: str, json_schema: dict[str, Any]) -> dict[str, Any] | None:
    if kind == "json_schema":
        return {
            "type": "json_schema",
            "json_schema": {"name": SCHEMA_NAME, "schema": json_schema, "strict": True},
        }
    if kind == "json_object":
        return {"type": "json_object"}
    return None


class OpenAICompatProvider:
    name = PROVIDER_NAME

    def __init__(self, credential: dict[str, Any]):
        self._api_key = str(credential.get("api_key") or "").strip()
        self._base_url = str(credential.get("base_url") or "").strip() or None
        #: Bu uçta işe yaradığı görülen biçim; aynı istek içinde yeniden denemede baştan aranmaz.
        self._format_index = 0
        self._limit_field = "max_tokens"

    def generate(
        self,
        *,
        system: str,
        prompt: str,
        model: str,
        max_tokens: int = 2000,
        json_schema: dict[str, Any] | None = None,
    ) -> LLMText:
        if not self._api_key:
            raise LLMError("LLM API anahtarı girilmemiş.")
        model = (model or "").strip()
        if not model:
            raise LLMError("Model adı girilmemiş. Ayarlardan hızlı ve akıllı model adlarını yazın.")
        url = completions_url(self._base_url)
        messages: list[dict[str, str]] = [{"role": "system", "content": system}] if system else []
        messages.append({"role": "user", "content": prompt})
        if json_schema is None:
            payload = self._post(url, self._body(model, messages, max_tokens, None))
            return self._text_result(model, payload)
        return self._structured(url, model, messages, max_tokens, json_schema)

    # --- İstek ---------------------------------------------------------------------------------

    def _body(
        self,
        model: str,
        messages: list[dict[str, str]],
        max_tokens: int,
        response_format: dict[str, Any] | None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {"model": model, "messages": messages, self._limit_field: int(max_tokens)}
        if response_format is not None:
            body["response_format"] = response_format
        return body

    def _request(self, url: str, body: dict[str, Any]) -> http.HttpResponse:
        try:
            return http.post(
                url,
                json=body,
                headers={"Authorization": f"Bearer {self._api_key}", "Accept": "application/json"},
                timeout=(CONNECT_TIMEOUT_SECONDS, READ_TIMEOUT_SECONDS),
                max_bytes=MAX_RESPONSE_BYTES,
                max_seconds=MAX_SECONDS,
                retries=0,
            )
        except http.BlockedUrlError:
            raise LLMError(
                "Bu LLM adresi kullanılamıyor: yerel ya da özel ağ adreslerine istek gönderilmez."
            ) from None
        except http.ResponseTooLargeError:
            raise LLMError("LLM servisi beklenenden büyük bir yanıt döndürdü.") from None
        except http.HttpError:
            raise LLMError("LLM servisine bağlanılamadı ya da servis zamanında yanıt vermedi.") from None

    def _post(
        self, url: str, body: dict[str, Any], *, tolerate_format_error: bool = False
    ) -> dict[str, Any] | None:
        """İsteği gönderir. `tolerate_format_error` açıkken biçim kaynaklı ret için None döner."""
        response = self._request(url, body)
        if response.status_code == 400 and self._switch_limit_name(response, body):
            response = self._request(url, body)
        if not response.ok:
            if tolerate_format_error and response.status_code in _FORMAT_ERROR_STATUSES:
                return None
            log.warning("OpenAI uyumlu çağrı başarısız: durum=%s", response.status_code)
            raise _status_error(response.status_code)
        try:
            payload = response.json()
        except (ValueError, http.HttpError):
            raise LLMError("LLM servisi anlaşılmayan bir yanıt döndürdü.") from None
        if not isinstance(payload, dict):
            raise LLMError("LLM servisi anlaşılmayan bir yanıt döndürdü.")
        return payload

    def _switch_limit_name(self, response: http.HttpResponse, body: dict[str, Any]) -> bool:
        """Yeni modeller `max_tokens` yerine `max_completion_tokens` ister; ret bundansa alanı değiştirir."""
        if self._limit_field != "max_tokens" or "max_completion_tokens" not in response.text:
            return False
        self._limit_field = "max_completion_tokens"
        body[self._limit_field] = body.pop("max_tokens")
        return True

    # --- Sonuç ---------------------------------------------------------------------------------

    def _text_result(self, model: str, payload: dict[str, Any] | None) -> LLMText:
        text, finish = _message_text(payload or {})
        if finish == "content_filter":
            raise LLMError("Model bu isteği içerik süzgeci nedeniyle yanıtlamadı.")
        if finish == "length":
            raise LLMError(
                "Yanıt uzunluk sınırına takıldı ve yarıda kesildi. Daha kısa bir metinle yeniden deneyin."
            )
        if not text.strip():
            raise LLMError("Model boş yanıt döndürdü. Lütfen yeniden deneyin.")
        used_model = str((payload or {}).get("model") or model)
        return LLMText(
            text=text, provider=PROVIDER_NAME, model=used_model, usage=_usage(model, payload or {})
        )

    def _structured(
        self,
        url: str,
        model: str,
        messages: list[dict[str, str]],
        max_tokens: int,
        json_schema: dict[str, Any],
    ) -> LLMText:
        usage_total = LLMUsage()
        attempt_messages = list(messages)
        for attempt in range(2):
            payload = self._post_with_format(url, model, attempt_messages, max_tokens, json_schema)
            result = self._text_result(model, payload)
            usage_total = LLMUsage(
                input_tokens=usage_total.input_tokens + result.usage.input_tokens,
                output_tokens=usage_total.output_tokens + result.usage.output_tokens,
                cost_usd=round(usage_total.cost_usd + result.usage.cost_usd, 6),
            )
            data = parse_json_object(result.text, json_schema)
            if data is not None:
                text = json.dumps(data, ensure_ascii=False)
                return LLMText(text=text, provider=PROVIDER_NAME, model=result.model, usage=usage_total)
            if attempt == 0:
                attempt_messages = [*messages, {"role": "user", "content": _RETRY_NOTE}]
        raise LLMError("Model istenen biçimde yanıt üretemedi. Lütfen yeniden deneyin.")

    def _post_with_format(
        self,
        url: str,
        model: str,
        messages: list[dict[str, str]],
        max_tokens: int,
        json_schema: dict[str, Any],
    ) -> dict[str, Any]:
        while True:
            kind = _FORMAT_LADDER[self._format_index]
            last = self._format_index == len(_FORMAT_LADDER) - 1
            body = self._body(model, messages, max_tokens, _response_format(kind, json_schema))
            payload = self._post(url, body, tolerate_format_error=not last)
            if payload is not None:
                return payload
            self._format_index += 1


def register() -> None:
    """Sağlayıcıyı kaydeder. Varsayılan model yoktur: ad uca göre değişir, kullanıcı ayarlardan yazar."""
    service.register_provider(
        PROVIDER_NAME,
        OpenAICompatProvider,
        default_fast="",
        default_smart="",
        needs_key=True,
        label=PROVIDER_LABEL,
    )

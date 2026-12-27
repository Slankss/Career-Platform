"""Anthropic (Claude) sağlayıcısı: resmî `anthropic` SDK'sı ile tek seferlik, akışsız ileti isteği.

- Adres sabittir (`API_BASE_URL`); kimlik bilgisindeki `base_url` bu sağlayıcıda yok sayılır. Böylece
  kullanıcının verdiği bir adrese SDK üzerinden (SSRF denetimi olmadan) istek gitmez.
- Düşünme (thinking) ve örnekleme parametreleri gönderilmez: güncel modellerde uyarlamalı düşünme
  varsayılandır, eski değerler 400 döndürür. Model adı kullanıcı tarafından değiştirilebildiği için
  modele özgü başka parametre de eklenmez.
- API anahtarı, istem ve yanıt metni loga ya da hata iletisine yazılmaz; hata iletileri sabit Türkçe
  metinlerdir.
"""

from __future__ import annotations

import logging
from typing import Any

from app.integrations.llm import service
from app.integrations.llm.base import LLMError, LLMText, LLMUsage

log = logging.getLogger(__name__)

PROVIDER_NAME = "anthropic"
PROVIDER_LABEL = "Anthropic (Claude)"
DEFAULT_FAST_MODEL = "claude-haiku-5-5"
DEFAULT_SMART_MODEL = "claude-sonnet-5-6"
API_BASE_URL = "https://api.anthropic.com"

REQUEST_TIMEOUT_SECONDS = 120.0
CONNECT_TIMEOUT_SECONDS = 10.0
MAX_RETRIES = 1
#: Düşünme belirteçleri de `max_tokens` sınırına sayılır; istenen çıktının kesilmemesi için pay bırakılır.
MIN_MAX_TOKENS = 4096
MAX_TOKENS_HEADROOM = 2

#: Model adı öneki -> (girdi, çıktı) USD / 1M belirteç. Bilinmeyen modelde maliyet 0 kaydedilir.
PRICES_PER_MTOK: tuple[tuple[str, float, float], ...] = (
    ("claude-fable-5-2", 8.0, 40.0),
    ("claude-mythos-5-2", 8.0, 40.0),
    ("claude-fable-5", 10.0, 50.0),
    ("claude-mythos-5", 10.0, 50.0),
    ("claude-opus-5-6", 4.0, 20.0),
    ("claude-opus-5-5", 4.0, 20.0),
    ("claude-opus", 5.0, 25.0),
    ("claude-sonnet-5", 2.0, 10.0),
    ("claude-sonnet", 3.0, 15.0),
    ("claude-haiku-5-5", 0.10, 0.50),
    ("claude-haiku", 1.0, 5.0),
)
#: Haiku 5.5'te 100 bin belirteci aşan istemler ikinci fiyat listesinden ücretlenir.
HAIKU_LONG_PROMPT_TOKENS = 100_000
HAIKU_LONG_PROMPT_PRICE = (0.50, 2.50)
CACHE_READ_FACTOR = 0.1
CACHE_WRITE_FACTOR = 1.25

_STOP_MESSAGES: dict[str, str] = {
    "refusal": "Model bu isteği güvenlik gerekçesiyle yanıtlamadı.",
    "max_tokens": "Yanıt uzunluk sınırına takıldı ve yarıda kesildi. Daha kısa bir metinle yeniden deneyin.",
    "schema_enforcement_failed": "Model istenen biçimde yanıt üretemedi. Lütfen yeniden deneyin.",
}


def _price_for(model: str, prompt_tokens: int) -> tuple[float, float]:
    if model.startswith("claude-haiku-5-5") and prompt_tokens > HAIKU_LONG_PROMPT_TOKENS:
        return HAIKU_LONG_PROMPT_PRICE
    for prefix, price_in, price_out in PRICES_PER_MTOK:
        if model.startswith(prefix):
            return price_in, price_out
    return 0.0, 0.0


def estimate_cost(model: str, usage: Any) -> LLMUsage:
    """SDK'nın `usage` nesnesinden belirteç sayıları ve tahmini maliyet (önbellek satırları dahil)."""
    fresh = int(getattr(usage, "input_tokens", 0) or 0)
    cache_read = int(getattr(usage, "cache_read_input_tokens", 0) or 0)
    cache_write = int(getattr(usage, "cache_creation_input_tokens", 0) or 0)
    output = int(getattr(usage, "output_tokens", 0) or 0)
    prompt_tokens = fresh + cache_read + cache_write
    price_in, price_out = _price_for(model, prompt_tokens)
    weighted_input = fresh + cache_read * CACHE_READ_FACTOR + cache_write * CACHE_WRITE_FACTOR
    cost = (weighted_input * price_in + output * price_out) / 1_000_000
    return LLMUsage(input_tokens=prompt_tokens, output_tokens=output, cost_usd=round(cost, 6))


def _build_client(api_key: str) -> Any:
    """SDK istemcisi. Testler bu işlevi değiştirir; gerçek ağ çağrısı yalnız buradan çıkar."""
    import anthropic

    return anthropic.Anthropic(
        api_key=api_key,
        base_url=API_BASE_URL,
        timeout=anthropic.Timeout(REQUEST_TIMEOUT_SECONDS, connect=CONNECT_TIMEOUT_SECONDS),
        max_retries=MAX_RETRIES,
    )


def _output_format(json_schema: dict[str, Any]) -> dict[str, Any]:
    """Yapılandırılmış çıktı ayarı; desteklenmeyen kısıtlar SDK yardımcısıyla şemadan ayıklanır."""
    import anthropic

    return {"format": {"type": "json_schema", "schema": anthropic.transform_schema(json_schema)}}


def _status_error(exc: Any) -> LLMError:
    status = int(getattr(exc, "status_code", 0) or 0)
    if status >= 500:
        return LLMError(f"Anthropic şu anda yanıt veremiyor (HTTP {status}). Biraz sonra yeniden deneyin.")
    return LLMError(f"Anthropic isteği kabul etmedi (HTTP {status}).")


def _translate(exc: Exception) -> LLMError:
    """SDK hatasını kullanıcıya gösterilebilir `LLMError` iletisine çevirir (en özelden genele)."""
    import anthropic

    if isinstance(exc, anthropic.APITimeoutError):
        return LLMError("Anthropic zamanında yanıt vermedi. Lütfen yeniden deneyin.")
    if isinstance(exc, anthropic.APIConnectionError):
        return LLMError("Anthropic sunucusuna bağlanılamadı. Ağ bağlantısını denetleyin.")
    if isinstance(exc, anthropic.AuthenticationError):
        return LLMError("Anthropic API anahtarı geçersiz. Ayarlardan anahtarı güncelleyin.")
    if isinstance(exc, anthropic.PermissionDeniedError):
        return LLMError("API anahtarının bu modeli kullanma izni yok.")
    if isinstance(exc, anthropic.NotFoundError):
        return LLMError("Model bulunamadı. Ayarlardaki model adını denetleyin.")
    if isinstance(exc, anthropic.RateLimitError):
        return LLMError("Anthropic istek sınırına ulaşıldı. Biraz sonra yeniden deneyin.")
    if isinstance(exc, anthropic.BadRequestError):
        return LLMError("Anthropic isteği reddetti. Model adını ve hesap ayarlarını denetleyin.")
    if isinstance(exc, anthropic.APIStatusError):
        return _status_error(exc)
    return LLMError("Anthropic çağrısı başarısız oldu.")


def _final_text(message: Any) -> str:
    """Yanıttaki son metin bloğu (düşünme blokları atlanır; JSON çıktısı son metin bloğundadır)."""
    for block in reversed(list(getattr(message, "content", None) or [])):
        if getattr(block, "type", "") == "text" and getattr(block, "text", ""):
            return str(block.text)
    return ""


class AnthropicProvider:
    name = PROVIDER_NAME

    def __init__(self, credential: dict[str, Any]):
        self._api_key = str(credential.get("api_key") or "").strip()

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
            raise LLMError("Anthropic API anahtarı girilmemiş.")
        model = (model or DEFAULT_FAST_MODEL).strip()
        request: dict[str, Any] = {
            "model": model,
            "max_tokens": max(int(max_tokens) * MAX_TOKENS_HEADROOM, MIN_MAX_TOKENS),
            "messages": [{"role": "user", "content": prompt}],
        }
        if system:
            request["system"] = system
        if json_schema is not None:
            request["output_config"] = _output_format(json_schema)
        message = self._send(request)
        return self._result(message, model)

    def _send(self, request: dict[str, Any]) -> Any:
        import anthropic

        try:
            return _build_client(self._api_key).messages.create(**request)
        except anthropic.APIError as exc:
            # SDK iletisi istekten parça taşıyabilir; günlüğe yalnız tür ve durum kodu yazılır.
            log.warning(
                "Anthropic çağrısı başarısız: tür=%s durum=%s",
                type(exc).__name__,
                getattr(exc, "status_code", "-"),
            )
            raise _translate(exc) from None

    @staticmethod
    def _result(message: Any, model: str) -> LLMText:
        stop_reason = str(getattr(message, "stop_reason", "") or "")
        if stop_reason in _STOP_MESSAGES:
            raise LLMError(_STOP_MESSAGES[stop_reason])
        text = _final_text(message)
        if not text.strip():
            raise LLMError("Model boş yanıt döndürdü. Lütfen yeniden deneyin.")
        used_model = str(getattr(message, "model", "") or model)
        usage = estimate_cost(used_model, getattr(message, "usage", None))
        return LLMText(text=text, provider=PROVIDER_NAME, model=used_model, usage=usage)


def register() -> None:
    """Sağlayıcıyı kaydeder (`service.load_providers()` çağırır; yinelenebilir)."""
    service.register_provider(
        PROVIDER_NAME,
        AnthropicProvider,
        default_fast=DEFAULT_FAST_MODEL,
        default_smart=DEFAULT_SMART_MODEL,
        needs_key=True,
        label=PROVIDER_LABEL,
    )

"""LLM sağlayıcı sözleşmesi ve ortak türler.

Sağlayıcı veritabanına dokunmaz; kimlik bilgisini kurucusunda alır. Bütçe, önbellek ve kayıt
`service.py` içindedir.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable


class LLMError(Exception):
    """Sağlayıcı hatası ya da doğrulanamayan çıktı."""


class LLMDisabled(LLMError):
    """Kullanıcı LLM ayarlamamış. Her özellik bu durumda LLM'siz yoluna devam eder."""


class LLMBudgetExceeded(LLMDisabled):
    """Aylık bütçe doldu; çağıran bunu "LLM kapalı" gibi ele alabilir."""


class LLMQuotaExceeded(LLMBudgetExceeded):
    """Sağlayıcının kendi kullanım sınırı doldu (ör. günlük istek sayısı); iletisi kullanıcıya gösterilir."""


@dataclass(frozen=True, slots=True)
class LLMUsage:
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0


@dataclass(frozen=True, slots=True)
class LLMText:
    text: str
    provider: str = ""
    model: str = ""
    usage: LLMUsage = field(default_factory=LLMUsage)
    #: Yanıt önbellekten geldiyse True (yeni maliyet oluşmadı).
    cached: bool = False


@runtime_checkable
class LLMProvider(Protocol):
    """Tek bir sağlayıcıya metin ürettiren istemci."""

    name: str

    def generate(
        self,
        *,
        system: str,
        prompt: str,
        model: str,
        max_tokens: int = 2000,
        json_schema: dict[str, Any] | None = None,
    ) -> LLMText:
        """Metni üretir. `json_schema` verilirse yanıt o şemaya uyan tek bir JSON nesnesi olmalıdır.

        Hata durumunda `LLMError` yükseltir; API anahtarı hata iletisine yazılmaz.
        """
        ...

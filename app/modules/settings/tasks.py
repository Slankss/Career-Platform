"""Ayarlar arka plan işleri: yapay zekâ bağlantı sınaması ve veri dışa aktarımı. Yalnız servis çağırır."""

from __future__ import annotations

from app.core import files
from app.core.errors import DomainError
from app.core.tasks import TaskContext
from app.core.timeutil import utcnow
from app.integrations.llm import service as llm
from app.integrations.llm.base import LLMBudgetExceeded, LLMDisabled, LLMError, LLMQuotaExceeded
from app.modules.settings import data

LLM_TEST_KIND = "settings.llm_test"
LLM_TEST_FEATURE = "connection_test"
_TEST_SYSTEM = "Kısa ve yalın yanıt ver."
_TEST_PROMPT = "Bağlantı sınaması: yalnızca “hazır” sözcüğünü yaz."


def llm_test_task(ctx: TaskContext) -> None:
    """Kullanıcının kayıtlı sağlayıcısına tek bir kısa istek gönderir ve sonucu günlüğe yazar."""
    user_id = ctx.user_id
    if user_id is None:
        raise DomainError("Bu iş bir kullanıcı adına çalışmalı.")
    ctx.log("Sağlayıcıya kısa bir sınama isteği gönderiliyor.")
    try:
        result = llm.generate_text(user_id, LLM_TEST_FEATURE, _TEST_SYSTEM, _TEST_PROMPT, max_tokens=20)
    except LLMQuotaExceeded as exc:
        raise DomainError(str(exc), code="llm_quota") from exc
    except LLMBudgetExceeded as exc:
        raise DomainError("Aylık bütçe dolduğu için istek gönderilmedi.", code="llm_budget") from exc
    except LLMDisabled as exc:
        raise DomainError(
            "Yapay zekâ ayarı eksik: sağlayıcı ve API anahtarını kaydedin.", code="llm_disabled"
        ) from exc
    except LLMError as exc:
        # Sağlayıcının hata metni anahtar parçası içerebilir; günlüğe yalnız hata türü yazılır.
        raise DomainError(
            f"Sağlayıcı isteği kabul etmedi ({type(exc).__name__}). "
            "Anahtarı, adresi ve model adlarını denetleyin.",
            code="llm_failed",
        ) from exc
    ctx.log(f"Yanıt alındı. Sağlayıcı: {result.provider or '—'}, model: {result.model or '—'}.")
    if result.cached:
        ctx.log("Yanıt önbellekten geldi; yeni bir maliyet oluşmadı.")
    ctx.log("Bağlantı çalışıyor.")
    ctx.result["ok"] = True
    ctx.result["model"] = result.model


def export_task(ctx: TaskContext) -> None:
    """Kullanıcının tüm verisini ZIP olarak üretip `exports` alanına yazar."""
    user_id = ctx.user_id
    if user_id is None:
        raise DomainError("Bu iş bir kullanıcı adına çalışmalı.")
    ctx.log("Kayıtlar ve dosyalar toplanıyor.")
    content, stats = data.build_export(user_id, ctx.progress)
    ctx.check_cancelled()
    filename = f"verilerim-{utcnow():%Y%m%d-%H%M}.zip"
    stored = files.save_bytes(user_id, data.EXPORT_AREA, content, filename)
    data.discard_previous_exports(user_id, keep_run_id=ctx.run_id)
    ctx.log(f"{stats['tables']} tablo, {stats['rows']} kayıt ve {stats['files']} dosya arşive eklendi.")
    ctx.result.update({"stored_name": stored.stored_name, "filename": filename, "size": stored.size, **stats})

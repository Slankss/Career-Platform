"""CV arka plan görevleri: PDF üretimi ve yüklenen dosyanın ayrıştırılması. Yalnız servis çağırır."""

from __future__ import annotations

from app.core.errors import DomainError
from app.core.tasks import TaskContext
from app.integrations.llm.base import LLMBudgetExceeded, LLMDisabled, LLMError, LLMQuotaExceeded
from app.modules.cv import imports, service


def render_version_pdf(ctx: TaskContext, version_id: int) -> None:
    ctx.log("PDF hazırlanıyor.")
    service.render_pdf(ctx.user_id, version_id)
    ctx.result["version_id"] = version_id
    ctx.log("PDF hazır; sürüm sayfasından indirebilirsiniz.")


def process_upload(ctx: TaskContext, upload_id: int) -> None:
    ctx.log("Dosyadan metin çıkarılıyor.")
    record = imports.process_upload(ctx.user_id, upload_id)
    ctx.result["upload_id"] = upload_id
    warnings = imports.warnings_of(record)
    for warning in warnings:
        level = warning.get("level", "warn")
        ctx.log(
            str(warning.get("message", "")), level=level if level in ("info", "warn", "error") else "warn"
        )
    ctx.log(f"Ayrıştırma bitti: {len(record.text)} karakter metin, {len(warnings)} uyarı.")


def structure_upload(ctx: TaskContext, upload_id: int) -> None:
    ctx.log("Metin yapay zekâ ile bölümlere ayrılıyor.")
    try:
        imports.structure_with_llm(ctx.user_id, upload_id)
    except LLMQuotaExceeded as exc:
        raise DomainError(f"{exc} Kural tabanlı sonuç korundu.") from None
    except LLMBudgetExceeded:
        raise DomainError("Aylık yapay zekâ bütçeniz doldu; kural tabanlı sonuç korundu.") from None
    except LLMDisabled:
        raise DomainError("Yapay zekâ desteği kapalı; kural tabanlı sonuç korundu.") from None
    except LLMError:
        raise DomainError("Yapay zekâ yanıtı kullanılamadı; kural tabanlı sonuç korundu.") from None
    ctx.result["upload_id"] = upload_id
    ctx.log("Yeni ayrıştırma hazır; inceleme ekranından denetleyin.")

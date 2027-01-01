"""ATS arka plan görevleri. Yalnız servis çağırır; yapay zekâ çağrısı istek içinde yapılmaz."""

from __future__ import annotations

from app.core.errors import DomainError
from app.core.tasks import TaskContext
from app.integrations.llm.base import LLMBudgetExceeded, LLMDisabled, LLMError, LLMQuotaExceeded
from app.modules.ats import service


def analyze_report(ctx: TaskContext, report_id: int) -> None:
    ctx.log("İlan ve CV yapay zekâ ile karşılaştırılıyor.")
    try:
        report = service.analyze_with_llm(ctx.user_id, report_id)
    except LLMQuotaExceeded as exc:
        raise DomainError(f"{exc} Rapor değişmedi.") from None
    except LLMBudgetExceeded:
        raise DomainError("Aylık yapay zekâ bütçeniz doldu; rapor değişmedi.") from None
    except LLMDisabled:
        raise DomainError("Yapay zekâ desteği kapalı; rapor değişmedi.") from None
    except LLMError:
        raise DomainError("Yapay zekâ yanıtı kullanılamadı; rapor değişmedi.") from None
    analysis = (report.result or {}).get("llm") or {}
    ctx.result["report_id"] = report_id
    gaps, rewrites = len(analysis.get("gaps") or []), len(analysis.get("rewrites") or [])
    ctx.log(
        f"{gaps} eksik ve {rewrites} yeniden yazım önerisi doğrulandı; "
        f"CV'nizle doğrulanamayan {analysis.get('dropped', 0)} öneri elendi."
    )

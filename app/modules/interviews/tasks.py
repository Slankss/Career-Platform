"""Mülakat arka plan görevleri: ağ isteği ve LLM çağrısı içeren işler istek dışında çalışır."""

from __future__ import annotations

from app.core.tasks import TaskContext
from app.modules.interviews import generation, research


def fetch_about(ctx: TaskContext, set_id: int) -> None:
    ctx.log("Şirketin sitesinde tanıtım metni aranıyor.")
    source = research.fetch_about(ctx.user_id, set_id, log=ctx.log)
    ctx.result["url"] = source["url"]
    ctx.result["note_saved"] = source.get("note_id") is not None


def summarize_company(ctx: TaskContext, set_id: int) -> None:
    ctx.log("Eldeki kaynaklardan özet hazırlanıyor.")
    summary = research.summarize(ctx.user_id, set_id)
    ctx.log(
        f"Özet {len(summary['sources'])} kaynağa dayanılarak üretildi. Doğruluğunu kaynaklardan denetleyin."
    )
    ctx.result["sources"] = len(summary["sources"])


def generate_questions(ctx: TaskContext, set_id: int, count: int) -> None:
    ctx.log("İlana özel sorular üretiliyor.")
    added = generation.generate_questions(ctx.user_id, set_id, count)
    ctx.log(f"{added} soru eklendi. Üretilen sorular «tahmini» olarak işaretlendi.")
    ctx.result["added"] = added

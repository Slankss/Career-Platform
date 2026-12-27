"""Ön yazı görevleri: LLM çağrısı saniyeler sürdüğü için istek içinde değil burada yapılır."""

from __future__ import annotations

from app.core.tasks import TaskContext
from app.modules.cover_letters import service
from app.modules.cover_letters.assist import ACTION_LABELS

TASK_KIND = "cover_letters.assist"


def assist_letter(ctx: TaskContext, letter_id: int, action: str) -> None:
    """LLM'den öneri alır ve onay bekleyen öneri olarak saklar; ön yazının metnine dokunmaz."""
    # Görev başarısız olsa da hangi ön yazıya ait olduğu kayıtta kalsın (günlük yalnız o sayfada gösterilir).
    ctx.result["letter_id"] = letter_id
    parsed = service.parse_action(action)
    ctx.log(f"{ACTION_LABELS[parsed]}: öneri isteniyor. Kanıt olarak yalnız CV bilgileriniz gönderilir.")
    ctx.progress(0, 2)
    proposal = service.run_assist(ctx.user_id, letter_id, parsed)
    ctx.progress(1, 2)
    if proposal.get("job_text_truncated"):
        ctx.log("İlan metni çok uzun olduğu için yalnız baş kısmı kullanıldı.", level="warn")
    flagged = len(proposal.get("claims") or [])
    if flagged:
        ctx.log(
            f"Öneride CV'nizde bulunmayan {flagged} iddia işaretlendi. Uygulamadan önce inceleyin.",
            level="warn",
        )
    else:
        ctx.log("Öneride CV'nizde bulunmayan bir iddia saptanmadı.")
    ctx.log("Öneri hazır. Ön yazınız siz onaylayana kadar değişmez.")
    ctx.progress(2, 2)
    ctx.result["claims"] = flagged

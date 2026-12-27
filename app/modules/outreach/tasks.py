"""Outreach arka plan görevleri ve periyodik işler. Yalnız servis çağırır."""

from __future__ import annotations

from collections.abc import Callable

from app.core.errors import DomainError
from app.core.tasks import TaskContext, periodic
from app.modules.outreach import replies, sender, service, template_service


def _user(ctx: TaskContext) -> int:
    if ctx.user_id is None:
        raise DomainError("Bu iş bir kullanıcı adına çalışır.", code="task_user")
    return ctx.user_id


def _logger(ctx: TaskContext) -> Callable[[str, str], None]:
    def write(message: str, level: str = "info") -> None:
        ctx.log(message, level)

    return write


def _report(ctx: TaskContext, result: sender.BatchResult) -> None:
    ctx.result.update(sender.batch_summary(result))
    ctx.log(
        f"{result.sent} ileti gönderildi, {result.failed} başarısız, {result.retried} yeniden denenecek, "
        f"{result.skipped} atlandı."
    )
    notes = {
        "limit": ("Günlük limit doldu; kalan iletiler sırada bekliyor.", "warn"),
        "auth": ("Posta sunucusu girişi reddetti; kampanya duraklatıldı.", "error"),
        "attachment": ("Bir ek bulunamadı; kampanya duraklatıldı.", "error"),
        "temporary": ("Sunucu geçici hata veriyor; kalan iletiler sonra denenecek.", "warn"),
        "cancelled": ("Gönderim iptal edildi; kalan iletiler sırada bekliyor.", "warn"),
    }
    if result.reason in notes:
        ctx.log(*notes[result.reason])


def send_now_task(ctx: TaskContext, campaign_id: int) -> None:
    """Kampanyadan hemen bir paket gönderir."""
    user_id = _user(ctx)
    result = sender.send_now(user_id, campaign_id, log=_logger(ctx), should_stop=lambda: ctx.cancelled)
    _report(ctx, result)


def send_selected_task(ctx: TaskContext, message_ids: list[int]) -> None:
    """Seçilen sıradaki iletileri hemen gönderir; iptal iki ileti arasında etkili olur."""
    user_id = _user(ctx)
    ctx.progress(0, len(message_ids))
    done = {"count": 0}

    def write(message: str, level: str = "info") -> None:
        done["count"] += 1
        ctx.log(message, level)
        ctx.progress(min(done["count"], len(message_ids)), len(message_ids))

    result = sender.send_selected(user_id, message_ids, log=write, should_stop=lambda: ctx.cancelled)
    _report(ctx, result)


def check_replies_task(ctx: TaskContext) -> None:
    """Kullanıcının posta kutularını yanıtlar için tarar."""
    user_id = _user(ctx)
    result = replies.check_user(user_id, log=_logger(ctx), should_stop=lambda: ctx.cancelled)
    ctx.result.update(result.as_dict())


def scan_sent_task(ctx: TaskContext, account_id: int, days: int = 365) -> None:
    """Gönderilenler klasöründen daha önce yazılmış şirketleri bulur."""
    user_id = _user(ctx)
    result = replies.scan_sent(user_id, account_id, days=days, log=_logger(ctx))
    ctx.result.update(result.as_dict())


def verify_connection_task(ctx: TaskContext, account_id: int) -> None:
    """Posta hesabının bağlantısını kayıtlı bilgilerle sınar."""
    user_id = _user(ctx)
    account = service.get_account(user_id, account_id)
    ctx.log(f"{account.smtp_host} ile bağlantı sınanıyor.")
    service.verify_connection(user_id, account_id)
    ctx.log("Bağlantı başarılı: giden posta sunucusu girişi kabul etti.")
    if account.imap_host:
        ctx.log("Gelen posta kutusu da açılabildi; yanıt takibi çalışacak.")
    else:
        ctx.log("Gelen posta sunucusu tanımlı değil; yanıt takibi yapılamaz.", "warn")


def suggest_opening_task(ctx: TaskContext, company_id: int, language: str = "tr") -> None:
    """Şirkete özel giriş cümlesi önerir (LLM çağrısı saniyeler sürebildiği için görevde çalışır).

    Öneri yalnız sonuçta gösterilir; şablona ya da kuyruğa kendiliğinden yazılmaz.
    """
    user_id = _user(ctx)
    ctx.log("Giriş cümlesi hazırlanıyor.")
    sentence = template_service.suggest_opening(user_id, company_id, language)
    ctx.result.update({"company_id": company_id, "opening": sentence})
    ctx.log("Öneri hazır. Beğenirseniz şablonunuza elle ekleyin.")


@periodic(minutes=1)
def send_due() -> None:
    """Zamanı gelen kampanyaların turunu çalıştırır (tüm kullanıcılar)."""
    sender.run_due()


@periodic(minutes=30)
def check_replies() -> None:
    """Yanıt bekleyen iletisi olan hesapların posta kutusunu tarar (tüm kullanıcılar)."""
    replies.check_all()

"""Hatırlatma periyodik işleri. Yalnız servis çağırır."""

from __future__ import annotations

from app.core.tasks import periodic
from app.modules.reminders import service


@periodic(minutes=5)
def notify_due() -> None:
    """Zamanı gelen hatırlatmalar için bildirim yazar (her hatırlatma bir kez)."""
    service.notify_due()

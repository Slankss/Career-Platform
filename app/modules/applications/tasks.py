"""Başvurular periyodik işleri. Yalnız servis çağırır."""

from __future__ import annotations

from app.core.tasks import periodic
from app.modules.applications import service


@periodic(minutes=360)
def no_response_rule() -> None:
    """Uzun süredir yanıtsız başvuruları kullanıcının kuralına göre işaretler ya da önerir (idempotent)."""
    service.run_no_response_rule()

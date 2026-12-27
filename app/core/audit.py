"""Denetim kaydı yardımcısı (`AuditLog`). Sır ve içerik yazılmaz; yalnız kim, ne, hangi kayıt."""

from __future__ import annotations

from typing import Any

from app.core.timeutil import utcnow
from app.extensions import db
from app.models.user import AuditLog


def record(
    action: str,
    *,
    user_id: int | None = None,
    target_type: str | None = None,
    target_id: int | None = None,
    ip: str | None = None,
    data: dict[str, Any] | None = None,
    commit: bool = False,
) -> AuditLog:
    """Denetim satırı ekler (ör. `record("auth.login", user_id=3, ip=request.remote_addr)`).

    Varsayılan olarak commit etmez; çağıranın işlemiyle birlikte yazılır.
    """
    entry = AuditLog(
        user_id=user_id,
        action=action[:64],
        target_type=target_type,
        target_id=target_id,
        ip=(ip or None) and str(ip)[:64],
        data=dict(data or {}),
        at=utcnow(),
    )
    db.session.add(entry)
    if commit:
        db.session.commit()
    return entry

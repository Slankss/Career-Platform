"""Kimlik modülünün periyodik işleri."""

from __future__ import annotations

from sqlalchemy import delete

from app.core.tasks import periodic
from app.core.timeutil import utcnow
from app.extensions import db
from app.models.user import Invite
from app.security import ratelimit


@periodic(minutes=720)
def purge_login_attempts() -> None:
    """Saklama süresini aşan giriş denemesi kayıtlarını siler."""
    ratelimit.purge()


@periodic(minutes=1440)
def purge_expired_invites() -> None:
    """Kullanılmamış ve süresi dolmuş davetleri siler."""
    db.session.execute(delete(Invite).where(Invite.used_at.is_(None), Invite.expires_at < utcnow()))
    db.session.commit()

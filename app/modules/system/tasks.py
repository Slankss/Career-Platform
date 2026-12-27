"""Sistem modülünün periyodik işleri."""

from __future__ import annotations

import logging

from sqlalchemy import select

from app.core import files
from app.core import tasks as core_tasks
from app.core.tasks import periodic
from app.extensions import db
from app.models.user import User

logger = logging.getLogger(__name__)


@periodic(minutes=30)
def fail_stale_task_runs() -> None:
    """Saatlerdir güncellenmeyen "çalışıyor" kayıtlarını kapatır; durum çubuğunda hayalet iş kalmasın."""
    core_tasks.fail_stale_runs()


@periodic(minutes=720)
def purge_deleted_user_files() -> None:
    """Silinmiş hesaplardan diskte kalan klasörleri kaldırır (silme anında kilitli ya da izinsiz kalanlar)."""
    known = set(db.session.scalars(select(User.id)))
    removed = files.purge_leftover_user_dirs(known)
    if removed:
        logger.info("Silinmiş hesaplardan kalan %s klasör kaldırıldı.", removed)

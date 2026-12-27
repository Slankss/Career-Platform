"""Kullanıcının kendi verisi: dışa aktarım (ZIP içinde JSON + dosyalar) ve hesap silme.

Dışa aktarım tablo listesini elle tutmaz: sahiplik sütunu (`user_id` / `owner_user_id`) taşıyan her
tablo kendiliğinden dahil olur. Böylece sonradan eklenen bir modülün verisi dışarıda kalmaz.
"""

from __future__ import annotations

import io
import json
import logging
import zipfile
from collections.abc import Callable
from datetime import date, datetime
from decimal import Decimal
from enum import Enum
from pathlib import Path
from typing import Any

from sqlalchemy import Table, delete, func, or_, select, update

from app.core import audit, files
from app.core.enums import TaskStatus
from app.core.errors import DomainError, NotFoundError
from app.core.tenancy import get_owned_or_404, owned
from app.core.text import normalize_email
from app.core.timeutil import utcnow
from app.extensions import db
from app.models.system import TaskRun
from app.models.user import Invite, LoginAttempt, User
from app.modules.settings.service import confirm_password

logger = logging.getLogger(__name__)

EXPORT_KIND = "settings.export"
EXPORT_AREA = "exports"
_OWNER_COLUMNS = ("user_id", "owner_user_id")
#: Dışa aktarıma girmeyen sütunlar: şifreli sırlar, parola özeti ve oturum/erişim belirteçleri.
_SECRET_COLUMNS = frozenset({"password_hash", "session_nonce", "ics_token", "token"})
_SECRET_SUFFIX = "_enc"  # noqa: S105 - sütun adı eki, parola değil
#: Başka bir kullanıcıyı gösteren sütunlar (kopyanın kaynağını yayınlayan hesap); arşive konmaz.
_FOREIGN_USER_COLUMNS = frozenset({"origin_user_id"})
_README = """Bu arşiv hesabınıza ait verilerin tamamını içerir.

hesap.json       Hesap bilgileriniz (parola ve oturum belirteçleri hariç).
veri/<tablo>.json  Size ait kayıtlar; her dosya bir kayıt listesidir.
dosyalar/<alan>/   Yüklediğiniz ve uygulamanın sizin için ürettiği dosyalar. Dosyaların özgün
                 adları ilgili tablodaki "stored_name" ve "filename" alanlarıyla eşleşir.

Şifreli saklanan sırlar (API anahtarları, posta hesabı parolaları) arşive konmaz.
Zamanlar UTC ve ISO 8601 biçimindedir.
"""

Progress = Callable[[int, int], None]


# --- Dışa aktarım -----------------------------------------------------------------------------------


def _owner_column(table: Table) -> Any | None:
    for name in _OWNER_COLUMNS:
        if name in table.c:
            return table.c[name]
    return None


def _is_secret(column_name: str) -> bool:
    return (
        column_name in _SECRET_COLUMNS
        or column_name in _FOREIGN_USER_COLUMNS
        or column_name.endswith(_SECRET_SUFFIX)
    )


def _jsonable(value: Any) -> Any:
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (bytes, bytearray, memoryview)):
        return None
    return value


def _rows(table: Table, condition: Any) -> list[dict[str, Any]]:
    columns = [column for column in table.c if not _is_secret(column.name)]
    result = db.session.execute(select(*columns).where(condition).order_by(*table.primary_key.columns))
    return [{key: _jsonable(value) for key, value in row._mapping.items()} for row in result]


def _link_condition(table: Table, user_id: int) -> Any | None:
    """Sahiplik sütunu olmayan bağlantı tablosu (çoktan çoğa) için: sahipli üst tablo üzerinden süzgeç."""
    if _owner_column(table) is not None or not table.foreign_keys:
        return None
    if any(not column.foreign_keys for column in table.c):
        return None  # yalnız tüm sütunları yabancı anahtar olan saf bağlantı tabloları
    for foreign_key in table.foreign_keys:
        parent_owner = _owner_column(foreign_key.column.table)
        if parent_owner is not None:
            return foreign_key.parent.in_(select(foreign_key.column).where(parent_owner == user_id))
    return None


def export_tables(user_id: int) -> list[tuple[Table, Any]]:
    """Dışa aktarılacak tablolar ve kullanıcıya özgü süzgeçleri."""
    selected = []
    for table in db.metadata.sorted_tables:
        owner = _owner_column(table)
        condition = owner == user_id if owner is not None else _link_condition(table, user_id)
        if condition is not None:
            selected.append((table, condition))
    return selected


def _account(user: User) -> dict[str, Any]:
    return {
        "id": user.id,
        "email": user.email,
        "display_name": user.display_name,
        "timezone": user.timezone,
        "theme": str(user.theme),
        "density": str(user.density),
        "is_admin": user.is_admin,
        "created_at": _jsonable(user.created_at),
        "last_login_at": _jsonable(user.last_login_at),
        "exported_at": utcnow().isoformat(),
    }


def _dump(archive: zipfile.ZipFile, name: str, payload: Any) -> None:
    archive.writestr(name, json.dumps(payload, ensure_ascii=False, indent=2, default=str))


def _user_files(user_id: int) -> list[tuple[str, Path]]:
    """(arşiv içi ad, yol) ikilileri. Önceki dışa aktarımlar arşive yeniden konmaz."""
    root = files.user_dir(user_id)
    if not root.is_dir():
        return []
    found = []
    for area in sorted(files.areas()):
        if area == EXPORT_AREA:
            continue
        folder = files.user_dir(user_id, area)
        if not folder.is_dir():
            continue
        for path in sorted(folder.iterdir()):
            if path.is_file() and not path.is_symlink():
                found.append((f"dosyalar/{area}/{path.name}", path))
    return found


def build_export(user_id: int, progress: Progress | None = None) -> tuple[bytes, dict[str, int]]:
    """Kullanıcının verisini ZIP olarak üretir: `(içerik, {"tables", "rows", "files"})`."""
    user = db.session.get(User, user_id)
    if user is None:
        raise NotFoundError("Kullanıcı bulunamadı.")
    tables = export_tables(user_id)
    stored = _user_files(user_id)
    total = len(tables) + len(stored)
    stats = {"tables": 0, "rows": 0, "files": 0}
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("BENİOKU.txt", _README)
        _dump(archive, "hesap.json", _account(user))
        _dump(
            archive,
            "veri/giris_denemeleri.json",
            _rows(LoginAttempt.__table__, LoginAttempt.email == user.email),
        )
        for index, (table, condition) in enumerate(tables, start=1):
            rows = _rows(table, condition)
            _dump(archive, f"veri/{table.name}.json", rows)
            stats["tables"] += 1
            stats["rows"] += len(rows)
            if progress:
                progress(index, total)
        for index, (name, path) in enumerate(stored, start=len(tables) + 1):
            archive.write(path, name)
            stats["files"] += 1
            if progress:
                progress(index, total)
    return buffer.getvalue(), stats


def export_runs(user_id: int, limit: int = 5) -> list[TaskRun]:
    stmt = owned(TaskRun, user_id).where(TaskRun.kind == EXPORT_KIND).order_by(TaskRun.id.desc()).limit(limit)
    return list(db.session.scalars(stmt))


def has_active_export(user_id: int) -> bool:
    stmt = (
        select(func.count())
        .select_from(TaskRun)
        .where(
            TaskRun.user_id == user_id,
            TaskRun.kind == EXPORT_KIND,
            TaskRun.status.in_((TaskStatus.QUEUED, TaskStatus.RUNNING)),
        )
    )
    return bool(db.session.scalar(stmt))


def discard_previous_exports(user_id: int, keep_run_id: int | None = None) -> int:
    """Eski dışa aktarım dosyalarını siler (diskte yalnız sonuncusu kalır). Silinen dosya sayısını döner."""
    removed = 0
    for run in db.session.scalars(owned(TaskRun, user_id).where(TaskRun.kind == EXPORT_KIND)):
        stored_name = (run.result or {}).get("stored_name")
        if run.id == keep_run_id or not stored_name:
            continue
        removed += int(files.delete(user_id, EXPORT_AREA, stored_name))
        run.result = {key: value for key, value in run.result.items() if key != "stored_name"}
    db.session.commit()
    return removed


def export_file(user_id: int, run_id: int) -> tuple[Path, str]:
    """İndirilecek dosya: `(yol, indirme adı)`. Başkasının işi ya da silinmiş dosya 404."""
    run = get_owned_or_404(TaskRun, run_id, user_id)
    result = run.result or {}
    if run.kind != EXPORT_KIND or run.status != TaskStatus.DONE or not result.get("stored_name"):
        raise NotFoundError("Dışa aktarım dosyası bulunamadı.")
    path = files.resolve(user_id, EXPORT_AREA, str(result["stored_name"]))
    return path, str(result.get("filename") or "verilerim.zip")


def delete_export(user_id: int, run_id: int) -> bool:
    run = get_owned_or_404(TaskRun, run_id, user_id)
    result = run.result or {}
    if run.kind != EXPORT_KIND:
        raise NotFoundError("Dışa aktarım bulunamadı.")
    removed = files.delete(user_id, EXPORT_AREA, result.get("stored_name"))
    run.result = {key: value for key, value in result.items() if key != "stored_name"}
    db.session.commit()
    return removed


# --- Hesap silme ------------------------------------------------------------------------------------


def _is_last_active_admin(user: User) -> bool:
    if not (user.is_admin and user.is_active):
        return False
    others = db.session.scalar(
        select(func.count())
        .select_from(User)
        .where(User.is_admin.is_(True), User.is_active.is_(True), User.id != user.id)
    )
    return not others


def deletion_summary(user_id: int) -> dict[str, int]:
    """Silme onayında sayıyla gösterilecek özet: kayıt ve dosya sayısı."""
    rows = 0
    for table, condition in export_tables(user_id):
        rows += int(db.session.scalar(select(func.count()).select_from(table).where(condition)) or 0)
    return {"rows": rows, "files": len(_user_files(user_id))}


def _forget_invites(user_id: int, email: str) -> None:
    """Silinen hesabın adresini davet kayıtlarından çıkarır (commit etmez).

    Kullanıcı silinmeden önce çağrılır: `used_by_id` silmeyle NULL olur ve satır artık bulunamaz.
    Kullanılmış davetin satırı yöneticinin geçmişi olarak kalır, yalnız adresi boşaltılır (e-posta
    değişmiş olsa da `used_by_id` ile bulunur). Bu adrese yazılmış, henüz kullanılmamış davet silinir:
    adresi boşaltmak onu herkesin kullanabileceği açık bir davete çevirirdi.
    """
    db.session.execute(delete(Invite).where(Invite.email == email, Invite.used_at.is_(None)))
    db.session.execute(
        update(Invite).where(or_(Invite.used_by_id == user_id, Invite.email == email)).values(email=None)
    )


def delete_account(user_id: int, password: str, confirmation: str, ip: str | None = None) -> None:
    """Hesabı, kullanıcıya ait tüm satırları ve dosyaları kalıcı olarak siler.

    Satırlar veritabanının `ON DELETE CASCADE` kuralıyla silinir (yayınlanan kayıtlar dahil); başka
    kullanıcıların daha önce aldığı kopyalar sahiplerinde kalır.
    """
    user = db.session.get(User, user_id)
    if user is None:
        raise NotFoundError("Kullanıcı bulunamadı.")
    confirm_password(user, password, ip, message="Parolanız hatalı.")
    if normalize_email(confirmation) != user.email:
        raise DomainError("Onay için e-posta adresinizi aynen yazın.", code="confirmation_mismatch")
    if _is_last_active_admin(user):
        raise DomainError(
            "Etkin tek yönetici sizsiniz. Hesabı silmeden önce başka bir kullanıcıyı yönetici yapın.",
            code="last_admin",
            status_code=409,
        )
    email = user.email
    db.session.expunge(user)
    db.session.execute(delete(LoginAttempt).where(LoginAttempt.email == email))
    _forget_invites(user_id, email)
    db.session.execute(delete(User).where(User.id == user_id))
    # Kimin silindiği yazılmaz (e-posta kişisel veridir); yalnız bir hesabın silindiği iz olarak kalır.
    audit.record("settings.account_deleted", target_type="user", target_id=user_id)
    db.session.commit()
    db.session.expire_all()
    try:
        removed = files.delete_user_files(user_id)
    except OSError:
        logger.exception("Silinen hesabın dosyaları kaldırılamadı (user_id=%s)", user_id)
        removed = False
    if not removed:
        # Yönetici denetim kaydında görür; `system.purge_deleted_user_files` periyodik işi yeniden dener.
        audit.record("settings.account_files_left", target_type="user", target_id=user_id, commit=True)

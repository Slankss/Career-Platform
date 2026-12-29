"""Kullanıcı dosyaları: `DATA_DIR/users/<user_id>/<alan>/<uuid><uzantı>`.

Veritabanında yalnız saklama adı tutulur; yol her seferinde buradan çözülür ve kullanıcı klasörünün
dışına çıkamaz. İndirme uçları önce kaydın sahipliğini (`core.tenancy`) denetler, sonra `resolve` çağırır.
"""

from __future__ import annotations

import logging
import mimetypes
import re
import shutil
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

from flask import current_app
from werkzeug.datastructures import FileStorage

from app.core.errors import DomainError

logger = logging.getLogger(__name__)

_STORED_NAME_RE = re.compile(r"^[0-9a-f]{32}\.[a-z0-9]{1,8}$")
_AREA_RE = re.compile(r"^[a-z][a-z0-9_]{0,39}$")

_MIME_BY_EXT: dict[str, str] = {
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".doc": "application/msword",
    ".odt": "application/vnd.oasis.opendocument.text",
    ".rtf": "application/rtf",
    ".txt": "text/plain",
    ".md": "text/markdown",
    ".csv": "text/csv",
    ".json": "application/json",
    ".ics": "text/calendar",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".zip": "application/zip",
}

# Uzantı -> dosyanın başında beklenen imzalar. Uzantısı değiştirilmiş dosyaları yakalar.
_ZIP = (b"PK\x03\x04", b"PK\x05\x06")
_MAGIC: dict[str, tuple[bytes, ...]] = {
    ".pdf": (b"%PDF-",),
    ".docx": _ZIP,
    ".xlsx": _ZIP,
    ".odt": _ZIP,
    ".zip": _ZIP,
    ".doc": (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1",),
    ".rtf": (b"{\\rtf",),
    ".png": (b"\x89PNG\r\n\x1a\n",),
    ".jpg": (b"\xff\xd8\xff",),
    ".jpeg": (b"\xff\xd8\xff",),
}
_TEXT_EXTENSIONS = frozenset({".txt", ".md", ".csv", ".json", ".ics"})


@dataclass(frozen=True, slots=True)
class FileArea:
    name: str
    extensions: frozenset[str]
    max_bytes: int | None = None


@dataclass(frozen=True, slots=True)
class StoredFile:
    """Saklanan dosyanın veritabanına yazılacak bilgileri."""

    area: str
    stored_name: str
    filename: str
    size: int
    mime: str
    path: Path


class FileError(DomainError):
    """Yükleme reddedildi ya da dosya bulunamadı."""


_areas: dict[str, FileArea] = {}


def register_area(
    name: str, extensions: set[str] | frozenset[str] | tuple[str, ...], max_bytes: int | None = None
) -> None:
    """Yeni bir dosya alanı tanımlar (modülün `init_app` işlevinde). Uzantılar noktalı ve küçük harf."""
    if not _AREA_RE.match(name):
        raise ValueError(f"Geçersiz alan adı: {name!r}")
    normalized = frozenset(ext.lower() if ext.startswith(".") else f".{ext.lower()}" for ext in extensions)
    unknown = normalized - set(_MIME_BY_EXT)
    if unknown:
        raise ValueError(f"İçerik türü bilinmeyen uzantı: {', '.join(sorted(unknown))}")
    _areas[name] = FileArea(name=name, extensions=normalized, max_bytes=max_bytes)


register_area("attachments", {".pdf", ".docx", ".doc", ".odt", ".rtf", ".txt", ".png", ".jpg", ".jpeg"})
register_area("resume_uploads", {".pdf", ".docx", ".txt"})
register_area("resume_pdf", {".pdf"})
register_area("snapshots", {".pdf", ".json", ".txt"})
register_area("imports", {".xlsx", ".csv", ".txt", ".json"})
register_area("exports", {".xlsx", ".csv", ".json", ".ics", ".zip", ".pdf"})


def areas() -> dict[str, FileArea]:
    return dict(_areas)


def _area(name: str) -> FileArea:
    try:
        return _areas[name]
    except KeyError as exc:
        raise ValueError(f"Tanımsız dosya alanı: {name!r}") from exc


def _users_root() -> Path:
    return Path(current_app.config["DATA_DIR"]) / "users"


def user_dir(user_id: int, area: str | None = None, *, create: bool = False) -> Path:
    """Kullanıcının (ya da bir alanının) klasörü."""
    path = _users_root() / str(int(user_id))
    if area is not None:
        path = path / _area(area).name
    if create:
        path.mkdir(parents=True, exist_ok=True)
    return path


def _extension(filename: str | None) -> str:
    return Path(filename or "").suffix.lower()


def safe_filename(filename: str | None, default: str = "dosya") -> str:
    """Gösterim ve indirme için ad: yol parçaları ve denetim karakterleri atılır, Türkçe harfler korunur."""
    name = (filename or "").replace("\\", "/").rsplit("/", 1)[-1]
    name = "".join(ch for ch in name if ch.isprintable() and ch not in '<>:"|?*').strip(" .")
    return name[:200] or default


def _check_content(extension: str, head: bytes) -> None:
    signatures = _MAGIC.get(extension)
    if signatures is not None:
        if not head.startswith(signatures):
            raise FileError("Dosyanın içeriği uzantısıyla uyuşmuyor.", code="file_content_mismatch")
        return
    if extension in _TEXT_EXTENSIONS and b"\x00" in head:
        raise FileError("Dosya metin dosyası gibi görünmüyor.", code="file_content_mismatch")


def _not_writable(path: Path, exc: PermissionError) -> FileError:
    """Yol yalnız günlüğe yazılır; kullanıcı ne yapacağını bilir ama sunucunun yolunu görmez."""
    logger.error(
        "Veri klasörüne yazılamıyor: %s (%s). Klasör sahipliğini düzeltin; bkz. README, Sorun giderme.",
        path,
        exc.strerror,
    )
    return FileError(
        "Dosya kaydedilemedi: sunucunun veri klasörüne yazma izni yok. "
        "Çözüm README'deki Sorun giderme bölümünde; sunucuyu siz yönetmiyorsanız yöneticiye bildirin.",
        code="storage_not_writable",
        status_code=500,
    )


def _store(user_id: int, area: str, stream: BinaryIO, filename: str, max_bytes: int | None) -> StoredFile:
    spec = _area(area)
    extension = _extension(filename)
    if extension not in spec.extensions:
        allowed = ", ".join(sorted(e.lstrip(".") for e in spec.extensions))
        raise FileError(f"Bu dosya türü kabul edilmiyor. İzin verilenler: {allowed}.", code="file_type")
    limit = max_bytes or spec.max_bytes or int(current_app.config.get("MAX_CONTENT_LENGTH") or 0) or None

    head = stream.read(16)
    if not head:
        raise FileError("Dosya boş.", code="file_empty")
    _check_content(extension, head)

    stored_name = f"{uuid.uuid4().hex}{extension}"
    target = user_dir(user_id, area) / stored_name
    try:
        user_dir(user_id, area, create=True)
        out = target.open("xb")
    except PermissionError as exc:
        raise _not_writable(target.parent, exc) from exc
    size = 0
    try:
        with out:
            chunk = head
            while chunk:
                size += len(chunk)
                if limit and size > limit:
                    raise FileError(
                        f"Dosya çok büyük. En fazla {limit // (1024 * 1024) or 1} MB yüklenebilir.",
                        code="file_too_large",
                        status_code=413,
                    )
                out.write(chunk)
                chunk = stream.read(64 * 1024)
    except BaseException:
        target.unlink(missing_ok=True)
        raise
    mime = _MIME_BY_EXT.get(extension) or mimetypes.guess_type(stored_name)[0] or "application/octet-stream"
    return StoredFile(
        area=area,
        stored_name=stored_name,
        filename=safe_filename(filename),
        size=size,
        mime=mime,
        path=target,
    )


def save_upload(user_id: int, area: str, upload: FileStorage, *, max_bytes: int | None = None) -> StoredFile:
    """Yüklenen dosyayı doğrulayıp rastgele adla saklar.

    Uzantı alanın beyaz listesinde olmalı ve içerik imzası uzantıyla uyuşmalıdır; aksi halde `FileError`.
    """
    if upload is None or not upload.filename:
        raise FileError("Dosya seçilmedi.", code="file_missing")
    return _store(user_id, area, upload.stream, upload.filename, max_bytes)


def save_bytes(user_id: int, area: str, data: bytes, filename: str) -> StoredFile:
    """Uygulamanın ürettiği içeriği (PDF, dışa aktarım) saklar; `filename` uzantı ve görünen ad içindir."""
    import io

    return _store(user_id, area, io.BytesIO(data), filename, max_bytes=None)


def resolve(user_id: int, area: str, stored_name: str) -> Path:
    """Saklama adından tam yol. Ad biçime uymuyorsa ya da dosya yoksa `FileError` (404)."""
    if not isinstance(stored_name, str) or not _STORED_NAME_RE.match(stored_name):
        raise FileError("Dosya bulunamadı.", code="file_not_found", status_code=404)
    base = user_dir(user_id, area).resolve()
    path = (base / stored_name).resolve()
    if not path.is_relative_to(base):
        raise FileError("Dosya bulunamadı.", code="file_not_found", status_code=404)
    if not path.is_file():
        raise FileError("Dosya bulunamadı.", code="file_not_found", status_code=404)
    return path


def exists(user_id: int, area: str, stored_name: str | None) -> bool:
    if not stored_name:
        return False
    try:
        resolve(user_id, area, stored_name)
    except FileError:
        return False
    return True


def read_bytes(user_id: int, area: str, stored_name: str) -> bytes:
    return resolve(user_id, area, stored_name).read_bytes()


def delete(user_id: int, area: str, stored_name: str | None) -> bool:
    """Dosyayı siler; dosya yoksa False (hata vermez)."""
    if not stored_name:
        return False
    try:
        path = resolve(user_id, area, stored_name)
    except FileError:
        return False
    path.unlink(missing_ok=True)
    return True


def delete_user_files(user_id: int) -> bool:
    """Kullanıcının tüm dosyalarını siler (hesap silinirken); diskte hiçbir şey kalmadıysa True.

    Klasör silinemezse (kilitli dosya, izin) kimlikle erişilen yerde bırakılmaz: `.silinen-…` adına
    taşınır ve yeniden silinmeye çalışılır. Böylece `users/<id>/` yolunu sonradan hiçbir hesap göremez.
    Artık yine silinemezse False döner (yol boşalmıştır; artığı `purge_leftover_user_dirs` yeniden dener).
    Taşıma da başarısızsa `OSError` fırlar.
    """
    root = _users_root().resolve()
    path = user_dir(user_id).resolve()
    if not (path.is_relative_to(root) and path != root and path.is_dir()):
        return True
    try:
        shutil.rmtree(path)
    except OSError:
        tombstone = root / f"{TOMBSTONE_PREFIX}{int(user_id)}-{uuid.uuid4().hex}"
        path.rename(tombstone)
        try:
            shutil.rmtree(tombstone)
        except OSError:
            # Kimlikle erişilen yol boşaldı; artığı `purge_leftover_user_dirs` (periyodik iş) yeniden dener.
            logger.exception("Kullanıcı klasörü silinemedi: %s (user_id=%s)", tombstone.name, user_id)
            return False
    return True


TOMBSTONE_PREFIX = ".silinen-"


def purge_leftover_user_dirs(known_user_ids: set[int]) -> int:
    """Silinmiş hesaplardan kalan klasörleri kaldırır; kaldırılan klasör sayısını döner.

    Hedefler: `.silinen-…` artıkları ve adı, `known_user_ids` içinde olmayan bir kimlik olan klasörler
    (hesap silinirken kaldırılamamış dosyalar). Başka adlara dokunulmaz. Sembolik bağ izlenmez, yalnız
    bağın kendisi kaldırılır. Kaldırılamayan klasör loglanır ve bir sonraki çağrıda yeniden denenir.
    """
    root = _users_root()
    if not root.is_dir():
        return 0
    removed = 0
    for path in sorted(root.iterdir()):
        name = path.name
        is_tombstone = name.startswith(TOMBSTONE_PREFIX)
        is_orphan = name.isascii() and name.isdigit() and int(name) not in known_user_ids
        if not (is_tombstone or is_orphan):
            continue
        try:
            if path.is_symlink() or not path.is_dir():
                path.unlink()
            else:
                shutil.rmtree(path)
        except OSError:
            logger.warning("Silinmiş hesaptan kalan klasör kaldırılamadı: %s", name)
            continue
        removed += 1
    return removed


def discard_stale_user_dir(user_id: int) -> bool:
    """Yeni oluşturulan kullanıcının kimliğinde önceden kalmış klasör varsa kaldırır; kaldırdıysa True.

    Yeni kullanıcının dosyası olamaz: böyle bir klasör, aynı kimliği daha önce taşımış silinmiş bir
    hesaptan kalmıştır (silme sırasında hata, eski şemada kimliğin yeniden kullanılması ya da geri
    yüklenen yedek) ve içindekiler yeni kullanıcıya gösterilmemelidir. Kaldırılamazsa `OSError` fırlar.
    """
    path = user_dir(user_id)
    if not (path.exists() or path.is_symlink()):
        return False
    if path.is_symlink() or not path.is_dir():
        path.unlink()
    else:
        delete_user_files(user_id)
    if path.exists() or path.is_symlink():
        raise OSError(f"Eski kullanıcı klasörü kaldırılamadı: {path.name}")
    logger.warning("Yeni kullanıcı kimliğinde kalmış eski klasör kaldırıldı (user_id=%s)", user_id)
    return True


def mime_for(filename: str) -> str:
    return _MIME_BY_EXT.get(_extension(filename), "application/octet-stream")

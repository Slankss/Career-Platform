"""Eski veritabanını salt-okunur okur.

Eski şema (eski `database.py`): `settings` (tek satır), `contacts` (adres başına bir satır; şirket adı
`name` sütunundadır ve şirket düzeyi alanlar her satıra kopyalanır), `schedules`, `attachments`,
`mail_variants`, `mail_templates`, `tags`. Sütunların çoğu sonradan `ALTER TABLE` ile eklenmiştir; eski
bir yedekte tablo ya da sütun eksik olabilir. Eksikler varsayılan değerle okunur ve `LegacyData.missing`
içinde bildirilir.

Dosya `mode=ro` ile açılır ve ayrıca `PRAGMA query_only` kurulur: bu modül kaynağa hiçbir koşulda yazmaz.
Kaynağın YANINA da dosya yazılmaz:

- WAL kipindeki bir veritabanını `mode=ro` ile açmak bile `-shm`/`-wal` dosyası oluşturur (ya da var olanı
  değiştirir). Bu yüzden WAL kipindeki dosya `immutable=1` ile açılır; `-wal` dosyasında işlenmemiş veri
  varsa (ana dosya tek başına eksiktir) aktarım reddedilir.
- Yarım kalmış bir yazmanın `-journal` dosyası varsa salt-okunur bağlantı onu geri saramaz: reddedilir.
- Bütün tablolar tek okuma işleminde okunur (tablolar arasında tutarlı görüntü); okuma boyunca dosya
  değiştiyse sonuç kullanılmaz.

Metin UTF-8 olarak çözülemiyorsa bozuk baytlar `\ufffd` ile değiştirilir: tek bozuk satır bütün aktarımı
durdurmaz (eski araç da bu satırları listeleyemezdi ama veri oradadır).
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import quote

from app.core.errors import DomainError

_SQLITE_MAGIC = b"SQLite format 3\x00"
#: Sıcak (geri sarılmamış) rollback journal dosyasının ilk sekiz baytı.
_JOURNAL_MAGIC = bytes.fromhex("d9d505f920a163d7")
#: Başlığın 18. ve 19. baytı (yazma/okuma biçim sürümü): 2 ise veritabanı WAL kipindedir.
_WAL_FORMAT_VERSION = 2
_BUSY_HINT = (
    "Eski aracı durdurun ve dosyanın tutarlı bir kopyasını alın "
    '(ör. `sqlite3 mailer.db ".backup kopya.db"`), sonra kopyayı verin.'
)
#: Eski şemanın her sürümünde bulunan tablolar; bunlar yoksa dosya eski aracın veritabanı değildir.
_REQUIRED_TABLES = ("settings", "contacts")
#: Yeni platformun tabloları: yanlışlıkla yeni veritabanı verilirse reddedilir (`contacts` adı ortaktır).
_NEW_PLATFORM_TABLES = ("users", "alembic_version", "companies", "outreach_messages")
#: Eski şemada genel şablonu olmayan (şablonlardan önceki) kurulumlar için üretilen şablonun kimliği.
SYNTHETIC_GENERAL_ID = -1
GENERAL_TEMPLATE_NAME = "Genel"


class LegacyImportError(DomainError):
    """İçe aktarma yapılamadı. İletide kişisel veri (adres, ad) bulunmaz."""


@dataclass(frozen=True, slots=True)
class LegacyContact:
    id: int
    name: str
    email: str
    status: str
    sent_at: str | None
    enabled: bool
    replied: bool
    replied_at: str | None
    website: str | None
    priority: bool
    tag_id: int | None


@dataclass(frozen=True, slots=True)
class LegacyTemplate:
    id: int
    name: str
    subject: str
    body: str
    is_general: bool
    created_at: str | None


@dataclass(frozen=True, slots=True)
class LegacyTag:
    id: int
    name: str
    template_id: int | None
    created_at: str | None


@dataclass(frozen=True, slots=True)
class LegacyAttachment:
    id: int
    filename: str
    path: str
    template_id: int | None


@dataclass(frozen=True, slots=True)
class LegacySettings:
    smtp_server: str = ""
    smtp_port: int | None = None
    smtp_email: str = ""
    #: Parolanın kendisi hiç okunmaz; yalnız "kayıtlı mıydı" bilgisi SQL içinde hesaplanır.
    had_password: bool = False
    interval_minutes: int | None = None
    batch_size: int | None = None
    daily_limit: int | None = None
    scheduler_active: bool = False


@dataclass(slots=True)
class LegacyData:
    settings: LegacySettings = field(default_factory=LegacySettings)
    contacts: list[LegacyContact] = field(default_factory=list)
    templates: list[LegacyTemplate] = field(default_factory=list)
    tags: list[LegacyTag] = field(default_factory=list)
    attachments: list[LegacyAttachment] = field(default_factory=list)
    prefixes: list[str] = field(default_factory=list)
    #: `schedules.status` değerleri (pending | done | failed | missed | cancelled).
    schedules: list[str] = field(default_factory=list)
    #: Bu yedekte bulunmayan tablo ve sütunlar (`tablo` ya da `tablo.sütun`).
    missing: list[str] = field(default_factory=list)


def _decode(raw: bytes) -> str:
    return raw.decode("utf-8", "replace")


def _sidecar(path: Path, suffix: str) -> Path:
    return path.with_name(path.name + suffix)


def _size(path: Path) -> int:
    try:
        return path.stat().st_size
    except OSError:
        return 0


def _has_hot_journal(path: Path) -> bool:
    journal = _sidecar(path, "-journal")
    try:
        with journal.open("rb") as handle:
            return handle.read(len(_JOURNAL_MAGIC)) == _JOURNAL_MAGIC
    except OSError:
        return False


def _fingerprint(path: Path) -> tuple[int, int, int]:
    """Ana dosyanın boyutu ve değişme zamanı ile `-wal` dosyasının boyutu (okuma sırasında yazıldı mı?)."""
    stat = path.stat()
    return stat.st_size, stat.st_mtime_ns, _size(_sidecar(path, "-wal"))


def _connect(path: Path, *, immutable: bool = False) -> sqlite3.Connection:
    """Salt-okunur bağlantı. `immutable`: kilit almaz ve yan dosya açmaz (WAL kipindeki kaynak için)."""
    uri = f"file:{quote(str(path.resolve()))}?mode=ro" + ("&immutable=1" if immutable else "")
    # isolation_level=None: okuma işlemi açıkça `BEGIN` ile başlatılır.
    connection = sqlite3.connect(uri, uri=True, timeout=5, isolation_level=None)
    connection.row_factory = sqlite3.Row
    connection.text_factory = _decode
    connection.execute("PRAGMA query_only = ON")
    return connection


def _text(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, bytes | bytearray | memoryview):
        # Metin sütununa BLOB olarak yazılmış değer.
        return _decode(bytes(value))
    return "" if value is None else str(value)


def _optional_text(value: Any) -> str | None:
    text = _text(value).strip()
    return text or None


def _int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


class _Reader:
    def __init__(self, connection: sqlite3.Connection) -> None:
        self.connection = connection
        self.missing: list[str] = []
        self.tables = {
            str(row[0]) for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        }

    def has_table(self, table: str) -> bool:
        if table in self.tables:
            return True
        self.missing.append(table)
        return False

    def columns(self, table: str) -> set[str]:
        # Tablo adı sabit listeden gelir (kullanıcı girdisi değildir).
        return {str(row["name"]) for row in self.connection.execute(f"PRAGMA table_info({table})")}

    def rows(self, table: str, wanted: dict[str, Any], *, order_by: str = "id") -> list[dict[str, Any]]:
        """`wanted`: sütun -> yoksa kullanılacak varsayılan. Yalnız var olan sütunlar seçilir."""
        present = self.columns(table)
        selected = [name for name in wanted if name in present]
        self.missing.extend(f"{table}.{name}" for name in wanted if name not in present)
        if not selected:
            return []
        order = f" ORDER BY {order_by}" if order_by in present else ""
        sql = f"SELECT {', '.join(selected)} FROM {table}{order}"  # noqa: S608 - adlar sabit listeden
        return [
            {name: (row[name] if name in present else default) for name, default in wanted.items()}
            for row in self.connection.execute(sql)
        ]


def _validate(reader: _Reader) -> None:
    if any(table in reader.tables for table in _NEW_PLATFORM_TABLES):
        raise LegacyImportError(
            "Bu dosya yeni platformun veritabanına benziyor; eski aracın `mailer.db` dosyasını verin.",
            code="legacy_new_schema",
        )
    absent = [table for table in _REQUIRED_TABLES if table not in reader.tables]
    if absent:
        raise LegacyImportError(
            "Dosya eski aracın veritabanı gibi görünmüyor; eksik tablolar: " + ", ".join(absent) + ".",
            code="legacy_schema",
        )
    if not {"email", "status"} <= reader.columns("contacts"):
        raise LegacyImportError(
            "Dosya eski aracın veritabanı gibi görünmüyor; `contacts` tablosunda beklenen sütunlar yok.",
            code="legacy_schema",
        )


def _read_settings(reader: _Reader) -> tuple[LegacySettings, str, str]:
    """Ayarlar ve (şablonlardan önceki kurulumlar için) eski tek konu/metin çifti."""
    present = reader.columns("settings")
    wanted = (
        "smtp_server",
        "smtp_port",
        "smtp_email",
        "interval_minutes",
        "batch_size",
        "daily_limit",
        "scheduler_active",
        "subject",
        "body",
    )
    names = [name for name in wanted if name in present]
    reader.missing.extend(f"settings.{name}" for name in wanted if name not in present)
    # `smtp_password` sütunu SELECT listesine hiç girmez: değer bu sürece yüklenmez. Yalnız dolu olup
    # olmadığı SQLite içinde hesaplanır (çıktıda "parolayı yeniden girin" uyarısı için).
    had_password = "COALESCE(smtp_password, '') != ''" if "smtp_password" in present else "0"
    sql = f"SELECT {', '.join([*names, f'{had_password} AS had_password'])} FROM settings LIMIT 1"  # noqa: S608
    row = reader.connection.execute(sql).fetchone()
    if row is None:
        return LegacySettings(), "", ""

    def get(name: str) -> Any:
        return row[name] if name in names else None

    settings = LegacySettings(
        smtp_server=_text(get("smtp_server")).strip(),
        smtp_port=_int(get("smtp_port")),
        smtp_email=_text(get("smtp_email")).strip(),
        had_password=bool(row["had_password"]),
        interval_minutes=_int(get("interval_minutes")),
        batch_size=_int(get("batch_size")),
        daily_limit=_int(get("daily_limit")),
        scheduler_active=bool(get("scheduler_active")),
    )
    return settings, _text(get("subject")), _text(get("body"))


def _read(reader: _Reader) -> LegacyData:
    data = LegacyData()
    data.settings, old_subject, old_body = _read_settings(reader)

    for row in reader.rows(
        "contacts",
        {
            "id": 0,
            "name": "",
            "email": "",
            "status": "pending",
            "sent_at": None,
            "enabled": 1,
            "replied": 0,
            "replied_at": None,
            "website": None,
            "priority": 0,
            "tag_id": None,
        },
    ):
        data.contacts.append(
            LegacyContact(
                id=_int(row["id"]) or 0,
                name=_text(row["name"]),
                email=_text(row["email"]),
                status=_text(row["status"]).strip().lower() or "pending",
                sent_at=_optional_text(row["sent_at"]),
                enabled=bool(row["enabled"]),
                replied=bool(row["replied"]),
                replied_at=_optional_text(row["replied_at"]),
                website=_optional_text(row["website"]),
                priority=bool(row["priority"]),
                tag_id=_int(row["tag_id"]),
            )
        )

    if reader.has_table("mail_templates"):
        for row in reader.rows(
            "mail_templates",
            {"id": 0, "name": "", "subject": "", "body": "", "is_general": 0, "created_at": None},
        ):
            data.templates.append(
                LegacyTemplate(
                    id=_int(row["id"]) or 0,
                    name=_text(row["name"]),
                    subject=_text(row["subject"]),
                    body=_text(row["body"]),
                    is_general=bool(row["is_general"]),
                    created_at=_optional_text(row["created_at"]),
                )
            )
    general_id = next((item.id for item in data.templates if item.is_general), None)
    if general_id is None and (old_subject.strip() or old_body.strip()):
        # Şablonlardan önceki kurulum: Ayarlar'daki tek konu/metin çifti eski aracın kendi geçişinde
        # "Genel" şablona taşınıyordu (`init_db`); aynı eşleme burada yapılır.
        general_id = SYNTHETIC_GENERAL_ID
        data.templates.insert(
            0,
            LegacyTemplate(
                id=SYNTHETIC_GENERAL_ID,
                name=GENERAL_TEMPLATE_NAME,
                subject=old_subject,
                body=old_body,
                is_general=True,
                created_at=None,
            ),
        )

    if reader.has_table("tags"):
        for row in reader.rows("tags", {"id": 0, "name": "", "template_id": None, "created_at": None}):
            data.tags.append(
                LegacyTag(
                    id=_int(row["id"]) or 0,
                    name=_text(row["name"]),
                    template_id=_int(row["template_id"]),
                    created_at=_optional_text(row["created_at"]),
                )
            )

    if reader.has_table("attachments"):
        for row in reader.rows("attachments", {"id": 0, "filename": "", "path": "", "template_id": None}):
            template_id = _int(row["template_id"])
            data.attachments.append(
                LegacyAttachment(
                    id=_int(row["id"]) or 0,
                    filename=_text(row["filename"]),
                    path=_text(row["path"]),
                    # Şablona bağlı olmayan ek, eski aracın geçişindeki gibi genel şablona aittir.
                    template_id=template_id if template_id is not None else general_id,
                )
            )

    if reader.has_table("mail_variants"):
        data.prefixes = [_text(row["prefix"]) for row in reader.rows("mail_variants", {"prefix": ""})]
    if reader.has_table("schedules"):
        data.schedules = [
            _text(row["status"]).strip().lower() for row in reader.rows("schedules", {"status": "pending"})
        ]
    data.missing = list(dict.fromkeys(reader.missing))
    return data


def read_legacy_database(path: Path) -> LegacyData:
    """Eski veritabanını okur ve bağlantıyı kapatır. Dosya eski şemaya benzemiyorsa `LegacyImportError`."""
    if not path.is_file():
        raise LegacyImportError("Veritabanı dosyası bulunamadı.", code="legacy_missing")
    try:
        with path.open("rb") as handle:
            header = handle.read(20)
        before = _fingerprint(path)
    except OSError as exc:
        raise LegacyImportError("Veritabanı dosyası okunamadı.", code="legacy_unreadable") from exc
    if header[: len(_SQLITE_MAGIC)] != _SQLITE_MAGIC:
        raise LegacyImportError("Dosya bir SQLite veritabanı değil.", code="legacy_not_sqlite")
    wal_mode = len(header) >= 20 and _WAL_FORMAT_VERSION in (header[18], header[19])
    if _size(_sidecar(path, "-wal")) > 0:
        raise LegacyImportError(
            "Veritabanının yanında işlenmemiş değişiklikler içeren bir `-wal` dosyası var; "
            "ana dosya tek başına eksik. " + _BUSY_HINT,
            code="legacy_busy",
        )
    if _has_hot_journal(path):
        raise LegacyImportError(
            "Veritabanının yanında yarım kalmış bir yazmanın `-journal` dosyası var. " + _BUSY_HINT,
            code="legacy_busy",
        )
    try:
        connection = _connect(path, immutable=wal_mode)
    except sqlite3.Error as exc:
        raise LegacyImportError("Veritabanı dosyası açılamadı.", code="legacy_unreadable") from exc
    try:
        # Tek okuma işlemi: bütün tablolar aynı görüntüden okunur (rollback kipinde paylaşımlı kilit yalnız
        # okuma süresince tutulur ve `close` ile bırakılır).
        connection.execute("BEGIN")
        reader = _Reader(connection)
        _validate(reader)
        data = _read(reader)
    except sqlite3.Error as exc:
        raise LegacyImportError(
            f"Veritabanı okunamadı ({type(exc).__name__}); "
            "dosya bozuk ya da eski araç hâlâ yazıyor olabilir.",
            code="legacy_unreadable",
        ) from exc
    finally:
        connection.close()
    try:
        changed = _fingerprint(path) != before
    except OSError:
        changed = True
    if changed:
        raise LegacyImportError(
            "Veritabanı okunurken değişti; okunan veri tutarsız olabilir. " + _BUSY_HINT,
            code="legacy_busy",
        )
    return data

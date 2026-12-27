"""Sentetik eski veritabanı üreticisi.

`CREATE TABLE` deyimleri eski `database.py` içindeki `init_db()` işlevinden METİN olarak kopyalanmıştır
(eski kod içe aktarılmaz ve çalıştırılmaz). `ALTER TABLE` deyimleri de aynı işlevin geçiş adımlarıdır:
"güncel" şema = temel tablolar + bütün geçişler, "eski" şema = yalnız ilk sürümün tabloları.
"""

from __future__ import annotations

import hashlib
import sqlite3
from pathlib import Path

#: Eski aracın parolası yerine konan işaret; hiçbir çıktıda ve yeni veritabanında görünmemelidir.
SECRET_SENTINEL = "SENTINEL-gizli-uygulama-parolasi-7f3a"

DDL_SETTINGS = """
        CREATE TABLE IF NOT EXISTS settings (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            smtp_server TEXT,
            smtp_port INTEGER,
            smtp_email TEXT,
            smtp_password TEXT,
            interval_minutes INTEGER DEFAULT 5,
            batch_size INTEGER DEFAULT 1,
            subject TEXT,
            body TEXT,
            scheduler_active INTEGER DEFAULT 0,
            daily_limit INTEGER DEFAULT 0
        )
"""
DDL_CONTACTS = """
        CREATE TABLE IF NOT EXISTS contacts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT,
            email TEXT NOT NULL,
            status TEXT DEFAULT 'pending',
            sent_at TEXT,
            enabled INTEGER NOT NULL DEFAULT 1,
            replied INTEGER NOT NULL DEFAULT 0,
            replied_at TEXT
        )
"""
DDL_SCHEDULES = """
        CREATE TABLE IF NOT EXISTS schedules (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            start_at TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            created_at TEXT NOT NULL,
            note TEXT
        )
"""
DDL_ATTACHMENTS = """
        CREATE TABLE IF NOT EXISTS attachments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            filename TEXT NOT NULL,
            path TEXT NOT NULL
        )
"""
DDL_MAIL_VARIANTS = """
        CREATE TABLE IF NOT EXISTS mail_variants (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            prefix TEXT NOT NULL UNIQUE COLLATE NOCASE
        )
"""
DDL_MAIL_TEMPLATES = """
        CREATE TABLE IF NOT EXISTS mail_templates (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE COLLATE NOCASE,
            subject TEXT NOT NULL DEFAULT '',
            body TEXT NOT NULL DEFAULT '',
            is_general INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL
        )
"""
DDL_TAGS = """
        CREATE TABLE IF NOT EXISTS tags (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE COLLATE NOCASE,
            template_id INTEGER NOT NULL REFERENCES mail_templates(id),
            created_at TEXT NOT NULL
        )
"""
#: `init_db()` içindeki geçiş adımları (sırasıyla).
MIGRATIONS = (
    "ALTER TABLE settings ADD COLUMN scheduler_started_at TEXT",
    "ALTER TABLE settings ADD COLUMN stop_reason TEXT",
    "ALTER TABLE contacts ADD COLUMN website TEXT",
    "ALTER TABLE contacts ADD COLUMN priority INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE contacts ADD COLUMN tag_id INTEGER",
    "ALTER TABLE attachments ADD COLUMN template_id INTEGER",
)

PDF_BYTES = b"%PDF-1.4\n% sentetik test eki\n%%EOF\n"


def file_hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _settings(connection: sqlite3.Connection, **extra: object) -> None:
    values = {
        "smtp_server": "smtp.gmail.com",
        "smtp_port": 465,
        "smtp_email": "Eski.Hesap@example.com",
        "smtp_password": SECRET_SENTINEL,
        "interval_minutes": 7,
        "batch_size": 2,
        "scheduler_active": 1,
        "daily_limit": 40,
        **extra,
    }
    connection.execute("INSERT OR IGNORE INTO settings (id) VALUES (1)")
    assignments = ", ".join(f"{name} = ?" for name in values)
    connection.execute(f"UPDATE settings SET {assignments} WHERE id = 1", list(values.values()))  # noqa: S608


def build_current(path: Path) -> Path:
    """Güncel şemalı eski veritabanı: şablonlar, etiket, ekler, önekler, zamanlamalar, 9 adres satırı."""
    connection = sqlite3.connect(path)
    for ddl in (
        DDL_SETTINGS,
        DDL_CONTACTS,
        DDL_SCHEDULES,
        DDL_ATTACHMENTS,
        DDL_MAIL_VARIANTS,
        DDL_MAIL_TEMPLATES,
        DDL_TAGS,
    ):
        connection.execute(ddl)
    for statement in MIGRATIONS:
        connection.execute(statement)
    _settings(connection)
    connection.executemany(
        "INSERT INTO mail_templates (id, name, subject, body, is_general, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        [
            (
                1,
                "Genel",
                "Açık pozisyonlar hakkında",
                "Merhaba,\n\nEkibinizle tanışmak isterim.",
                1,
                "2025-01-10T08:00:00",
            ),
            (2, "Ajans", "İş birliği", "Merhaba,\n\nAjansınızla çalışmak isterim.", 0, "2025-02-01T09:30:00"),
            (3, "Taslak", "", "", 0, "2025-02-02T09:30:00"),
        ],
    )
    connection.execute(
        "INSERT INTO tags (id, name, template_id, created_at) VALUES (1, 'ajans', 2, '2025-02-01T10:00:00')"
    )
    connection.executemany(
        "INSERT INTO attachments (filename, path, template_id) VALUES (?, ?, ?)",
        [
            ("ozgecmis.pdf", "/app/data/uploads/templates/1/ozgecmis.pdf", 1),
            ("kayip.pdf", "/app/data/uploads/templates/2/kayip.pdf", 2),
        ],
    )
    connection.executemany("INSERT INTO mail_variants (prefix) VALUES (?)", [("info",), ("satis",)])
    connection.executemany(
        "INSERT INTO schedules (start_at, status, created_at) VALUES (?, ?, ?)",
        [
            ("2099-01-01T09:00:00", "pending", "2025-05-01T09:00:00"),
            ("2025-03-01T09:00:00", "done", "2025-02-28T09:00:00"),
        ],
    )
    rows = [
        # (id, name, email, status, sent_at, enabled, replied, replied_at, website, priority, tag_id)
        (1, "Acme Yazılım", "info@acme.example", "sent", "2025-03-01T10:00:00", 1, 1, "2025-03-05T12:30:00",
         "https://www.acme.example", 1, 1),
        (2, " Acme Yazılım ", "ik@acme.example", "sent", "2025-03-01T10:05:00", 1, 1, "2025-03-05T12:30:00",
         "https://www.acme.example", 1, 1),
        (3, "Beta Lojistik", "hr@beta.example", "pending", None, 0, 0, None, None, 0, None),
        (4, "Beta Lojistik", "info@beta.example", "pending", None, 0, 0, None, None, 0, None),
        (5, "Gamma Sağlık", "jobs@gamma.example", "failed", None, 1, 0, None, None, 0, None),
        (6, "", "kisi@gmail.com", "pending", None, 1, 0, None, None, 0, None),
        (7, "Acme Yazılım", "INFO@acme.example", "pending", None, 1, 0, None, None, 0, None),
        (8, "Delta Enerji", "bozuk-adres", "pending", None, 1, 0, None, None, 0, None),
        (9, None, "kariyer@epsilon.example", "sent", "2025-04-02T09:00:00", 1, 0, None, None, 0, None),
    ]  # fmt: skip
    connection.executemany(
        "INSERT INTO contacts (id, name, email, status, sent_at, enabled, replied, replied_at, website, "
        "priority, tag_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        rows,
    )
    connection.commit()
    connection.close()
    return path


def _without_columns(ddl: str, *columns: str) -> str:
    """`init_db()` bu sütunları yoksa `ALTER TABLE` ile ekler: ilk sürümün tablosunda yoklardı."""
    kept = [line for line in ddl.splitlines() if line.strip().split(" ")[0] not in columns]
    text = "\n".join(kept)
    # Son sütun çıkarıldıysa önceki satırın sonundaki virgül kalır.
    head, _, tail = text.rpartition(")")
    return head.rstrip().rstrip(",") + "\n)" + tail


#: İlk sürüm: `daily_limit`, `enabled`, `replied`, `replied_at` geçişle sonradan eklenmiştir.
DDL_SETTINGS_V1 = _without_columns(DDL_SETTINGS, "daily_limit")
DDL_CONTACTS_V1 = _without_columns(DDL_CONTACTS, "enabled", "replied", "replied_at")


def build_old(path: Path) -> Path:
    """İlk sürümün şeması: şablon, etiket, önek tablosu ve sonradan eklenen sütunlar yok."""
    connection = sqlite3.connect(path)
    for ddl in (DDL_SETTINGS_V1, DDL_CONTACTS_V1, DDL_SCHEDULES, DDL_ATTACHMENTS):
        connection.execute(ddl)
    connection.execute("INSERT OR IGNORE INTO settings (id) VALUES (1)")
    connection.execute(
        "UPDATE settings SET smtp_server = 'smtp.ornek-posta.example', smtp_port = 587, "
        "smtp_email = 'eski.hesap@example.com', smtp_password = ?, subject = 'Eski konu', "
        "body = 'Eski tek şablonun metni.' WHERE id = 1",
        (SECRET_SENTINEL,),
    )
    connection.execute(
        "INSERT INTO attachments (filename, path) VALUES ('ozgecmis.pdf', '/app/data/uploads/ozgecmis.pdf')"
    )
    connection.executemany(
        "INSERT INTO contacts (name, email, status, sent_at) VALUES (?, ?, ?, ?)",
        [
            ("Zeta Mimarlık", "info@zeta.example", "sent", "2024-11-20T15:45:00"),
            ("Zeta Mimarlık", "ik@zeta.example", "pending", None),
        ],
    )
    connection.commit()
    connection.close()
    return path


def build_uploads(root: Path) -> Path:
    """Eski `data/uploads` düzeni: `templates/<şablon kimliği>/<dosya>` ve (ilk sürümde) kökte dosya."""
    (root / "templates" / "1").mkdir(parents=True)
    (root / "templates" / "1" / "ozgecmis.pdf").write_bytes(PDF_BYTES)
    (root / "ozgecmis.pdf").write_bytes(PDF_BYTES)
    return root

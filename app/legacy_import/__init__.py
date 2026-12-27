"""Eski tek kullanıcılı posta aracının verisini bir kullanıcının hesabına aktarır (`flask legacy-import run`).

- `source`: eski SQLite dosyasını SALT-OKUNUR açar, şemayı doğrular, satırları düz veri sınıflarına okur.
- `importer`: okunan veriyi yeni modüllerin servis işlevleri ve modelleriyle hedef kullanıcıya yazar.
- `report`: Türkçe özet tablosu.

Bu paket eski aracın kodunu içe aktarmaz ve çalıştırmaz; e-posta göndermez, görev başlatmaz, ağa çıkmaz.
"""

from __future__ import annotations

from app.legacy_import.importer import ImportOptions, run_import
from app.legacy_import.report import Summary
from app.legacy_import.source import LegacyImportError

__all__ = ["ImportOptions", "LegacyImportError", "Summary", "run_import"]

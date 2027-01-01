"""Uygulamanın sürüm numarası: tek doğruluk kaynağı.

Anlamsal sürümleme (BÜYÜK.KÜÇÜK.YAMA):
- BÜYÜK: geriye dönük uyumu bozan ya da güncellerken elle adım isteyen değişiklik.
- KÜÇÜK: geriye uyumlu yeni özellik.
- YAMA: hata düzeltmesi; yeni özellik yok.

Sürüm değişince `pyproject.toml` ve `CHANGELOG.md` de güncellenir (bir test eşleşmeyi denetler).
"""

from __future__ import annotations

__version__ = "2.4.0"

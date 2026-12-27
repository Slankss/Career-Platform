"""Görüşme hazırlık listesi: `QuestionSet.checklist` JSON sütunundaki öğeler.

Öğe: `{"id": kısa kimlik, "group": grup anahtarı, "text": metin, "done": bool}`. Liste her değişiklikte
yeniden atanır (iç içe değişiklik izlenmez).
"""

from __future__ import annotations

import secrets
from typing import Any

from app.core.errors import DomainError, NotFoundError
from app.core.text import normalize_ws

GROUPS: dict[str, str] = {
    "research": "Araştırma",
    "questions": "Onlara soracaklarım",
    "logistics": "Lojistik",
    "documents": "Belgeler",
}
MAX_ITEMS = 60
MAX_TEXT = 300

_DEFAULTS: tuple[tuple[str, str], ...] = (
    ("research", "Kurumun ne yaptığını ve kime hizmet verdiğini iki cümleyle anlatabiliyorum"),
    ("research", "İlandaki sorumlulukları kendi deneyimimle eşleştirdim"),
    ("research", "Görüşeceğim kişilerin adını ve görevini öğrendim"),
    ("research", "Kurumla ilgili son dönemden bir gelişme okudum"),
    ("questions", "Ekip ve bağlı olacağım yönetici hakkında bir soru hazırladım"),
    ("questions", "İlk üç ayda benden beklenenleri soracağım"),
    ("questions", "Sürecin sonraki adımını ve takvimini soracağım"),
    ("logistics", "Görüşmenin saatini, süresini ve yerini ya da bağlantısını doğruladım"),
    ("logistics", "Yolu ya da kamera, ses ve internet bağlantısını denedim"),
    ("logistics", "Ücret beklentimi ve işe başlama tarihimi netleştirdim"),
    ("documents", "Gönderdiğim özgeçmişin aynısı elimin altında"),
    ("documents", "İstenen belge ve çalışma örneklerini hazırladım"),
)


def _item(group: str, text: str) -> dict[str, Any]:
    return {"id": secrets.token_hex(4), "group": group, "text": text, "done": False}


def defaults() -> list[dict[str, Any]]:
    return [_item(group, text) for group, text in _DEFAULTS]


def _clean_text(text: str | None) -> str:
    clean = normalize_ws(text or "")[:MAX_TEXT]
    if not clean:
        raise DomainError("Madde metni boş olamaz.", code="checklist_empty")
    return clean


def _clean_group(group: str | None) -> str:
    if group not in GROUPS:
        raise DomainError("Geçersiz madde grubu.", code="checklist_group")
    return str(group)


def _find(items: list[dict[str, Any]], item_id: str | None) -> dict[str, Any]:
    for item in items:
        if item.get("id") == item_id:
            return item
    raise NotFoundError("Madde bulunamadı.", code="checklist_missing")


def add(items: list[Any], group: str | None, text: str | None) -> list[dict[str, Any]]:
    if len(items) >= MAX_ITEMS:
        raise DomainError(f"Listede en çok {MAX_ITEMS} madde olabilir.", code="checklist_full")
    return [*map(dict, items), _item(_clean_group(group), _clean_text(text))]


def toggle(items: list[Any], item_id: str | None) -> list[dict[str, Any]]:
    copy = [dict(item) for item in items]
    target = _find(copy, item_id)
    target["done"] = not target.get("done")
    return copy


def rename(items: list[Any], item_id: str | None, text: str | None) -> list[dict[str, Any]]:
    copy = [dict(item) for item in items]
    _find(copy, item_id)["text"] = _clean_text(text)
    return copy


def remove(items: list[Any], item_id: str | None) -> list[dict[str, Any]]:
    copy = [dict(item) for item in items]
    copy.remove(_find(copy, item_id))
    return copy


def grouped(items: list[Any]) -> list[tuple[str, str, list[dict[str, Any]]]]:
    """Şablon için: (grup anahtarı, etiket, öğeler); boş gruplar da döner (ekleme formu için)."""
    return [
        (key, label, [item for item in items if item.get("group") == key]) for key, label in GROUPS.items()
    ]


def progress(items: list[Any]) -> tuple[int, int]:
    return sum(1 for item in items if item.get("done")), len(items)

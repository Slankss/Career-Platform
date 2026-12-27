"""Zaman çizelgesi sunumu: `ApplicationEvent` satırlarını `ui.timeline` öğelerine çevirir.

Servis arayüz metni üretmez; olay türünün Türkçe karşılığı, ikonu ve tonu burada seçilir.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from typing import Any

from app.core.enums import EventSource, status_meta
from app.core.notify import site_path
from app.core.timeutil import format_dt, parse_iso
from app.models.application import ApplicationEvent
from app.modules.applications.service import EventKind

Item = dict[str, Any]

SOURCE_LABELS: dict[str, str] = {
    EventSource.MANUAL: "Elle",
    EventSource.OUTREACH: "Outreach",
    EventSource.GMAIL: "Gelen kutusu",
    EventSource.SYSTEM: "Otomatik",
}


def _tone(color: str) -> str:
    return color.removeprefix("syn-")


def _join(*parts: Any) -> str:
    return " · ".join(str(part) for part in parts if part)


def _when(value: Any, tz: str | None) -> str:
    return format_dt(parse_iso(str(value)) if value else None, tz)


def _created(data: Item, _tz: str | None) -> Item:
    stage = status_meta("application_stage", data.get("stage")).label if data.get("stage") else ""
    channel = status_meta("channel", data.get("channel")).label if data.get("channel") else ""
    body = _join(f"Aşama: {stage}" if stage else "", f"Kanal: {channel}" if channel else "")
    return {"title": "Başvuru kaydı oluşturuldu", "body": body, "icon": "plus", "tone": "gray"}


def _stage_changed(data: Item, _tz: str | None) -> Item:
    old = status_meta("application_stage", data.get("old"))
    new = status_meta("application_stage", data.get("new"))
    return {
        "title": f"{old.label} → {new.label}",
        "body": data.get("note") or "",
        "icon": new.icon,
        "tone": _tone(new.color),
    }


def _note(data: Item, _tz: str | None) -> Item:
    return {"title": "Not", "body": data.get("text") or "", "icon": "sticky-note", "tone": "yellow"}


def _email_sent(data: Item, _tz: str | None) -> Item:
    body = _join(data.get("to_email"), data.get("subject"))
    return {"title": "E-posta gönderildi", "body": body, "icon": "send", "tone": "blue"}


def _reply_received(data: Item, _tz: str | None) -> Item:
    body = _join(data.get("from_email"), data.get("subject"))
    return {"title": "Yanıt geldi", "body": body, "icon": "reply", "tone": "green"}


def _interview_body(data: Item, tz: str | None) -> str:
    kind = status_meta("interview_kind", data.get("kind")).label if data.get("kind") else ""
    minutes = f"{data['duration_minutes']} dk" if data.get("duration_minutes") else ""
    return _join(kind, _when(data.get("scheduled_at"), tz), minutes)


def _interview_scheduled(data: Item, tz: str | None) -> Item:
    body = _interview_body(data, tz)
    return {"title": "Mülakat planlandı", "body": body, "icon": "calendar-plus", "tone": "purple"}


def _interview_updated(data: Item, tz: str | None) -> Item:
    outcome = data.get("outcome")
    if outcome and outcome != "pending" and not data.get("rescheduled"):
        meta = status_meta("interview_outcome", outcome)
        return {
            "title": f"Mülakat sonucu: {meta.label}",
            "body": _interview_body(data, tz),
            "icon": meta.icon,
            "tone": _tone(meta.color),
        }
    title = "Mülakat yeniden planlandı" if data.get("rescheduled") else "Mülakat güncellendi"
    return {"title": title, "body": _interview_body(data, tz), "icon": "calendar-clock", "tone": "purple"}


def _interview_removed(data: Item, tz: str | None) -> Item:
    return {"title": "Mülakat silindi", "body": _interview_body(data, tz), "icon": "calendar", "tone": "gray"}


#: Değerlendirmedeki genel izlenim -> (etiket, ikon, ton). Anahtarlar `interviews.day.FEELINGS` ile aynıdır.
_DEBRIEF_FEELINGS: dict[str, tuple[str, str, str]] = {
    "good": ("İyi geçti", "circle-check", "green"),
    "mixed": ("Karışık", "circle-dot", "yellow"),
    "bad": ("Kötü geçti", "circle-x", "red"),
}
_DEBRIEF_DEFAULT = ("", "clipboard-check", "purple")


def _interview_debrief(data: Item, _tz: str | None) -> Item:
    """Mülakat sonrası değerlendirme (`interviews` modülü yazar): izlenim başlıkta, ayrıntı gövdede.

    Veri anahtarları: title, text, interview_id, feeling, asked. Gövde metni izlenimi de içerir;
    başlıktaki özet, satırı açmadan nasıl geçtiğini ve kaç soru not edildiğini gösterir.
    """
    label, icon, tone = _DEBRIEF_FEELINGS.get(str(data.get("feeling") or ""), _DEBRIEF_DEFAULT)
    asked = data.get("asked")
    count = len(asked) if isinstance(asked, list) else 0
    title = _join("Mülakat değerlendirmesi", label, f"{count} soru not edildi" if count else "")
    item: Item = {"title": title, "body": str(data.get("text") or ""), "icon": icon, "tone": tone}
    if data.get("interview_id"):
        item["interview_id"] = data["interview_id"]
    return item


def _reminder_created(data: Item, tz: str | None) -> Item:
    body = _join(data.get("title"), _when(data.get("due_at"), tz))
    return {"title": "Hatırlatma eklendi", "body": body, "icon": "bell", "tone": "cyan"}


def _reminder_done(data: Item, _tz: str | None) -> Item:
    return {
        "title": "Hatırlatma tamamlandı",
        "body": data.get("title") or "",
        "icon": "check",
        "tone": "green",
    }


def _snapshot(data: Item, _tz: str | None) -> Item:
    item: Item = {"title": "Başvuru anı arşivlendi", "icon": "archive", "tone": "cyan"}
    if data.get("snapshot_id"):
        # `url_for` istek dışında (arka plan görevi şirket özetini hazırlarken) çalışmaz.
        item["url"] = site_path("applications.snapshot_detail", snapshot_id=data["snapshot_id"])
    return item


def _document_linked(data: Item, _tz: str | None) -> Item:
    title = "Ön yazı bağlandı" if data.get("document") == "cover_letter" else "CV sürümü bağlandı"
    return {"title": title, "icon": "file-text", "tone": "cyan"}


def _archived(_data: Item, _tz: str | None) -> Item:
    return {"title": "Arşive taşındı", "icon": "archive", "tone": "gray"}


def _unarchived(_data: Item, _tz: str | None) -> Item:
    return {"title": "Arşivden çıkarıldı", "icon": "archive-restore", "tone": "gray"}


def _no_response_suggested(data: Item, _tz: str | None) -> Item:
    days = data.get("days")
    return {
        "title": f"{days} gündür yanıt yok" if days else "Uzun süredir yanıt yok",
        "body": "Başvuruyu «Yanıt yok» olarak işaretleyebilirsiniz.",
        "icon": "hourglass",
        "tone": "orange",
    }


_PRESENTERS: dict[str, Callable[[Item, str | None], Item]] = {
    EventKind.CREATED: _created,
    EventKind.STAGE_CHANGED: _stage_changed,
    EventKind.NOTE: _note,
    EventKind.EMAIL_SENT: _email_sent,
    EventKind.REPLY_RECEIVED: _reply_received,
    EventKind.INTERVIEW_SCHEDULED: _interview_scheduled,
    EventKind.INTERVIEW_UPDATED: _interview_updated,
    EventKind.INTERVIEW_REMOVED: _interview_removed,
    EventKind.INTERVIEW_DEBRIEF: _interview_debrief,
    EventKind.REMINDER_CREATED: _reminder_created,
    EventKind.REMINDER_DONE: _reminder_done,
    EventKind.SNAPSHOT: _snapshot,
    EventKind.DOCUMENT_LINKED: _document_linked,
    EventKind.ARCHIVED: _archived,
    EventKind.UNARCHIVED: _unarchived,
    EventKind.NO_RESPONSE_SUGGESTED: _no_response_suggested,
}


def _generic(data: Item, _tz: str | None) -> Item:
    """Başka modülün eklediği, burada tanınmayan olay: verdiği başlık ve metin gösterilir."""
    return {
        "title": str(data.get("title") or "Kayıt"),
        "body": str(data.get("text") or ""),
        "icon": "circle-dot",
        "tone": "gray",
    }


def present(
    events: Iterable[ApplicationEvent],
    tz: str | None = None,
    interview_urls: Mapping[int, str] | None = None,
) -> list[Item]:
    """Olayları `ui.timeline` öğelerine çevirir (sıra korunur).

    `interview_urls`: hâlâ duran mülakatların görüşme günü adresleri (kimlik -> adres). Verilirse
    mülakat değerlendirmesi satırı o sayfaya bağlanır; silinmiş mülakatın satırı bağlantısız kalır.
    """
    items: list[Item] = []
    for event in events:
        item = _PRESENTERS.get(event.kind, _generic)(dict(event.data or {}), tz)
        interview_id = item.pop("interview_id", None)
        if interview_urls and interview_id in interview_urls:
            item["url"] = interview_urls[interview_id]
        item["at"] = event.occurred_at
        item["source"] = SOURCE_LABELS.get(event.source, "")
        items.append(item)
    return items

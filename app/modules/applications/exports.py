"""Tek başvurunun dışa aktarımı: tarayıcıda açılan bir HTML özeti ve arşiv dosyalarıyla ZIP paketi."""

from __future__ import annotations

import contextlib
import io
import json
import zipfile
from typing import Any

from flask import render_template

from app.core import files
from app.core.text import slugify
from app.core.timeutil import format_dt
from app.models.application import Application, ApplicationSnapshot, Interview
from app.modules.applications import service, timeline


def _application_dict(application: Application, tz: str | None) -> dict[str, Any]:
    return {
        "unvan": application.title,
        "sirket": application.company_label,
        "asama": application.stage.value,
        "kanal": application.channel.value,
        "basvuru_tarihi": format_dt(application.applied_at, tz, "iso"),
        "kaynak_baglantisi": application.source_url or "",
        "konum": application.location,
        "ucret_notu": application.salary_note,
        "tavsiye_eden": application.referrer,
        "sonraki_adim": application.next_action,
        "sonraki_adim_tarihi": format_dt(application.next_action_at, tz, "iso"),
        "notlar": application.notes,
    }


def _interview_dict(interview: Interview, tz: str | None) -> dict[str, Any]:
    return {
        "tarih": format_dt(interview.scheduled_at, tz, "iso"),
        "sure_dakika": interview.duration_minutes,
        "tur": interview.kind.value,
        "yer": interview.location,
        "sonuc": interview.outcome.value,
        "notlar": interview.notes,
    }


def _write_snapshot(
    archive: zipfile.ZipFile, user_id: int, number: int, snapshot: ApplicationSnapshot
) -> None:
    folder = f"arsiv-{number:02d}"
    if snapshot.job_description_text:
        archive.writestr(f"{folder}/ilan.txt", snapshot.job_description_text)
    if snapshot.cover_letter_text:
        archive.writestr(f"{folder}/on-yazi.txt", snapshot.cover_letter_text)
    if snapshot.resume_data:
        archive.writestr(
            f"{folder}/cv.json", json.dumps(dict(snapshot.resume_data), ensure_ascii=False, indent=2)
        )
    if snapshot.resume_pdf:
        # Dosya diskten silinmişse paket yine de üretilir; eksik yalnız PDF olur.
        with contextlib.suppress(files.FileError):
            archive.writestr(f"{folder}/cv.pdf", files.read_bytes(user_id, "snapshots", snapshot.resume_pdf))


def build_bundle(user_id: int, application_id: int, tz: str | None = None) -> tuple[str, bytes]:
    """`(dosya adı, zip içeriği)`: `basvuru.html`, `basvuru.json` ve her arşiv kaydının dosyaları."""
    application = service.get_application(user_id, application_id)
    events = service.timeline_events(user_id, application.id, limit=1000)
    interviews = service.application_interviews(user_id, application.id)
    snapshots = service.application_snapshots(user_id, application.id)
    html = render_template(
        "applications/bundle.html",
        application=application,
        events=timeline.present(events, tz),
        interviews=interviews,
        snapshots=snapshots,
        resume_texts={
            snapshot.id: service.resume_text(dict(snapshot.resume_data or {})) for snapshot in snapshots
        },
    )
    payload = {
        "basvuru": _application_dict(application, tz),
        "mulakatlar": [_interview_dict(interview, tz) for interview in interviews],
        "olaylar": [
            {
                "zaman": format_dt(event.occurred_at, tz, "iso"),
                "tur": event.kind,
                "veri": dict(event.data or {}),
            }
            for event in events
        ],
    }
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("basvuru.html", html)
        archive.writestr("basvuru.json", json.dumps(payload, ensure_ascii=False, indent=2))
        for number, snapshot in enumerate(reversed(snapshots), start=1):
            _write_snapshot(archive, user_id, number, snapshot)
    name = slugify(f"{application.title} {application.company_label}", max_length=60) or "basvuru"
    return f"{name}.zip", buffer.getvalue()

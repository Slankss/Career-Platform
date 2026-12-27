"""Şirket araştırma özeti: platformun bildiklerini toplar, siteden alıntı alır, isteğe bağlı özetler.

Üretilen ya da siteden alınan metin hiçbir yerde doğrulanmış bilgi gibi sunulmaz: alıntı kaynağıyla,
özet "üretilmiş" etiketi ve kullandığı kaynakların listesiyle saklanır.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from urllib.parse import urljoin

from pydantic import BaseModel, Field
from sqlalchemy import func, select

from app.core import http
from app.core.enums import MessageStatus
from app.core.errors import DomainError
from app.core.tenancy import owned
from app.core.text import normalize_ws
from app.core.timeutil import utcnow
from app.extensions import db
from app.integrations.llm import service as llm
from app.integrations.llm.base import LLMDisabled, LLMError
from app.models.company import Company, CompanyNote
from app.models.interview import QuestionSet
from app.models.job import JobPosting
from app.models.outreach import OutreachMessage
from app.modules.interviews import bridge, checklist, service

#: Tanıtım sayfası için sırayla denenen yollar; en sonda ana sayfa.
ABOUT_PATHS: tuple[str, ...] = ("hakkimizda", "about", "about-us", "kurumsal", "")
MIN_ABOUT_CHARS = 200
MAX_ABOUT_CHARS = 3000
MAX_PAGE_BYTES = 1_500_000
NOTE_TITLE = "Şirketin kendi tanıtımı (web sitesinden)"
MAX_SUMMARY_NOTES = 5
MAX_MATERIAL_CHARS = 1500

Log = Callable[[str], None]


@dataclass(frozen=True, slots=True)
class OutreachSummary:
    sent: int
    replied: int
    last_sent_at: datetime | None
    last_reply_at: datetime | None
    last_reply_subject: str | None


@dataclass(frozen=True, slots=True)
class Brief:
    company: Company | None = None
    facts: dict[str, Any] | None = None
    notes: list[CompanyNote] = field(default_factory=list)
    open_jobs: list[JobPosting] = field(default_factory=list)
    outreach: OutreachSummary | None = None
    timeline: list[dict[str, Any]] = field(default_factory=list)
    source: dict[str, Any] | None = None
    summary: dict[str, Any] | None = None

    @property
    def can_fetch(self) -> bool:
        return bool(self.company is not None and self.company.website)


class CompanySummary(BaseModel):
    """LLM çıktısı: kısa özet ve görüşmede değinilebilecek noktalar."""

    summary: str = Field(max_length=2000)
    talking_points: list[str] = Field(default_factory=list, max_length=6)


# --- Toplama ---------------------------------------------------------------------------------------


def _notes(user_id: int, company_id: int) -> list[CompanyNote]:
    stmt = owned(CompanyNote, user_id).where(CompanyNote.company_id == company_id)
    return list(
        db.session.scalars(stmt.order_by(CompanyNote.created_at.desc(), CompanyNote.id.desc()).limit(20))
    )


def outreach_summary(user_id: int, company_id: int) -> OutreachSummary | None:
    """Şirkete gönderilen e-postaların ve gelen yanıtların özeti; hiç gönderim yoksa None."""
    scope = (
        OutreachMessage.user_id == user_id,
        OutreachMessage.company_id == company_id,
        OutreachMessage.status == MessageStatus.SENT,
    )
    sent, replied, last_sent, last_reply = db.session.execute(
        select(
            func.count(OutreachMessage.id),
            func.count(OutreachMessage.replied_at),
            func.max(OutreachMessage.sent_at),
            func.max(OutreachMessage.replied_at),
        ).where(*scope)
    ).one()
    if not sent:
        return None
    subject = db.session.scalar(
        select(OutreachMessage.reply_subject)
        .where(*scope, OutreachMessage.replied_at.is_not(None))
        .order_by(OutreachMessage.replied_at.desc())
        .limit(1)
    )
    return OutreachSummary(int(sent), int(replied or 0), last_sent, last_reply, subject)


def gather(user_id: int, question_set: QuestionSet, tz: str | None = None) -> Brief:
    """Setin bağlı olduğu şirket ve başvuru için platformdaki bilgileri bir araya getirir."""
    context = service.context_of(user_id, question_set)
    company = context.company
    research = dict(question_set.research or {})
    timeline = (
        bridge.application_timeline(user_id, context.application.id, tz)
        if context.application is not None
        else []
    )
    if company is None:
        return Brief(timeline=timeline, source=research.get("source"), summary=research.get("summary"))
    return Brief(
        company=company,
        facts=bridge.company_brief(user_id, company.id),
        notes=_notes(user_id, company.id),
        open_jobs=bridge.open_jobs(user_id, company),
        outreach=outreach_summary(user_id, company.id),
        timeline=timeline,
        source=research.get("source"),
        summary=research.get("summary"),
    )


# --- Hazırlık listesi ------------------------------------------------------------------------------


def update_checklist(
    user_id: int,
    set_id: int,
    op: str,
    *,
    item_id: str | None = None,
    group: str | None = None,
    text: str | None = None,
) -> QuestionSet:
    """Hazırlık listesinde tek değişiklik: add | toggle | rename | remove | reset."""
    question_set = service.get_set(user_id, set_id)
    items = list(question_set.checklist or [])
    if op == "add":
        items = checklist.add(items, group, text)
    elif op == "toggle":
        items = checklist.toggle(items, item_id)
    elif op == "rename":
        items = checklist.rename(items, item_id, text)
    elif op == "remove":
        items = checklist.remove(items, item_id)
    elif op == "reset":
        items = checklist.defaults()
    else:
        raise DomainError("Geçersiz işlem.", code="checklist_op")
    question_set.checklist = items
    db.session.commit()
    return question_set


# --- Siteden alıntı --------------------------------------------------------------------------------


def about_candidates(website: str | None) -> list[str]:
    """Şirket sitesinde tanıtım metni aranacak adresler."""
    base = (website or "").strip()
    if not base:
        return []
    if "://" not in base:
        base = f"https://{base}"
    root = base if base.endswith("/") else f"{base}/"
    return list(dict.fromkeys(urljoin(root, path) for path in ABOUT_PATHS))


def extract_text(html: str, url: str) -> str:
    """Sayfanın ana metni (menü ve alt bilgi ayıklanmış), boşlukları sadeleştirilmiş ve kısaltılmış."""
    import trafilatura

    text = trafilatura.extract(html, url=url, include_comments=False, include_tables=False) or ""
    paragraphs = [normalize_ws(line) for line in text.splitlines()]
    clean = "\n\n".join(paragraph for paragraph in paragraphs if paragraph)
    if len(clean) <= MAX_ABOUT_CHARS:
        return clean
    return clean[:MAX_ABOUT_CHARS].rsplit(" ", 1)[0] + " …"


def _first_about(website: str, log: Log) -> tuple[str, str] | None:
    for url in about_candidates(website):
        try:
            response = http.get(
                url, headers={"Accept": "text/html"}, timeout=8, max_bytes=MAX_PAGE_BYTES, retries=0
            )
        except http.BlockedUrlError:
            log("Adres güvenlik kuralına takıldı; istek gönderilmedi.")
            return None
        except http.HttpError:
            log("Sayfa alınamadı; sıradaki adres deneniyor.")
            continue
        if not response.ok:
            continue
        text = extract_text(response.text, response.url)
        if len(text) >= MIN_ABOUT_CHARS:
            return response.url, text
    return None


def fetch_about(user_id: int, set_id: int, log: Log | None = None) -> dict[str, Any]:
    """Şirketin sitesindeki tanıtım metnini alır ve kaynak adresiyle saklar.

    Metin şirketin kendi anlatımıdır; alıntı olarak gösterilir. Şirketler modülü izin verirse aynı metin
    araştırma notu olarak da kaydedilir.
    """
    say = log or (lambda _message: None)
    question_set = service.get_set(user_id, set_id)
    company = service.context_of(user_id, question_set).company
    if company is None or not company.website:
        raise DomainError("Bu sete bağlı şirketin web sitesi kayıtlı değil.", code="about_no_website")
    found = _first_about(company.website, say)
    if found is None:
        raise DomainError(
            "Şirketin sitesinde okunabilir bir tanıtım metni bulunamadı.", code="about_not_found"
        )
    url, text = found
    previous = dict(question_set.research or {}).get("source") or {}
    note_id = bridge.save_company_note(user_id, company.id, NOTE_TITLE, text, url, previous.get("note_id"))
    source = {"url": url, "text": text, "fetched_at": utcnow().isoformat(), "note_id": note_id}
    question_set.research = {**(question_set.research or {}), "source": source}
    db.session.commit()
    say(f"{len(text)} karakterlik tanıtım metni alındı.")
    return source


def clear_research(user_id: int, set_id: int, part: str) -> QuestionSet:
    """Saklanan alıntıyı (`source`) ya da üretilmiş özeti (`summary`) siler."""
    if part not in ("source", "summary"):
        raise DomainError("Geçersiz işlem.", code="research_part")
    question_set = service.get_set(user_id, set_id)
    question_set.research = {
        key: value for key, value in (question_set.research or {}).items() if key != part
    }
    db.session.commit()
    return question_set


# --- Üretilmiş özet --------------------------------------------------------------------------------


def _materials(brief: Brief) -> list[dict[str, Any]]:
    """Özetin dayanacağı kaynaklar: etiket, varsa adres ve metin."""
    items: list[dict[str, Any]] = []
    if brief.company is not None and (brief.company.description or "").strip():
        items.append(
            {"label": "Şirket kaydınızdaki açıklama", "url": None, "text": brief.company.description}
        )
    for note in brief.notes[:MAX_SUMMARY_NOTES]:
        if note.body.strip() and note.title != NOTE_TITLE:
            items.append(
                {"label": f"Araştırma notu: {note.title}", "url": note.source_url, "text": note.body}
            )
    if brief.source and brief.source.get("text"):
        items.append(
            {
                "label": "Şirketin sitesinden alıntı",
                "url": brief.source.get("url"),
                "text": brief.source["text"],
            }
        )
    if brief.open_jobs:
        titles = "\n".join(job.title for job in brief.open_jobs)
        items.append({"label": "Şirketin açık ilanları", "url": None, "text": titles})
    return items


_SUMMARY_SYSTEM = (
    "Bir iş görüşmesine hazırlanan adaya yardım ediyorsun. Yalnız verilen kaynaklarda yazan bilgiyi kullan; "
    "kaynakta olmayan hiçbir şeyi ekleme, tahmin yürütme, sayı uydurma. Türkçe yaz. Özet en çok 120 sözcük "
    "olsun; ardından görüşmede değinilebilecek en çok 5 kısa nokta ver. "
)


def summarize(user_id: int, set_id: int) -> dict[str, Any]:
    """Eldeki kaynaklardan kısa bir şirket özeti üretir ve kaynak listesiyle saklar."""
    question_set = service.get_set(user_id, set_id)
    brief = gather(user_id, question_set)
    materials = _materials(brief)
    if not materials:
        raise DomainError(
            "Özetlenecek kaynak yok. Önce şirket açıklaması, araştırma notu ya da siteden alıntı ekleyin.",
            code="summary_no_sources",
        )
    prompt = "\n\n".join(
        llm.wrap_untrusted(f"kaynak_{index}", item["text"][:MAX_MATERIAL_CHARS])
        for index, item in enumerate(materials, start=1)
    )
    try:
        result = llm.generate_structured(
            user_id,
            "interview_company_summary",
            _SUMMARY_SYSTEM + llm.UNTRUSTED_NOTICE,
            prompt,
            CompanySummary,
        )
    except LLMDisabled as exc:
        raise DomainError("Yapay zekâ desteği kapalı ya da aylık bütçe doldu.", code="llm_disabled") from exc
    except LLMError as exc:
        raise DomainError("Özet üretilemedi. Biraz sonra yeniden deneyin.", code="llm_failed") from exc
    summary = {
        "text": result.summary.strip(),
        "points": [normalize_ws(point) for point in result.talking_points if normalize_ws(point)],
        # Kaynak listesi modelin beyanından değil, ona verilen girdilerden çıkarılır.
        "sources": [{"label": item["label"], "url": item["url"]} for item in materials],
        "generated_at": utcnow().isoformat(),
    }
    question_set.research = {**(question_set.research or {}), "summary": summary}
    db.session.commit()
    return summary

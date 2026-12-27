"""Ön yazı iş kuralları. İşlevler `user_id` alır, `current_user`'a bakmaz.

Ön yazı LLM olmadan da çalışır: taslak `generator` ile CV olgularından kurulur. LLM açıksa üretilen metin
doğrudan kaydedilmez; iddia denetiminden geçirilip `CoverLetter.proposal` içinde kullanıcının onayını bekler.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

from sqlalchemy import Select, func, select
from sqlalchemy.orm import selectinload

from app.core.enums import GeneratedBy, Language
from app.core.errors import DomainError
from app.core.tenancy import get_owned_or_404, get_visible_or_404, owned, visible
from app.core.text import fold, normalize_ws, truncate
from app.core.timeutil import format_dt, parse_iso, to_user_tz, utcnow
from app.extensions import db
from app.integrations.llm import LLMDisabled, LLMError
from app.integrations.llm import service as llm
from app.models.application import Application
from app.models.company import Company, CompanyNote
from app.models.cover_letter import CoverLetter
from app.models.job import JobPosting
from app.models.user import User
from app.modules.cover_letters import assist, bridge, claims, exports, redaction
from app.modules.cover_letters.assist import Action
from app.modules.cover_letters.facts import CvFacts, build_facts
from app.modules.cover_letters.generator import (
    DraftContext,
    Length,
    Tone,
    build_draft,
    matched_requirements,
    parse_language,
    parse_length,
    parse_tone,
)

MAX_TITLE = 200
MAX_BODY = 20_000
HISTORY_LIMIT = 10
#: Otomatik kayıt her tuş vuruşunda sürüm biriktirmesin: en çok bu aralıkta bir eski metin saklanır.
HISTORY_INTERVAL = timedelta(minutes=15)
BRIEF_LENGTH = 240
SNIPPET_MAX_LENGTH = 400
APPLICATION_CHOICE_LIMIT = 50
MAX_COVERAGE_ITEMS = 30

MODE_DRAFT = "draft"
MODE_BLANK = "blank"
MODE_TEMPLATE = "template"
MODES: tuple[str, ...] = (MODE_DRAFT, MODE_BLANK, MODE_TEMPLATE)

#: Şablonlarda kullanılabilen değişkenler: (ad, arayüz etiketi).
VARIABLES: tuple[tuple[str, str], ...] = (
    ("sirket", "Şirket adı"),
    ("pozisyon", "Pozisyon"),
    ("ad_soyad", "Adınız ve soyadınız"),
    ("tarih", "Bugünün tarihi"),
)
_VARIABLE_RE = re.compile(r"\{\{\s*([a-z_]+)\s*\}\}")
_LINE_BREAK_RE = re.compile("\r\n?|[\u2028\u2029]")
#: Sekme ve satır sonu dışındaki denetim karakterleri: DOCX (XML) dışa aktarımını bozar, anlamı da yoktur.
_CONTROL_RE = re.compile("[\x00-\x08\x0b-\x1f\x7f-\x9f]")
_SENTENCE_RE = re.compile(r"(?<=[.!?])\s+")

STARTER_TEMPLATE_TITLE = "Yeni şablon"
STARTER_TEMPLATE_BODY = (
    "Sayın Yetkili,\n\n"
    "{{sirket}} bünyesindeki {{pozisyon}} pozisyonuna başvurmak istiyorum.\n\n"
    "[Bu bölüme her başvuruda kullanabileceğiniz bir deneyiminizi yazın.]\n\n"
    "Özgeçmişim ektedir. Görüşme fırsatı verirseniz memnuniyet duyarım.\n\n"
    "Saygılarımla,\n{{ad_soyad}}"
)

HISTORY_SOURCES: dict[str, str] = {
    "edit": "Elle düzenleme",
    "draft": "Taslak yeniden oluşturuldu",
    "llm": "Yapay zekâ önerisi uygulandı",
    "restore": "Eski sürüme dönüldü",
    "redact": "Kişisel bilgiler temizlendi",
}


# --- Bağlantılar ------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Links:
    """Ön yazının bağlı olduğu ilan, başvuru ve şirket (hepsi isteğe bağlı)."""

    job: JobPosting | None = None
    application: Application | None = None
    company: Company | None = None

    @property
    def job_title(self) -> str:
        if self.job is not None:
            return self.job.title or ""
        return self.application.title if self.application is not None else ""

    @property
    def company_name(self) -> str:
        if self.company is not None:
            return self.company.name
        if self.application is not None and self.application.company_label:
            return self.application.company_label
        return (self.job.company_name or "") if self.job is not None else ""


def resolve_links(
    user_id: int, job_id: int | None = None, application_id: int | None = None, company_id: int | None = None
) -> Links:
    """İstekteki kimlikleri kayıtlara çevirir; başkasının kaydı 404 verir. Başvuru eksikleri tamamlar.

    404 yalnız İSTEKTE verilen kimlikler içindir. Başvurudan türeyen ilan artık görünmüyorsa (sahibi
    yayından kaldırmış ya da silmiş olabilir) ilan sessizce boş kalır; kullanıcı kendi başvurusu için
    ön yazı açabilmelidir (`letter_links` ile aynı kural).
    """
    application = get_owned_or_404(Application, application_id, user_id) if application_id else None
    if application is not None:
        company_id = company_id or application.company_id
    if job_id:
        job = get_visible_or_404(JobPosting, job_id, user_id)
    elif application is not None and application.job_id:
        job = _first(visible(JobPosting, user_id).where(JobPosting.id == application.job_id))
    else:
        job = None
    if job is not None and company_id is None and job.company_id is not None:
        owned_company = _first(owned(Company, user_id).where(Company.id == job.company_id))
        company_id = owned_company.id if owned_company is not None else None
    company = get_owned_or_404(Company, company_id, user_id) if company_id else None
    return Links(job=job, application=application, company=company)


def _first(stmt: Select[Any]) -> Any:
    return db.session.scalars(stmt.limit(1)).first()


def letter_links(user_id: int, letter: CoverLetter) -> Links:
    """Kayıtlı ön yazının bağlantıları. Silinmiş ya da artık görünmeyen kayıt sessizce boş kalır."""
    job = (
        _first(visible(JobPosting, user_id).where(JobPosting.id == letter.job_id)) if letter.job_id else None
    )
    application = (
        _first(owned(Application, user_id).where(Application.id == letter.application_id))
        if letter.application_id
        else None
    )
    company = (
        _first(owned(Company, user_id).where(Company.id == letter.company_id)) if letter.company_id else None
    )
    return Links(job=job, application=application, company=company)


def company_brief(user_id: int, company: Company | None) -> str:
    """Şirket kaydından kısa özet: açıklamanın ilk cümleleri, yoksa en yeni şirket notu."""
    if company is None:
        return ""
    source = normalize_ws(company.description)
    if not source:
        note = _first(
            owned(CompanyNote, user_id)
            .where(CompanyNote.company_id == company.id)
            .order_by(CompanyNote.created_at.desc(), CompanyNote.id.desc())
        )
        source = normalize_ws(note.body) if note is not None else ""
    brief = ""
    for sentence in _SENTENCE_RE.split(source):
        if brief and len(brief) + len(sentence) + 1 > BRIEF_LENGTH:
            break
        brief = f"{brief} {sentence}".strip()
    return truncate(brief, BRIEF_LENGTH)


def _requirements(links: Links) -> dict[str, Any]:
    return bridge.job_requirements(links.job) if links.job is not None else {"skills": [], "text": ""}


def draft_context(user_id: int, links: Links, facts: CvFacts | None = None) -> DraftContext:
    return DraftContext(
        facts=facts if facts is not None else build_facts(user_id),
        job_title=links.job_title,
        company_name=links.company_name,
        requirements=tuple(_requirements(links)["skills"]),
        company_brief=company_brief(user_id, links.company),
    )


# --- Değişkenler ------------------------------------------------------------------------------------


_MONTHS_EN = (
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)


def _today_text(timezone: str | None, language: Language) -> str:
    if language != Language.EN:
        return format_dt(utcnow(), timezone, "long")
    today = to_user_tz(utcnow(), timezone)
    return f"{today.day} {_MONTHS_EN[today.month - 1]} {today.year}"


def variable_values(
    user_id: int, links: Links, facts: CvFacts | None = None, language: Language = Language.TR
) -> dict[str, str]:
    facts = facts if facts is not None else build_facts(user_id)
    user = db.session.get(User, user_id)
    timezone = getattr(user, "timezone", None)
    return {
        "sirket": links.company_name,
        "pozisyon": links.job_title,
        "ad_soyad": facts.name or normalize_ws(getattr(user, "display_name", "") or ""),
        "tarih": _today_text(timezone, language),
    }


def render_variables(text: str | None, values: dict[str, str]) -> str:
    """`{{sirket}}` gibi değişkenleri doldurur; değeri bilinmeyen değişken metinde olduğu gibi kalır."""

    def swap(match: re.Match[str]) -> str:
        return values.get(match.group(1)) or match.group(0)

    return _VARIABLE_RE.sub(swap, text or "")


def unresolved_variables(text: str | None) -> list[str]:
    """Metinde kalan değişken adları (dışa aktarmadan önce kullanıcı uyarılır)."""
    names: list[str] = []
    for name in _VARIABLE_RE.findall(text or ""):
        if name not in names:
            names.append(name)
    return names


def resolved_body(user_id: int, letter: CoverLetter) -> str:
    """Dışa aktarılacak metin: ön yazıdaki değişkenler bağlı kayıtlara göre doldurulur."""
    if not unresolved_variables(letter.body):
        return letter.body
    values = variable_values(user_id, letter_links(user_id, letter), language=parse_language(letter.language))
    return render_variables(letter.body, values)


# --- Okuma ------------------------------------------------------------------------------------------


def list_query(
    user_id: int, q: str | None = None, *, templates: bool = False, language: str | None = None
) -> Select[tuple[CoverLetter]]:
    """Kullanıcının ön yazıları ya da şablonları (en son değişen başta); `q` başlıkta arar."""
    stmt = owned(CoverLetter, user_id).where(CoverLetter.is_template.is_(templates))
    for term in fold(q).split():
        stmt = stmt.where(CoverLetter.title_norm.contains(term, autoescape=True))
    if language in set(Language):
        stmt = stmt.where(CoverLetter.language == Language(language))
    return stmt.order_by(CoverLetter.updated_at.desc(), CoverLetter.id.desc())


def counts(user_id: int) -> dict[str, int]:
    rows = db.session.execute(
        select(CoverLetter.is_template, func.count())
        .where(CoverLetter.user_id == user_id)
        .group_by(CoverLetter.is_template)
    ).all()
    found = {bool(is_template): int(total) for is_template, total in rows}
    return {"letters": found.get(False, 0), "templates": found.get(True, 0)}


def get_letter(user_id: int, letter_id: int) -> CoverLetter:
    return get_owned_or_404(CoverLetter, letter_id, user_id)


def get_visible_letter(user_id: int, letter_id: int) -> CoverLetter:
    """Kendi ön yazısı ya da başkasının yayınladığı ön yazı; değilse 404."""
    return get_visible_or_404(CoverLetter, letter_id, user_id)


def template_choices(user_id: int) -> list[CoverLetter]:
    return list(db.session.scalars(list_query(user_id, templates=True).limit(APPLICATION_CHOICE_LIMIT)))


def application_choices(user_id: int, keep_id: int | None = None) -> list[Application]:
    """Ön yazının bağlanabileceği başvurular: arşivlenmemiş en yeni kayıtlar ve hâlen bağlı olan."""
    stmt = (
        owned(Application, user_id)
        .options(selectinload(Application.company))
        .where(Application.archived_at.is_(None))
        .order_by(Application.id.desc())
        .limit(APPLICATION_CHOICE_LIMIT)
    )
    rows = list(db.session.scalars(stmt))
    if keep_id and all(row.id != keep_id for row in rows):
        kept = _first(
            owned(Application, user_id)
            .options(selectinload(Application.company))
            .where(Application.id == keep_id)
        )
        if kept is not None:
            rows.append(kept)
    return rows


def application_counts(user_id: int, letter_ids: list[int]) -> dict[int, int]:
    """Listedeki ön yazıların her birine bağlı başvuru sayısı (silme onayında sayıyla söylenir)."""
    if not letter_ids:
        return {}
    rows = db.session.execute(
        select(Application.cover_letter_id, func.count())
        .where(Application.user_id == user_id, Application.cover_letter_id.in_(letter_ids))
        .group_by(Application.cover_letter_id)
    ).all()
    return {int(letter_id): int(total) for letter_id, total in rows}


def has_resume(user_id: int) -> bool:
    """Taslağın dayanacağı bir CV ya da kariyer profili var mı?"""
    return not build_facts(user_id).is_empty


def search_letters(user_id: int, query: str, limit: int) -> list[CoverLetter]:
    """Komut paleti araması: kullanıcının ön yazıları ve şablonları."""
    stmt = owned(CoverLetter, user_id)
    for term in fold(query).split():
        stmt = stmt.where(CoverLetter.title_norm.contains(term, autoescape=True))
    return list(db.session.scalars(stmt.order_by(CoverLetter.updated_at.desc()).limit(limit)))


def text_stats(body: str | None) -> dict[str, int]:
    text = body or ""
    return {"words": len(text.split()), "chars": len(text)}


# --- Yazma ------------------------------------------------------------------------------------------


def _clean_title(title: Any) -> str:
    cleaned = normalize_ws(_CONTROL_RE.sub("", str(title or "")))[:MAX_TITLE]
    if not cleaned:
        raise DomainError("Ön yazının başlığı boş olamaz.", code="cover_letter_title_empty")
    return cleaned


def _clean_body(body: Any) -> str:
    text = _CONTROL_RE.sub("", _LINE_BREAK_RE.sub("\n", str(body or ""))).strip()
    if len(text) > MAX_BODY:
        raise DomainError(
            f"Ön yazı en çok {MAX_BODY} karakter olabilir; şu an {len(text)} karakter.",
            code="cover_letter_too_long",
        )
    return text


def _default_title(links: Links, timezone: str | None) -> str:
    parts = [part for part in (links.job_title, links.company_name) if part]
    if parts:
        return " · ".join(parts)[:MAX_TITLE]
    return f"Ön yazı {format_dt(utcnow(), timezone, 'date')}"


def _remember(letter: CoverLetter, source: str, *, throttle: bool = False) -> None:
    """Değişmeden önceki metni sürüm geçmişine ekler (en çok `HISTORY_LIMIT` sürüm tutulur)."""
    previous = letter.body or ""
    history = list(letter.history or [])
    if not previous.strip() or (history and history[-1].get("body") == previous):
        return
    if throttle and history:
        last_at = parse_iso(str(history[-1].get("at") or ""))
        if last_at is not None and utcnow() - last_at < HISTORY_INTERVAL:
            return
    history.append({"at": utcnow().isoformat(timespec="seconds"), "body": previous, "source": source})
    letter.history = history[-HISTORY_LIMIT:]


def _template_body(
    user_id: int, template_id: int | None, links: Links, facts: CvFacts
) -> tuple[str, CoverLetter]:
    if not template_id:
        raise DomainError("Kullanılacak şablonu seçin.", code="cover_letter_template_missing")
    template = get_owned_or_404(CoverLetter, template_id, user_id)
    if not template.is_template:
        raise DomainError("Seçilen kayıt bir şablon değil.", code="cover_letter_not_template")
    values = variable_values(user_id, links, facts, parse_language(template.language))
    return render_variables(template.body, values), template


def default_language(user_id: int) -> Language:
    """Yeni ön yazının varsayılan dili (Ayarlar > belge dili)."""
    return bridge.document_language(user_id)


def create_letter(
    user_id: int,
    *,
    title: str | None = None,
    job_id: int | None = None,
    application_id: int | None = None,
    company_id: int | None = None,
    language: Any = None,
    tone: Any = Tone.FORMAL,
    length: Any = Length.MEDIUM,
    mode: str = MODE_DRAFT,
    template_id: int | None = None,
) -> CoverLetter:
    """Yeni ön yazı: CV'den kurulan taslak, kullanıcının şablonu ya da boş sayfa.

    Dil verilmezse kullanıcının Ayarlar'da seçtiği belge dili kullanılır.
    """
    if mode not in MODES:
        raise DomainError("Geçersiz başlangıç seçeneği.", code="cover_letter_mode")
    links = resolve_links(user_id, job_id, application_id, company_id)
    language = default_language(user_id) if language is None else parse_language(language)
    tone, length = parse_tone(tone), parse_length(length)
    body, generated_by = "", GeneratedBy.MANUAL
    if mode != MODE_BLANK:
        facts = build_facts(user_id)
        generated_by = GeneratedBy.TEMPLATE
        if mode == MODE_TEMPLATE:
            body, template = _template_body(user_id, template_id, links, facts)
            language, tone = template.language, parse_tone(template.tone or tone)
        else:
            body = build_draft(draft_context(user_id, links, facts), language, tone, length)
    user = db.session.get(User, user_id)
    letter = CoverLetter(
        user_id=user_id,
        title=_clean_title(title)
        if normalize_ws(title or "")
        else _default_title(links, getattr(user, "timezone", None)),
        job_id=links.job.id if links.job is not None else None,
        application_id=links.application.id if links.application is not None else None,
        company_id=links.company.id if links.company is not None else None,
        language=language,
        tone=tone.value,
        length=length.value,
        body=body,
        generated_by=generated_by,
    )
    db.session.add(letter)
    db.session.commit()
    _attach_if_free(user_id, letter, links.application)
    return letter


def _attach_if_free(user_id: int, letter: CoverLetter, application: Application | None) -> None:
    """Başvurunun sayfasından açılan ön yazı, başvurunun henüz ön yazısı yoksa onun belgesi olur.

    Başvuruda başka bir ön yazı varsa dokunulmaz; kullanıcı "Başvuruya ekle" ile kendisi değiştirir.
    """
    if application is None or application.cover_letter_id is not None:
        return
    try:
        bridge.attach_to_application(user_id, application.id, letter.id)
    except DomainError:
        db.session.rollback()


def is_attached(user_id: int, letter: CoverLetter) -> bool:
    """Ön yazı bağlı olduğu başvurunun belgesi mi?"""
    if letter.application_id is None:
        return False
    application = _first(owned(Application, user_id).where(Application.id == letter.application_id))
    return application is not None and application.cover_letter_id == letter.id


def create_template(user_id: int) -> CoverLetter:
    """Değişkenleri gösteren örnek metinle yeni bir şablon açar."""
    template = CoverLetter(
        user_id=user_id,
        title=STARTER_TEMPLATE_TITLE,
        body=STARTER_TEMPLATE_BODY,
        tone=Tone.FORMAL.value,
        length=Length.MEDIUM.value,
        is_template=True,
    )
    db.session.add(template)
    db.session.commit()
    return template


def update_letter(
    user_id: int,
    letter_id: int,
    *,
    title: Any,
    body: Any,
    language: Any = None,
    tone: Any = None,
    length: Any = None,
    autosave: bool = False,
) -> CoverLetter:
    """Başlığı ve metni kaydeder; metin değiştiyse önceki hali sürüm geçmişine girer."""
    letter = get_letter(user_id, letter_id)
    # Otomatik kayıtta başlık o an boşsa yazılan metin yine de kaybolmasın: eski başlık korunur.
    keep_title = autosave and not normalize_ws(str(title or ""))
    new_title, new_body = (letter.title if keep_title else _clean_title(title)), _clean_body(body)
    if new_body != letter.body:
        _remember(letter, "edit", throttle=autosave)
        letter.body = new_body
    letter.title = new_title
    if language is not None:
        letter.language = parse_language(language)
    if tone is not None:
        letter.tone = parse_tone(tone).value
    if length is not None:
        letter.length = parse_length(length).value
    db.session.commit()
    return letter


def regenerate_draft(user_id: int, letter_id: int, *, language: Any, tone: Any, length: Any) -> CoverLetter:
    """Taslağı seçilen dil, ton ve uzunlukla yeniden kurar; eski metin sürüm geçmişinde kalır."""
    letter = get_letter(user_id, letter_id)
    if letter.is_template:
        raise DomainError("Şablonlar için taslak oluşturulmaz.", code="cover_letter_is_template")
    language, tone, length = parse_language(language), parse_tone(tone), parse_length(length)
    body = build_draft(draft_context(user_id, letter_links(user_id, letter)), language, tone, length)
    _remember(letter, "draft")
    letter.body, letter.language, letter.tone, letter.length = body, language, tone.value, length.value
    letter.generated_by, letter.model = GeneratedBy.TEMPLATE, None
    db.session.commit()
    return letter


def _copy(
    source: CoverLetter, user_id: int, *, title: str, is_template: bool, keep_links: bool
) -> CoverLetter:
    copy = CoverLetter(
        user_id=user_id,
        title=title[:MAX_TITLE],
        language=source.language,
        tone=source.tone,
        length=source.length,
        body=source.body,
        generated_by=source.generated_by,
        model=source.model,
        is_template=is_template,
    )
    if keep_links:
        copy.job_id, copy.company_id = source.job_id, source.company_id
    db.session.add(copy)
    db.session.flush()
    return copy


def duplicate_letter(user_id: int, letter_id: int) -> CoverLetter:
    """Kopya özeldir; başvuru bağlantısı, sürüm geçmişi ve bekleyen öneri taşınmaz."""
    source = get_letter(user_id, letter_id)
    copy = _copy(
        source, user_id, title=f"{source.title} (kopya)", is_template=source.is_template, keep_links=True
    )
    db.session.commit()
    return copy


def save_as_template(user_id: int, letter_id: int) -> CoverLetter:
    """Ön yazının metninden şablon üretir; şirket ve pozisyon adları değişkene çevrilir."""
    source = get_letter(user_id, letter_id)
    links = letter_links(user_id, source)
    template = _copy(source, user_id, title=f"{source.title} (şablon)", is_template=True, keep_links=False)
    template.body = _generalise(source.body, links, build_facts(user_id))
    db.session.commit()
    return template


_SENTENCE_PARTS_RE = re.compile(r"((?<=[.!?])[ \t]+|\n+)")
_OWN_HISTORY_RE = re.compile(
    r"olarak\s+(?:çalış|görev|hizmet)|\b(?:worked|served|working|serving|work)\s+as\b", re.IGNORECASE
)


def _is_own_history(sentence: str, facts: CvFacts) -> bool:
    """Cümle kullanıcının geçmiş görevini mi anlatıyor? (CV'deki işveren ya da "olarak çalıştım" kalıbı)"""
    folded = fold(sentence)
    employers = (fold(item.employer) for item in facts.work if item.employer)
    return bool(_OWN_HISTORY_RE.search(sentence)) or any(name in folded for name in employers)


def _variable_for(text: str, name: str, value: str) -> str:
    return re.sub(re.escape(value), f"{{{{{name}}}}}", text, flags=re.IGNORECASE) if len(value) >= 3 else text


def _generalise(body: str, links: Links, facts: CvFacts) -> str:
    """Başvurulan şirket ve pozisyon adlarını değişkene çevirir.

    Kullanıcının geçmiş görevini anlatan cümlelerde pozisyon adına dokunulmaz: ilanın unvanı eski
    unvanıyla aynıysa "{{pozisyon}} olarak çalıştım" sonraki her başvuruda yanlış bir iddiaya dönüşürdü.
    """
    parts = _SENTENCE_PARTS_RE.split(body)
    for index in range(0, len(parts), 2):
        sentence = _variable_for(parts[index], "sirket", links.company_name)
        if not _is_own_history(sentence, facts):
            sentence = _variable_for(sentence, "pozisyon", links.job_title)
        parts[index] = sentence
    return "".join(parts)


def clone_letter(source: CoverLetter, user_id: int) -> CoverLetter:
    """Yayınlanmış ön yazının kopyası: yalnız metin ve biçim ayarları gelir. Commit etmez."""
    return _copy(source, user_id, title=source.title, is_template=source.is_template, keep_links=False)


def delete_counts(user_id: int, letter_id: int) -> dict[str, int]:
    """Silme onayında sayıyla söylenecekler: bu ön yazıya bağlı başvuru sayısı."""
    get_letter(user_id, letter_id)
    total = db.session.scalar(
        select(func.count())
        .select_from(Application)
        .where(Application.user_id == user_id, Application.cover_letter_id == letter_id)
    )
    return {"applications": int(total or 0)}


def delete_letter(user_id: int, letter_id: int) -> None:
    """Ön yazıyı siler. Başvurulardaki bağlantı boşalır; başvuru arşivindeki metin kopyası kalır."""
    db.session.delete(get_letter(user_id, letter_id))
    db.session.commit()


# --- Sürüm geçmişi ----------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Version:
    index: int
    at: Any
    source: str
    body: str

    @property
    def words(self) -> int:
        return len(self.body.split())


def versions(letter: CoverLetter) -> list[Version]:
    """Sürüm geçmişi, en yenisi başta."""
    rows = []
    for index, item in enumerate(letter.history or []):
        if isinstance(item, dict) and item.get("body"):
            rows.append(
                Version(
                    index=index,
                    at=parse_iso(str(item.get("at") or "")),
                    source=HISTORY_SOURCES.get(str(item.get("source")), "Değişiklik"),
                    body=str(item["body"]),
                )
            )
    return rows[::-1]


def restore_version(user_id: int, letter_id: int, index: int) -> CoverLetter:
    letter = get_letter(user_id, letter_id)
    history = list(letter.history or [])
    if not 0 <= index < len(history) or not isinstance(history[index], dict):
        raise DomainError("Bu sürüm artık yok.", code="cover_letter_version_missing", status_code=404)
    body = str(history[index].get("body") or "")
    _remember(letter, "restore")
    letter.body = body
    db.session.commit()
    return letter


# --- İlanla karşılaştırma ve iddia denetimi -----------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Review:
    """Yan panelin içeriği: ilanın aradıkları, yazının değindikleri ve CV'de karşılığı olmayan iddialar."""

    has_job: bool
    coverage: list[dict[str, str]] = field(default_factory=list)
    claims: list[claims.Claim] = field(default_factory=list)
    addressed: int = 0
    stats: dict[str, int] = field(default_factory=dict)
    variables: list[str] = field(default_factory=list)


def claim_context(user_id: int, links: Links, facts: CvFacts) -> tuple[str, ...]:
    """Yazıda anılması iddia sayılmayan metinler: şirket, pozisyon, şirket özeti, kullanıcının adı."""
    user = db.session.get(User, user_id)
    job_company = (links.job.company_name or "") if links.job is not None else ""
    values = (
        links.company_name,
        job_company,
        links.job_title,
        company_brief(user_id, links.company),
        facts.name,
        normalize_ws(getattr(user, "display_name", "") or ""),
    )
    return tuple(value for value in values if value)


def _coverage(body: str, requirements: list[str], facts: CvFacts) -> list[dict[str, str]]:
    folded = fold(body)
    items = []
    for name in requirements[:MAX_COVERAGE_ITEMS]:
        if fold(name) in folded:
            items.append({"kind": "match", "text": name, "detail": "Yazıda geçiyor"})
        elif facts.has_skill(name):
            items.append({"kind": "partial", "text": name, "detail": "CV'nizde var, yazıda geçmiyor"})
        else:
            items.append({"kind": "missing", "text": name, "detail": "CV'nizde yok"})
    return items


def review(user_id: int, letter: CoverLetter) -> Review:
    links = letter_links(user_id, letter)
    facts = build_facts(user_id)
    requirements = list(dict.fromkeys(_requirements(links)["skills"]))
    coverage = _coverage(letter.body, requirements, facts)
    found = (
        []
        if letter.is_template
        else claims.find_unsupported_claims(letter.body, facts, claim_context(user_id, links, facts), user_id)
    )
    return Review(
        has_job=links.job is not None,
        coverage=coverage,
        claims=found,
        addressed=sum(1 for item in coverage if item["kind"] == "match"),
        stats=text_stats(letter.body),
        variables=unresolved_variables(letter.body),
    )


def matched_skills(user_id: int, links: Links) -> list[str]:
    """İlanın aradıklarından CV'de karşılığı olanlar (yeni ön yazı sayfasındaki önizleme için)."""
    return matched_requirements(tuple(_requirements(links)["skills"]), build_facts(user_id))


# --- LLM önerisi ------------------------------------------------------------------------------------


def llm_enabled(user_id: int) -> bool:
    return llm.is_enabled(user_id)


def parse_action(value: Any) -> Action:
    if value not in set(Action):
        raise DomainError("Geçersiz işlem.", code="cover_letter_action")
    return Action(value)


def ensure_can_assist(user_id: int, letter_id: int, action: Action) -> CoverLetter:
    """Görev başlatılmadan önceki denetim: LLM açık mı, eylem bu ön yazıya uygulanabilir mi?"""
    letter = get_letter(user_id, letter_id)
    if letter.is_template:
        raise DomainError("Şablonlarda yapay zekâ yardımı kullanılmaz.", code="cover_letter_is_template")
    if not llm.is_enabled(user_id):
        raise DomainError(
            "Yapay zekâ yardımı kapalı. Ayarlardan bir dil modeli tanımlayabilir ya da taslağı elle "
            "düzenleyebilirsiniz.",
            code="llm_disabled",
        )
    if action in assist.EDIT_ACTIONS and not letter.body.strip():
        raise DomainError("Önce ön yazıya metin ekleyin.", code="cover_letter_empty")
    return letter


def _assist_input(user_id: int, letter: CoverLetter, links: Links, facts: CvFacts) -> assist.AssistInput:
    return assist.AssistInput(
        facts=facts,
        language=parse_language(letter.language),
        tone=parse_tone(letter.tone),
        length=parse_length(letter.length),
        job_title=links.job_title,
        company_name=links.company_name,
        job_text=str(_requirements(links)["text"]),
        company_brief=company_brief(user_id, links.company),
        current_body=letter.body,
    )


def run_assist(user_id: int, letter_id: int, action: Action) -> dict[str, Any]:
    """LLM'den öneri alır, iddia denetiminden geçirir ve onay bekleyen öneri olarak saklar.

    Ön yazının metni bu işlevde değişmez; kullanıcı öneriyi `apply_proposal` ile kabul eder.
    """
    letter = ensure_can_assist(user_id, letter_id, action)
    links = letter_links(user_id, letter)
    facts = build_facts(user_id)
    data = _assist_input(user_id, letter, links, facts)
    attempt = _attempts(letter).get(action.value, 0) + 1
    try:
        result = assist.run(user_id, action, data, attempt=attempt)
    except LLMDisabled:
        raise DomainError(
            "Yapay zekâ yardımı şu anda kullanılamıyor: ayar eksik ya da aylık bütçe dolmuş.",
            code="llm_disabled",
        ) from None
    except LLMError as exc:
        raise DomainError(str(exc) or "Yapay zekâ yanıt veremedi.", code="llm_error") from None
    attempts = {**_attempts(letter), action.value: attempt}
    if not result.text.strip():
        # Boş yanıt da önbelleğe girer; sayaç ilerlemezse sonraki istek aynı boş yanıtı geri alır.
        letter.proposal = {**(letter.proposal or {}), "attempts": attempts}
        db.session.commit()
        raise DomainError("Yapay zekâ boş bir metin döndürdü. Yeniden deneyin.", code="llm_empty")
    found = claims.find_unsupported_claims(result.text, facts, claim_context(user_id, links, facts), user_id)
    letter.proposal = {
        "body": result.text,
        "action": action.value,
        "model": result.model,
        "claims": [claim.to_dict() for claim in found],
        "created_at": utcnow().isoformat(timespec="seconds"),
        "job_text_truncated": data.job_text_truncated,
        "attempts": attempts,
    }
    db.session.commit()
    return dict(letter.proposal)


def _attempts(letter: CoverLetter) -> dict[str, int]:
    """Eylem başına istenen öneri sayısı; yinelenen istek önbellekteki aynı metni döndürmesin diye tutulur."""
    raw = (letter.proposal or {}).get("attempts")
    if not isinstance(raw, dict):
        return {}
    return {str(key): value for key, value in raw.items() if isinstance(value, int)}


def _cleared_proposal(letter: CoverLetter) -> dict[str, Any]:
    attempts = _attempts(letter)
    return {"attempts": attempts} if attempts else {}


def proposal_claims(letter: CoverLetter) -> list[claims.Claim]:
    rows = (letter.proposal or {}).get("claims") or []
    return [claims.Claim(str(row.get("kind")), str(row.get("text"))) for row in rows if isinstance(row, dict)]


def apply_proposal(user_id: int, letter_id: int) -> CoverLetter:
    """Kullanıcının incelediği öneriyi ön yazıya yazar; önceki metin sürüm geçmişine girer."""
    letter = get_letter(user_id, letter_id)
    proposal = dict(letter.proposal or {})
    body = str(proposal.get("body") or "")
    if not body.strip():
        raise DomainError("Bekleyen bir öneri yok.", code="cover_letter_no_proposal")
    _remember(letter, "llm")
    letter.body = _clean_body(body)
    letter.generated_by = GeneratedBy.LLM
    letter.model = str(proposal.get("model") or "")[:100] or None
    letter.proposal = _cleared_proposal(letter)
    db.session.commit()
    return letter


def discard_proposal(user_id: int, letter_id: int) -> CoverLetter:
    letter = get_letter(user_id, letter_id)
    letter.proposal = _cleared_proposal(letter)
    db.session.commit()
    return letter


# --- Yayınlama öncesi temizlik -------------------------------------------------------------------------


def _personal_info(user_id: int) -> redaction.PersonalInfo:
    facts = build_facts(user_id)
    user = db.session.get(User, user_id)
    display_name = normalize_ws(getattr(user, "display_name", "") or "")
    # Şehir ve bölge adı tek başına kişiyi tanıtmaz; yalnız açık adres ve posta kodu aranır.
    return redaction.PersonalInfo(names=(facts.name, display_name), address_parts=facts.address[:2])


def personal_details(user_id: int, letter: CoverLetter) -> redaction.RedactionResult:
    """Metinde ve başlıkta bulunan kişisel bilgilerin sayımı (hiçbir şey değiştirmez)."""
    info = _personal_info(user_id)
    result = redaction.redact(letter.body, info, parse_language(letter.language))
    title = redaction.redact(letter.title, info, parse_language(letter.language))
    for kind, count in title.counts.items():
        result.counts[kind] += count
    return result


def redact_letter(user_id: int, letter_id: int) -> redaction.RedactionResult:
    """Ad soyad, e-posta, telefon ve adresleri yer tutucuyla değiştirir; eski metin sürüm geçmişinde kalır."""
    letter = get_letter(user_id, letter_id)
    info = _personal_info(user_id)
    language = parse_language(letter.language)
    result = redaction.redact(letter.body, info, language)
    title = redaction.redact(letter.title, info, language)
    for kind, count in title.counts.items():
        result.counts[kind] += count
    if result.total:
        _remember(letter, "redact")
        letter.body = result.text
        letter.title = _clean_title(title.text)
        db.session.commit()
    return result


# --- Başvuruya bağlama --------------------------------------------------------------------------------


def attach_to_application(user_id: int, letter_id: int, application_id: int) -> CoverLetter:
    """Ön yazıyı başvurunun belgesi yapar (başvuru tablosuna başvurular modülünün servisi yazar)."""
    letter = get_letter(user_id, letter_id)
    if letter.is_template:
        raise DomainError(
            "Şablon başvuruya eklenemez; önce şablondan bir ön yazı oluşturun.",
            code="cover_letter_is_template",
        )
    application = get_owned_or_404(Application, application_id, user_id)
    bridge.attach_to_application(user_id, application.id, letter.id)
    letter.application_id = application.id
    letter.job_id = letter.job_id or application.job_id
    letter.company_id = letter.company_id or application.company_id
    db.session.commit()
    return letter


# --- Dışa aktarma -------------------------------------------------------------------------------------


def export_document(user_id: int, letter: CoverLetter) -> exports.LetterDocument:
    """Dışa aktarılacak belge: değişkenleri dolu metin, CV'deki ad ve iletişim bilgisi, CV'nin görünümü."""
    links = letter_links(user_id, letter)
    facts = build_facts(user_id)
    values = variable_values(user_id, links, facts, parse_language(letter.language))
    accent, fonts = bridge.cv_style(user_id)
    return exports.LetterDocument(
        title=letter.title,
        body=render_variables(letter.body, values),
        name=values["ad_soyad"],
        contacts=tuple(item for item in (facts.email, facts.phone) if item),
        date=values["tarih"],
        recipient=links.company_name,
        language=parse_language(letter.language).value,
        accent=accent,
        fonts=fonts,
    )


def export_letter(user_id: int, letter_id: int, fmt: str) -> tuple[bytes, str, str]:
    """`(içerik, dosya adı, içerik türü)`. Şablon da dışa aktarılabilir; değişkenleri olduğu gibi kalır."""
    if fmt not in exports.FORMATS:
        raise DomainError("Bu biçim desteklenmiyor.", code="cover_letter_format", status_code=404)
    letter = get_letter(user_id, letter_id)
    document = export_document(user_id, letter)
    return exports.render(document, fmt), exports.filename(letter.title, fmt), exports.FORMATS[fmt][1]


# --- Outreach için kişiselleştirme ----------------------------------------------------------------------

_SNIPPETS: dict[Language, tuple[str, str, str]] = {
    Language.TR: (
        "{company} bünyesinde öne çıkan {skills} başlıkları kendi birikimimle örtüştüğü için size yazıyorum.",
        "{company} bünyesindeki {title} pozisyonu deneyimimle örtüştüğü için size yazıyorum.",
        "{company} ekibine nasıl katkı sağlayabileceğimi paylaşmak için yazıyorum.",
    ),
    Language.EN: (
        "I am writing because the focus on {skills} at {company} matches my own background.",
        "I am writing because the {title} position at {company} matches my experience.",
        "I am writing to share how I could contribute to the team at {company}.",
    ),
}
_SNIPPET_SKILLS = 3


def _deterministic_snippet(company: Company, links: Links, facts: CvFacts, language: Language) -> str:
    with_skills, with_title, plain = _SNIPPETS[language]
    wanted = [str(item) for item in company.tech_stack or [] if item] + list(_requirements(links)["skills"])
    shared = matched_requirements(tuple(wanted), facts)[:_SNIPPET_SKILLS]
    if shared:
        return with_skills.format(company=company.name, skills=", ".join(shared))
    if links.job_title:
        return with_title.format(company=company.name, title=links.job_title)
    return plain.format(company=company.name)


def _usable_snippet(text: str, facts: CvFacts, context: tuple[str, ...], user_id: int) -> bool:
    if not text or "\n" in text or len(text) > SNIPPET_MAX_LENGTH:
        return False
    return not claims.find_unsupported_claims(text, facts, context, user_id)


def personalise_snippet(
    user_id: int, company_id: int, job_id: int | None = None, *, language: Language = Language.TR
) -> str:
    """Şirkete özel tek cümlelik e-posta girişi (outreach modülü için).

    LLM açıksa cümleyi o yazar; çıktı tek cümle değilse, CV'de olmayan bir iddia taşıyorsa ya da LLM
    kapalı/hatalıysa CV ile şirket kaydının kesişiminden kurulan sabit kalıplı cümleye düşülür.
    LLM çağrısı saniyeler sürebilir: istek içinde değil, görev içinde çağırın.
    """
    links = resolve_links(user_id, job_id=job_id, company_id=company_id)
    company = links.company
    if company is None:  # resolve_links şirket kimliği verildiğinde bunu zaten 404'e çevirir
        raise DomainError("Şirket bulunamadı.", code="company_missing", status_code=404)
    facts = build_facts(user_id)
    fallback = _deterministic_snippet(company, links, facts, language)
    if not llm.is_enabled(user_id):
        return fallback
    brief = company_brief(user_id, company)
    context = (company.name, brief, links.job_title, *(str(item) for item in company.tech_stack or []))
    try:
        text = assist.run_snippet(user_id, facts, company.name, brief, links.job_title, language).strip()
    except LLMError:
        return fallback
    return normalize_ws(text) if _usable_snippet(text, facts, context, user_id) else fallback

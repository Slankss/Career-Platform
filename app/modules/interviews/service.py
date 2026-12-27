"""Mülakat iş kuralları: soru setleri ve sorular. İşlevler `user_id` alır, `current_user`'a bakmaz.

Tekrar (Leitner) `practice.py`, STAR hikâyeleri `stories.py`, şirket araştırması `research.py`,
görüşme günü `day.py`, soru üretimi `generation.py` içindedir.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import Select, and_, case, func, or_, select
from sqlalchemy.orm import selectinload

from app.core import skills as skill_dictionary
from app.core.enums import QuestionCategory, status_meta
from app.core.errors import DomainError
from app.core.profile import get_career_profile
from app.core.search import fold_match
from app.core.tenancy import get_owned_or_404, get_visible_or_404, owned, visible
from app.core.text import fold, normalize_ws
from app.core.timeutil import day_bounds, utcnow
from app.extensions import db
from app.models.application import Application, Interview
from app.models.company import Company
from app.models.interview import Question, QuestionSet, StarStory
from app.models.job import JobPosting
from app.models.user import User
from app.modules.interviews import bank, bridge, checklist

#: Set boyutu: (alan bilgisi, davranışsal, şirket) soru sayıları.
SIZES: dict[str, tuple[int, int, int]] = {"short": (8, 4, 4), "medium": (12, 6, 6), "long": (18, 8, 8)}
LANGUAGES: tuple[str, ...] = ("tr", "en")
MAX_QUESTIONS = 300
MAX_TEXT = 1000
MAX_NOTES = 10000
#: Topluluk önizlemesinde tür başına gösterilen örnek soru sayısı.
PREVIEW_QUESTIONS = 5
#: Yapılmış görüşme bu kadar gün boyunca listede kalır: değerlendirme çoğu zaman sonuç gelince yazılır.
RECENT_DAYS = 30
#: Alan çıkarımında sayılmayan sözlük alanları (kendi soru havuzları yok).
_NON_POOL_DOMAINS = frozenset({"general", "languages", "certifications"})


@dataclass(frozen=True, slots=True)
class SetContext:
    """Setin bağlandığı kayıtlar (hepsi isteğe bağlı)."""

    application: Application | None = None
    job: JobPosting | None = None
    company: Company | None = None


@dataclass(frozen=True, slots=True)
class SetStats:
    total: int = 0
    due: int = 0
    new: int = 0
    mastered: int = 0


# --- Bağlam ve öneriler ----------------------------------------------------------------------------


def _owned_company(user_id: int, company_id: int | None) -> Company | None:
    if not company_id:
        return None
    return db.session.scalar(owned(Company, user_id).where(Company.id == company_id))


def resolve_context(
    user_id: int, application_id: int | None = None, job_id: int | None = None, company_id: int | None = None
) -> SetContext:
    """Verilen kimlikleri kullanıcının görebildiği kayıtlara çevirir; yabancı kimlik 404 verir.

    Başvuru verilmişse eksik ilan ve şirket ondan tamamlanır.
    """
    application = get_owned_or_404(Application, application_id, user_id) if application_id else None
    job = get_visible_or_404(JobPosting, job_id, user_id) if job_id else None
    company = get_owned_or_404(Company, company_id, user_id) if company_id else None
    if application is not None:
        # İlişki doğrudan okunmaz: ilan yayından kalktıysa bağlama (ve LLM istemine) girmez.
        if job is None and application.job_id:
            job = db.session.scalar(visible(JobPosting, user_id).where(JobPosting.id == application.job_id))
        company = company or _owned_company(user_id, application.company_id)
    if job is not None and company is None:
        company = _owned_company(user_id, job.company_id)
    return SetContext(application=application, job=job, company=company)


def context_of(user_id: int, question_set: QuestionSet) -> SetContext:
    """Var olan setin bağlamı. Kayıt silinmiş ya da artık görünmüyorsa o parça boş kalır."""
    application = (
        db.session.scalar(owned(Application, user_id).where(Application.id == question_set.application_id))
        if question_set.application_id
        else None
    )
    job = (
        db.session.scalar(visible(JobPosting, user_id).where(JobPosting.id == question_set.job_id))
        if question_set.job_id
        else None
    )
    return SetContext(application, job, _owned_company(user_id, question_set.company_id))


def suggest_title(context: SetContext) -> str:
    if context.application is not None:
        parts = [context.application.title, context.application.company_label]
    elif context.job is not None:
        parts = [context.job.title, context.job.company_name]
    elif context.company is not None:
        return f"{context.company.name} mülakat hazırlığı"[:200]
    else:
        return "Mülakat hazırlığı"
    return " · ".join(part for part in parts if part)[:200]


def job_skills(context: SetContext) -> list[str]:
    return list(bridge.job_requirements(context.job)["skills"]) if context.job is not None else []


def suggest_domains(user_id: int, context: SetContext) -> list[str]:
    """Soru havuzu olan alanlar: önce ilanın becerilerinden çıkanlar (sıklığa göre), sonra profildekiler."""
    counts: dict[str, int] = {}
    for name in job_skills(context):
        domain = skill_dictionary.domain_of(name)
        if domain and domain not in _NON_POOL_DOMAINS:
            counts[domain] = counts.get(domain, 0) + 1
    ranked = sorted(counts, key=lambda key: -counts[key])
    # Tek bir araç adı yüzünden ilgisiz alan eklenmesin: ikinci ve sonraki alanlar en az iki beceriyle girer.
    from_job = [domain for index, domain in enumerate(ranked) if index == 0 or counts[domain] >= 2]
    pools = set(bank.pool_domains())
    merged = [*from_job, *get_career_profile(user_id).domains]
    return [domain for domain in dict.fromkeys(merged) if domain in pools]


def _criteria(
    user_id: int,
    context: SetContext,
    domains: Sequence[str],
    language: str,
    size: str,
    exclude: Iterable[str],
) -> bank.Criteria:
    profile = get_career_profile(user_id)
    technical, behavioral, company = SIZES.get(size, SIZES["medium"])
    pools = set(bank.pool_domains())
    seniority = (context.job.seniority if context.job is not None else None) or profile.seniority
    return bank.Criteria(
        domains=tuple(domain for domain in dict.fromkeys(domains) if domain in pools),
        job_skills=tuple(job_skills(context)),
        profile_skills=tuple(profile.skills),
        seniority=str(seniority) if seniority else None,
        language=language,
        technical=technical,
        behavioral=behavioral,
        company=company,
        exclude=frozenset(fold(text) for text in exclude),
    )


# --- Setler ----------------------------------------------------------------------------------------


def _clean_title(title: str | None) -> str:
    clean = normalize_ws(title or "")[:200]
    if not clean:
        raise DomainError("Set adı boş olamaz.", code="set_title_empty")
    return clean


def _clean_language(language: str | None) -> str:
    return language if language in LANGUAGES else "tr"


def get_set(user_id: int, set_id: int) -> QuestionSet:
    return get_owned_or_404(QuestionSet, set_id, user_id)


def get_visible_set(user_id: int, set_id: int) -> QuestionSet:
    """Kendi seti ya da yayınlanmış set (salt okunur görünüm için)."""
    return get_visible_or_404(QuestionSet, set_id, user_id)


def text_search(columns: Sequence[Any], q: str | None) -> Any:
    """Türkçe duyarlı "içinde geçer" koşulu (`core.search.fold_match`): büyük/küçük harf ve aksan farkı
    gözetmez, kullanıcının yazdığı `%` ve `_` joker sayılmaz. Her sözcük sütunlardan birinde geçmelidir."""
    return and_(*(or_(*(fold_match(column, term) for column in columns)) for term in fold(q).split()))


def sets_query(user_id: int, q: str | None = None) -> Select[tuple[QuestionSet]]:
    stmt = owned(QuestionSet, user_id)
    if fold(q):
        stmt = stmt.where(text_search((QuestionSet.title, QuestionSet.description), q))
    return stmt.order_by(QuestionSet.updated_at.desc(), QuestionSet.id.desc())


def set_stats(user_id: int, set_ids: Iterable[int], tz: str | None = None) -> dict[int, SetStats]:
    """Set başına toplam, bugün tekrar edilecek, hiç çalışılmamış ve iyi bilinen soru sayıları (tek sorgu)."""
    ids = list(set_ids)
    if not ids:
        return {}
    _, day_end = day_bounds(tz=tz)
    due = case((Question.next_review_at < day_end, 1), else_=0)
    new = case((Question.next_review_at.is_(None), 1), else_=0)
    mastered = case((Question.box >= 4, 1), else_=0)
    rows = db.session.execute(
        select(Question.set_id, func.count(Question.id), func.sum(due), func.sum(new), func.sum(mastered))
        .where(Question.user_id == user_id, Question.set_id.in_(ids))
        .group_by(Question.set_id)
    )
    stats = {
        row[0]: SetStats(int(row[1]), int(row[2] or 0), int(row[3] or 0), int(row[4] or 0)) for row in rows
    }
    return {set_id: stats.get(set_id, SetStats()) for set_id in ids}


def create_set(
    user_id: int,
    *,
    title: str,
    description: str = "",
    language: str = "tr",
    application_id: int | None = None,
    job_id: int | None = None,
    company_id: int | None = None,
    domains: Sequence[str] = (),
    size: str = "medium",
    fill: bool = True,
) -> QuestionSet:
    """Seti oluşturur; `fill` açıksa soru bankasından ilana ve profile göre doldurur."""
    context = resolve_context(user_id, application_id, job_id, company_id)
    question_set = QuestionSet(
        user_id=user_id,
        title=_clean_title(title),
        description=(description or "").strip()[:MAX_NOTES],
        language=_clean_language(language),
        application_id=context.application.id if context.application else None,
        job_id=context.job.id if context.job else None,
        company_id=context.company.id if context.company else None,
        checklist=checklist.defaults(),
    )
    db.session.add(question_set)
    db.session.flush()
    if fill:
        criteria = _criteria(user_id, context, domains, question_set.language, size, ())
        _append_bank_questions(question_set, bank.select(criteria), start=0)
    db.session.commit()
    return question_set


def update_set(
    user_id: int, set_id: int, *, title: str, description: str = "", language: str = "tr"
) -> QuestionSet:
    question_set = get_set(user_id, set_id)
    question_set.title = _clean_title(title)
    question_set.description = (description or "").strip()[:MAX_NOTES]
    question_set.language = _clean_language(language)
    db.session.commit()
    return question_set


def delete_set(user_id: int, set_id: int) -> int:
    """Seti sorularıyla birlikte siler; silinen soru sayısını döner."""
    question_set = get_set(user_id, set_id)
    count = len(question_set.questions)
    db.session.delete(question_set)
    db.session.commit()
    return count


# --- Sorular ---------------------------------------------------------------------------------------


def _clean_category(category: Any) -> QuestionCategory:
    try:
        return QuestionCategory(str(category))
    except ValueError as exc:
        raise DomainError("Geçersiz soru türü.", code="question_category") from exc


def _clean_text(text: str | None) -> str:
    clean = normalize_ws(text or "")[:MAX_TEXT]
    if not clean:
        raise DomainError("Soru metni boş olamaz.", code="question_text_empty")
    return clean


def _story_id(user_id: int, story_id: int | None) -> int | None:
    """Bağlanacak hikâye kullanıcının kendi hikâyesi olmalıdır; yabancı kimlik 404 verir."""
    return get_owned_or_404(StarStory, story_id, user_id).id if story_id else None


def _next_position(set_id: int) -> int:
    highest = db.session.scalar(select(func.max(Question.position)).where(Question.set_id == set_id))
    return int(highest or 0) + 1


def _question_count(set_id: int) -> int:
    return int(db.session.scalar(select(func.count(Question.id)).where(Question.set_id == set_id)) or 0)


def _check_room(set_id: int, adding: int = 1) -> None:
    if _question_count(set_id) + adding > MAX_QUESTIONS:
        raise DomainError(f"Bir sette en çok {MAX_QUESTIONS} soru olabilir.", code="set_full")


def get_question(user_id: int, question_id: int) -> Question:
    return get_owned_or_404(Question, question_id, user_id)


def questions_query(question_set: QuestionSet, category: str | None = None) -> Select[tuple[Question]]:
    stmt = select(Question).where(Question.set_id == question_set.id).options(selectinload(Question.story))
    if category in set(QuestionCategory):
        stmt = stmt.where(Question.category == category)
    return stmt.order_by(Question.position, Question.id)


def category_counts(question_set: QuestionSet) -> dict[str, int]:
    rows = db.session.execute(
        select(Question.category, func.count(Question.id))
        .where(Question.set_id == question_set.id)
        .group_by(Question.category)
    )
    return {str(category): int(count) for category, count in rows}


def add_question(
    user_id: int,
    set_id: int,
    *,
    text: str,
    category: Any = QuestionCategory.TECHNICAL,
    hint: str = "",
    answer_notes: str = "",
    story_id: int | None = None,
    topic: str = "",
    source: str = "manual",
    estimated: bool = False,
) -> Question:
    question_set = get_set(user_id, set_id)
    _check_room(question_set.id)
    question = Question(
        user_id=user_id,
        set_id=question_set.id,
        text=_clean_text(text),
        category=_clean_category(category),
        hint=(hint or "").strip()[:MAX_NOTES],
        answer_notes=(answer_notes or "").strip()[:MAX_NOTES],
        story_id=_story_id(user_id, story_id),
        topic=normalize_ws(topic or "")[:120],
        source=source,
        estimated=estimated,
        position=_next_position(question_set.id),
    )
    db.session.add(question)
    db.session.commit()
    return question


def update_question(
    user_id: int,
    question_id: int,
    *,
    text: str,
    category: Any,
    hint: str = "",
    answer_notes: str = "",
    story_id: int | None = None,
    topic: str = "",
) -> Question:
    question = get_question(user_id, question_id)
    question.text = _clean_text(text)
    question.category = _clean_category(category)
    question.hint = (hint or "").strip()[:MAX_NOTES]
    question.answer_notes = (answer_notes or "").strip()[:MAX_NOTES]
    question.story_id = _story_id(user_id, story_id)
    question.topic = normalize_ws(topic or "")[:120]
    db.session.commit()
    return question


def delete_question(user_id: int, question_id: int) -> int:
    """Soruyu siler ve setinin kimliğini döner."""
    question = get_question(user_id, question_id)
    set_id = question.set_id
    db.session.delete(question)
    db.session.commit()
    return set_id


def _renumber(questions: Sequence[Question]) -> None:
    for position, question in enumerate(questions, start=1):
        question.position = position


def _ordered(set_id: int) -> list[Question]:
    return list(
        db.session.scalars(
            select(Question).where(Question.set_id == set_id).order_by(Question.position, Question.id)
        )
    )


def move_question(user_id: int, question_id: int, direction: str) -> Question:
    """Soruyu bir sıra yukarı ya da aşağı taşır (sürüklemenin klavye karşılığı)."""
    if direction not in ("up", "down"):
        raise DomainError("Geçersiz yön.", code="move_direction")
    question = get_question(user_id, question_id)
    ordered = _ordered(question.set_id)
    index = ordered.index(question)
    target = index - 1 if direction == "up" else index + 1
    if 0 <= target < len(ordered):
        ordered[index], ordered[target] = ordered[target], ordered[index]
    _renumber(ordered)
    db.session.commit()
    return question


def reorder(user_id: int, set_id: int, ordered_ids: Iterable[Any]) -> int:
    """Verilen kimlik sırasını uygular; listede olmayan sorular yerinde kalır.

    Kısmi liste (süzülmüş ya da sayfalanmış görünüm) yalnız kendi sorularının bulunduğu sıraları yeniden
    dağıtır; öbür soruları başa ya da sona itmez.
    """
    question_set = get_set(user_id, set_id)
    current = _ordered(question_set.id)
    by_id = {question.id: question for question in current}
    wanted: dict[int, Question] = {}
    for raw in ordered_ids:
        question = by_id.get(int(raw)) if str(raw).isdigit() else None
        if question is None:
            raise DomainError("Sıralama bu sete ait olmayan bir soru içeriyor.", code="reorder_foreign")
        wanted.setdefault(question.id, question)
    queue = iter(wanted.values())
    _renumber([next(queue) if question.id in wanted else question for question in current])
    db.session.commit()
    return len(wanted)


# --- Soru bankasından ekleme -----------------------------------------------------------------------


def _append_bank_questions(question_set: QuestionSet, picked: Sequence[bank.BankQuestion], start: int) -> int:
    for offset, item in enumerate(picked, start=1):
        db.session.add(
            Question(
                user_id=question_set.user_id,
                set_id=question_set.id,
                text=item.text(question_set.language),
                category=item.category,
                hint=item.hint,
                topic=item.section_label,
                source="bank",
                # Banka soruları gerçek bir görüşmeden alınmadı; arayüzde "tahmini" olarak işaretlenir.
                estimated=True,
                position=start + offset,
            )
        )
    return len(picked)


def existing_texts(set_id: int) -> set[str]:
    return {fold(text) for text in db.session.scalars(select(Question.text).where(Question.set_id == set_id))}


def add_from_bank(user_id: int, set_id: int, uids: Iterable[str]) -> int:
    """Bankadan seçilen soruları sete ekler; sette zaten olanlar atlanır. Eklenen sayıyı döner."""
    question_set = get_set(user_id, set_id)
    existing = existing_texts(question_set.id)
    picked: list[bank.BankQuestion] = []
    for uid in dict.fromkeys(uids):
        item = bank.question_by_uid(str(uid))
        if item is not None and fold(item.text(question_set.language)) not in existing:
            picked.append(item)
    if not picked:
        return 0
    _check_room(question_set.id, len(picked))
    added = _append_bank_questions(question_set, picked, start=_next_position(question_set.id) - 1)
    db.session.commit()
    return added


def fill_from_bank(user_id: int, set_id: int, domains: Sequence[str] = (), size: str = "short") -> int:
    """Sete, içinde olmayan sorulardan bir tur daha ekler (ilan ve profile göre seçilir)."""
    question_set = get_set(user_id, set_id)
    context = context_of(user_id, question_set)
    chosen = list(domains) or suggest_domains(user_id, context)
    criteria = _criteria(
        user_id, context, chosen, question_set.language, size, existing_texts(question_set.id)
    )
    picked = bank.select(criteria)
    if not picked:
        return 0
    _check_room(question_set.id, len(picked))
    added = _append_bank_questions(question_set, picked, start=_next_position(question_set.id) - 1)
    db.session.commit()
    return added


# --- Yayınlama -------------------------------------------------------------------------------------


def clone_set(source: QuestionSet, user_id: int) -> QuestionSet:
    """Yayınlanmış setin kopyası: sorular ve yanıt iskeletleri taşınır.

    Sahibinin yanıt notları, hikâye bağlantıları, tekrar durumu, hazırlık listesi, şirket araştırması ve
    başvuru/ilan/şirket bağlantıları taşınmaz. Commit etmez.
    """
    copy = QuestionSet(
        user_id=user_id,
        title=source.title,
        description=source.description,
        language=source.language,
        checklist=checklist.defaults(),
    )
    db.session.add(copy)
    db.session.flush()
    for position, question in enumerate(source.questions, start=1):
        db.session.add(
            Question(
                user_id=user_id,
                set_id=copy.id,
                text=question.text,
                category=question.category,
                hint=question.hint,
                topic=question.topic,
                source=question.source,
                estimated=question.estimated,
                position=position,
            )
        )
    db.session.flush()
    return copy


def set_summary(question_set: QuestionSet) -> str:
    """Topluluk listesindeki kısa özet: soru sayısı ve dil (kişisel not içermez)."""
    count = _question_count(question_set.id)
    language = "İngilizce" if question_set.language == "en" else "Türkçe"
    return f"{count} soru · {language}"


def set_preview(question_set: QuestionSet) -> list[tuple[str, str]]:
    """Topluluk önizlemesi: kopyalamadan önce görülecek, paylaşılması güvenli alanlar (düz metin).

    Yalnız kopyaya da taşınan içerik verilir: açıklama, dil, tür başına soru sayısı ve örnek sorular.
    Sahibinin yanıt notları, hikâye bağlantıları, tekrar durumu, hazırlık listesi, şirket araştırması ve
    setin bağlı olduğu başvuru/ilan/şirket önizlemeye girmez.
    """
    counts = category_counts(question_set)
    fields: list[tuple[str, str]] = [
        ("Açıklama", question_set.description or ""),
        ("Dil", "İngilizce" if question_set.language == "en" else "Türkçe"),
    ]
    for category in QuestionCategory:
        total = counts.get(category.value, 0)
        if not total:
            continue
        rows = db.session.scalars(questions_query(question_set, category.value).limit(PREVIEW_QUESTIONS))
        lines = [f"- {question.text}" for question in rows]
        if total > len(lines):
            lines.append(f"… ve {total - len(lines)} soru daha")
        label = status_meta("question_category", category).label
        fields.append((f"{label} ({total} soru)", "\n".join(lines)))
    return fields


# --- Görüşmeler, özet, arama -----------------------------------------------------------------------


def interviews_window(user_id: int, now: datetime | None = None) -> tuple[list[Interview], list[Interview]]:
    """(yaklaşan görüşmeler, son `RECENT_DAYS` günde yapılmış görüşmeler); başvurularıyla yüklenir."""
    moment = now or utcnow()
    base = owned(Interview, user_id).options(
        selectinload(Interview.application).selectinload(Application.company)
    )
    upcoming = base.where(Interview.scheduled_at >= moment).order_by(Interview.scheduled_at).limit(5)
    recent = (
        base.where(
            Interview.scheduled_at < moment, Interview.scheduled_at >= moment - timedelta(days=RECENT_DAYS)
        )
        .order_by(Interview.scheduled_at.desc())
        .limit(5)
    )
    return list(db.session.scalars(upcoming)), list(db.session.scalars(recent))


def _timezone(user_id: int, tz: str | None) -> str | None:
    if tz:
        return tz
    user = db.session.get(User, user_id)
    return user.timezone if user is not None else None


def summary(user_id: int, tz: str | None = None) -> dict[str, Any]:
    """Pano özeti: bugün tekrar edilecek ve hiç çalışılmamış soru, set sayısı, seri, sıradaki görüşme."""
    from app.modules.interviews import practice

    zone = _timezone(user_id, tz)
    stats = practice.stats(user_id, zone)
    upcoming, _recent = interviews_window(user_id)
    following = upcoming[0] if upcoming else None
    return {
        "due_reviews": stats.due,
        "new_questions": stats.new,
        "sets": int(
            db.session.scalar(select(func.count(QuestionSet.id)).where(QuestionSet.user_id == user_id)) or 0
        ),
        "streak": stats.streak,
        "next_interview": None
        if following is None
        else {
            "id": following.id,
            "application_id": following.application_id,
            "scheduled_at": following.scheduled_at,
            "kind": str(following.kind),
            "title": following.application.title,
            "company": following.application.company_label,
        },
    }


def search(user_id: int, query: str, limit: int) -> list[tuple[str, int, str]]:
    """Palet araması: ("set" | "story", kimlik, başlık) üçlüleri."""
    if not fold(query) or limit <= 0:
        return []
    sets = (
        owned(QuestionSet, user_id)
        .where(text_search((QuestionSet.title,), query))
        .order_by(QuestionSet.updated_at.desc(), QuestionSet.id.desc())
        .limit(limit)
    )
    found = [("set", row.id, row.title) for row in db.session.scalars(sets)]
    if len(found) < limit:
        story_rows = (
            owned(StarStory, user_id)
            .where(text_search((StarStory.title,), query))
            .order_by(StarStory.updated_at.desc(), StarStory.id.desc())
            .limit(limit - len(found))
        )
        found.extend(("story", story.id, story.title) for story in db.session.scalars(story_rows))
    return found

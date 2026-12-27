"""LLM ile ilana özel soru üretimi (isteğe bağlı; modül LLM olmadan soru bankasıyla çalışır).

İlan metni güvenilmez veridir: etiketli blokta verilir, çıktı şemayla doğrulanır ve düz metin olarak
saklanır. Üretilen sorular "tahmini" işaretlenir, kaynağı "llm" olarak yazılır.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from app.core import skills as skill_dictionary
from app.core.enums import STATUS_META
from app.core.errors import DomainError
from app.core.profile import get_career_profile
from app.core.text import fold, normalize_ws
from app.extensions import db
from app.integrations.llm import service as llm
from app.integrations.llm.base import LLMDisabled, LLMError
from app.models.interview import Question, QuestionSet
from app.modules.interviews import bridge, service

DEFAULT_COUNT = 10
MAX_COUNT = 20
MAX_JOB_CHARS = 6000
MAX_OUTLINE = 1500


class GeneratedQuestion(BaseModel):
    text: str = Field(min_length=5, max_length=600)
    category: Literal["technical", "behavioral", "company"] = "technical"
    #: Örnek yanıtın ana hatları (madde madde); adayın kendi yanıtı değildir.
    outline: str = Field(default="", max_length=4000)


class GeneratedSet(BaseModel):
    questions: list[GeneratedQuestion] = Field(default_factory=list, max_length=40)


def is_available(user_id: int) -> bool:
    return llm.is_enabled(user_id)


def _system(language: str) -> str:
    tongue = "İngilizce" if language == "en" else "Türkçe"
    return (
        "Bir iş görüşmesine hazırlanan adaya soru hazırlıyorsun. Verilen ilana ve adayın alanına özgü, "
        "gerçek görüşmelerde sorulabilecek sorular yaz; her soru için yanıtın ana hatlarını 2-4 kısa madde "
        "olarak ver. Şirket hakkında bilgi uydurma; ilanda yazmayan bir şeyi olgu gibi sunma. "
        f"Soruları ve ana hatları {tongue} yaz. category alanı: technical (alan bilgisi), behavioral "
        "(davranışsal), company (şirket ve motivasyon). " + llm.UNTRUSTED_NOTICE
    )


def _seniority_label(seniority: object) -> str:
    key = ("seniority", str(seniority or ""))
    return STATUS_META[key].label if key in STATUS_META else "belirtilmedi"


def _prompt(user_id: int, question_set: QuestionSet, count: int, existing: list[str]) -> str:
    context = service.context_of(user_id, question_set)
    profile = get_career_profile(user_id)
    domains = ", ".join(skill_dictionary.domain_label(key) for key in profile.domains) or "belirtilmedi"
    seniority = (context.job.seniority if context.job is not None else None) or profile.seniority
    lines = [
        f"{count} soru üret.",
        f"Adayın alanı: {domains}. Kıdem: {_seniority_label(seniority)}.",
    ]
    if context.job is not None:
        requirements = bridge.job_requirements(context.job)
        lines.append(llm.wrap_untrusted("ilan", str(requirements["text"])[:MAX_JOB_CHARS]))
    else:
        # Başlık da güvenilmez veridir: kopyalanan sette başka bir kullanıcının yazdığı metindir.
        lines.append("İlan metni yok. Hazırlık başlığı aşağıdadır:")
        lines.append(llm.wrap_untrusted("hazirlik_basligi", question_set.title))
    if existing:
        lines.append("Şu sorular zaten var, yineleme:")
        lines.append(llm.wrap_untrusted("mevcut_sorular", "\n".join(existing[:60])))
    return "\n\n".join(lines)


def generate_questions(user_id: int, set_id: int, count: int = DEFAULT_COUNT) -> int:
    """İlana özel sorular üretip sete ekler; eklenen soru sayısını döner."""
    question_set = service.get_set(user_id, set_id)
    wanted = max(1, min(int(count), MAX_COUNT))
    existing = [question.text for question in question_set.questions]
    try:
        result = llm.generate_structured(
            user_id,
            "interview_questions",
            _system(question_set.language),
            _prompt(user_id, question_set, wanted, existing),
            GeneratedSet,
            smart=True,
            max_tokens=3000,
        )
    except LLMDisabled as exc:
        raise DomainError("Yapay zekâ desteği kapalı ya da aylık bütçe doldu.", code="llm_disabled") from exc
    except LLMError as exc:
        raise DomainError("Sorular üretilemedi. Biraz sonra yeniden deneyin.", code="llm_failed") from exc
    return _store(question_set, result.questions[:wanted], existing)


def _store(question_set: QuestionSet, generated: list[GeneratedQuestion], existing: list[str]) -> int:
    seen = {fold(text) for text in existing}
    room = service.MAX_QUESTIONS - len(existing)
    position = max((question.position for question in question_set.questions), default=0)
    added = 0
    for item in generated:
        text = normalize_ws(item.text)[: service.MAX_TEXT]
        if not text or fold(text) in seen or added >= room:
            continue
        seen.add(fold(text))
        added += 1
        db.session.add(
            Question(
                user_id=question_set.user_id,
                set_id=question_set.id,
                text=text,
                category=item.category,
                hint=item.outline.strip()[:MAX_OUTLINE],
                source="llm",
                estimated=True,
                position=position + added,
            )
        )
    db.session.commit()
    return added

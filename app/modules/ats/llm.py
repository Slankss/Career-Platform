"""İsteğe bağlı yapay zekâ yorumu: eksik analizi ve madde yeniden yazım önerileri.

Model çıktısına güvenilmez. Her öneri CV ile karşılaştırılır: yeniden yazılacak özgün madde CV'de
harfiyen bulunmalı, öneri CV'de olmayan bir sayı ya da beceri eklememelidir. Doğrulanamayan öneri
kullanıcıya gösterilmez; kaç önerinin elendiği söylenir. İlan metni dış kaynaktır ve istemde
`wrap_untrusted` ile veri olarak sarılır.
"""

from __future__ import annotations

import re
from typing import Any

from pydantic import BaseModel, Field

from app.core import skills as skill_dictionary
from app.core.text import fold, normalize_ws
from app.integrations.llm import service as llm

FEATURE = "ats_analysis"
TEXT_LIMIT = 16_000
MAX_GAPS = 8
MAX_REWRITES = 6
_NUMBER_RE = re.compile(r"\d+(?:[.,]\d+)?")
_LINK_RE = re.compile(r"https?://|www\.|\S@\S+\.\S", re.IGNORECASE)
_APOSTROPHE_RE = re.compile(r"['’]")
_PUNCTUATION = ".,;:!?()[]{}«»\"'“”‘’…-–—/"
_SENTENCE_END = (".", "!", "?", ":", "…")

SYSTEM = (
    "Bir kariyer danışmanısın. Sana bir iş ilanı ve bir özgeçmiş verilecek. Görevin: (1) ilanın açıkça "
    "istediği ama özgeçmişte karşılığı olmayan gereksinimleri listelemek, (2) özgeçmişteki var olan "
    "maddeleri ilanın diline yaklaştıracak yeniden yazım önerileri vermek.\n"
    "Kurallar: Özgeçmişte olmayan hiçbir deneyim, beceri, sertifika, kurum ya da sayı uydurma. "
    "Yeniden yazım önerisinde `original` alanına özgeçmişteki maddeyi harfi harfine kopyala; "
    "`suggestion` yalnızca o maddedeki bilgiyi kullansın. Bir gereksinimi karşılamak için kişinin "
    "yapmadığı bir şeyi yazmasını önerme; bunun yerine eksik olarak bildir. Türkçe yaz; özgeçmiş "
    "İngilizceyse önerileri İngilizce yaz.\n" + llm.UNTRUSTED_NOTICE
)


class Gap(BaseModel):
    requirement: str = Field(default="", max_length=200)
    comment: str = Field(default="", max_length=500)


class Rewrite(BaseModel):
    original: str = Field(default="", max_length=600)
    suggestion: str = Field(default="", max_length=600)
    reason: str = Field(default="", max_length=300)


class Analysis(BaseModel):
    gaps: list[Gap] = Field(default_factory=list)
    rewrites: list[Rewrite] = Field(default_factory=list)


def _flat(text: str) -> str:
    return normalize_ws(fold(text))


def _numbers(text: str) -> set[str]:
    return {match.group().replace(",", ".") for match in _NUMBER_RE.finditer(text)}


def novel_names(suggestion: str, cv_text: str) -> list[str]:
    """Öneride geçip CV'de geçmeyen özel ad adayları.

    Beceri sözlüğü her mesleğin aracını, kurumunu ya da belgesini bilmez; sözlük dışı bir adın
    eklenmesi de uydurma deneyimdir. Aday: cümle ortasında büyük harfle başlayan, tümü büyük harfli ya da
    harf ve rakamı birlikte içeren sözcük. Cümle başındaki büyük harf ad sayılmaz.
    """
    known = _flat(cv_text)
    found: list[str] = []
    sentence_start = True
    for token in suggestion.split():
        word = token.strip(_PUNCTUATION)
        starts, sentence_start = sentence_start, token.endswith(_SENTENCE_END)
        letters = [ch for ch in word if ch.isalpha()]
        if not letters:
            continue
        mixed = any(ch.isdigit() for ch in word)
        all_caps = len(letters) >= 2 and all(ch.isupper() for ch in letters)
        capital = word[0].isupper() and not starts
        if not (mixed or all_caps or capital):
            continue
        # Türkçe ek kesme işaretiyle ayrılır: «Excel'de» için aranan «Excel»dir.
        stem = _APOSTROPHE_RE.split(word)[0]
        if _flat(stem) not in known and word not in found:
            found.append(word)
    return found


def safe_note(text: str) -> str:
    """Modelin serbest metni (yorum, gerekçe): bağlantı ya da e-posta içeriyorsa gösterilmez.

    Bu alanlar CV'ye karşı doğrulanamaz; ilandaki gizli bir talimatın kullanıcıyı başka bir adrese
    yönlendirmesinin tek yolu burasıdır.
    """
    note = normalize_ws(text)
    return "" if _LINK_RE.search(note) else note


def verify_rewrite(
    rewrite: Rewrite, cv_text: str, cv_skills: set[str], user_id: int | None = None
) -> str | None:
    """Öneri CV'ye sadıksa None, değilse elenme nedeni."""
    original = normalize_ws(rewrite.original)
    suggestion = normalize_ws(rewrite.suggestion)
    if not original or not suggestion:
        return "boş öneri"
    if _flat(original) not in _flat(cv_text):
        return "özgün madde CV'de yok"
    if _flat(original) == _flat(suggestion):
        return "öneri özgün maddeyle aynı"
    if _numbers(suggestion) - _numbers(cv_text):
        return "CV'de olmayan sayı eklenmiş"
    names = novel_names(suggestion, cv_text)
    if names:
        return "CV'de olmayan özel ad eklenmiş: " + ", ".join(names[:5])
    added = set(skill_dictionary.skill_names(suggestion, user_id)) - cv_skills
    if added:
        return "CV'de olmayan beceri eklenmiş: " + ", ".join(sorted(added))
    return None


def verify_gap(gap: Gap, job_text: str, cv_skills: set[str], user_id: int | None = None) -> str | None:
    """Eksik, ilanda gerçekten geçiyor ve CV'de bulunmuyorsa None."""
    requirement = normalize_ws(gap.requirement)
    if not requirement:
        return "boş gereksinim"
    names = set(skill_dictionary.skill_names(requirement, user_id))
    job_names = set(skill_dictionary.skill_names(job_text, user_id))
    in_job = _flat(requirement) in _flat(job_text) or bool(names and names <= job_names)
    if not in_job:
        return "gereksinim ilanda yok"
    if names and names <= cv_skills:
        return "gereksinim CV'de zaten var"
    return None


def analyze(user_id: int, job_text: str, cv_text: str) -> dict[str, Any]:
    """Modelden eksik ve yeniden yazım önerisi ister, doğrular ve yalnız doğrulananları döndürür.

    LLM kapalıysa `LLMDisabled`, bütçe dolduysa `LLMBudgetExceeded` yükselir (çağıran çevirir).
    """
    prompt = (
        "İş ilanı:\n"
        + llm.wrap_untrusted("ilan", job_text[:TEXT_LIMIT])
        + "\n\nÖzgeçmiş:\n"
        + llm.wrap_untrusted("ozgecmis", cv_text[:TEXT_LIMIT])
        + f"\n\nEn çok {MAX_GAPS} eksik ve en çok {MAX_REWRITES} yeniden yazım önerisi ver."
    )
    result = llm.generate_structured(user_id, FEATURE, SYSTEM, prompt, Analysis, smart=True, max_tokens=2500)
    cv_skills = set(skill_dictionary.skill_names(cv_text, user_id))

    gaps: list[dict[str, str]] = []
    rewrites: list[dict[str, str]] = []
    dropped: list[str] = []
    for gap in result.gaps[:MAX_GAPS]:
        problem = verify_gap(gap, job_text, cv_skills, user_id)
        if problem:
            dropped.append(problem)
        else:
            gaps.append({"requirement": normalize_ws(gap.requirement), "comment": safe_note(gap.comment)})
    for rewrite in result.rewrites[:MAX_REWRITES]:
        problem = verify_rewrite(rewrite, cv_text, cv_skills, user_id)
        if problem:
            dropped.append(problem)
        else:
            rewrites.append(
                {
                    "original": normalize_ws(rewrite.original),
                    "suggestion": normalize_ws(rewrite.suggestion),
                    "reason": safe_note(rewrite.reason),
                }
            )
    return {
        "gaps": gaps,
        "rewrites": rewrites,
        "dropped": len(dropped),
        "dropped_reasons": sorted(set(dropped)),
    }

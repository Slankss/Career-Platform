"""LLM'siz ön yazı taslağı: CV olgularından, ilanın aradıklarından ve şirket özetinden kurulur.

Kural: taslağa yalnız `CvFacts` içindeki bilgiler yazılır; hiçbir deneyim, sayı ya da unvan uydurulmaz.
Değişkenlere Türkçe ek getirilmez (ünlü uyumu bozulmasın diye iki nokta ve "bünyesinde" gibi ek almayan
kalıplar kullanılır). Metinler her meslek için geçerlidir.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from app.core.enums import Language
from app.core.text import fold
from app.modules.cover_letters.facts import CvFacts, WorkFact


class Tone(StrEnum):
    FORMAL = "formal"
    FRIENDLY = "friendly"
    CONFIDENT = "confident"


class Length(StrEnum):
    SHORT = "short"
    MEDIUM = "medium"
    LONG = "long"


TONE_LABELS: dict[str, str] = {Tone.FORMAL: "Resmî", Tone.FRIENDLY: "Samimi", Tone.CONFIDENT: "Özgüvenli"}
LENGTH_LABELS: dict[str, str] = {
    Length.SHORT: "Kısa (yaklaşık 120 sözcük)",
    Length.MEDIUM: "Orta (yaklaşık 200 sözcük)",
    Length.LONG: "Uzun (yaklaşık 300 sözcük)",
}
LENGTH_WORDS: dict[str, int] = {Length.SHORT: 120, Length.MEDIUM: 200, Length.LONG: 300}
EVIDENCE_PARAGRAPHS: dict[str, int] = {Length.SHORT: 1, Length.MEDIUM: 2, Length.LONG: 3}
SKILLS_PER_PARAGRAPH = 3
MAX_LISTED = 6


def parse_tone(value: object) -> Tone:
    return Tone(value) if value in set(Tone) else Tone.FORMAL


def parse_length(value: object) -> Length:
    return Length(value) if value in set(Length) else Length.MEDIUM


def parse_language(value: object) -> Language:
    return Language(value) if value in set(Language) else Language.TR


@dataclass(frozen=True, slots=True)
class DraftContext:
    facts: CvFacts
    job_title: str = ""
    company_name: str = ""
    #: İlanın aradığı beceriler (ilanlar modülünden, kanonik adlar).
    requirements: tuple[str, ...] = ()
    #: Şirket kaydındaki açıklamadan ya da nottan alınmış kısa özet.
    company_brief: str = ""


@dataclass(frozen=True, slots=True)
class Phrases:
    """Bir dil ve ton için kalıplar. Açılış sırası: (unvan+şirket, yalnız unvan, yalnız şirket, hiçbiri)."""

    greeting: str
    openings: tuple[str, str, str, str]
    closing: str
    sign_off: str


@dataclass(frozen=True, slots=True)
class Wording:
    """Bir dilin tondan bağımsız kalıpları."""

    conjunction: str
    match_note: str
    evidence_one: str
    evidence_many: str
    worked_both: str
    worked_position: str
    worked_employer: str
    example: str
    other_skills: str
    certificates: str
    education: str
    key_skills: str
    company_line: str
    placeholder: str


PHRASES: dict[tuple[Language, Tone], Phrases] = {
    (Language.TR, Tone.FORMAL): Phrases(
        "Sayın Yetkili,",
        (
            "{company} bünyesindeki {title} pozisyonuna başvurmak istiyorum.",
            "{title} pozisyonuna başvurmak istiyorum.",
            "{company} bünyesinde çalışmak üzere başvuruyorum.",
            "Açık pozisyonunuza başvurmak istiyorum.",
        ),
        "Özgeçmişim ektedir. Görüşme fırsatı verirseniz deneyimimi ayrıntılı olarak anlatmaktan "
        "memnuniyet duyarım.",
        "Saygılarımla,",
    ),
    (Language.TR, Tone.FRIENDLY): Phrases(
        "Merhaba,",
        (
            "{company} ekibindeki {title} ilanını görünce başvurmak istedim.",
            "{title} ilanını görünce başvurmak istedim.",
            "{company} ekibinde çalışmayı istediğim için yazıyorum.",
            "Ekibinizde çalışmayı istediğim için yazıyorum.",
        ),
        "Uygun olduğunuz bir zamanda tanışmayı ve ekibinize nasıl katkı sağlayabileceğimi konuşmayı "
        "çok isterim.",
        "İyi çalışmalar dilerim,",
    ),
    (Language.TR, Tone.CONFIDENT): Phrases(
        "Sayın Yetkili,",
        (
            "{company} bünyesindeki {title} pozisyonu için aradığınız birikime sahip olduğumu düşünüyorum.",
            "{title} pozisyonu için aradığınız birikime sahip olduğumu düşünüyorum.",
            "{company} ekibine değer katacak birikime sahip olduğumu düşünüyorum.",
            "Ekibinize değer katacak birikime sahip olduğumu düşünüyorum.",
        ),
        "Bu role hızla uyum sağlayıp katkı vereceğime inanıyorum. Ayrıntıları bir görüşmede konuşmaya "
        "hazırım.",
        "Saygılarımla,",
    ),
    (Language.EN, Tone.FORMAL): Phrases(
        "Dear Hiring Manager,",
        (
            "I am writing to apply for the {title} position at {company}.",
            "I am writing to apply for the {title} position.",
            "I am writing to express my interest in joining {company}.",
            "I am writing to apply for your open position.",
        ),
        "My résumé is attached. I would welcome the opportunity to discuss my experience in an interview.",
        "Sincerely,",
    ),
    (Language.EN, Tone.FRIENDLY): Phrases(
        "Hello,",
        (
            "I was glad to see the {title} opening at {company} and would like to apply.",
            "I was glad to see the {title} opening and would like to apply.",
            "I would love to join the team at {company}.",
            "I would love to join your team.",
        ),
        "I would be happy to talk whenever it suits you and tell you more about how I could contribute.",
        "Best regards,",
    ),
    (Language.EN, Tone.CONFIDENT): Phrases(
        "Dear Hiring Manager,",
        (
            "I believe my background is a strong match for the {title} position at {company}.",
            "I believe my background is a strong match for the {title} position.",
            "I believe my background would add value to the team at {company}.",
            "I believe my background would add value to your team.",
        ),
        "I am confident I can adapt to this role quickly and contribute. I am ready to discuss the "
        "details in an interview.",
        "Sincerely,",
    ),
}

WORDING: dict[Language, Wording] = {
    Language.TR: Wording(
        conjunction="ve",
        match_note="İlanınızda aranan niteliklerin özgeçmişimle örtüştüğünü düşünüyorum.",
        evidence_one="İlanda öne çıkan {skills} konusunda deneyimim var.",
        evidence_many="İlanda öne çıkan {skills} konularında deneyimim var.",
        worked_both="{employer} bünyesinde {position} olarak çalıştım.",
        worked_position="{position} olarak çalıştım.",
        worked_employer="{employer} bünyesinde çalıştım.",
        example="Bu görevden bir örnek: {text}",
        other_skills="Özgeçmişimde yer alan ve ilanla örtüşen diğer yetkinlikler: {skills}.",
        certificates="Sahip olduğum sertifikalar: {items}.",
        education="Eğitim bilgim: {items}.",
        key_skills="Öne çıkan yetkinliklerim: {skills}.",
        company_line="{company} ile ilgili dikkatimi çeken nokta şu: {brief}",
        placeholder="[Bu bölüme ilanla ilgili bir deneyiminizi ve somut bir sonucunu yazın.]",
    ),
    Language.EN: Wording(
        conjunction="and",
        match_note="I believe the qualifications in your posting match my résumé.",
        evidence_one="My experience covers {skills}, which your posting highlights.",
        evidence_many="My experience covers {skills}, which your posting highlights.",
        worked_both="I worked as {position} at {employer}.",
        worked_position="I worked as {position}.",
        worked_employer="I worked at {employer}.",
        example="One example from that role: {text}",
        other_skills="Other skills on my résumé that match the posting: {skills}.",
        certificates="Certifications I hold: {items}.",
        education="Education: {items}.",
        key_skills="Key skills: {skills}.",
        company_line="What stands out to me about {company}: {brief}",
        placeholder="[Describe one relevant experience and a concrete result here.]",
    ),
}


def matched_requirements(requirements: tuple[str, ...] | list[str], facts: CvFacts) -> list[str]:
    """İlanın aradıklarından CV'de karşılığı olanlar (ilan sırasıyla, yinelenmeden)."""
    seen: set[str] = set()
    matched = []
    for name in requirements:
        key = fold(name)
        if key and key not in seen and facts.has_skill(name):
            seen.add(key)
            matched.append(name)
    return matched


def _join(names: list[str], conjunction: str) -> str:
    if len(names) <= 1:
        return "".join(names)
    return f"{', '.join(names[:-1])} {conjunction} {names[-1]}"


def _sentence(text: str) -> str:
    text = text.strip()
    return text if not text or text[-1] in ".!?…" else f"{text}."


def _opening(ctx: DraftContext, phrases: Phrases, wording: Wording, has_match: bool) -> str:
    index = (0 if ctx.company_name else 1) if ctx.job_title else (2 if ctx.company_name else 3)
    opening = phrases.openings[index].format(title=ctx.job_title, company=ctx.company_name)
    return f"{opening} {wording.match_note}" if has_match else opening


def _supporting_work(skills: list[str], facts: CvFacts, used: set[int]) -> tuple[int, WorkFact] | None:
    for index, item in enumerate(facts.work):
        if index in used:
            continue
        haystack = fold(item.searchable)
        if any(fold(skill) in haystack for skill in skills):
            return index, item
    return None


def _worked(item: WorkFact, wording: Wording) -> str:
    if item.employer and item.position:
        return wording.worked_both.format(employer=item.employer, position=item.position)
    if item.position:
        return wording.worked_position.format(position=item.position)
    return wording.worked_employer.format(employer=item.employer)


def _example(item: WorkFact, skills: list[str], wording: Wording) -> str:
    keys = [fold(skill) for skill in skills]
    chosen = next((line for line in item.highlights if any(key in fold(line) for key in keys)), "")
    chosen = chosen or (item.highlights[0] if item.highlights else item.summary)
    return wording.example.format(text=_sentence(chosen)) if chosen else ""


def _work_paragraph(item: WorkFact, skills: list[str], wording: Wording) -> str:
    return " ".join(part for part in (_worked(item, wording), _example(item, skills, wording)) if part)


def _evidence_paragraphs(matched: list[str], facts: CvFacts, wording: Wording, count: int) -> list[str]:
    """Eşleşen gereksinimlere bağlı paragraflar; her biri CV'deki bir görevle desteklenmeye çalışılır."""
    paragraphs: list[str] = []
    used: set[int] = set()
    groups = [matched[i : i + SKILLS_PER_PARAGRAPH] for i in range(0, len(matched), SKILLS_PER_PARAGRAPH)]
    for group in groups[:count]:
        support = _supporting_work(group, facts, used)
        names = _join(group, wording.conjunction)
        if support is None:
            paragraphs.append(wording.other_skills.format(skills=names))
            continue
        used.add(support[0])
        lead = (wording.evidence_one if len(group) == 1 else wording.evidence_many).format(skills=names)
        paragraphs.append(f"{lead} {_work_paragraph(support[1], group, wording)}")
    for extra in _extra_paragraphs(facts, wording, used, bool(matched)):
        if len(paragraphs) >= count:
            break
        paragraphs.append(extra)
    return paragraphs or [wording.placeholder]


def _extra_paragraphs(facts: CvFacts, wording: Wording, used: set[int], has_match: bool) -> list[str]:
    """Eşleşme yetmediğinde paragrafı dolduran, yine yalnız CV'den gelen bilgiler."""
    extras: list[str] = []
    for index, item in enumerate(facts.work):
        if index not in used:
            extras.append(_work_paragraph(item, [], wording))
            break
    if facts.certificates:
        extras.append(wording.certificates.format(items=", ".join(facts.certificates[:MAX_LISTED])))
    if facts.skills and not has_match:
        extras.append(wording.key_skills.format(skills=", ".join(facts.skills[:MAX_LISTED])))
    if facts.education:
        extras.append(wording.education.format(items="; ".join(facts.education[:2])))
    return extras


def build_draft(
    ctx: DraftContext,
    language: Language = Language.TR,
    tone: Tone = Tone.FORMAL,
    length: Length = Length.MEDIUM,
) -> str:
    """Açılış, kanıt paragrafları, şirkete özgü satır ve kapanıştan oluşan düz metin taslak."""
    phrases, wording = PHRASES[(language, tone)], WORDING[language]
    matched = matched_requirements(ctx.requirements, ctx.facts)
    blocks = [phrases.greeting, _opening(ctx, phrases, wording, bool(matched))]
    blocks.extend(_evidence_paragraphs(matched, ctx.facts, wording, EVIDENCE_PARAGRAPHS[length]))
    if ctx.company_name and ctx.company_brief:
        blocks.append(
            wording.company_line.format(company=ctx.company_name, brief=_sentence(ctx.company_brief))
        )
    blocks.append(phrases.closing)
    signature = f"{phrases.sign_off}\n{ctx.facts.name}" if ctx.facts.name else phrases.sign_off
    blocks.append(signature)
    return "\n\n".join(blocks)

"""Soru bankası: modülle gelen veri dosyalarını okur ve ilana/profile göre soru seçer.

Dosyalar `bank/<ad>.txt` altındadır (biçim: `bank/_README.txt`). Dosya adı `core.skills.DOMAINS`
anahtarıysa o alanın havuzudur; diğerleri (`general_*`) her meslek için geçerlidir.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from app.core import skills as skill_dictionary
from app.core.enums import QuestionCategory, Seniority
from app.core.text import fold

BANK_DIR = Path(__file__).parent / "bank"
GENERAL = "general"
LEVELS = frozenset("jms")
_SEPARATOR = "||"

_LEVEL_OF: dict[str, str] = {
    Seniority.INTERN: "j",
    Seniority.JUNIOR: "j",
    Seniority.MID: "m",
    Seniority.SENIOR: "s",
    Seniority.LEAD: "s",
    Seniority.MANAGER: "s",
    Seniority.EXECUTIVE: "s",
}


class BankFormatError(ValueError):
    """Veri dosyası biçime uymuyor (yalnız geliştirme hatası; test denetler)."""


@dataclass(frozen=True, slots=True)
class BankQuestion:
    uid: str
    domain: str
    section: str
    section_label: str
    category: QuestionCategory
    text_tr: str
    text_en: str = ""
    hint: str = ""
    levels: frozenset[str] = LEVELS

    def text(self, language: str = "tr") -> str:
        """İstenen dildeki metin; İngilizcesi yoksa Türkçesi."""
        return self.text_en if language == "en" and self.text_en else self.text_tr


@dataclass(frozen=True, slots=True)
class BankSection:
    key: str
    domain: str
    label: str
    category: QuestionCategory
    skills: tuple[str, ...]
    questions: tuple[BankQuestion, ...]

    @property
    def uid(self) -> str:
        return f"{self.domain}.{self.key}"


@dataclass(frozen=True, slots=True)
class Criteria:
    """Seçim ölçütleri. `job_skills` ilanın aradıkları, `profile_skills` kullanıcının bildikleridir."""

    domains: tuple[str, ...] = ()
    job_skills: tuple[str, ...] = ()
    profile_skills: tuple[str, ...] = ()
    seniority: str | None = None
    language: str = "tr"
    technical: int = 12
    behavioral: int = 6
    company: int = 6
    exclude: frozenset[str] = frozenset()


def level_of(seniority: str | None) -> str:
    return _LEVEL_OF.get(str(seniority or ""), "m")


# --- Okuma -----------------------------------------------------------------------------------------


def _parse_header(line: str, domain: str, source: str) -> tuple[str, str, QuestionCategory, tuple[str, ...]]:
    parts = [part.strip() for part in line[1:].split("|")]
    if len(parts) < 3 or not parts[0] or not parts[1]:
        raise BankFormatError(f"{source}: bölüm satırı 'anahtar | etiket | tür | beceriler' olmalı: {line!r}")
    try:
        category = QuestionCategory(parts[2])
    except ValueError as exc:
        raise BankFormatError(f"{source}: bilinmeyen tür {parts[2]!r}") from exc
    names = tuple(name.strip() for name in parts[3].split(",") if name.strip()) if len(parts) > 3 else ()
    return parts[0], parts[1], category, names


def _parse_question(line: str, source: str) -> tuple[frozenset[str], str, str, str]:
    levels = LEVELS
    body = line
    if line.startswith("["):
        tag, _, body = line[1:].partition("]")
        levels = frozenset(tag.strip())
        if not levels or not levels <= LEVELS:
            raise BankFormatError(f"{source}: kıdem etiketi j, m, s harflerinden oluşmalı: {line!r}")
    parts = [part.strip() for part in body.split(_SEPARATOR)]
    if not parts[0] or len(parts) > 3:
        raise BankFormatError(f"{source}: soru satırı 'TR || EN || ipucu' olmalı: {line!r}")
    parts += [""] * (3 - len(parts))
    return levels, parts[0], parts[1], parts[2]


def _parse_file(path: Path) -> list[BankSection]:
    domain = path.stem if path.stem in skill_dictionary.DOMAINS else GENERAL
    sections: list[BankSection] = []
    header: tuple[str, str, QuestionCategory, tuple[str, ...]] | None = None
    rows: list[BankQuestion] = []

    def close() -> None:
        if header is None:
            return
        if not rows:
            raise BankFormatError(f"{path.name}: {header[0]!r} bölümünde soru yok")
        sections.append(BankSection(header[0], domain, header[1], header[2], header[3], tuple(rows)))

    for number, raw in enumerate(path.read_text("utf-8").splitlines(), start=1):
        line = raw.strip()
        source = f"{path.name}:{number}"
        if not line or line.startswith("#"):
            continue
        if line.startswith("@"):
            close()
            header, rows = _parse_header(line, domain, source), []
            continue
        if header is None:
            raise BankFormatError(f"{source}: sorudan önce bölüm satırı (@) gerekli")
        levels, text_tr, text_en, hint = _parse_question(line, source)
        rows.append(
            BankQuestion(
                uid=f"{domain}.{header[0]}.{len(rows) + 1}",
                domain=domain,
                section=header[0],
                section_label=header[1],
                category=header[2],
                text_tr=text_tr,
                text_en=text_en,
                hint=hint,
                levels=levels,
            )
        )
    close()
    return sections


@lru_cache(maxsize=1)
def load() -> tuple[BankSection, ...]:
    """Tüm bölümler, dosya ve satır sırasıyla (süreç boyunca bir kez okunur)."""
    sections: list[BankSection] = []
    for path in sorted(BANK_DIR.glob("*.txt")):
        if not path.name.startswith("_"):
            sections.extend(_parse_file(path))
    return tuple(sections)


def sections(domain: str | None = None, category: str | None = None) -> list[BankSection]:
    return [
        section
        for section in load()
        if (domain is None or section.domain == domain) and (category is None or section.category == category)
    ]


def pool_domains() -> list[str]:
    """Kendi alan havuzu olan alanlar, `core.skills.DOMAINS` sırasıyla."""
    present = {section.domain for section in load()}
    return [key for key in skill_dictionary.DOMAINS if key in present and key != GENERAL]


def competencies() -> list[str]:
    """Davranışsal bölümlerin etiketleri: STAR hikâyelerinin kapsaması beklenen yetkinlikler."""
    return [section.label for section in sections(GENERAL, QuestionCategory.BEHAVIORAL)]


def question_by_uid(uid: str) -> BankQuestion | None:
    return _index().get(uid)


@lru_cache(maxsize=1)
def _index() -> dict[str, BankQuestion]:
    return {question.uid: question for section in load() for question in section.questions}


def search(
    domain: str | None = None,
    section_uid: str | None = None,
    category: str | None = None,
    q: str | None = None,
) -> list[BankQuestion]:
    """Bankada gezinme: alan, bölüm, tür ve serbest metne göre süzülmüş sorular."""
    needle = fold(q or "")
    found: list[BankQuestion] = []
    for section in sections(domain or None, category or None):
        if section_uid and section.uid != section_uid:
            continue
        for question in section.questions:
            haystack = fold(f"{question.text_tr} {question.text_en} {section.label}")
            if not needle or needle in haystack:
                found.append(question)
    return found


# --- Seçim -----------------------------------------------------------------------------------------


def _folded(names: Iterable[str]) -> frozenset[str]:
    return frozenset(fold(name) for name in names if name)


def _score(section: BankSection, job: frozenset[str], profile: frozenset[str]) -> int:
    """İlanın aradığı beceri, kullanıcının kendi becerisinden ağır basar: hazırlık ilana göredir."""
    own = _folded(section.skills)
    return 3 * len(own & job) + len(own & profile)


def _eligible(section: BankSection, level: str, exclude: frozenset[str], language: str) -> list[BankQuestion]:
    fitting = [
        question
        for question in section.questions
        if level in question.levels and fold(question.text(language)) not in exclude
    ]
    # Kıdeme özel sorular dosyada bölüm sonundadır; araya serpilmezse kısa setlere hiç giremezler.
    common = [question for question in fitting if question.levels == LEVELS]
    targeted = [question for question in fitting if question.levels != LEVELS]
    mixed: list[BankQuestion] = []
    for index in range(max(len(common), len(targeted))):
        mixed.extend(pool[index] for pool in (common, targeted) if index < len(pool))
    return mixed


def _round_robin(pools: Sequence[list[BankQuestion]], count: int) -> list[BankQuestion]:
    """Havuzlardan sırayla birer soru alır; böylece tek konu seti doldurmaz."""
    picked: list[BankQuestion] = []
    depth = 0
    while len(picked) < count and any(depth < len(pool) for pool in pools):
        for pool in pools:
            if depth < len(pool) and len(picked) < count:
                picked.append(pool[depth])
        depth += 1
    return picked


def ranked_sections(criteria: Criteria) -> list[BankSection]:
    """Seçilen alanların alan bilgisi bölümleri; ilanla en çok örtüşen başta, eşitlikte dosya sırası."""
    job, profile = _folded(criteria.job_skills), _folded(criteria.profile_skills)
    pool = [
        section
        for section in load()
        if section.domain in criteria.domains and section.category == QuestionCategory.TECHNICAL
    ]
    order = {section.uid: index for index, section in enumerate(pool)}
    return sorted(
        pool, key=lambda s: (-_score(s, job, profile), criteria.domains.index(s.domain), order[s.uid])
    )


def _technical(criteria: Criteria, level: str) -> list[BankQuestion]:
    ranked = ranked_sections(criteria)
    job, profile = _folded(criteria.job_skills), _folded(criteria.profile_skills)
    matched = [section for section in ranked if _score(section, job, profile) > 0]
    # Örtüşen konu varsa yalnız onlar ve birkaç temel bölüm; yoksa alanın başlangıç bölümleri.
    chosen = (matched + [s for s in ranked if s not in matched][:2]) if matched else ranked
    pools = [_eligible(section, level, criteria.exclude, criteria.language) for section in chosen]
    return _round_robin([pool for pool in pools if pool], criteria.technical)


def _general(category: QuestionCategory, count: int, criteria: Criteria, level: str) -> list[BankQuestion]:
    pools = [
        _eligible(section, level, criteria.exclude, criteria.language)
        for section in sections(GENERAL, category)
    ]
    return _round_robin([pool for pool in pools if pool], count)


def select(criteria: Criteria) -> list[BankQuestion]:
    """Set için soru seçer: önce alan bilgisi, sonra davranışsal, sonra şirket soruları."""
    level = level_of(criteria.seniority)
    return [
        *_technical(criteria, level),
        *_general(QuestionCategory.BEHAVIORAL, criteria.behavioral, criteria, level),
        *_general(QuestionCategory.COMPANY, criteria.company, criteria, level),
    ]

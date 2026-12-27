"""CV ve kariyer profilinden çıkarılan olgular.

Ön yazıda kullanılabilecek tek kanıt kaynağı budur: taslak üretici yalnız bu olguları yazar, LLM istemi
yalnız bunları kanıt olarak taşır ve iddia denetimi çıktıyı bunlara karşı sınar. Meslekten bağımsızdır:
alanlar JSON Resume şemasının ortak bölümleridir.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from flask import has_request_context, request

from app.core.profile import CareerProfile, get_career_profile
from app.core.text import fold, normalize_ws
from app.modules.cover_letters import bridge

MAX_HIGHLIGHT_LENGTH = 280
_REQUEST_CACHE_KEY = "cover_letters.cv_facts"


@dataclass(frozen=True, slots=True)
class WorkFact:
    employer: str
    position: str
    summary: str = ""
    highlights: tuple[str, ...] = ()

    @property
    def searchable(self) -> str:
        return " ".join((self.position, self.summary, *self.highlights))


@dataclass(frozen=True, slots=True)
class CvFacts:
    """Bir kullanıcının doğrulanabilir bilgileri. Boş nesne geçerlidir (CV ve profil yok)."""

    name: str = ""
    label: str = ""
    email: str = ""
    phone: str = ""
    address: tuple[str, ...] = ()
    summary: str = ""
    work: tuple[WorkFact, ...] = ()
    education: tuple[str, ...] = ()
    certificates: tuple[str, ...] = ()
    languages: tuple[str, ...] = ()
    skills: tuple[str, ...] = ()
    target_titles: tuple[str, ...] = ()
    #: CV'nin düz metni ile profil terimleri: iddia denetiminin arama yaptığı gövde.
    text: str = ""
    has_resume: bool = False
    skill_keys: frozenset[str] = field(default_factory=frozenset)

    @property
    def is_empty(self) -> bool:
        return not (self.has_resume or self.skills or self.target_titles)

    def has_skill(self, name: str) -> bool:
        key = fold(name)
        return bool(key) and (key in self.skill_keys or key in fold(self.text))


def _text(value: Any) -> str:
    return normalize_ws(value) if isinstance(value, str) else ""


def _items(value: Any) -> list[dict[str, Any]]:
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def _lines(value: Any) -> tuple[str, ...]:
    if not isinstance(value, list):
        return ()
    return tuple(text[:MAX_HIGHLIGHT_LENGTH] for text in (_text(item) for item in value) if text)


def _work(data: dict[str, Any]) -> tuple[WorkFact, ...]:
    facts = []
    for item in _items(data.get("work")):
        fact = WorkFact(
            employer=_text(item.get("name")),
            position=_text(item.get("position")),
            summary=_text(item.get("summary")),
            highlights=_lines(item.get("highlights")),
        )
        if fact.employer or fact.position:
            facts.append(fact)
    return tuple(facts)


def _education(data: dict[str, Any]) -> tuple[str, ...]:
    rows = []
    for item in _items(data.get("education")):
        study = " ".join(part for part in (_text(item.get("studyType")), _text(item.get("area"))) if part)
        row = ", ".join(part for part in (study, _text(item.get("institution"))) if part)
        if row:
            rows.append(row)
    return tuple(rows)


def _named(data: dict[str, Any], section: str, key: str = "name") -> tuple[str, ...]:
    return tuple(name for name in (_text(item.get(key)) for item in _items(data.get(section))) if name)


def _address(basics: dict[str, Any]) -> tuple[str, ...]:
    location = basics.get("location")
    if not isinstance(location, dict):
        return ()
    parts = (_text(location.get(key)) for key in ("address", "postalCode", "city", "region"))
    return tuple(part for part in parts if part)


def _unique(names: list[str]) -> tuple[str, ...]:
    seen: set[str] = set()
    result = []
    for name in names:
        key = fold(name)
        if key and key not in seen:
            seen.add(key)
            result.append(name)
    return tuple(result)


def _keywords(data: dict[str, Any]) -> list[str]:
    words: list[str] = []
    for group in _items(data.get("skills")):
        words.extend(_lines(group.get("keywords")))
    return words


def facts_from(data: dict[str, Any] | None, profile: CareerProfile, user_id: int) -> CvFacts:
    """Verilen CV verisi ve profilden olguları kurar (veritabanına dokunmaz; `bridge` hariç)."""
    data = data or {}
    basics = data.get("basics") if isinstance(data.get("basics"), dict) else {}
    resume_text = bridge.resume_text(data) if data else ""
    skill_names = _unique(
        [*(bridge.resume_skills(data, user_id) if data else []), *_keywords(data), *profile.skills]
    )
    languages = _unique([*_named(data, "languages", "language"), *profile.languages])
    profile_text = "\n".join([*profile.skills, *profile.target_titles, *profile.languages])
    return CvFacts(
        name=_text(basics.get("name")),
        label=_text(basics.get("label")),
        email=_text(basics.get("email")),
        phone=_text(basics.get("phone")),
        address=_address(basics),
        summary=_text(basics.get("summary")),
        work=_work(data),
        education=_education(data),
        certificates=_named(data, "certificates"),
        languages=languages,
        skills=skill_names,
        target_titles=tuple(profile.target_titles),
        text="\n".join(part for part in (resume_text, profile_text) if part),
        has_resume=bool(data),
        skill_keys=frozenset(fold(name) for name in skill_names),
    )


def compute_facts(user_id: int) -> CvFacts:
    """Olguları her çağrıda yeniden kurar (önbelleksiz)."""
    return facts_from(bridge.default_resume_data(user_id), get_career_profile(user_id), user_id)


def build_facts(user_id: int) -> CvFacts:
    """Kullanıcının temel CV'si ve kariyer profilinden olgular.

    Bir istek içinde kullanıcı başına bir kez kurulur: ayrıntı sayfası aynı olgulara birkaç yerden
    (inceleme, kişisel bilgi denetimi, değişkenler) ihtiyaç duyar ve her kurulum CV'yi yeniden
    ayrıştırır. Önbellek isteğin kendi `environ` sözlüğünde durur, istekle birlikte biter; istek
    dışında (görev, kabuk, test) hiçbir şey saklanmaz. Ön yazı uçları CV'yi ve profili değiştirmez,
    bu yüzden istek içinde bayatlayamaz.
    """
    if not has_request_context():
        return compute_facts(user_id)
    cache: dict[int, CvFacts] = request.environ.setdefault(_REQUEST_CACHE_KEY, {})
    if user_id not in cache:
        cache[user_id] = compute_facts(user_id)
    return cache[user_id]


def facts_block(facts: CvFacts) -> str:
    """LLM istemindeki kanıt bloğu: yalnız CV ve profilde yazanlar, başlıklı satırlar halinde."""
    lines: list[str] = []
    if facts.name:
        lines.append(f"Ad soyad: {facts.name}")
    if facts.label:
        lines.append(f"Unvan: {facts.label}")
    if facts.summary:
        lines.append(f"Özet: {facts.summary}")
    for item in facts.work:
        head = " / ".join(part for part in (item.position, item.employer) if part)
        lines.append(f"Deneyim: {head}")
        if item.summary:
            lines.append(f"  - {item.summary}")
        lines.extend(f"  - {highlight}" for highlight in item.highlights)
    lines.extend(f"Eğitim: {row}" for row in facts.education)
    if facts.certificates:
        lines.append("Sertifikalar: " + ", ".join(facts.certificates))
    if facts.skills:
        lines.append("Beceriler: " + ", ".join(facts.skills))
    if facts.languages:
        lines.append("Diller: " + ", ".join(facts.languages))
    return "\n".join(lines) or "(CV bilgisi yok)"

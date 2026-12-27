"""İlanın aradıkları ile CV'nin örtüşmesi: beceri sözlüğüyle, sözlük yetmezse anahtar sözcükle.

Sonuç bir yüzde değildir. Sayılar yalnız bu uygulamanın ilanda bulabildiği gereksinimler içindir ve
öyle sunulur ("9 zorunlu gereksinimin 6'sı karşılanıyor"); gerçek başvuru sistemleri farklı çalışır.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Any

from app.core import skills as skill_dictionary
from app.core.text import fold, normalize_ws, truncate

PRIORITY_MUST = "must"
PRIORITY_NICE = "nice"
PRIORITY_OTHER = "other"

STATUS_MATCH = "match"
STATUS_PARTIAL = "partial"
STATUS_MISSING = "missing"

SOURCE_SKILL = "skill"
SOURCE_KEYWORD = "keyword"
#: Kullanıcının CV'sine yazdığı, sözlükte olmayan terim (ilanda geçtiği için gereksinim sayıldı).
SOURCE_OWN = "own"
_MIN_OWN_TERM_CHARS = 3

#: İlanda bundan az sözlük becerisi bulunursa istatistiksel anahtar sözcükler de eklenir.
MIN_DICTIONARY_SKILLS = 3
KEYWORD_LIMIT = 15
_MAX_HEADING_CHARS = 70
_EVIDENCE_CHARS = 140

# Karşılaştırma `fold` edilmiş metinle yapılır (küçük harf, Türkçe harfler sadeleşmiş).
_MUST_HEADINGS = (
    "aranan nitelik",
    "aranan ozellik",
    "genel nitelik",
    "nitelikler",
    "gereksinim",
    "gereklilik",
    "zorunlu",
    "olmazsa olmaz",
    "aradigimiz",
    "beklentilerimiz",
    "requirements",
    "required qualifications",
    "qualifications",
    "must have",
    "must-have",
    "what you need",
    "what we are looking for",
    "what we're looking for",
    "who you are",
    "minimum qualifications",
    "basic qualifications",
)
_NICE_HEADINGS = (
    "tercih sebebi",
    "tercih nedeni",
    "tercih edilen",
    "tercihen",
    "arti sayilacak",
    "arti deger",
    "avantaj",
    "nice to have",
    "nice-to-have",
    "preferred",
    "bonus",
    "good to have",
    "desirable",
    "pluses",
)
_OTHER_HEADINGS = (
    "is tanimi",
    "gorev",
    "sorumluluk",
    "hakkimizda",
    "hakkinda",
    "yan haklar",
    "sunduklarimiz",
    "neler sunuyoruz",
    "calisma kosullari",
    "responsibilities",
    "about us",
    "about the",
    "what you will do",
    "what you'll do",
    "benefits",
    "we offer",
    "what we offer",
    "perks",
    "how to apply",
    "basvuru",
)
_NICE_INLINE = (
    "tercih sebebi",
    "tercih nedeni",
    "tercih edilir",
    "tercihen",
    "arti olarak",
    "artidir",
    "arti sayilir",
    "avantajdir",
    "avantaj sayilir",
    "avantaj saglar",
    "is a plus",
    "a plus",
    "nice to have",
    "preferred",
    "bonus",
    "desirable",
    "would be an advantage",
)
_MUST_INLINE = (
    "zorunlu",
    "sarttir",
    "sart.",
    "gereklidir",
    "must have",
    "is required",
    "are required",
    "mandatory",
)


@dataclass(frozen=True, slots=True)
class Item:
    """İlandaki tek gereksinim ve CV'deki karşılığı."""

    name: str
    priority: str
    status: str
    source: str = SOURCE_SKILL
    #: CV'de geçtiği satır (eşleşmede) ya da kısmi eşleşmenin gerekçesi.
    evidence: str = ""
    #: İlanda kaç kez geçtiği.
    count: int = 1

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class Coverage:
    items: list[Item] = field(default_factory=list)
    #: İlan zorunlu/tercih ayrımı yapıyor muydu.
    zones_detected: bool = False
    used_keywords: bool = False

    def of(self, priority: str) -> list[Item]:
        return [item for item in self.items if item.priority == priority]

    def to_dict(self) -> dict[str, Any]:
        return {
            "items": [item.to_dict() for item in self.items],
            "zones_detected": self.zones_detected,
            "used_keywords": self.used_keywords,
            "counts": counts(self.items),
            "statements": statements(self.items),
        }


# --- Türkçe sayı ekleri ---------------------------------------------------------------------------

_UNIT_SUFFIX = {1: "i", 2: "si", 3: "ü", 4: "ü", 5: "i", 6: "sı", 7: "si", 8: "i", 9: "u"}
_TEN_SUFFIX = {1: "u", 2: "si", 3: "u", 4: "ı", 5: "si", 6: "ı", 7: "i", 8: "i", 9: "ı"}


def possessive(number: int) -> str:
    """Sayıyı iyelik ekiyle yazar: 6 → «6'sı», 3 → «3'ü», 10 → «10'u», 0 → «0'ı»."""
    value = abs(int(number))
    if value == 0:
        suffix = "ı"
    elif value % 10:
        suffix = _UNIT_SUFFIX[value % 10]
    elif value % 100:
        suffix = _TEN_SUFFIX[value % 100 // 10]
    elif value % 1000:
        suffix = "ü"  # yüz
    elif value % 1_000_000:
        suffix = "i"  # bin
    else:
        suffix = "u"  # milyon
    return f"{number}'{suffix}"


# --- İlan bölgeleri -------------------------------------------------------------------------------


def _heading_zone(folded: str, raw: str) -> str | None:
    """Satır bir bölüm başlığıysa bölgesini döndürür; değilse None."""
    stripped = raw.strip()
    if len(stripped) > _MAX_HEADING_CHARS:
        return None
    short = len(stripped.split()) <= 5 and "," not in stripped and not stripped.endswith(".")
    looks_like_heading = stripped.endswith(":") or stripped == stripped.upper() or short
    if not looks_like_heading or stripped[:1] in "-•*·–—":
        return None
    # Önce "tercih": «Tercih edilen nitelikler» başlığı «nitelikler» sözcüğünü de içerir.
    for zone, markers in (
        (PRIORITY_NICE, _NICE_HEADINGS),
        (PRIORITY_MUST, _MUST_HEADINGS),
        (PRIORITY_OTHER, _OTHER_HEADINGS),
    ):
        if any(marker in folded for marker in markers):
            return zone
    return None


def line_zones(text: str) -> list[tuple[int, int, str]]:
    """Her satır için (başlangıç, bitiş, bölge). Bölge `must`, `nice` ya da `other`."""
    zones: list[tuple[int, int, str]] = []
    current = PRIORITY_OTHER
    offset = 0
    for line in text.splitlines(keepends=True):
        folded = fold(line)
        heading = _heading_zone(folded, line)
        if heading is not None:
            current = heading
            zone = heading
        elif any(marker in folded for marker in _NICE_INLINE):
            zone = PRIORITY_NICE
        elif any(marker in folded for marker in _MUST_INLINE):
            zone = PRIORITY_MUST
        else:
            zone = current
        zones.append((offset, offset + len(line), zone))
        offset += len(line)
    return zones


def _zone_at(zones: list[tuple[int, int, str]], position: int) -> str:
    for start, end, zone in zones:
        if start <= position < end:
            return zone
    return PRIORITY_OTHER


# --- Karşılaştırma --------------------------------------------------------------------------------


def _line_at(text: str, position: int) -> str:
    start = text.rfind("\n", 0, position) + 1
    end = text.find("\n", position)
    line = text[start : end if end != -1 else len(text)]
    return truncate(normalize_ws(line.lstrip("•·-–—* ")), _EVIDENCE_CHARS)


def _priority(zones_of_hits: list[str]) -> str:
    # Bir beceri hem zorunlu hem tercih bölümünde geçiyorsa zorunlu sayılır.
    if PRIORITY_MUST in zones_of_hits:
        return PRIORITY_MUST
    if zones_of_hits and all(zone == PRIORITY_NICE for zone in zones_of_hits):
        return PRIORITY_NICE
    return PRIORITY_OTHER


def _keyword_in(keyword: str, folded_cv: str) -> bool:
    return re.search(rf"(?<!\w){re.escape(fold(keyword))}", folded_cv) is not None


def _own_terms(
    cv_skills: list[str], job_text: str, zones: list[tuple[int, int, str]], *, taken: set[str]
) -> dict[str, list[str]]:
    """CV'nin beceri bölümüne elle yazılmış, sözlükte olmayan ve ilanda tam sözcük olarak geçen terimler.

    Sözlüğün kapsamadığı mesleklerde ilanın aradıkları yalnız böyle görülebilir. Dönen değer terim ->
    geçtiği satırların bölgeleridir. Eksik olanlar bilinemez; yalnız karşılananlar eklenir.
    """
    folded_job = fold(job_text)
    lines = [(fold(job_text[start:end]), zone) for start, end, zone in zones]
    found: dict[str, list[str]] = {}
    for raw in cv_skills:
        name = normalize_ws(str(raw))
        needle = fold(name)
        if len(needle) < _MIN_OWN_TERM_CHARS or needle in taken or needle not in folded_job:
            continue
        if skill_dictionary.canonical(name):
            continue
        pattern = re.compile(rf"(?<!\w){re.escape(needle)}(?!\w)")
        hits = [zone for folded, zone in lines if pattern.search(folded)]
        if hits:
            found[name] = hits
            taken.add(needle)
    return found


def compare(
    job_text: str,
    cv_text: str,
    *,
    user_id: int | None = None,
    job_skills: list[str] | None = None,
    cv_skills: list[str] | None = None,
) -> Coverage:
    """İlanın aradıklarını CV ile karşılaştırır.

    `job_skills`, ilan kaydında zaten çıkarılmış beceri adlarıdır (metinde konumu yoksa bölgesi
    belirsiz sayılır). `cv_skills`, CV'nin beceri bölümünde elle yazılmış adlardır.
    """
    job_text = job_text or ""
    cv_text = cv_text or ""
    zones = line_zones(job_text)
    detected = {zone for _start, _end, zone in zones}
    coverage = Coverage(zones_detected=bool(detected & {PRIORITY_MUST, PRIORITY_NICE}))

    wanted: dict[str, list[str]] = {}
    for hit in skill_dictionary.extract_skills(job_text, user_id, all_occurrences=True):
        wanted.setdefault(hit.name, []).append(_zone_at(zones, hit.start))
    for name in job_skills or []:
        canonical = skill_dictionary.canonical(name) or normalize_ws(str(name))
        if canonical and canonical not in wanted:
            wanted[canonical] = []

    cv_hits = {hit.name: hit for hit in skill_dictionary.extract_skills(cv_text, user_id)}
    cv_names = set(cv_hits)
    for name in cv_skills or []:
        canonical = skill_dictionary.canonical(name)
        if canonical:
            cv_names.add(canonical)
    folded_cv = fold(cv_text)

    for name, hit_zones in wanted.items():
        priority = _priority(hit_zones)
        count = max(1, len(hit_zones))
        if name in cv_names:
            hit = cv_hits.get(name)
            evidence = _line_at(cv_text, hit.start) if hit else "Beceriler bölümünde yazılı"
            coverage.items.append(Item(name, priority, STATUS_MATCH, evidence=evidence, count=count))
        elif _keyword_in(name, folded_cv):
            # Sözlük ayrı bir beceri saymadı (başka bir ifadenin parçası ya da belirsiz) ama sözcük geçiyor.
            # Aynı alandan başka bir beceri bilerek "kısmi" sayılmaz: Almanca, İngilizce istemini karşılamaz.
            evidence = "Sözcük CV'de başka bir ifadenin içinde geçiyor"
            coverage.items.append(Item(name, priority, STATUS_PARTIAL, evidence=evidence, count=count))
        else:
            coverage.items.append(Item(name, priority, STATUS_MISSING, count=count))

    own = _own_terms(cv_skills or [], job_text, zones, taken={fold(name) for name in wanted})
    for name, hit_zones in own.items():
        coverage.items.append(
            Item(
                name,
                _priority(hit_zones),
                STATUS_MATCH,
                source=SOURCE_OWN,
                evidence="Beceriler bölümünüzdeki terim ilanda geçiyor",
                count=len(hit_zones),
            )
        )

    if len(wanted) < MIN_DICTIONARY_SKILLS:
        coverage.used_keywords = True
        known = {fold(name) for name in (*wanted, *own)}
        for keyword in skill_dictionary.extract_keywords(job_text, KEYWORD_LIMIT):
            if fold(keyword) in known:
                continue
            status = STATUS_MATCH if _keyword_in(keyword, folded_cv) else STATUS_MISSING
            coverage.items.append(Item(keyword, PRIORITY_OTHER, status, source=SOURCE_KEYWORD))

    order = {PRIORITY_MUST: 0, PRIORITY_NICE: 1, PRIORITY_OTHER: 2}
    status_order = {STATUS_MISSING: 0, STATUS_PARTIAL: 1, STATUS_MATCH: 2}
    coverage.items.sort(
        key=lambda item: (order[item.priority], item.source == SOURCE_KEYWORD, status_order[item.status])
    )
    return coverage


# --- Sayılar ve cümleler --------------------------------------------------------------------------


def _as_dict(item: Item | dict[str, Any]) -> dict[str, Any]:
    return item.to_dict() if isinstance(item, Item) else item


def counts(items: list[Item] | list[dict[str, Any]]) -> dict[str, dict[str, int]]:
    """Önceliğe göre toplam / karşılanan / kısmi / eksik sayıları."""
    result = {
        priority: {"total": 0, STATUS_MATCH: 0, STATUS_PARTIAL: 0, STATUS_MISSING: 0}
        for priority in (PRIORITY_MUST, PRIORITY_NICE, PRIORITY_OTHER)
    }
    for raw in items:
        item = _as_dict(raw)
        bucket = result.get(str(item.get("priority")))
        status = str(item.get("status"))
        if bucket is None or status not in bucket:
            continue
        bucket["total"] += 1
        bucket[status] += 1
    return result


_NOUNS = {
    PRIORITY_MUST: "zorunlu gereksinimin",
    PRIORITY_NICE: "tercih sebebi gereksinimin",
    PRIORITY_OTHER: "gereksinimin",
}


def statements(items: list[Item] | list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Her öncelik için tek cümle: «9 zorunlu gereksinimin 6'sı karşılanıyor»."""
    result = []
    tallies = counts(items)
    for priority in (PRIORITY_MUST, PRIORITY_NICE, PRIORITY_OTHER):
        tally = tallies[priority]
        if not tally["total"]:
            continue
        text = f"{tally['total']} {_NOUNS[priority]} {possessive(tally[STATUS_MATCH])} karşılanıyor"
        if tally[STATUS_PARTIAL]:
            text += f", {possessive(tally[STATUS_PARTIAL])} kısmen"
        result.append({"priority": priority, "text": text + ".", **tally})
    return result

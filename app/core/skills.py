"""Alanlara ayrılmış beceri sözlüğü ve metinden beceri/anahtar sözcük çıkarımı.

Sözlük verisi `app/core/skills_data/<alan>.txt` dosyalarındadır (biçim için oradaki `_README.txt`);
bu dosyada yalnız eşleştirme mantığı vardır. Platform meslekten bağımsızdır: hiçbir alan varsayılan değildir.
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from dataclasses import dataclass, replace
from functools import lru_cache
from pathlib import Path

DATA_DIR = Path(__file__).resolve().parent / "skills_data"

#: Alan anahtarı -> Türkçe etiket (sıra arayüzdeki gösterim sırasıdır).
DOMAINS: dict[str, str] = {
    "software": "Yazılım geliştirme",
    "cybersecurity": "Siber güvenlik",
    "data_ai": "Veri ve yapay zekâ",
    "cloud_infra": "Bulut ve altyapı",
    "design": "Tasarım",
    "product_project": "Ürün ve proje yönetimi",
    "marketing": "Pazarlama",
    "sales": "Satış",
    "finance": "Finans ve muhasebe",
    "hr": "İnsan kaynakları",
    "legal": "Hukuk",
    "operations": "Operasyon ve lojistik",
    "engineering": "Mühendislik",
    "healthcare": "Sağlık",
    "education": "Eğitim",
    "general": "Genel yetkinlikler",
    "languages": "Diller",
    "certifications": "Sertifikalar",
}

#: Kullanıcının kendi eklediği terimlerin alanı (sözlükte yoktur).
CUSTOM_DOMAIN = "custom"
CUSTOM_PREFERENCE_KEY = "custom_skills"

# Bağlam gerektiren (~) terimler, aynı "aile"den kesin bir eşleşme varsa kabul edilir.
_FAMILIES: dict[str, str] = {
    "software": "tech",
    "cybersecurity": "tech",
    "data_ai": "tech",
    "cloud_infra": "tech",
    "product_project": "business",
    "marketing": "business",
    "sales": "business",
    "finance": "business",
    "hr": "business",
    "legal": "business",
    "operations": "business",
}


def _context_key(skill: Skill) -> str:
    """Bağlam gerektiren terimin hangi kesin eşleşmelerle doğrulanacağını belirleyen anahtar.

    Genel yetkinlikler hemen her metinde geçer ("takım çalışması"), bu yüzden bağlam sayılmaz:
    oradaki belirsiz araç adları (Slack, Zoom, Word) yalnız kendi grubundan bir eşleşmeyle doğrulanır.
    """
    if skill.domain == "general":
        return f"general:{skill.group or ''}"
    return _FAMILIES.get(skill.domain, skill.domain)


_CHAR_MAP: dict[str, str] = {
    "ı": "i", "İ": "i", "I": "i", "ş": "s", "Ş": "s", "ğ": "g", "Ğ": "g",
    "ü": "u", "Ü": "u", "ö": "o", "Ö": "o", "ç": "c", "Ç": "c",
    "â": "a", "Â": "a", "î": "i", "Î": "i", "û": "u", "Û": "u",
    "-": " ", "‐": " ", "‑": " ", "–": " ", "—": " ", "_": " ",
    "’": "'", "‘": "'", "`": "'", "´": "'",
}  # fmt: skip
_TURKISH_LETTERS = frozenset("çğıöşüÇĞİÖŞÜ")

# Katlanmış Türkçe çekim ekleri ve İngilizce çoğul ekleri; yalnız "eklenebilir" terimlerden sonra geçerlidir.
_SUFFIXES: frozenset[str] = frozenset(
    [
        "s",
        "es",
        "e",
        "a",
        "ye",
        "ya",
        "i",
        "u",
        "yi",
        "yu",
        "in",
        "un",
        "nin",
        "nun",
        "de",
        "da",
        "te",
        "ta",
        "den",
        "dan",
        "ten",
        "tan",
        "deki",
        "daki",
        "le",
        "la",
        "yle",
        "yla",
        "ler",
        "lar",
        "leri",
        "lari",
        "lerin",
        "larin",
        "lerde",
        "larda",
        "lerden",
        "lardan",
        "lere",
        "lara",
        "lerini",
        "larini",
        "lerinde",
        "larinda",
        "si",
        "su",
        "sini",
        "sunu",
        "sine",
        "suna",
        "sinde",
        "sunda",
        "sinden",
        "sundan",
        "sinin",
        "sunun",
        "ni",
        "nu",
        "ne",
        "na",
        "nde",
        "nda",
        "nden",
        "ndan",
        "ndeki",
        "ndaki",
        "nin",
        "dir",
        "dur",
        "tir",
        "tur",
    ]
)
_MAX_SUFFIX = max(len(s) for s in _SUFFIXES)
_MIN_SUFFIXABLE_LENGTH = 7

_TOKEN_RE = re.compile(r"\w+")
_SINGLE_PREV = frozenset(" ,(/;:|•·[")
_SINGLE_NEXT = frozenset(" ,)/;|]")


@dataclass(frozen=True, slots=True)
class Skill:
    """Sözlükteki kanonik beceri."""

    name: str
    domain: str
    group: str | None = None


@dataclass(frozen=True, slots=True)
class SkillHit:
    """Metinde bulunan beceri: kanonik ad, alan, eşleşen metin ve konum (özgün metindeki indeksler)."""

    name: str
    domain: str
    matched: str
    start: int
    end: int
    count: int = 1
    group: str | None = None


@dataclass(frozen=True, slots=True)
class _Alias:
    folded: str
    lead: int  # ilk sözcük karakterinden önceki karakter sayısı (".net" için 1)
    skill: Skill
    exact: str | None  # doluysa özgün metinle harfi harfine eşleşmeli
    needs_context: bool
    suffixable: bool
    single: bool  # tek karakterli terim (C, R): komşu karakter kuralı sıkıdır


@dataclass(slots=True)
class _Dictionary:
    skills: dict[str, Skill]  # kanonik ad -> Skill
    index: dict[str, list[_Alias]]  # ilk sözcük -> terimler
    stems: dict[str, list[_Alias]]  # tek sözcüklü, ek alabilen terimler
    lookup: dict[str, Skill]  # katlanmış ad/takma ad -> Skill
    conflicts: list[str]


def _fold_char(ch: str) -> str:
    mapped = _CHAR_MAP.get(ch)
    if mapped is not None:
        return mapped
    lowered = ch.lower()
    if len(lowered) != 1:
        return ch
    return " " if lowered.isspace() else lowered


def _fold(text: str) -> str:
    """Eşleştirme için katlama: Türkçe harfler ASCII'ye, tire/alt çizgi boşluğa, boşluklar teke."""
    return " ".join("".join(_fold_char(ch) for ch in text if not unicodedata.combining(ch)).split())


def _fold_with_map(text: str) -> tuple[str, list[int]]:
    """Katlanmış metin ve her karakterinin özgün metindeki konumu (sonda bir bitiş nöbetçisi)."""
    out: list[str] = []
    positions: list[int] = []
    previous_space = True
    for i, ch in enumerate(text):
        # Ayrışık (NFD) metinde harf + birleşen işaret gelir (PDF çıkarımı, macOS panosu). İşaret
        # atlanır; taban harf, bileşik harfle aynı ASCII'ye katlanır ve konumlar özgün metinde kalır.
        if unicodedata.combining(ch):
            continue
        c = _fold_char(ch)
        if c == " ":
            if previous_space:
                continue
            previous_space = True
        else:
            previous_space = False
        out.append(c)
        positions.append(i)
    if out and out[-1] == " ":
        out.pop()
        positions.pop()
    positions.append(len(text))
    return "".join(out), positions


def _original_end(text: str, positions: list[int], end: int) -> int:
    """Katlanmış `end` (hariç) konumunun özgün metindeki karşılığı; son harfin birleşen işaretleri dahil."""
    stop = positions[end - 1] + 1
    while stop < len(text) and unicodedata.combining(text[stop]):
        stop += 1
    return stop


def _make_alias(term: str, skill: Skill, *, force_plain: bool = False) -> _Alias | None:
    exact = needs_context = forced_suffix = False
    while term[:1] in "=~+" and len(term) > 1 and not force_plain:
        marker, term = term[0], term[1:].strip()
        exact = exact or marker == "="
        needs_context = needs_context or marker == "~"
        forced_suffix = forced_suffix or marker == "+"
    raw = unicodedata.normalize("NFC", " ".join(term.split()))
    folded = _fold(raw)
    match = _TOKEN_RE.search(folded)
    if not folded or match is None:
        return None
    letters = sum(1 for ch in folded if ch.isalnum())
    suffixable = forced_suffix or (
        not exact
        and (letters >= _MIN_SUFFIXABLE_LENGTH or " " in folded or bool(_TURKISH_LETTERS.intersection(raw)))
        and folded[-1].isalpha()
    )
    return _Alias(
        folded=folded,
        lead=match.start(),
        skill=skill,
        exact=raw if exact else None,
        needs_context=needs_context,
        suffixable=suffixable,
        single=len(folded) == 1,
    )


def _add_alias(dictionary: _Dictionary, alias: _Alias) -> None:
    first = _TOKEN_RE.search(alias.folded)
    assert first is not None
    bucket = dictionary.index.setdefault(first.group(), [])
    for existing in bucket:
        if existing.folded == alias.folded and existing.exact == alias.exact:
            if existing.skill.name != alias.skill.name and not (
                existing.needs_context and alias.needs_context
            ):
                dictionary.conflicts.append(f"{alias.folded!r}: {existing.skill.name} / {alias.skill.name}")
                return
            if existing.skill.name == alias.skill.name:
                return
    bucket.append(alias)
    if alias.suffixable and " " not in alias.folded and alias.lead == 0 and alias.folded.isalnum():
        dictionary.stems.setdefault(alias.folded, []).append(alias)
    dictionary.lookup.setdefault(alias.folded, alias.skill)


def _parse_line(line: str) -> tuple[str, list[str]]:
    name, _, rest = line.partition("|")
    aliases = [a.strip() for a in rest.split(",") if a.strip()]
    return name.strip(), aliases


def _load_file(dictionary: _Dictionary, domain: str, path: Path) -> None:
    group: str | None = None
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("[") and line.endswith("]"):
            group = line[1:-1].strip() or None
            continue
        marked_name, aliases = _parse_line(line)
        name = marked_name.lstrip("=~+").strip()
        if not name:
            continue
        if name in dictionary.skills:
            dictionary.conflicts.append(f"yinelenen kanonik ad: {name}")
            continue
        skill = Skill(name=name, domain=domain, group=group)
        dictionary.skills[name] = skill
        for term in [marked_name, *aliases]:
            alias = _make_alias(term, skill)
            if alias is not None:
                _add_alias(dictionary, alias)


@lru_cache(maxsize=1)
def _dictionary() -> _Dictionary:
    dictionary = _Dictionary(skills={}, index={}, stems={}, lookup={}, conflicts=[])
    for domain in DOMAINS:
        path = DATA_DIR / f"{domain}.txt"
        if path.is_file():
            _load_file(dictionary, domain, path)
    return dictionary


@lru_cache(maxsize=1)
def _stopwords() -> frozenset[str]:
    path = DATA_DIR / "_stopwords.txt"
    words: set[str] = set()
    if path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.startswith("#"):
                words.update(_fold(word) for word in line.split())
    return frozenset(words)


def _custom_aliases(user_id: int) -> list[_Alias]:
    """Kullanıcının `Preference "custom_skills"` içindeki terimleri.

    Değer bir listedir; öğe ya düz metin ya da `{"name": ..., "aliases": [...]}` sözlüğüdür.
    """
    from app.core.prefs import get_pref

    raw = get_pref(user_id, CUSTOM_PREFERENCE_KEY, [])
    aliases: list[_Alias] = []
    if not isinstance(raw, list):
        return aliases
    for item in raw[:500]:
        if isinstance(item, str):
            name, extra = item, []
        elif isinstance(item, dict) and isinstance(item.get("name"), str):
            name = item["name"]
            extra = [a for a in item.get("aliases", []) if isinstance(a, str)]
        else:
            continue
        name = " ".join(name.split())[:120]
        if not name:
            continue
        skill = Skill(name=name, domain=CUSTOM_DOMAIN)
        for term in [name, *extra]:
            alias = _make_alias(term, skill, force_plain=True)
            if alias is not None:
                aliases.append(alias)
    return aliases


@dataclass(frozen=True, slots=True)
class _Candidate:
    start: int
    end: int
    alias: _Alias


def _match_at(
    folded: str, original: str, positions: list[int], start: int, alias: _Alias
) -> _Candidate | None:
    n = len(folded)
    if start < 0 or not folded.startswith(alias.folded, start):
        return None
    end = start + len(alias.folded)
    prev = folded[start - 1] if start > 0 else ""
    nxt = folded[end] if end < n else ""
    if prev.isalnum() or prev == "@":
        return None
    if alias.single:
        if prev and prev not in _SINGLE_PREV:
            return None
        # Cümle sonu noktası kabul edilir; "C. Yılmaz" gibi kısaltmalar edilmez.
        if nxt and nxt not in _SINGLE_NEXT and not (nxt == "." and end + 1 >= n):
            return None
    elif nxt.isalnum():
        if not alias.suffixable:
            return None
        stop = end
        while stop < n and folded[stop].isalpha():
            stop += 1
        if (stop < n and folded[stop].isdigit()) or folded[end:stop] not in _SUFFIXES:
            return None
    elif nxt and nxt in "+#" and alias.folded[-1].isalnum():
        return None
    if alias.exact is not None:
        surface = original[positions[start] : _original_end(original, positions, end)]
        if surface != alias.exact and unicodedata.normalize("NFC", surface) != alias.exact:
            return None
    return _Candidate(start=start, end=end, alias=alias)


def _candidates(folded: str, original: str, positions: list[int], extra: list[_Alias]) -> list[_Candidate]:
    dictionary = _dictionary()
    index, stems = dictionary.index, dictionary.stems
    extra_index: dict[str, list[_Alias]] = {}
    for alias in extra:
        first = _TOKEN_RE.search(alias.folded)
        if first is not None:
            extra_index.setdefault(first.group(), []).append(alias)

    found: list[_Candidate] = []
    for token in _TOKEN_RE.finditer(folded):
        word, at = token.group(), token.start()
        options = list(index.get(word, ()))
        if extra_index:
            options.extend(extra_index.get(word, ()))
        # "muhasebede" -> "muhasebe" + "de": tek sözcüklü, ek alabilen terimler gövdeden bulunur.
        for cut in range(1, min(_MAX_SUFFIX, len(word) - 3) + 1):
            if word[-cut:] in _SUFFIXES:
                stem = word[:-cut]
                options.extend(stems.get(stem, ()))
                if extra_index:
                    options.extend(a for a in extra_index.get(stem, ()) if a.suffixable and a.folded == stem)
        for alias in options:
            candidate = _match_at(folded, original, positions, at - alias.lead, alias)
            if candidate is not None:
                found.append(candidate)
    return found


def _resolve_overlaps(
    candidates: list[_Candidate], taken: list[_Candidate] | None = None
) -> list[_Candidate]:
    """Çakışanlardan en uzunu (eşitse önce geleni) tutar."""
    kept: list[_Candidate] = list(taken or [])
    result: list[_Candidate] = []
    for cand in sorted(candidates, key=lambda c: (-(c.end - c.start), c.start)):
        if any(cand.start < other.end and other.start < cand.end for other in kept):
            continue
        kept.append(cand)
        result.append(cand)
    return result


def extract_skills(
    text: str | None, user_id: int | None = None, *, all_occurrences: bool = False
) -> list[SkillHit]:
    """Metindeki becerileri bulur; ilk geçiş sırasıyla, her kanonik ad bir kez (`count` geçiş sayısı).

    - Sözcük sınırına duyarlıdır; `C++`, `C#`, `.NET`, `Node.js`, `ISO 27001` gibi adları tanır.
    - Türkçe ekleri (`Python'da`, `muhasebede`) ve İ/ı farklarını tolere eder.
    - Belirsiz kısa terimler (`Go`, `R`, `IR`, `SOC`) yalnız doğru yazımla ve/veya aynı alandan başka bir
      beceri eşlik ediyorsa kabul edilir.
    - `user_id` verilirse kullanıcının özel terimleri (`Preference "custom_skills"`) de eşleşir.
    - `all_occurrences=True` her geçişi ayrı `SkillHit` olarak döndürür (metin vurgulama için).
    """
    if not text:
        return []
    folded, positions = _fold_with_map(text)
    if not folded:
        return []
    extra = _custom_aliases(user_id) if user_id is not None else []
    candidates = _candidates(folded, text, positions, extra)

    plain = _resolve_overlaps([c for c in candidates if not c.alias.needs_context])
    families = {_context_key(c.alias.skill) for c in plain}
    whole = len(folded)
    contextual = [
        c
        for c in candidates
        if c.alias.needs_context
        and (_context_key(c.alias.skill) in families or (c.start == 0 and c.end == whole))
    ]
    chosen = sorted(plain + _resolve_overlaps(contextual, taken=plain), key=lambda c: c.start)

    hits: list[SkillHit] = []
    for cand in chosen:
        skill = cand.alias.skill
        start, end = positions[cand.start], _original_end(text, positions, cand.end)
        hits.append(
            SkillHit(
                name=skill.name,
                domain=skill.domain,
                matched=text[start:end],
                start=start,
                end=end,
                group=skill.group,
            )
        )
    if all_occurrences:
        return hits
    counts = Counter(hit.name for hit in hits)
    unique: dict[str, SkillHit] = {}
    for hit in hits:
        if hit.name not in unique:
            unique[hit.name] = replace(hit, count=counts[hit.name])
    return list(unique.values())


def skill_names(text: str | None, user_id: int | None = None) -> list[str]:
    """`extract_skills` sonucunun yalnız kanonik adları."""
    return [hit.name for hit in extract_skills(text, user_id)]


def canonical(name: str | None) -> str | None:
    """Ad ya da takma addan kanonik beceri adı (`"k8s"` -> `"Kubernetes"`); sözlükte yoksa None."""
    if not name:
        return None
    skill = _dictionary().lookup.get(_fold(name))
    return skill.name if skill else None


def domain_of(name: str | None) -> str | None:
    """Becerinin alan anahtarı (`"Splunk"` -> `"cybersecurity"`); sözlükte yoksa None."""
    if not name:
        return None
    skill = _dictionary().lookup.get(_fold(name))
    return skill.domain if skill else None


def domain_label(domain: str | None) -> str:
    """Alan anahtarının Türkçe etiketi; özel terimler için "Kendi terimlerim"."""
    if domain == CUSTOM_DOMAIN:
        return "Kendi terimlerim"
    return DOMAINS.get(domain or "", "Diğer")


def all_skills(domain: str | None = None) -> list[Skill]:
    """Sözlükteki tüm kanonik beceriler (isteğe bağlı alan süzgeciyle), dosya sırasıyla."""
    skills = _dictionary().skills.values()
    return [s for s in skills if domain is None or s.domain == domain]


def search_skills(query: str | None, limit: int = 20, domain: str | None = None) -> list[Skill]:
    """Otomatik tamamlama: önce adı sorguyla başlayanlar, sonra içerenler (Türkçe duyarsız)."""
    needle = _fold(query or "")
    if not needle:
        return []
    starts: list[Skill] = []
    contains: list[Skill] = []
    seen: set[str] = set()
    for folded, skill in _dictionary().lookup.items():
        if skill.name in seen or (domain is not None and skill.domain != domain):
            continue
        if folded.startswith(needle):
            starts.append(skill)
            seen.add(skill.name)
        elif needle in folded:
            contains.append(skill)
            seen.add(skill.name)
    starts.sort(key=lambda s: len(s.name))
    return (starts + [s for s in contains if s not in starts])[:limit]


def dictionary_conflicts() -> list[str]:
    """Sözlük verisindeki çakışmalar (aynı terimin iki kesin beceriye gitmesi); boş olmalıdır."""
    return list(_dictionary().conflicts)


_WORD_RE = re.compile(r"[^\W\d_]{2,}(?:[+#]{1,2})?")
_SEGMENT_RE = re.compile(r"[.,;:!?()\[\]{}\n\r\t|/•·\"“”]+")


def extract_keywords(text: str | None, limit: int = 30) -> list[str]:
    """Sözlük dışı alanlar için istatistiksel anahtar sözcük çıkarımı (yedek yöntem).

    Türkçe ve İngilizce durak sözcükleri ile ilan kalıp sözcüklerini ayıklar; sık geçen tek
    sözcükleri ve en az iki kez geçen ikili öbekleri sıklık sırasıyla, küçük harfle döndürür.
    """
    if not text or limit <= 0:
        return []
    from app.core.text import tr_lower

    text = unicodedata.normalize("NFC", text)  # ayrışık metinde birleşen işaretler sözcüğü bölmesin
    stop = _stopwords()
    unigrams: Counter[str] = Counter()
    bigrams: Counter[tuple[str, str]] = Counter()
    surface: dict[str, str] = {}
    order: dict[str, int] = {}
    position = 0
    for segment in _SEGMENT_RE.split(text):
        previous: str | None = None
        for word in _WORD_RE.findall(segment):
            # Türkçe küçültme (I -> ı) yalnız Türkçe harf içeren sözcüğe uygulanır; yoksa İngilizce
            # metin "ıncident", "sıem" diye gösterilirdi.
            lowered = tr_lower(word) if _TURKISH_LETTERS.intersection(word) else word.lower()
            key = _fold(lowered)
            position += 1
            if len(key) < 3 or key in stop:
                previous = None
                continue
            unigrams[key] += 1
            surface.setdefault(key, lowered)
            order.setdefault(key, position)
            if previous is not None:
                bigrams[(previous, key)] += 1
            previous = key

    scored: list[tuple[float, int, str]] = []
    covered: Counter[str] = Counter()
    for (first, second), count in bigrams.items():
        if count >= 2:
            scored.append((count * 2.0, order[first], f"{surface[first]} {surface[second]}"))
            covered[first] += count
            covered[second] += count
    for key, count in unigrams.items():
        # Tüm geçişleri seçilmiş bir öbeğin içindeyse sözcüğü ayrıca listeleme.
        if covered[key] >= count:
            continue
        scored.append((float(count), order[key], surface[key]))
    scored.sort(key=lambda item: (-item[0], item[1]))
    return [phrase for _, _, phrase in scored[:limit]]

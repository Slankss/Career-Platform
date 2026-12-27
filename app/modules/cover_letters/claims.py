"""Ön yazıdaki iddiaların CV'ye karşı kodla denetlenmesi.

LLM çıktısı (ve istenirse kullanıcının kendi metni) taranır: yazıda geçen beceri, sertifika, kurum adı,
unvan, sayı ve yıllardan CV'de karşılığı olmayanlar "CV'nizde bulunmayan iddia" olarak listelenir. Denetim
bilerek kuşkucudur: emin olunamayan özel ad işaretlenir, son kararı kullanıcı verir.

Başvurulan şirketin adı, ilanın unvanı ve şirket özeti yazıda anılabilir; bunlar iddia sayılmaz
(`context`). Ancak "şu unvanla çalıştım" kalıbı bağlamdaki unvan için de CV'de aranır.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Final

from app.core import skills
from app.core.text import fold
from app.modules.cover_letters import generator
from app.modules.cover_letters.facts import CvFacts

KIND_SKILL: Final = "skill"
KIND_CERTIFICATE: Final = "certificate"
KIND_NAME: Final = "name"
KIND_TITLE: Final = "title"
KIND_NUMBER: Final = "number"
KIND_YEAR: Final = "year"

KIND_LABELS: dict[str, str] = {
    KIND_SKILL: "Beceri",
    KIND_CERTIFICATE: "Sertifika",
    KIND_NAME: "Kurum ya da özel ad",
    KIND_TITLE: "Unvan",
    KIND_NUMBER: "Sayı",
    KIND_YEAR: "Yıl",
}

#: Kişisel özellik anlatan genel yetkinlikler (iletişim, takım çalışması) doğrulanabilir olgu değildir.
_UNCHECKED_DOMAINS = frozenset({"general"})
_CERTIFICATE_DOMAIN = "certifications"
_MIN_CONTEXT_LENGTH = 3
_MIN_STEM = 4
_SUFFIX_TOLERANCE = 3
_TITLE_CORE = 2

_WORD_RE = re.compile(r"[^\W_]+(?:[-&][^\W_]+)*")
_NUMBER_RE = re.compile(r"\d+(?:[.,]\d+)*")
_YEAR_RE = re.compile(r"(?:19|20)\d\d")
_SENTENCE_END = ".!?:;\n"
_TITLE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"((?:[^\W_]+[ \t]+){1,6})olarak[ \t]+(?:çalış|görev|hizmet)", re.IGNORECASE),
    re.compile(
        r"\b(?:worked|served|working|serving|work)[ \t]+as[ \t]+(?:an?[ \t]+|the[ \t]+)?"
        r"((?:[^\W_]+[ \t]*){1,6}?)(?=[ \t]+(?:at|for|in|with|where)\b|[,.;\n]|$)",
        re.IGNORECASE,
    ),
)
_EXTRA_STOP_WORDS = (
    "I Ben Türkçe İngilizce Almanca Fransızca English Turkish German French Türkiye "
    "Ocak Şubat Mart Nisan Mayıs Haziran Temmuz Ağustos Eylül Ekim Kasım Aralık "
    "January February March April May June July August September October November December "
    "Dear Sayın Merhaba Hello Hi Sincerely Regards Saygılarımla Bay Bayan Mr Ms Mrs Dr "
    "CV LinkedIn"
)
#: Cümleyi açan sıradan sözcükler: ardından gelen özel adın parçası sayılmaz ("Ayrıca Delta Lojistik").
_OPENER_WORDS = (
    "Ayrıca Özellikle Bununla Bunun Bu Şu O Halen Hâlâ Daha Son İlk Önce Sonra Şimdi "
    "Ardından Böylece Kısaca Örneğin Aynı Her Tüm Hem Ve Ancak Fakat Ama Çünkü Önceki "
    "Geçmişte Bugün Yine Buna Burada "
    "At In On During While As With My The A An Additionally Furthermore Moreover Currently "
    "Previously Since After Before Through Throughout Also When For From Most Recently "
    "Earlier Later Then There Here This That These Those Our Your And But However Because "
    "Although"
)
_OPENERS = frozenset(fold(word) for word in _OPENER_WORDS.split())
_APOSTROPHES = "'’"


@dataclass(frozen=True, slots=True)
class Claim:
    kind: str
    text: str

    @property
    def label(self) -> str:
        return KIND_LABELS.get(self.kind, "İddia")

    def to_dict(self) -> dict[str, str]:
        return {"kind": self.kind, "text": self.text}


def _words(text: str) -> list[str]:
    return [fold(match.group()) for match in _WORD_RE.finditer(text)]


def _template_words() -> frozenset[str]:
    """Taslak üreticinin kendi kalıplarındaki sözcükler: büyük harfle başlasalar da özel ad değildir."""
    texts: list[str] = [_EXTRA_STOP_WORDS]
    for phrases in generator.PHRASES.values():
        texts.extend([phrases.greeting, *phrases.openings, phrases.closing, phrases.sign_off])
    for wording in generator.WORDING.values():
        texts.extend(str(getattr(wording, name)) for name in wording.__slots__)
    return frozenset(word for text in texts for word in _words(text))


_STOP_WORDS = _template_words()


class _Corpus:
    """CV metni ile izin verilen bağlamın aranabilir hali."""

    def __init__(self, facts: CvFacts, context: tuple[str, ...]):
        self.facts = facts
        self.cv_text = fold(facts.text)
        self.cv_words = f" {' '.join(_words(facts.text))} "
        joined = "\n".join((facts.text, *context))
        self.numbers = frozenset(_digits(match.group()) for match in _NUMBER_RE.finditer(joined))

    def has_word(self, word: str) -> bool:
        """Sözcük CV'de geçiyor mu? Türkçe ekler için sondan birkaç harf hoş görülür."""
        key = fold(word)
        if key in _STOP_WORDS:
            return True
        stem = key[: max(_MIN_STEM, len(key) - _SUFFIX_TOLERANCE)]
        return f" {stem}" in self.cv_words

    def has_phrase(self, phrase: str) -> bool:
        return fold(phrase) in self.cv_text


def _digits(value: str) -> str:
    return re.sub(r"\D", "", value)


def _mask(text: str, spans: list[tuple[int, int]]) -> str:
    chars = list(text)
    for start, end in spans:
        for index in range(max(0, start), min(len(chars), end)):
            if chars[index] != "\n":
                chars[index] = " "
    return "".join(chars)


def _context_spans(text: str, context: tuple[str, ...]) -> list[tuple[int, int]]:
    spans = []
    for item in context:
        item = item.strip()
        if len(item) < _MIN_CONTEXT_LENGTH:
            continue
        spans.extend(match.span() for match in re.finditer(re.escape(item), text, re.IGNORECASE))
    return spans


def _skill_claims(
    text: str, corpus: _Corpus, user_id: int | None
) -> tuple[list[Claim], list[tuple[int, int]]]:
    claims, spans = [], []
    for hit in skills.extract_skills(text, user_id, all_occurrences=True):
        spans.append((hit.start, hit.end))
        if hit.domain in _UNCHECKED_DOMAINS:
            continue
        if corpus.facts.has_skill(hit.name) or corpus.has_phrase(hit.matched):
            continue
        kind = KIND_CERTIFICATE if hit.domain == _CERTIFICATE_DOMAIN else KIND_SKILL
        claims.append(Claim(kind, hit.name))
    return claims, spans


def _number_claims(text: str, corpus: _Corpus) -> list[Claim]:
    claims = []
    for match in _NUMBER_RE.finditer(text):
        raw = match.group()
        if _digits(raw) in corpus.numbers:
            continue
        claims.append(Claim(KIND_YEAR if _YEAR_RE.fullmatch(raw) else KIND_NUMBER, raw))
    return claims


@dataclass(slots=True)
class _Run:
    """Büyük harfle başlayan ardışık sözcük öbeği."""

    words: list[str]
    at_start: bool
    #: Öbek kesme işaretiyle ek almış ("Acme'de"): Türkçede ve İngilizcede özel ad işaretidir.
    suffixed: bool = False

    def checked(self) -> list[str]:
        """CV'de aranacak sözcükler.

        Cümle başındaki tek sözcük sıradan bir sözcük olabilir; kesme işaretiyle ek almadıysa sınanmaz.
        Cümleyi açan bağlaç ve zarflar da ("Ayrıca", "During") özel adın parçası değildir.
        """
        if not self.at_start:
            return self.words
        if fold(self.words[0]) in _OPENERS:
            return self.words[1:]
        return self.words if len(self.words) > 1 or self.suffixed else []


def _capitalised_runs(text: str) -> list[_Run]:
    runs: list[_Run] = []
    current: _Run | None = None
    previous_end = 0
    for match in _WORD_RE.finditer(text):
        word, gap = match.group(), text[previous_end : match.start()]
        previous_end = match.end()
        if not word[0].isupper():
            current = None
            continue
        if current is not None and gap != "" and gap.strip(" \t") == "":
            current.words.append(word)
        else:
            before = text[: match.start()].rstrip(" \t")
            current = _Run([word], at_start=not before or before[-1] in _SENTENCE_END)
            runs.append(current)
        current.suffixed = text[match.end() : match.end() + 1] in _APOSTROPHES and match.end() < len(text)
    return runs


def _name_claims(text: str, corpus: _Corpus, skill_words: frozenset[str]) -> list[Claim]:
    """Özel ad iddiaları. Beceri olarak tanınan sözcükler (`skill_words`) ayrıca denetlendiği için burada
    bilinen sayılır; yine de öbeğin parçası kalır ki "Acme Lojistik" tek sözcüğe bölünüp gözden kaçmasın."""
    claims = []
    for run in _capitalised_runs(text):
        checked = [word for word in run.checked() if fold(word) not in skill_words]
        if checked and not all(corpus.has_word(word) for word in checked):
            claims.append(Claim(KIND_NAME, " ".join(run.words)))
    return claims


def _title_words(words: list[str]) -> list[str]:
    """ "olarak çalıştım" kalıbından önceki sözcüklerden unvanı oluşturanlar.

    Kalıp sözcükleri ("bünyesinde") ve ek kalıntıları ("Bankası'nda" -> "nda") unvana dahil edilmez.
    """
    for index in range(len(words) - 1, -1, -1):
        if fold(words[index]) in _STOP_WORDS:
            words = words[index + 1 :]
            break
    core = words[-_TITLE_CORE:]
    if len(core) == _TITLE_CORE and core[0].islower() and core[1][:1].isupper():
        core = core[1:]
    return core


def _title_claims(text: str, corpus: _Corpus) -> list[Claim]:
    claims = []
    for pattern in _TITLE_PATTERNS:
        for match in pattern.finditer(text):
            core = _title_words(match.group(1).split())
            if core and not corpus.has_phrase(" ".join(core)):
                claims.append(Claim(KIND_TITLE, " ".join(core)))
    return claims


def _unique(claims: list[Claim]) -> list[Claim]:
    seen: set[str] = set()
    result = []
    for claim in claims:
        key = fold(claim.text)
        # Aynı metin hem beceri hem özel ad olarak yakalanabilir; ilk (daha belirli) tür kalır.
        if key and key not in seen:
            seen.add(key)
            result.append(claim)
    return result


def find_unsupported_claims(
    text: str | None, facts: CvFacts, context: tuple[str, ...] = (), user_id: int | None = None
) -> list[Claim]:
    """Yazıda geçip CV'de karşılığı bulunmayan iddialar (yazıdaki sırayla değil, türe göre)."""
    if not text or not text.strip():
        return []
    corpus = _Corpus(facts, tuple(item for item in context if item))
    titles = _title_claims(text, corpus)
    masked = _mask(text, _context_spans(text, context))
    skill_claims, skill_spans = _skill_claims(masked, corpus, user_id)
    plain = _mask(masked, skill_spans)
    skill_words = frozenset(word for start, end in skill_spans for word in _words(masked[start:end]))
    names = _name_claims(masked, corpus, skill_words)
    return _unique([*titles, *skill_claims, *names, *_number_claims(plain, corpus)])

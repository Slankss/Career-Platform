"""İlan ile kullanıcının kariyer profili ve temel CV'si arasındaki eşleşme.

Sonuç açıklanabilirdir: hangi beceriler eşleşti, hangileri eksik, unvan/kıdem/konum/çalışma biçimi uyuyor
mu. Uydurma bir yüzde üretilmez; sıralama için kullanılan `rank` yalnız iç sıralama anahtarıdır ve
kullanıcıya gösterilmez. Sözlüğün az beceri bulduğu mesleklerde anahtar sözcük karşılaştırmasına düşülür.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import ColumnElement, Select, and_, exists, func, or_, select

from app.core import skills as skill_dictionary
from app.core.enums import Seniority, TrEligible, WorkplaceType, status_meta
from app.core.profile import CareerProfile, get_career_profile
from app.core.text import fold
from app.extensions import db
from app.models.job import JobPosting
from app.modules.jobs import bridge, search

#: Sözlük bundan az beceri bulursa ilanın anahtar sözcükleri de karşılaştırılır.
MIN_DICTIONARY_SKILLS = 3
KEYWORD_LIMIT = 12
TEXT_SCAN_CHARS = 6000
#: Toplu sıralamada taranan metin (tam karşılaştırma yalnız gösterilen sayfa için yapılır).
RANK_SCAN_CHARS = 1200
#: Uygunluk sıralaması en yeni bu kadar aday içinden yapılır (istek süresi sınırlı kalsın diye).
CANDIDATE_LIMIT = 400
MIN_TITLE_TOKEN = 3

_SENIORITY_ORDER: tuple[str, ...] = tuple(member.value for member in Seniority)
_MATCH, _PARTIAL, _MISSING = "match", "partial", "missing"
_FIT_WEIGHTS: dict[str, dict[str, float]] = {
    "title": {_MATCH: 4.0, _PARTIAL: 2.0, _MISSING: 0.0},
    "seniority": {_MATCH: 1.0, _PARTIAL: 0.5, _MISSING: -1.0},
    "location": {_MATCH: 1.0, _PARTIAL: 0.5, _MISSING: -2.0},
    "workplace": {_MATCH: 1.0, _PARTIAL: 0.0, _MISSING: -1.0},
}
_EXCLUDED_PENALTY = 100.0
_BASIS_NOUNS = {"skills": "becerinin", "mixed": "beceri ve anahtar sözcüğün", "keywords": "anahtar sözcüğün"}
_KEYWORD_DETAIL = "İlanda geçen sözcük"
#: Katlanmış metnin sözcük parçaları ("e-fatura" -> e, fatura).
_TOKEN_RE = re.compile(r"[a-z0-9]+")


@dataclass(frozen=True, slots=True)
class UserContext:
    """Eşleşmede kullanılan kullanıcı verisi; istek başına bir kez kurulur."""

    user_id: int
    profile: CareerProfile
    #: Katlanmış ad -> gösterilecek ad (profil becerileri + temel CV'nin becerileri).
    skills: dict[str, str]
    #: Katlanmış CV metni + profil terimleri (anahtar sözcük karşılaştırması için).
    text: str
    #: Hedef unvanların katlanmış sözcükleri.
    titles: tuple[tuple[str, ...], ...]
    exclude: tuple[str, ...]

    @property
    def has_skills(self) -> bool:
        return bool(self.skills)

    @property
    def has_targets(self) -> bool:
        return bool(self.skills or self.titles)


@dataclass(frozen=True, slots=True)
class Fit:
    """Tek bir ölçütün (unvan, kıdem, konum, çalışma biçimi) sonucu."""

    key: str
    label: str
    state: str
    detail: str


@dataclass(slots=True)
class MatchResult:
    matched: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    #: "skills": beceri sözlüğü; "keywords": sözlük beceri bulamadı, yalnız ilan metnindeki sözcükler;
    #: "mixed": sözlük az beceri buldu, liste ilan metnindeki sözcüklerle genişletildi;
    #: "none": karşılaştırılacak şey yok.
    basis: str = "none"
    fits: list[Fit] = field(default_factory=list)
    excluded: list[str] = field(default_factory=list)
    rank: float = 0.0
    #: `matched` + `missing` içinde sözlük becerisi OLMAYAN, ilan metninden çıkarılmış sözcükler.
    keywords: list[str] = field(default_factory=list)

    @property
    def total(self) -> int:
        return len(self.matched) + len(self.missing)

    @property
    def missing_skills(self) -> list[str]:
        """Eksiklerden yalnız sözlük becerisi olanlar (ilan metninden çıkarılan sözcükler hariç)."""
        words = set(self.keywords)
        return [name for name in self.missing if name not in words]

    @property
    def summary(self) -> str:
        """Kısa özet: "12 becerinin 8'i eşleşiyor". Yüzde verilmez."""
        if not self.total:
            return "İlanda karşılaştırılacak beceri bulunamadı"
        noun = _BASIS_NOUNS.get(self.basis, "anahtar sözcüğün")
        count = len(self.matched)
        if count == 0:
            return f"{self.total} {noun} hiçbiri eşleşmiyor"
        if count == self.total:
            return f"{self.total} {noun} tümü eşleşiyor"
        return f"{self.total} {noun} {count}{number_suffix(count)} eşleşiyor"

    def diff_items(self) -> list[dict[str, Any]]:
        """`ui.diff_list` öğeleri: önce ölçütler, sonra eşleşen ve eksik beceriler."""
        items: list[dict[str, Any]] = [
            {"kind": fit.state, "text": fit.label, "detail": fit.detail} for fit in self.fits
        ]
        items += [
            {"kind": "missing", "text": f"Hariç tuttuğunuz sözcük: {word}", "detail": "İlanda geçiyor"}
            for word in self.excluded
        ]
        # İlan metninden çıkarılan sözcük beceri değildir; "eksik beceri" gibi okunmasın diye adlandırılır.
        words = set(self.keywords)
        for kind, names in (("match", self.matched), ("missing", self.missing)):
            for name in names:
                item: dict[str, Any] = {"kind": kind, "text": name}
                if name in words:
                    item["detail"] = _KEYWORD_DETAIL
                items.append(item)
        return items

    def to_dict(self) -> dict[str, Any]:
        """Kaydedilen ilanda saklanan özet (`SavedJob.match`)."""
        return {
            "matched": list(self.matched),
            "missing": list(self.missing),
            "basis": self.basis,
            "summary": self.summary,
            "fits": [{"key": f.key, "state": f.state, "detail": f.detail} for f in self.fits],
            "excluded": list(self.excluded),
        }


_UNIT_SUFFIX = {1: "'i", 2: "'si", 3: "'ü", 4: "'ü", 5: "'i", 6: "'sı", 7: "'si", 8: "'i", 9: "'u"}
_TENS_SUFFIX = {1: "'u", 2: "'si", 3: "'u", 4: "'ı", 5: "'si", 6: "'ı", 7: "'i", 8: "'i", 9: "'ı"}


def number_suffix(number: int) -> str:
    """Sayıya gelen iyelik eki: 8'i, 3'ü, 6'sı, 10'u, 40'ı, 100'ü."""
    number = abs(int(number))
    if number == 0:
        return "'ı"
    if number % 10:
        return _UNIT_SUFFIX[number % 10]
    if number % 100:
        return _TENS_SUFFIX[(number // 10) % 10]
    return "'ü" if number % 1000 else "'i"


# --- Kullanıcı bağlamı ------------------------------------------------------------------------------


def _skill_map(names: Iterable[str]) -> dict[str, str]:
    result: dict[str, str] = {}
    for raw in names:
        name = skill_dictionary.canonical(raw) or raw
        key = fold(name)
        if key and key not in result:
            result[key] = name
    return result


def build_context(user_id: int) -> UserContext:
    profile = get_career_profile(user_id)
    skills = _skill_map([*profile.skills, *bridge.resume_skills(user_id)])
    text = fold(" \n ".join([bridge.resume_text(user_id), *profile.skills, *profile.target_titles]))
    titles = tuple(
        tokens
        for tokens in (
            tuple(word for word in fold(title).split() if len(word) >= MIN_TITLE_TOKEN)
            for title in profile.target_titles
        )
        if tokens
    )
    exclude = tuple(key for key in (fold(word) for word in profile.exclude_keywords) if key)
    return UserContext(
        user_id=user_id, profile=profile, skills=skills, text=text, titles=titles, exclude=exclude
    )


# --- Ölçütler ---------------------------------------------------------------------------------------


def _title_fit(job_title: str, ctx: UserContext) -> Fit | None:
    if not ctx.titles:
        return None
    words = set(job_title.split())
    best = 0.0
    for tokens in ctx.titles:
        best = max(best, sum(1 for token in tokens if token in words or token in job_title) / len(tokens))
    if best >= 1.0:
        return Fit("title", "Unvan", _MATCH, "Hedef unvanlarınızdan biriyle örtüşüyor")
    if best > 0:
        return Fit("title", "Unvan", _PARTIAL, "Hedef unvanlarınızla kısmen örtüşüyor")
    return Fit("title", "Unvan", _MISSING, "Hedef unvanlarınız arasında değil")


def _seniority_fit(job: JobPosting, ctx: UserContext) -> Fit | None:
    wanted, offered = ctx.profile.seniority, job.seniority.value if job.seniority else None
    if not wanted or not offered:
        return None
    label = status_meta("seniority", offered).label
    distance = abs(_SENIORITY_ORDER.index(wanted) - _SENIORITY_ORDER.index(offered))
    if distance == 0:
        return Fit("seniority", "Kıdem", _MATCH, f"{label}: hedefinizle aynı")
    if distance == 1:
        return Fit("seniority", "Kıdem", _PARTIAL, f"{label}: hedefinize bir basamak uzak")
    return Fit("seniority", "Kıdem", _MISSING, f"{label}: hedefinizden farklı")


def _location_fit(job: JobPosting, ctx: UserContext) -> Fit | None:
    profile = ctx.profile
    wants_tr = "TR" in profile.countries
    if job.workplace_type == WorkplaceType.REMOTE:
        if wants_tr and job.tr_eligible == TrEligible.NO:
            return Fit("location", "Konum", _MISSING, "Uzaktan, ama Türkiye'den başvuruya kapalı")
        if wants_tr and job.tr_eligible == TrEligible.YES:
            return Fit("location", "Konum", _MATCH, "Uzaktan, Türkiye'den başvurulabilir")
        return None
    if not profile.locations and not profile.countries:
        return None
    place = job.location_norm or fold(job.location_raw)
    if any(fold(city) in place for city in profile.locations if fold(city)) and place:
        return Fit("location", "Konum", _MATCH, f"{job.city or job.location_raw}: tercih ettiğiniz yerlerden")
    if job.country and job.country in profile.countries:
        state = _PARTIAL if profile.locations else _MATCH
        return Fit("location", "Konum", state, f"{job.country}: tercih ettiğiniz ülkede")
    if not place and not job.country:
        return None
    return Fit("location", "Konum", _MISSING, f"{job.location_raw or job.country}: tercihleriniz dışında")


def _workplace_fit(job: JobPosting, ctx: UserContext) -> Fit | None:
    wanted = ctx.profile.workplace_types
    if not wanted or job.workplace_type == WorkplaceType.UNKNOWN:
        return None
    label = status_meta("workplace", job.workplace_type.value).label
    if job.workplace_type.value in wanted:
        return Fit("workplace", "Çalışma biçimi", _MATCH, f"{label}: tercihinize uygun")
    return Fit("workplace", "Çalışma biçimi", _MISSING, f"{label}: tercihleriniz arasında değil")


def _excluded(job: JobPosting, body: str, ctx: UserContext) -> list[str]:
    if not ctx.exclude:
        return []
    haystack = f"{job.title_norm} {fold(job.title)} {body}"
    # Sözcük başından eşleşir ("staj" -> "stajyer"); sözcük ortası ("it" -> "edit") sayılmaz.
    return [word for word in ctx.exclude if re.search(f"(?<![a-z0-9]){re.escape(word)}", haystack)]


# --- Beceriler --------------------------------------------------------------------------------------


def _split(names: Sequence[str], ctx: UserContext, *, in_text: bool) -> tuple[list[str], list[str]]:
    matched: list[str] = []
    missing: list[str] = []
    for name in names:
        key = fold(name)
        owned = key in ctx.skills or (in_text and bool(key) and key in ctx.text)
        (matched if owned else missing).append(name)
    return matched, missing


def _job_keywords(job: JobPosting, known: Sequence[str], scan_chars: int) -> list[str]:
    """İlan metninin anahtar sözcükleri; zaten listelenen bir becerinin yinelemesi olanlar atılır.

    "Vardiyalı çalışma" becerisi listedeyken "vardiyalı" ya da "çalışma" ayrıca sayılmaz: sözcüğün
    bütün parçaları listelenen becerilerin parçalarıysa yeni bir şey söylemiyordur.
    """
    seen = {fold(name) for name in known}
    parts = {token for name in seen for token in _TOKEN_RE.findall(name)}
    words = skill_dictionary.extract_keywords(
        f"{job.title}\n{job.description_text[:scan_chars]}", KEYWORD_LIMIT
    )
    kept: list[str] = []
    for word in words:
        key = fold(word)
        tokens = _TOKEN_RE.findall(key)
        if key in seen or (tokens and all(token in parts for token in tokens)):
            continue
        kept.append(word)
    return kept


def _compare_skills(
    job: JobPosting, ctx: UserContext, scan_chars: int
) -> tuple[list[str], list[str], str, list[str]]:
    """(eşleşen, eksik, dayanak, ilan metninden gelen sözcükler)."""
    names = [str(name) for name in job.skills or [] if name]
    if len(names) >= MIN_DICTIONARY_SKILLS:
        matched, missing = _split(names, ctx, in_text=False)
        return matched, missing, "skills", []
    keywords = _job_keywords(job, names, scan_chars)
    if not names and not keywords:
        return [], [], "none", []
    matched, missing = _split(names, ctx, in_text=False)
    extra_matched, extra_missing = _split(keywords, ctx, in_text=True)
    if not keywords:
        basis = "skills"
    elif names:
        basis = "mixed"
    else:
        basis = "keywords"
    return matched + extra_matched, missing + extra_missing, basis, keywords


def _rank(result: MatchResult) -> float:
    ratio = len(result.matched) / result.total if result.total else 0.0
    score = len(result.matched) + 3.0 * ratio
    score += sum(_FIT_WEIGHTS[fit.key][fit.state] for fit in result.fits)
    return score - (_EXCLUDED_PENALTY if result.excluded else 0.0)


def match_job(job: JobPosting, ctx: UserContext, *, scan_chars: int = TEXT_SCAN_CHARS) -> MatchResult:
    """İlanı kullanıcının profili ve CV'siyle karşılaştırır. `scan_chars`: metnin taranan baş kısmı."""
    matched, missing, basis, keywords = _compare_skills(job, ctx, scan_chars)
    # Hariç tutulan sözcükler her zaman tam metinde aranır: öneri listesinden eleme buna dayanır.
    body = fold(job.description_text[:TEXT_SCAN_CHARS]) if ctx.exclude else ""
    fits = [
        fit
        for fit in (
            _title_fit(job.title_norm or fold(job.title), ctx),
            _seniority_fit(job, ctx),
            _location_fit(job, ctx),
            _workplace_fit(job, ctx),
        )
        if fit is not None
    ]
    result = MatchResult(
        matched=matched,
        missing=missing,
        basis=basis,
        fits=fits,
        excluded=_excluded(job, body, ctx),
        keywords=keywords,
    )
    result.rank = _rank(result)
    return result


# --- Aday seçimi ve sıralama ------------------------------------------------------------------------


def target_condition(ctx: UserContext) -> ColumnElement[bool] | None:
    """Kullanıcının hedeflerine uyabilecek ilanlar: unvanı hedef unvanlara benzeyen ya da becerilerinden
    birini isteyenler. Hedef yoksa None."""
    clauses: list[ColumnElement[bool]] = [
        and_(*(JobPosting.title_norm.contains(token, autoescape=True) for token in tokens))
        for tokens in ctx.titles
    ]
    names = list(ctx.skills.values())
    if names:
        item = func.json_each(JobPosting.skills).table_valued("value").alias("profile_skill")
        clauses.append(exists(select(1).select_from(item).where(item.c.value.in_(names))))
    return or_(*clauses) if clauses else None


def candidates(stmt: Select[Any], limit: int = CANDIDATE_LIMIT) -> list[JobPosting]:
    """Sorgunun en yeni `limit` kaydı (sıralama bunların içinden yapılır)."""
    return list(db.session.scalars(search.newest_first(stmt).limit(limit)))


def rank_jobs(
    jobs: Sequence[JobPosting], ctx: UserContext, *, drop_excluded: bool = False
) -> list[tuple[JobPosting, MatchResult]]:
    """İlanları uygunluğa göre sıralar; eşitlikte gelen sıra (en yeni önce) korunur.

    Sıralama metnin baş kısmıyla yapılır (yüzlerce ilan istek süresine sığsın diye); sayfada gösterilen
    ilanlar için çağıran `match_job` ile tam karşılaştırmayı yeniden hesaplar.
    """
    pairs = [(job, match_job(job, ctx, scan_chars=RANK_SCAN_CHARS)) for job in jobs]
    if drop_excluded:
        pairs = [pair for pair in pairs if not pair[1].excluded]
    return sorted(pairs, key=lambda pair: -pair[1].rank)

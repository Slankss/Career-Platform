"""Kaynak dosyalarının ortak altyapısı: taban sınıf, hata türleri, güvenli istek ve ilan kurucu.

Kaynaklar veritabanına dokunmaz, kimlik bilgisini parametre alır ve yalnız `core.http` ile istek yapar.
"""

from __future__ import annotations

import re
import time
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, ClassVar, Literal
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser
from xml.etree.ElementTree import Element, ParseError

from defusedxml import ElementTree as SafeElementTree
from defusedxml.common import DefusedXmlException

from app.core import http
from app.core.enums import WorkplaceType
from app.core.text import fold, normalize_ws
from app.integrations.job_sources import normalize
from app.integrations.job_sources.base import Audience, JobQuery, Mode, NormalizedJob

#: Büyük panolar (yüzlerce ilan, tam açıklamalı) 5 MB'ı aşar; kaynak yanıtları için ayrı sınır.
MAX_FEED_BYTES = 40 * 1024 * 1024
FEED_TIMEOUT: tuple[float, float] = (5.0, 30.0)
_SLUG_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._\-]{0,99}")
_HOST_RE = re.compile(r"(?=.{4,253}$)(?:[a-z0-9](?:[a-z0-9\-]{0,61}[a-z0-9])?\.)+[a-z]{2,24}")

SourceKind = Literal["ats", "feed", "api"]


class SourceError(http.HttpError):
    """Kaynaktan veri alınamadı. `message` kullanıcıya gösterilebilir Türkçe metindir; adres içermez."""

    code = "source_error"

    def __init__(self, message: str, *, code: str | None = None):
        super().__init__(message)
        self.message = message
        if code is not None:
            self.code = code


class KeyRequired(SourceError):
    """Kaynak sistem düzeyi kimlik bilgisi ister ve verilmemiş."""

    code = "needs_key"


class TargetRequired(SourceError):
    """Kaynak bir pano hedefi (`target["slug"]`) ister ve verilmemiş ya da geçersiz."""

    code = "needs_target"


class SourceNotFound(SourceError):
    """Pano ya da kayıt kaynakta yok (HTTP 404)."""

    code = "not_found"


class RateLimited(SourceError):
    """Kaynak istek sınırına takıldı (HTTP 429); `retry_after` saniye cinsindendir."""

    code = "rate_limited"

    def __init__(self, message: str, *, retry_after: float | None = None):
        super().__init__(message)
        self.retry_after = retry_after


class BadResponse(SourceError):
    """Yanıt beklenen biçimde değil."""

    code = "bad_response"


@dataclass(frozen=True, slots=True)
class CredentialField:
    """Yönetim ekranında gösterilecek kimlik bilgisi alanı."""

    name: str
    label: str
    secret: bool = True
    required: bool = True
    help: str = ""


@dataclass(frozen=True, slots=True)
class SourceStatus:
    """Kaynağın çekime hazır olup olmadığı ve nedenini anlatan kısa Türkçe ileti."""

    ready: bool
    code: str
    message: str


class BaseSource:
    """Kaynakların ortak alanları. `JobProvider` sözleşmesindeki alanlara ek bilgiler taşır."""

    name: ClassVar[str] = ""
    label: ClassVar[str] = ""
    audience: ClassVar[Audience] = "general"
    mode: ClassVar[Mode] = "poll"
    min_interval_minutes: ClassVar[int] = 360
    needs_key: ClassVar[bool] = False
    attribution: ClassVar[str | None] = None
    #: Atıf metninin bağlanacağı adres (kullanım koşulu gereği gösterilir).
    attribution_url: ClassVar[str | None] = None
    #: "ats": şirket panosu (hedef ister); "feed": anahtarsız toplu besleme; "api": anahtarlı arama.
    kind: ClassVar[SourceKind] = "feed"
    requires_target: ClassVar[bool] = False
    #: Sistem ayarı anahtarı (`core.credentials.get_system_setting`), ör. "jobs.jooble".
    credential_service: ClassVar[str | None] = None
    credential_fields: ClassVar[tuple[CredentialField, ...]] = ()
    #: False ise kaynak yönetici açmadıkça çalıştırılmaz (kullanım koşulu belirsiz).
    enabled_by_default: ClassVar[bool] = True
    #: False ise sonuçlar yalnız canlı aramada gösterilir, ortak kataloğa toplu yazılmaz.
    storable: ClassVar[bool] = True
    homepage: ClassVar[str] = ""
    #: Yönetim ekranı için kısa açıklama (kapsam, sınır, koşul).
    description: ClassVar[str] = ""

    def status(
        self, credentials: Mapping[str, Any] | None = None, target: Mapping[str, Any] | None = None
    ) -> SourceStatus:
        """Çekimden önce sorulur: anahtar ya da hedef eksikse hata yerine nedenini bildirir."""
        missing = [
            field.label
            for field in self.credential_fields
            if field.required and not _value(credentials, field.name)
        ]
        if self.needs_key and missing:
            return SourceStatus(False, KeyRequired.code, f"Anahtar gerekli: {', '.join(missing)}.")
        if self.requires_target and not _value(target, "slug"):
            return SourceStatus(False, TargetRequired.code, "Pano adı gerekli.")
        return SourceStatus(True, "ok", "Hazır.")

    def fetch(
        self,
        *,
        query: JobQuery | None = None,
        credentials: Mapping[str, Any] | None = None,
        target: Mapping[str, Any] | None = None,
    ) -> list[NormalizedJob]:
        raise NotImplementedError

    def credential(self, credentials: Mapping[str, Any] | None, field: str = "api_key") -> str:
        """Zorunlu kimlik bilgisi alanı; yoksa `KeyRequired`."""
        value = _value(credentials, field)
        if not value:
            raise KeyRequired(f"{self.label} için anahtar gerekli.")
        return value

    def slug(self, target: Mapping[str, Any] | None) -> str:
        """Pano kısa adı. Adres yoluna yazıldığı için biçimi sıkı denetlenir."""
        value = _value(target, "slug")
        if not value:
            raise TargetRequired(f"{self.label} için pano adı gerekli.")
        if not _SLUG_RE.fullmatch(value) or ".." in value:
            raise TargetRequired(f"{self.label} pano adı geçersiz.")
        return value

    def host(self, target: Mapping[str, Any] | None) -> str:
        """Pano alan adı (özel kariyer alan adı kullanan ATS'ler için)."""
        value = _value(target, "slug").lower()
        if not value:
            raise TargetRequired(f"{self.label} için kariyer alan adı gerekli.")
        if "//" in value:
            value = urlsplit(value).hostname or ""
        value = value.split("/", 1)[0]
        if not _HOST_RE.fullmatch(value):
            raise TargetRequired(f"{self.label} kariyer alan adı geçersiz.")
        return value

    def job(self, **fields: Any) -> NormalizedJob | None:
        """Bu kaynağın adı ve atfıyla `build_job` çağırır."""
        fields.setdefault("attribution", self.attribution)
        return build_job(self.name, **fields)


def _value(mapping: Mapping[str, Any] | None, key: str) -> str:
    value = (mapping or {}).get(key)
    return value.strip() if isinstance(value, str) else ("" if value is None else str(value))


def company_name(target: Mapping[str, Any] | None, fallback: str = "") -> str:
    """Hedefte verilen şirket adı; yoksa `fallback`."""
    return _value(target, "company_name") or fallback


class JobList(list):  # type: ignore[type-arg]
    """Kaynağın döndürdüğü ilan listesi. `truncated` doğruysa liste üst sınırda kesilmiştir: panonun tam
    listesi değildir ve listede olmayan ilanlar "kapandı" sayılamaz."""

    truncated: bool = False


def job_list(jobs: Any, *, truncated: bool) -> JobList:
    result = JobList(jobs)
    result.truncated = truncated
    return result


#: Bir panonun tek taramasına ayrılan toplam süre: yavaş yanıt veren tek site çalışanı saatlerce tutamaz.
BOARD_BUDGET_SECONDS = 180.0
#: Çok istekli kaynaklarda tek isteğin (yeniden denemeler dahil) en uzun süresi.
BOARD_REQUEST_SECONDS = 25.0


class Deadline:
    """Çok istekli bir taramanın toplam süre sınırı."""

    def __init__(self, seconds: float = BOARD_BUDGET_SECONDS):
        self._end = time.monotonic() + seconds

    @property
    def passed(self) -> bool:
        return time.monotonic() >= self._end

    def check(self) -> None:
        """Liste okunurken süre dolduysa tarama hatayla biter: yarım liste tam liste sayılmaz."""
        if self.passed:
            raise SourceError("Kaynak çok yavaş yanıt verdi; tarama yarıda bırakıldı.", code="timeout")


# --- İstek ---------------------------------------------------------------------------------------


def request(url: str, **kwargs: Any) -> http.HttpResponse:
    """`core.http.fetch` + durum denetimi. 4xx/5xx yanıtı `SourceError` türlerine çevrilir."""
    kwargs.setdefault("max_bytes", MAX_FEED_BYTES)
    kwargs.setdefault("timeout", FEED_TIMEOUT)
    response = http.fetch(url, **kwargs)
    raise_for_source(response)
    return response


def raise_for_source(response: http.HttpResponse) -> None:
    status = response.status_code
    if status < 400:
        return
    if status == 404:
        raise SourceNotFound("Kaynakta böyle bir pano ya da kayıt yok (HTTP 404).")
    if status == 429:
        raise RateLimited(
            "Kaynak istek sınırına takıldı; daha sonra yeniden denenecek (HTTP 429).",
            retry_after=_retry_after(response.headers),
        )
    if status in (401, 403):
        raise SourceError(f"Kaynak erişimi reddetti (HTTP {status}).", code="unauthorized")
    raise SourceError(f"Kaynak hata döndürdü (HTTP {status}).", code="http_error")


def _retry_after(headers: Mapping[str, str]) -> float | None:
    for key, value in headers.items():
        if key.lower() == "retry-after":
            try:
                return max(0.0, float(value))
            except ValueError:
                return None
    return None


def get_json(url: str, **kwargs: Any) -> Any:
    response = request(url, **kwargs)
    try:
        return response.json()
    except http.HttpError:
        raise BadResponse("Kaynak geçerli JSON döndürmedi.") from None


def post_json(url: str, **kwargs: Any) -> Any:
    return get_json(url, method="POST", **kwargs)


def get_xml(url: str, **kwargs: Any) -> Element:
    """XML yanıtını defusedxml ile ayrıştırır (varlık genişletme ve dış varlık saldırılarına kapalı)."""
    response = request(url, **kwargs)
    try:
        return SafeElementTree.fromstring(response.content)
    except (ParseError, DefusedXmlException, ValueError):
        raise BadResponse("Kaynak geçerli XML döndürmedi.") from None


def as_dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def as_dicts(value: Any) -> list[dict[str, Any]]:
    """Listedeki sözlükleri döndürür; liste değilse boş liste (bozuk girdiler sessizce atlanır)."""
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def as_strings(value: Any) -> list[str]:
    """Listedeki metinleri döndürür; liste değilse ya da öğe metin değilse atlanır."""
    return [item for item in value if isinstance(item, str)] if isinstance(value, list) else []


def as_text(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, bool) or value is None:
        return ""
    return str(value) if isinstance(value, int | float) else ""


def expect_dict(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise BadResponse("Kaynak beklenen biçimde yanıt vermedi.")
    return value


def expect_list(value: Any) -> list[Any]:
    if not isinstance(value, list):
        raise BadResponse("Kaynak beklenen biçimde yanıt vermedi.")
    return value


# --- XML -----------------------------------------------------------------------------------------


def local_name(tag: Any) -> str:
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def children(element: Element, name: str) -> Iterator[Element]:
    """Ad alanına bakmadan doğrudan çocukları verir."""
    return (child for child in element if local_name(child.tag) == name)


def child_text(element: Element, name: str) -> str:
    for child in children(element, name):
        return (child.text or "").strip()
    return ""


def descendants(element: Element, name: str) -> Iterator[Element]:
    return (node for node in element.iter() if local_name(node.tag) == name)


# --- İlan kurucu ---------------------------------------------------------------------------------


def build_job(
    source: str,
    *,
    job_id: Any,
    url: Any,
    title: Any,
    company: Any = "",
    apply_url: Any = None,
    location: Any = "",
    country: Any = None,
    city: Any = None,
    remote: bool | None = None,
    hybrid: bool | None = None,
    onsite: bool | None = None,
    workplace_hints: Sequence[str | None] = (),
    regions: Sequence[str] | None = None,
    employment_hints: Sequence[Any] = (),
    seniority_hints: Sequence[str] = (),
    salary: normalize.Salary | None = None,
    html: Any = "",
    text: Any = "",
    is_snippet: bool = False,
    tags: Any = (),
    posted_at: datetime | None = None,
    expires_at: datetime | None = None,
    attribution: str | None = None,
    raw: Mapping[str, Any] | None = None,
    allow_missing_url: bool = False,
) -> NormalizedJob | None:
    """Ham alanlardan `NormalizedJob` üretir; kimlik, unvan ya da adres yoksa None (kayıt atlanır).

    `allow_missing_url` yalnız kullanıcının yapıştırdığı, bağlantısı olmayan ilanlar içindir.

    Konum, çalışma biçimi, Türkiye'den başvurulabilirlik, kıdem, çalışma türü ve beceriler burada
    tek yerden çıkarılır; kaynak dosyaları yalnız alan eşlemesi yapar.
    """
    source_job_id = normalize_ws(as_text(job_id))[:200]
    clean_title = normalize_ws(normalize.unescape(as_text(title)))[:300]
    clean_url = normalize.http_url(url)
    if not source_job_id or not clean_title or not (clean_url or allow_missing_url):
        return None
    location_raw = normalize_ws(normalize.unescape(as_text(location)))[:300]
    place = normalize.parse_location(location_raw)
    job_country = normalize.country_code(as_text(country)) or place.country
    job_city = normalize_ws(as_text(city))[:100] or place.city
    workplace = normalize.workplace_type(
        location_raw, *workplace_hints, remote=remote, hybrid=hybrid, onsite=onsite
    )
    raw_html = as_text(html)
    description_text = normalize.squeeze_lines(as_text(text)) or normalize.html_to_text(raw_html)
    description_html = normalize.clean_html(raw_html) or normalize.text_to_html(description_text)
    clean_tags = normalize.clean_tags(tags)
    pay = salary or normalize.Salary()
    return NormalizedJob(
        source=source,
        source_job_id=source_job_id,
        url=clean_url,
        title=clean_title,
        company_name=normalize_ws(normalize.unescape(as_text(company)))[:200],
        apply_url=normalize.http_url(apply_url) or None,
        location_raw=location_raw,
        country=job_country,
        city=job_city or None,
        workplace_type=workplace,
        tr_eligible=normalize.tr_eligible(
            job_country, workplace, regions if regions is not None else [location_raw]
        ),
        employment_type=normalize.employment_type(*employment_hints)
        or normalize.employment_type(clean_title),
        seniority=normalize.seniority(clean_title, seniority_hints, description_text),
        salary_min=pay.minimum,
        salary_max=pay.maximum,
        salary_currency=pay.currency if not pay.is_empty else None,
        salary_period=pay.period if not pay.is_empty else None,
        description_html=description_html,
        description_text=description_text,
        is_snippet=is_snippet,
        skills=normalize.skill_names(clean_title, description_text, tags=clean_tags),
        tags=clean_tags,
        posted_at=posted_at,
        expires_at=expires_at,
        attribution=attribution,
        raw=dict(raw or {}),
    )


def free_text_hints(title: str, body: str, location: str = "") -> dict[str, Any]:
    """Serbest metinli ilanlar (yapıştırılan metin, sayfa metni) için `build_job` ipuçları.

    Gövdede yalnız açık ifadeler sayılır (`normalize.workplace_type_in_text`): "remote ekiplerle",
    "contract görüşmeleri" gibi geçişler ilanı sınıflandırmaz. Konum alanı çalışma biçimini zaten
    söylüyorsa gövdeye bakılmaz.
    """
    head = body[:3000]
    workplace = WorkplaceType.UNKNOWN.value
    if normalize.workplace_type(location) == workplace:
        workplace = normalize.workplace_type_in_text(title, head)
    return {
        "remote": True if workplace == WorkplaceType.REMOTE.value else None,
        "hybrid": True if workplace == WorkplaceType.HYBRID.value else None,
        "onsite": True if workplace == WorkplaceType.ONSITE.value else None,
        "employment_hints": [normalize.employment_type_in_text(head)],
    }


def collect(jobs: Iterable[NormalizedJob | None]) -> list[NormalizedJob]:
    """None kayıtları ve aynı kimliğin yinelenenlerini atar."""
    seen: set[str] = set()
    result: list[NormalizedJob] = []
    for job in jobs:
        if job is None or job.source_job_id in seen:
            continue
        seen.add(job.source_job_id)
        result.append(job)
    return result


def apply_query(jobs: list[NormalizedJob], query: JobQuery | None) -> list[NormalizedJob]:
    """Sunucu tarafında süzme sunmayan kaynaklar için arama ölçütlerini istemci tarafında uygular."""
    if query is None:
        return jobs
    keywords = [fold(keyword) for keyword in query.keywords if fold(keyword)]
    country = normalize.country_code(query.country)
    result: list[NormalizedJob] = []
    for job in jobs:
        if query.since and job.posted_at and job.posted_at < query.since:
            continue
        if query.remote_only and job.workplace_type != WorkplaceType.REMOTE.value:
            continue
        if country and job.country and job.country != country:
            continue
        if keywords and not _matches(job, keywords):
            continue
        result.append(job)
    return result


def _matches(job: NormalizedJob, keywords: list[str]) -> bool:
    haystack = fold(" ".join([job.title, job.company_name, " ".join(job.tags), job.description_text[:4000]]))
    return any(keyword in haystack for keyword in keywords)


def since_only(jobs: list[NormalizedJob], query: JobQuery | None) -> list[NormalizedJob]:
    """Sunucu tarafında aranan kaynaklarda yalnız tarih alt sınırını uygular."""
    if query is None or query.since is None:
        return jobs
    return [job for job in jobs if job.posted_at is None or job.posted_at >= query.since]


def keywords_text(query: JobQuery | None) -> str:
    return " ".join(normalize_ws(keyword) for keyword in (query.keywords if query else ()) if keyword).strip()


def page_size(query: JobQuery | None, maximum: int, default: int = 50) -> int:
    limit = query.limit if query else default
    return max(1, min(int(limit or default), maximum))


def page_number(query: JobQuery | None) -> int:
    return max(1, int(query.page or 1)) if query else 1


# --- robots.txt ----------------------------------------------------------------------------------


#: Sitenin kuralları: ayrıştırılmış dosya, ya da dosya yoksa/okunamıyorsa tümüne izin (True) / yasak (False).
RobotsRules = RobotFileParser | bool


def robots_allows(url: str, *, cache: dict[str, RobotsRules] | None = None) -> bool:
    """Sitenin robots.txt dosyası bu adresi çekmeye izin veriyor mu?

    Dosya yoksa (4xx) ya da bağlantı kurulamıyorsa izinli sayılır; sunucu hata veriyorsa (5xx) site
    tümüyle yasak sayılır (RFC 9309). `cache` verilirse aynı sitenin dosyası bir kez okunur.
    """
    parts = urlsplit(url)
    if not parts.scheme or not parts.netloc:
        return False
    origin = f"{parts.scheme.lower()}://{parts.netloc.lower()}"
    rules = cache.get(origin) if cache is not None else None
    if rules is None:
        rules = _robots_rules(origin)
        if cache is not None:
            cache[origin] = rules
    return rules if isinstance(rules, bool) else rules.can_fetch(http.user_agent(), url)


def _robots_rules(origin: str) -> RobotsRules:
    try:
        response = http.get(f"{origin}/robots.txt", timeout=(4.0, 6.0), max_bytes=500_000, retries=0)
    except http.BlockedUrlError:
        return False
    except http.HttpError:
        return True
    if response.status_code >= 500:
        return False
    if response.status_code != 200:
        return True
    parser = RobotFileParser()
    parser.parse(response.text.splitlines())
    return parser

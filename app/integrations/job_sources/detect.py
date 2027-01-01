"""Bir şirketin kariyer sayfasından ATS panosunu bulma.

Adres ve sayfa içeriği güvenilmez veridir: sayfa yalnız `core.http` ile (özel ağ engeli, boyut ve süre
sınırı) alınır, robots.txt'ye uyulur ve içerikte yalnız bilinen ATS adres desenleri aranır.
Sonuç `Company.ats_type` / `Company.ats_slug` ve `AtsBoard` kayıtlarını dolduran `jobs.detect_ats`
ucunda kullanılır. Bu dosya veritabanına dokunmaz.
"""

from __future__ import annotations

import contextlib
import html as htmllib
import re
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

from app.core import http
from app.core.text import extract_domain, fold, normalize_website
from app.integrations.job_sources import _common as common
from app.integrations.job_sources import url_import

#: İlanları çekilebilen ATS türleri (bu paketteki kaynak adları).
SUPPORTED_ATS: frozenset[str] = frozenset(
    {
        "greenhouse",
        "lever",
        "lever_eu",
        "ashby",
        "workable",
        "smartrecruiters",
        "recruitee",
        "personio",
        "teamtailor",
        "workday",
        "successfactors",
        "oraclehcm",
    }
)
#: Tanınan ama kaynağı yazılmamış türler (belgesiz ya da kararsız uçlar).
RECOGNISED_ONLY: frozenset[str] = frozenset({"bamboohr"})

PAGE_MAX_BYTES = 2 * 1024 * 1024
PAGE_TIMEOUT: tuple[float, float] = (5.0, 8.0)
CAREER_PATHS: tuple[str, ...] = ("/kariyer", "/careers", "/jobs", "/career", "/join-us")
CAREER_SUBDOMAINS: tuple[str, ...] = ("kariyer", "careers", "jobs")
_RESERVED = frozenset(
    {"embed", "js", "v1", "boards", "api", "www", "app", "apply", "jobs", "careers", "help", "support",
     "docs", "static", "assets", "cdn", "j", "oneclick-ui", "job_board", "job_app", "postings", "widget"}
)  # fmt: skip
# Ad "%20" gibi kodlu bir karakterle sürüyorsa eşleşme reddedilir: yarım ad başka bir şirketin
# panosunu gösterebilir.
_SLUG = r"([A-Za-z0-9][A-Za-z0-9_\-]{0,99})(?![A-Za-z0-9_\-%])"
_DOTTED_SLUG = r"([A-Za-z0-9][A-Za-z0-9_.\-]{0,99})(?![A-Za-z0-9_.\-%])"
_SUB = r"([a-z0-9][a-z0-9\-]{0,62})"
_CAREER_WORDS_RE = re.compile(
    r"\b(kariyer|kariyer firsatlari|careers?|jobs|join us|join our team|is ilanlari|acik pozisyonlar|"
    r"work with us|we are hiring|bize katil)\b"
)
MAX_ANCHORS = 5000
_MAX_ANCHOR_TEXT = 300
#: Aynı siteye art arda iki sayfa isteği arasındaki bekleme (nezaket: site başına yaklaşık 1 istek/sn).
HOST_DELAY_SECONDS = 1.0
_TEAMTAILOR_MARK_RE = re.compile(
    r"teamtailor-cdn\.com|\bteamtailor\.com/|data-teamtailor|window\.teamtailor", re.I
)
# SAP SuccessFactors'ın markalı kariyer siteleri şirketin kendi alan adındadır; sayfadaki izlerden tanınır.
# Yalnız SuccessFactors'a bağlantı veren sıradan bir sayfa bu izleri taşımaz.
_SUCCESSFACTORS_MARK_RE = re.compile(
    r"[\"']ssoCompanyId[\"']\s*:|/platform/js/j2w/"
    r"|<(?:script|link|img)\b[^>]{0,400}(?:jobs2web\.com|rmkcdn\.successfactors\.com)",
    re.I,
)
#: SuccessFactors'ın kendi veri merkezi adresleri markalı site değildir; pano olarak eklenmez.
_SUCCESSFACTORS_OWN_HOST_RE = re.compile(r"(?:^|\.)(?:successfactors|sapsf)\.(?:com|eu|cn)$")
_PAGE_HOST_RE = re.compile(r"(?=.{4,100}$)(?:[a-z0-9](?:[a-z0-9\-]{0,61}[a-z0-9])?\.)+[a-z]{2,24}")
_LOCALE_RE = re.compile(r"[a-z]{2}-[a-z]{2}", re.I)
_ORACLE_HOST_RE = re.compile(r"(?:[a-z0-9](?:[a-z0-9\-]{0,61}[a-z0-9])?\.)+oraclecloud\.com")
#: Pano adının en büyük uzunluğu (`AtsBoard.slug` ve kaynakların ad denetimi).
_MAX_SLUG = 100


@dataclass(frozen=True, slots=True)
class AtsMatch:
    """Bulunan pano: ATS türü (kaynak adı) ve o ATS'teki şirket kısa adı."""

    ats_type: str
    slug: str

    def __iter__(self) -> Iterator[str]:
        """`ats_type, slug = detect_ats(...)` biçiminde açılabilsin."""
        yield self.ats_type
        yield self.slug

    @property
    def supported(self) -> bool:
        """Bu panonun ilanları çekilebiliyor mu?"""
        return self.ats_type in SUPPORTED_ATS


def _plain(ats_type: str) -> Callable[[re.Match[str]], AtsMatch | None]:
    # Cümle sonundaki nokta adın parçası değildir.
    return lambda match: _match(ats_type, match.group(1).rstrip("."))


def _subdomain(ats_type: str) -> Callable[[re.Match[str]], AtsMatch | None]:
    return lambda match: _match(ats_type, match.group(1).lower())


def _lever(match: re.Match[str]) -> AtsMatch | None:
    return _match("lever_eu" if match.group(1) else "lever", match.group(2))


def _personio(match: re.Match[str]) -> AtsMatch | None:
    # .com panoları için kaynak tam alan adını ister.
    sub, tld = match.group(1).lower(), match.group(2).lower()
    return _match("personio", sub if tld == "de" else f"{sub}.jobs.personio.com")


def _host(ats_type: str, suffix: str) -> Callable[[re.Match[str]], AtsMatch | None]:
    return lambda match: _match(ats_type, f"{match.group(1).lower()}{suffix}", check=match.group(1))


def _workday(match: re.Match[str]) -> AtsMatch | None:
    """`<kiracı>.wd<N>.<site>`: kiracı küçük harfe çevrilir, site adı yazıldığı gibi kalır."""
    tenant, site = match.group(1).lower(), match.group(3)
    # Yalnız dil parçası ("/en-US") ya da uç yolu ("/wday/...") bir site adı değildir.
    if site.lower() == "wday" or _LOCALE_RE.fullmatch(site):
        return None
    return _bounded(_match("workday", f"{tenant}.wd{match.group(2)}.{site}", check=tenant))


def _oracle(match: re.Match[str]) -> AtsMatch | None:
    """`<alan adı>__<site numarası>`: alan adında alt çizgi olmadığı için ad ilk `__` yerinden bölünür."""
    host = match.group(1).lower()
    if not _ORACLE_HOST_RE.fullmatch(host):
        return None
    return _bounded(AtsMatch("oraclehcm", f"{host}__{match.group(2)}"))


def _bounded(match: AtsMatch | None) -> AtsMatch | None:
    return match if match is not None and len(match.slug) <= _MAX_SLUG else None


def _match(ats_type: str, slug: str, *, check: str | None = None) -> AtsMatch | None:
    if (check or slug).lower() in _RESERVED:
        return None
    return AtsMatch(ats_type, slug)


# Üst sınır şart: sınırsız olursa yinelenen "...job_board?" dizileri her denemede metnin sonuna dek taranır.
_Q = r"[^\"'\s<>]{0,300}"
_GH = r"(?:boards|job-boards)(?:\.eu)?\.greenhouse\.io"
_WD = r"\.wd(\d{1,4})\.myworkdayjobs\.com/"
#: Desenlerin tanıdığı alan adları (her desen bunlardan birini içerir).
_ATS_DOMAIN_RE = re.compile(
    r"greenhouse\.io|lever\.co|ashbyhq\.com|workable\.com|smartrecruiters\.com|jobs\.personio|"
    r"recruitee\.com|teamtailor\.com|myworkdayjobs\.com|oraclecloud\.com|bamboohr\.com",
    re.I,
)
#: (desen, eşleşmeden `AtsMatch` üreten işlev). Sıra önemlidir: özgül desenler önce gelir.
_PATTERNS: tuple[tuple[re.Pattern[str], Callable[[re.Match[str]], AtsMatch | None]], ...] = (
    (re.compile(rf"{_GH}/embed/job_(?:board|app)(?:/js)?\?{_Q}?\bfor={_SLUG}", re.I), _plain("greenhouse")),
    (re.compile(rf"boards-api\.greenhouse\.io/v1/boards/{_SLUG}", re.I), _plain("greenhouse")),
    (re.compile(rf"{_GH}/{_SLUG}", re.I), _plain("greenhouse")),
    (re.compile(rf"api\.(eu\.)?lever\.co/v0/postings/{_SLUG}", re.I), _lever),
    (re.compile(rf"jobs\.(eu\.)?lever\.co/{_SLUG}", re.I), _lever),
    (re.compile(rf"api\.ashbyhq\.com/posting-api/job-board/{_DOTTED_SLUG}", re.I), _plain("ashby")),
    (re.compile(rf"jobs\.ashbyhq\.com/{_DOTTED_SLUG}", re.I), _plain("ashby")),
    (re.compile(rf"apply\.workable\.com/(?:api/v\d/(?:widget/)?accounts/)?{_SLUG}", re.I),
     _plain("workable")),
    (re.compile(rf"api\.smartrecruiters\.com/v1/companies/{_SLUG}", re.I), _plain("smartrecruiters")),
    (re.compile(rf"(?:jobs|careers)\.smartrecruiters\.com/{_SLUG}", re.I), _plain("smartrecruiters")),
    (re.compile(rf"\b{_SUB}\.jobs\.personio\.(de|com)\b", re.I), _personio),
    (re.compile(rf"\b{_SUB}\.recruitee\.com\b", re.I), _subdomain("recruitee")),
    (re.compile(rf"\b{_SUB}\.teamtailor\.com\b", re.I), _host("teamtailor", ".teamtailor.com")),
    # Uç adresi (`/wday/cxs/<kiracı>/<site>/jobs`) genel desenden önce gelir.
    (re.compile(rf"\b{_SUB}{_WD}wday/cxs/[a-z0-9][a-z0-9_\-]{{0,62}}/{_SLUG}", re.I), _workday),
    (re.compile(rf"\b{_SUB}{_WD}(?:[a-z]{{2}}-[a-z]{{2}}/)?{_SLUG}", re.I), _workday),
    (re.compile(rf"\b([a-z0-9][a-z0-9.\-]{{0,80}}\.oraclecloud\.com)/hcmUI/CandidateExperience/"
                rf"(?:[a-z\-]{{2,7}}/)?sites/{_SLUG}", re.I), _oracle),
    (re.compile(rf"\b{_SUB}\.bamboohr\.com\b", re.I), _subdomain("bamboohr")),
)  # fmt: skip


def detect_in_text(text: str | None) -> AtsMatch | None:
    """Metindeki (adres ya da HTML) ilk bilinen ATS adresini bulur; ağ isteği yapmaz."""
    if not text:
        return None
    haystack = htmllib.unescape(text[: PAGE_MAX_BYTES * 2])
    # Çoğu sayfada hiçbir ATS adı geçmez; desenler yalnız kendi alan adı metinde varsa çalıştırılır.
    present = {name.lower() for name in _ATS_DOMAIN_RE.findall(haystack)}
    best: tuple[int, int, AtsMatch] | None = None
    for order, (pattern, build) in enumerate(_PATTERNS):
        if not any(name in pattern.pattern.replace("\\", "") for name in present):
            continue
        for found in pattern.finditer(haystack):
            match = build(found)
            if match is None:
                continue
            # Çekilebilen türler önceliklidir; eşitlikte desen sırası belirler.
            rank = (0 if match.supported else 1, order, match)
            if best is None or rank[:2] < best[:2]:
                best = rank
            break
    return best[2] if best else None


def detect_ats(url: str, *, html: str | None = None) -> AtsMatch | None:
    """Kariyer sayfası adresinden (ve verilirse içeriğinden) ATS panosunu bulur; yoksa None.

    `html` verilmezse sayfa `core.http` ile bir kez çekilir (robots.txt izin veriyorsa). Yönlendirme
    sonrası son adres de taranır. Özel/yerel adres `core.http.BlockedUrlError` verir; sayfaya
    ulaşılamaması hata değildir (None döner). İlk değer adres değil sayfa içeriğiyse (HTML) yalnız
    içerik taranır.
    """
    if html is None and _is_markup(url):
        # Adres yerine sayfa içeriği verilmiş: içerik taranır, istek yapılmaz.
        url, html = "", url
    direct = detect_in_text(url)
    if direct is not None:
        return direct
    final_url = url
    if html is None:
        # Şemasız yazılan adres ("ornek.com/kariyer") https sayılır; http(s) dışı şema olduğu gibi
        # bırakılır ve `core.http` tarafından reddedilir.
        page = fetch_page(normalize_website(url) or url)
        if page is None:
            return None
        final_url, html = page
        redirected = detect_in_text(final_url)
        if redirected is not None:
            return redirected
    found = detect_in_text(html)
    if found is not None:
        return found
    host = _page_host(final_url)
    if host and _TEAMTAILOR_MARK_RE.search(html):
        return AtsMatch("teamtailor", host)
    branded = (
        _PAGE_HOST_RE.fullmatch(host)
        and not _SUCCESSFACTORS_OWN_HOST_RE.search(host)
        and not url_import.is_blocked(f"https://{host}/")
    )
    if branded and _SUCCESSFACTORS_MARK_RE.search(html[: PAGE_MAX_BYTES * 2]):
        return AtsMatch("successfactors", host)
    return None


def _page_host(url: str) -> str:
    try:
        return (urlsplit(url).hostname or "").lower()
    except ValueError:
        return ""


def _is_markup(value: str) -> bool:
    return "<" in value or len(value.split()) > 1


def _pause(seconds: float) -> None:
    time.sleep(seconds)


def fetch_page(
    url: str, *, robots_cache: dict[str, common.RobotsRules] | None = None
) -> tuple[str, str] | None:
    """Sayfayı güvenle çeker: `(son adres, HTML)`; ulaşılamazsa ya da robots.txt yasaklıyorsa None."""
    target = http.validate_url(url)
    if not common.robots_allows(target, cache=robots_cache):
        return None
    return _download(target)


def _download(target: str) -> tuple[str, str] | None:
    try:
        response = http.get(
            target,
            headers={"Accept": "text/html,application/xhtml+xml"},
            timeout=PAGE_TIMEOUT,
            max_bytes=PAGE_MAX_BYTES,
            retries=1,
        )
    except http.BlockedUrlError:
        raise
    except http.HttpError:
        return None
    if response.status_code != 200:
        return None
    return response.url, response.text


def careers_candidates(website: str) -> list[str]:
    """Şirket sitesinden denenecek kariyer sayfası adresleri (yol ve alt alan adı tahminleri)."""
    base = normalize_website(website)
    domain = extract_domain(base)
    if not base or not domain:
        return []
    root = f"https://{urlsplit(base).netloc}"
    urls = [f"{root}{path}" for path in CAREER_PATHS]
    urls += [f"https://{sub}.{domain}" for sub in CAREER_SUBDOMAINS]
    return urls


def find_careers_link(html: str, base_url: str) -> str | None:
    """Ana sayfadaki "Kariyer / Careers" bağlantısını bulur (aynı site ya da bilinen bir ATS adresi)."""
    base_domain = extract_domain(base_url)
    for href, text in _anchors(html[:PAGE_MAX_BYTES]):
        try:
            target = urljoin(base_url, href.strip())
            parts = urlsplit(target)
        except ValueError:
            continue
        if parts.scheme not in ("http", "https"):
            continue
        if not (_CAREER_WORDS_RE.search(fold(text)) or _CAREER_WORDS_RE.search(fold(parts.path))):
            continue
        domain = extract_domain(target)
        if domain == base_domain or domain.endswith("." + base_domain) or detect_in_text(target):
            return target
    return None


class _AnchorParser(HTMLParser):
    """Sayfadaki bağlantıları (adres, görünen metin) toplar.

    Düzenli ifade yerine ayrıştırıcı kullanılır: kapanmayan etiketlerle dolu bir sayfada düzenli ifade
    her bağlantı için belgenin sonuna dek tarar (karesel süre) ve görevi saatlerce kilitleyebilir.
    """

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.anchors: list[tuple[str, str]] = []
        self._href: str | None = None
        self._text: list[str] = []
        self._size = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "a":
            self._finish()
            self._href = next((value for key, value in attrs if key == "href" and value), None)

    def handle_endtag(self, tag: str) -> None:
        if tag == "a":
            self._finish()

    def handle_data(self, data: str) -> None:
        if self._href is not None and self._size < _MAX_ANCHOR_TEXT:
            self._text.append(data[:_MAX_ANCHOR_TEXT])
            self._size += len(data)

    def _finish(self) -> None:
        if self._href and len(self.anchors) < MAX_ANCHORS:
            self.anchors.append((self._href, " ".join(self._text)))
        self._href, self._text, self._size = None, [], 0

    def close(self) -> None:
        super().close()
        self._finish()


def _anchors(html: str) -> list[tuple[str, str]]:
    parser = _AnchorParser()
    # Bozuk HTML'de o ana dek toplanan bağlantılarla yetinilir.
    with contextlib.suppress(ValueError, AssertionError):
        parser.feed(html)
        parser.close()
    return parser.anchors


def _may_fetch(url: str, robots: dict[str, common.RobotsRules]) -> bool:
    try:
        target = http.validate_url(url)
    except http.BlockedUrlError:
        return False
    return common.robots_allows(target, cache=robots)


def _download_or_none(url: str) -> tuple[str, str] | None:
    try:
        return _download(url)
    except http.BlockedUrlError:  # yönlendirme özel ağa çıktı
        return None


def discover_ats(website: str, *, max_pages: int = 5) -> AtsMatch | None:
    """Şirket sitesinden başlayarak ATS panosunu arar: ana sayfa, oradaki kariyer bağlantısı, sonra
    bilinen kariyer yolları. En çok `max_pages` sayfa denenir; sitenin robots.txt dosyası bir kez
    okunur ve sayfa istekleri arasında `HOST_DELAY_SECONDS` beklenir.

    Birkaç saniye sürer; istek içinde değil arka plan görevinde çağrılır.
    """
    home = normalize_website(website)
    if not home:
        return None
    queue = [home]
    seen: set[str] = set()
    robots: dict[str, common.RobotsRules] = {}
    fetched = 0
    requested = False
    while queue and fetched < max_pages:
        url = queue.pop(0)
        if url in seen:
            continue
        seen.add(url)
        direct = detect_in_text(url)
        if direct is not None:
            return direct
        page = None
        if _may_fetch(url, robots):
            if requested:
                _pause(HOST_DELAY_SECONDS)
            requested = True
            page = _download_or_none(url)
        fetched += 1
        if page is None:
            if url == home:
                queue.extend(careers_candidates(home))
            continue
        final_url, html = page
        found = detect_ats(final_url, html=html)
        if found is not None:
            return found
        if url == home:
            link = find_careers_link(html, final_url)
            queue.extend(([link] if link else []) + careers_candidates(home))
    return None

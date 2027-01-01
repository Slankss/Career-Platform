"""İş uyarısı e-postalarını ilan kayıtlarına çevirir.

Tanınan gönderenler: LinkedIn, Indeed, kariyer.net, Glassdoor, Yenibiris, Eleman.net, Youthall, Toptalent,
Secretcv ve İşin Olsun; başka gönderenler için genel yedek kural çalışır.

Girdi, posta kutusundan ZATEN alınmış ileti gövdesidir. Bu dosya hiçbir bağlantıyı açmaz ya da izlemez:
bağlantıyı sunucudan açmak o siteye otomatik erişim olurdu. İletiden yalnız ilan kartında yazanlar
çıkarılır: unvan, şirket, konum, bağlantı ve varsa maaş, çalışma biçimi, çalışma türü, "kolay başvuru"
etiketi; izleme parametreleri atılır. Tıklama izleme bağlantısının içinde asıl ilan adresi yazıyorsa
(`?url=https%3A%2F%2F...`) adres bağlantı metninden çözülür, yine hiçbir istek yapılmaz. Şablonlar sık
değiştiği için kurallar hoşgörülüdür: tanınmayan düzen hata değil boş sonuçtur.
"""

from __future__ import annotations

import contextlib
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from html.parser import HTMLParser
from urllib.parse import parse_qs, unquote, urlsplit

from app.core.text import email_domain, fold, normalize_ws
from app.integrations.job_sources import _common as common
from app.integrations.job_sources import normalize
from app.integrations.job_sources.base import NormalizedJob

#: Uyarı türü -> `JobPosting.source` değeri.
ALERT_SOURCES: dict[str, str] = {
    "linkedin": "linkedin_alert",
    "indeed": "indeed_alert",
    "kariyernet": "kariyernet_alert",
    "glassdoor": "glassdoor_alert",
    "yenibiris": "yenibiris_alert",
    "eleman": "eleman_alert",
    "youthall": "youthall_alert",
    "toptalent": "toptalent_alert",
    "secretcv": "secretcv_alert",
    "isinolsun": "isinolsun_alert",
    "generic": "email_alert",
}
#: Tanınan uyarı gönderenlerinin alan adları (alt alan adları da sayılır) -> uyarı türü. Posta kutusu
#: taranırken yalnız bu alan adlarından (ve kullanıcının eklediklerinden) gelen iletiler istenir.
ALERT_DOMAINS: dict[str, str] = {
    "linkedin.com": "linkedin",
    "indeed.com": "indeed",
    "kariyer.net": "kariyernet",
    "glassdoor.com": "glassdoor",
    # Ülke alan adı `glassdoor.com`un alt alan adı değildir; ayrıca yazılır.
    "glassdoor.com.tr": "glassdoor",
    "yenibiris.com": "yenibiris",
    "eleman.net": "eleman",
    "youthall.com": "youthall",
    "toptalent.co": "toptalent",
    "secretcv.com": "secretcv",
    "isinolsun.com": "isinolsun",
}
#: Arayüz metinlerinde gösterilen site adları (tanınan gönderenler), gösterim sırasıyla.
ALERT_SITE_NAMES: tuple[str, ...] = (
    "LinkedIn",
    "Indeed",
    "kariyer.net",
    "Glassdoor",
    "Yenibiris",
    "Eleman.net",
    "Youthall",
    "Toptalent",
    "Secretcv",
    "İşin Olsun",
)
_ATTRIBUTION: dict[str, str] = {
    "linkedin": "LinkedIn iş uyarısı e-postası",
    "indeed": "Indeed iş uyarısı e-postası",
    "kariyernet": "kariyer.net iş uyarısı e-postası",
    "glassdoor": "Glassdoor iş uyarısı e-postası",
    "yenibiris": "Yenibiris iş uyarısı e-postası",
    "eleman": "Eleman.net iş uyarısı e-postası",
    "youthall": "Youthall iş uyarısı e-postası",
    "toptalent": "Toptalent iş uyarısı e-postası",
    "secretcv": "Secretcv iş uyarısı e-postası",
    "isinolsun": "İşin Olsun iş uyarısı e-postası",
    "generic": "İş uyarısı e-postası",
}
MAX_BODY_CHARS = 2_000_000
MAX_JOBS = 100
_MAX_DETAILS = 3
_MAX_LINE = 120
#: Bir kartın ilk bağlantısından sonra (ya da önce) bakılan satır sayısı.
_CARD_WINDOW = 8
#: Açıklamaya yazılan kart satırları: satır sayısı, satır ve toplam uzunluk sınırı.
_MAX_CARD_LINES = 10
_MAX_CARD_LINE_CHARS = 400
_MAX_CARD_CHARS = 1500
_MAX_SEARCH_CHARS = 80
#: Bundan uzun bağlantıda izleme sarmalı aranmaz.
_MAX_HREF_CHARS = 4000
EASY_APPLY_TAG = "Kolay başvuru"

_BLOCK_TAGS = frozenset(
    {"p", "div", "td", "th", "tr", "table", "li", "ul", "ol", "h1", "h2", "h3", "h4", "h5", "h6", "br", "hr",
     "section", "article", "header", "footer", "blockquote", "center"}
)  # fmt: skip
_SKIP_TAGS = frozenset({"script", "style", "head", "title"})
_URL_RE = re.compile(r"https?://[^\s<>\"')\]]+", re.I)
#: Satır sonundaki etiket artıkları. Düzenli ifade yerine `rstrip`: uzun tire dizilerinde doğrusal kalır.
_LABEL_TAIL_CHARS = " \t\r\n:：-–>»"
#: Bundan uzun düz metin satırı bir ilan kartı satırı olamaz; kesilir.
_MAX_TEXT_LINE_CHARS = 2000
#: Düğme ve gezinme metinleri: ilan hakkında bilgi taşımaz, açıklamaya da yazılmaz.
_BUTTON = (
    r"view job|see job|view details|view all jobs|see all jobs|see more jobs|apply|apply now|save job|"
    r"apply on company site|hemen basvur|basvur|ilana basvur|ilani gor|ilani goruntule|ilani incele|"
    r"ilana git|incele|hemen incele|detaylar?|detayli bilgi|detaylari gor|ilan detayi|ilani kaydet|kaydet|"
    r"tum ilanlar|tum ilanlari gor|tum ilanlari goruntule|diger ilanlar|benzer ilanlar|benzer ilanlari gor|"
    r"devamini oku|devami"
)
_BUTTON_RE = re.compile(rf"^(?:{_BUTTON})$")
_EASY_APPLY = r"(?:linkedin )?(?:easily|easy|quick) apply|(?:kolay|hizli) basvuru?|tek tikla basvur\w*"
_EASY_APPLY_RE = re.compile(rf"^(?:{_EASY_APPLY})$")
#: Şirket ya da konum sanılmaması gereken kart satırları (fold() edilmiş metne tam eşleşme). Bu satırlar
#: atılmaz: "kolay başvuru" etikete, hepsi kartın özet metnine gider.
_NOISE_RE = re.compile(
    rf"^(?:{_BUTTON}|{_EASY_APPLY}|new|yeni|yeni ilan|promoted|sponsored|sponsorlu|one cikan(?: ilan)?|acil|"
    r"actively recruiting|actively hiring|aktif ise alim|be an early applicant|ilk basvuranlardan olun|"
    r"just posted|today|bugun|yesterday|dun|\d+ (?:school )?alum\w*|\d+ connections?|\d+ baglanti\w*|"
    r"\d+\+? (?:basvuru|applicants?)|"
    r"\d+\+? (?:minutes?|dakika|days?|gun|saat|hours?|weeks?|hafta|months?|ay) (?:ago|once)(?: yayinlandi)?)$"
)
#: Tek başına duran çalışma biçimi etiketleri ("Hibrit", "(Remote)", "· İş yerinde").
_WORKPLACE_LABELS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("hybrid", re.compile(r"hybrid|hibrit(?: calisma)?")),
    ("remote", re.compile(r"(?:fully )?remote|(?:uzaktan|evden)(?: calisma)?|home ?office")),
    ("onsite", re.compile(r"on-?site|on site|in-?office|ofisten(?: calisma)?|ofiste|(?:is )?yerinde|sahada")),
)
#: Tek başına duran çalışma türü etiketleri; değeri `normalize.employment_type` belirler.
_EMPLOYMENT_LABEL_RE = re.compile(
    r"full[- ]?time|part[- ]?time|tam zamanli|yari zamanli|kismi zamanli|donemsel|gecici|sezonluk|"
    r"sozlesmeli|contract|contractor|temporary|internship|intern|staj|stajyer|freelance|serbest zamanli|"
    r"proje bazli|permanent|kadrolu"
)
_TOKEN_SPLIT_RE = re.compile(r"\s*[·•|,;/]\s*|\s+[-–—]\s+")
_PAREN_RE = re.compile(r"\(([^()]{2,40})\)")
_SALARY_LINE_RE = re.compile(r"[$€£₺]\s?\d|\d\s?(tl|try|usd|eur)\b", re.I)
_LINKEDIN_PATH_RE = re.compile(r"^/(?:comm/)?jobs/view/(?:[^/?#]*-)?(\d{6,})(?:/|$)")
_KARIYERNET_PATH_RE = re.compile(r"^/is-ilani/([a-z0-9\-]+?)-(\d{5,})(?:/|$)")
_INDEED_KEY_RE = re.compile(r"[0-9a-f]{12,32}", re.I)
_INDEED_HOST_RE = re.compile(r"(?:[a-z]{2}|www)\.indeed\.com")
_JOB_PATH_RE = re.compile(
    r"/(?:jobs?|job-?details?|careers?|kariyer|ilan|ilanlar|is-ilan[a-z]*|positions?|vacanc[a-z]+|"
    r"openings?|postings?|viewjob|o)/[^/]|[?&](?:gh_jid|jobid|job_id|jk)=",
    re.I,
)
_NOT_JOB_PATH_RE = re.compile(r"unsubscribe|preferences|settings|privacy|/search|/alerts?/|/help|login", re.I)
# Yalnız Glassdoor'un bilinen ülke alan adları; benzer görünen başka alan adları (glassdoor.tk) sayılmaz.
_GLASSDOOR_HOST_RE = re.compile(
    r"(?:[a-z0-9\-]+\.)*(glassdoor\.(?:com|com\.tr|co\.uk|de|fr|ca|co\.in|com\.au|nl|it|es|ie|sg|ch|at|be"
    r"|com\.br|com\.mx|com\.ar|com\.hk|co\.nz))"
)
_GLASSDOOR_PATH_RE = re.compile(
    r"/job-listing/[A-Za-z0-9._,~%+()!'&=\-]{1,300}\.htm|/partner/jobListing\.htm", re.I
)
_GLASSDOOR_ID_RE = re.compile(r"\d{6,20}")
_YENIBIRIS_PATH_RE = re.compile(r"^/is-ilani/([a-z0-9\-]+)/(\d{5,})(?:/|$)")
_ELEMAN_PATH_RE = re.compile(r"^/is-ilani/([a-z0-9\-]+?)-i(\d{5,})(?:/|$)")
_YOUTHALL_PATH_RE = re.compile(r"^/(tr|en)/([A-Za-z0-9\-]{1,80})/([A-Za-z0-9\-]{1,150}_\d{1,12})(?:/|$)")
_TOPTALENT_PATH_RE = re.compile(r"^/([a-z0-9\-]{1,200})-(\d{4,})(?:/|$)")
_SECRETCV_PATH_RE = re.compile(r"^/((?:[a-z0-9\-]{1,200}-)?(\d{6,}))(?:/|$)")
#: Tıklama izleme bağlantılarında asıl adresi taşıyan sorgu parametreleri.
_REDIRECT_PARAMS = frozenset(
    {"url", "u", "redirect", "redirect_url", "redirect_uri", "redirecturl", "target", "target_url",
     "targeturl", "dest", "destination", "link", "to", "goto", "r", "q", "href", "next", "continue",
     "returnurl", "return_url", "location"}
)  # fmt: skip
_INNER_URL_RE = re.compile(r"https?(?::|%)", re.I)
_ENCODED_URL_RE = re.compile(r"https?%", re.I)
#: LinkedIn uyarısının arama ifadesi: konu satırı ya da gövdedeki başlık ("Your job alert for X").
_QUOTES = "\"'“”‘’«»"
_SEARCH_RES: tuple[re.Pattern[str], ...] = (
    re.compile(r"\byour job alert (?:for|has been created:?) (?P<q>.+)$", re.I),
    re.compile(r"^(?:linkedin )?job alerts?\s*[:\-–]\s*(?P<q>.+)$", re.I),
    re.compile(rf"^[{_QUOTES}](?P<q>[^{_QUOTES}]+)[{_QUOTES}]\s*(?::|-|–|için\b)", re.I),
    re.compile(r"^(?P<q>.+?) için (?:[iİ]ş (?:ilanı )?uyarınız|[iİ]ş alarmınız)", re.I),
    re.compile(r"[iİ]ş (?:ilanı )?uyarınız\s*[:\-–]\s*(?P<q>.+)$", re.I),
    re.compile(r"^(?P<q>.+?) için \d+\+? yeni (?:iş )?ilan", re.I),
    re.compile(r"^(?P<q>.+?): \d+\+? (?:new jobs?|yeni (?:iş )?ilan)", re.I),
    re.compile(r"^\d+\+? new jobs? for (?P<q>.+)$", re.I),
)

Matcher = Callable[[str], "tuple[str, str] | None"]


@dataclass(slots=True)
class _Line:
    """Gövdenin bir satırı: metni ve satırdaki bağlantılar (adres, bağlantı metni)."""

    text: str = ""
    links: list[tuple[str, str]] = field(default_factory=list)


@dataclass(slots=True)
class _Hit:
    url: str
    index: int
    title: str = ""
    #: İlanın bağlantısını taşıyan son satır (kartın bittiği yeri bulmak için).
    last: int = 0


@dataclass(slots=True)
class _Card:
    """Bir ilan kartı: unvan, şirket/konum adayı satırlar ve karttaki bütün satırlar (unvan hariç)."""

    title: str = ""
    details: list[str] = field(default_factory=list)
    lines: list[str] = field(default_factory=list)


@dataclass(slots=True)
class _Body:
    lines: list[_Line] = field(default_factory=list)
    #: HTML yarıda kesilmiş görünüyor (okuma sınırı): son kart eksik olabilir.
    truncated: bool = False


class _LineParser(HTMLParser):
    """HTML gövdeyi blok öğe sınırlarında satırlara böler; bağlantıları satırlarıyla eşler."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.lines: list[_Line] = []
        #: Gövde bir bağlantının ortasında bitti: o bağlantının metni yarımdır.
        self.cut_in_anchor = False
        self._parts: list[str] = []
        self._links: list[tuple[str, str]] = []
        self._href: str | None = None
        self._anchor: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _SKIP_TAGS:
            self._skip += 1
        elif tag in _BLOCK_TAGS:
            self._flush()
        elif tag == "a":
            self._close_anchor()
            self._href = next((value for key, value in attrs if key == "href" and value), None)

    def handle_endtag(self, tag: str) -> None:
        if tag in _SKIP_TAGS:
            self._skip = max(0, self._skip - 1)
        elif tag == "a":
            self._close_anchor()
            self._href = None
        elif tag in _BLOCK_TAGS:
            self._flush()

    def handle_data(self, data: str) -> None:
        if self._skip:
            return
        self._parts.append(data)
        if self._href is not None:
            self._anchor.append(data)

    def _close_anchor(self) -> None:
        if self._href:
            self._links.append((self._href, normalize_ws(" ".join(self._anchor))))
        self._anchor = []

    def _flush(self) -> None:
        # Bağlantı bir kartın tamamını sarıyorsa her satır aynı bağlantıyla eşlenir.
        self._close_anchor()
        # Tek blokta yüz binlerce karakter bir kart satırı olamaz; her kart için yeniden işlenmesin.
        text = normalize_ws("".join(self._parts)[:_MAX_TEXT_LINE_CHARS])
        if text or self._links:
            self.lines.append(_Line(text, self._links))
        self._parts, self._links = [], []

    def close(self) -> None:
        super().close()
        if self._href is not None and not self._skip:
            # Yarım kalan bağlantı metni unvan sanılmaz: bağlantı da metni de atılır.
            self.cut_in_anchor = True
            self._href, self._anchor, self._parts = None, [], []
        self._flush()


# --- Genel arayüz --------------------------------------------------------------------------------


def detect_alert_kind(sender: str | None, subject: str | None = None) -> str:
    """Gönderen adresinden uyarı türünü bulur (`ALERT_SOURCES` anahtarı); tanınmıyorsa `generic`."""
    domain = email_domain(sender) or fold(sender)
    for known, kind in ALERT_DOMAINS.items():
        if domain == known or domain.endswith(f".{known}"):
            return kind
    return "generic"


def parse_alert(
    *,
    sender: str | None,
    subject: str | None = None,
    html: str | None = None,
    text: str | None = None,
    received_at: datetime | None = None,
) -> list[NormalizedJob]:
    """İş uyarısı iletisindeki ilanları döndürür; tanınmayan ileti boş liste verir.

    Önce gönderene özgü kural denenir; sonuç yoksa genel kural (ilan adresine benzeyen bağlantılar)
    çalışır. Kayıtlar özettir (`is_snippet=True`): yalnız e-postadaki ilan kartında yazanları içerir.
    """
    return _parse(detect_alert_kind(sender, subject), html, text, received_at, subject, fallback=True)


def parse_linkedin(
    html: str | None = None,
    text: str | None = None,
    received_at: datetime | None = None,
    subject: str | None = None,
) -> list[NormalizedJob]:
    return _parse("linkedin", html, text, received_at, subject)


def parse_indeed(
    html: str | None = None, text: str | None = None, received_at: datetime | None = None
) -> list[NormalizedJob]:
    return _parse("indeed", html, text, received_at)


def parse_kariyernet(
    html: str | None = None, text: str | None = None, received_at: datetime | None = None
) -> list[NormalizedJob]:
    return _parse("kariyernet", html, text, received_at)


def parse_generic(
    html: str | None = None, text: str | None = None, received_at: datetime | None = None
) -> list[NormalizedJob]:
    return _parse("generic", html, text, received_at)


def _parse(
    kind: str,
    html: str | None,
    text: str | None,
    received_at: datetime | None,
    subject: str | None = None,
    *,
    fallback: bool = False,
) -> list[NormalizedJob]:
    """HTML gövdeyi, gerekirse düz metin gövdeyi de okur.

    İleti okuma sınırında kesildiyse HTML parçasının sonu eksiktir; düz metin parçası iletide önce
    geldiği için çoğunlukla tamdır. Bu yüzden HTML'de bulunmayan ilanlar düz metinden tamamlanır.
    """
    bodies = [body for body in (_html_body(html), _text_body(text)) if body.lines]
    kinds = [kind] if kind == "generic" or not fallback else [kind, "generic"]
    for current in kinds:
        jobs: list[NormalizedJob] = []
        seen: set[str] = set()
        for body in bodies:
            if jobs and current == "generic":
                # Genel kuralda kimlik adresten türer; iki gövdedeki adres farklı yazılmış olabilir.
                break
            for job in _extract(body, current, received_at, subject):
                if job.source_job_id not in seen:
                    seen.add(job.source_job_id)
                    jobs.append(job)
        if jobs:
            return jobs[:MAX_JOBS]
    return []


# --- Bağlantı tanıma -----------------------------------------------------------------------------


def _split(href: str) -> tuple[str, str, str] | None:
    """Bağlantıyı (ana makine, yol, sorgu) olarak ayırır; http(s) değilse None."""
    try:
        parts = urlsplit(href.strip())
        host = parts.hostname
    except ValueError:
        return None
    if parts.scheme.lower() not in ("http", "https") or not host:
        return None
    return host.lower(), parts.path, parts.query


def _on_site(host: str, domain: str) -> bool:
    return host == domain or host.endswith(f".{domain}")


def _wrapped_urls(href: str) -> list[str]:
    """İzleme bağlantısının sorgu parametresinde yazan asıl adres(ler). Yalnız metin çözülür, istek yok.

    `https://click.site.example/track?url=https%3A%2F%2Fsite.example%2Filan%2F12` -> asıl adres. Değer iki
    kez kodlanmış olabilir; asıl adres başka bir biçimde (base64, kısa kod) gizlenmişse sonuç boştur.
    """
    if len(href) > _MAX_HREF_CHARS or not _INNER_URL_RE.search(href, 8):
        return []
    try:
        query = parse_qs(urlsplit(href.strip()).query, max_num_fields=60)
    except ValueError:
        return []
    found: list[str] = []
    for key, values in query.items():
        if key.lower() not in _REDIRECT_PARAMS:
            continue
        for value in values[:2]:
            candidate = value.strip()
            for _ in range(2):
                if not _ENCODED_URL_RE.match(candidate):
                    break
                candidate = unquote(candidate)
            if candidate[:7].lower() == "http://" or candidate[:8].lower() == "https://":
                found.append(candidate)
    return found


def _match(matcher: Matcher, href: str, depth: int = 0) -> tuple[str, str] | None:
    """Önce izleme bağlantısının içindeki asıl adres, sonra bağlantının kendisi denenir."""
    if depth < 2:
        for inner in _wrapped_urls(href):
            found = _match(matcher, inner, depth + 1)
            if found is not None:
                return found
    return matcher(href)


def _linkedin_link(href: str) -> tuple[str, str] | None:
    parts = _split(href)
    if parts is None or not _on_site(parts[0], "linkedin.com"):
        return None
    match = _LINKEDIN_PATH_RE.match(parts[1])
    if not match:
        return None
    job_id = match.group(1)
    return job_id, f"https://www.linkedin.com/jobs/view/{job_id}/"


def _indeed_link(href: str) -> tuple[str, str] | None:
    parts = _split(href)
    if parts is None or not _on_site(parts[0], "indeed.com"):
        return None
    key = (parse_qs(parts[2]).get("jk") or [""])[0]
    if not _INDEED_KEY_RE.fullmatch(key):
        return None
    # İzleme alt alan adları (ör. tıklama sayacı) yerine sitenin kendi ilan adresi yazılır.
    host = parts[0] if _INDEED_HOST_RE.fullmatch(parts[0]) else "www.indeed.com"
    return key.lower(), f"https://{host}/viewjob?jk={key.lower()}"


def _kariyernet_link(href: str) -> tuple[str, str] | None:
    parts = _split(href)
    if parts is None or not _on_site(parts[0], "kariyer.net"):
        return None
    match = _KARIYERNET_PATH_RE.match(parts[1].lower())
    if not match:
        return None
    return match.group(2), f"https://www.kariyer.net/is-ilani/{match.group(1)}-{match.group(2)}"


def _glassdoor_link(href: str) -> tuple[str, str] | None:
    """`/job-listing/<slug>.htm?jl=<id>` ya da `/partner/jobListing.htm?jobListingId=<id>`; ülke alan
    adları (`glassdoor.com.tr`, `glassdoor.co.uk`) da sayılır. Yol korunur, yalnız ilan kimliği kalır."""
    parts = _split(href)
    host = _GLASSDOOR_HOST_RE.fullmatch(parts[0]) if parts else None
    if parts is None or host is None or not _GLASSDOOR_PATH_RE.fullmatch(parts[1]) or ".." in parts[1]:
        return None
    with contextlib.suppress(ValueError):
        query = {key.lower(): values[0] for key, values in parse_qs(parts[2], max_num_fields=60).items()}
        for name, shown in (("jl", "jl"), ("joblistingid", "jobListingId")):
            job_id = query.get(name, "")
            if _GLASSDOOR_ID_RE.fullmatch(job_id) and len(parts[1]) <= 400:
                return job_id, f"https://www.{host.group(1)}{parts[1]}?{shown}={job_id}"
    return None


def _yenibiris_link(href: str) -> tuple[str, str] | None:
    parts = _split(href)
    if parts is None or not _on_site(parts[0], "yenibiris.com"):
        return None
    match = _YENIBIRIS_PATH_RE.match(parts[1].lower())
    if not match:
        return None
    return match.group(2), f"https://www.yenibiris.com/is-ilani/{match.group(1)}/{match.group(2)}"


def _eleman_link(href: str) -> tuple[str, str] | None:
    parts = _split(href)
    if parts is None or not _on_site(parts[0], "eleman.net"):
        return None
    match = _ELEMAN_PATH_RE.match(parts[1].lower())
    if not match:
        return None
    return match.group(2), f"https://www.eleman.net/is-ilani/{match.group(1)}-i{match.group(2)}"


def _youthall_link(href: str) -> tuple[str, str] | None:
    # Sondaki sayının site genelinde tekil olduğu bilinmiyor; kimlik `şirket/ilan_no` bütünüdür.
    parts = _split(href)
    if parts is None or not _on_site(parts[0], "youthall.com"):
        return None
    match = _YOUTHALL_PATH_RE.match(parts[1])
    if not match:
        return None
    lang, company, slug = match.groups()
    return f"{company}/{slug}".lower(), f"https://www.youthall.com/{lang}/{company}/{slug}"


def _toptalent_link(href: str) -> tuple[str, str] | None:
    parts = _split(href)
    if parts is None or not _on_site(parts[0], "toptalent.co"):
        return None
    match = _TOPTALENT_PATH_RE.match(parts[1].lower())
    if not match:
        return None
    return match.group(2), f"https://toptalent.co/{match.group(1)}-{match.group(2)}"


def _secretcv_link(href: str) -> tuple[str, str] | None:
    parts = _split(href)
    if parts is None or not _on_site(parts[0], "secretcv.com"):
        return None
    match = _SECRETCV_PATH_RE.match(parts[1].lower())
    if not match:
        return None
    return match.group(2), f"https://www.secretcv.com/{match.group(1)}"


def _generic_link(href: str) -> tuple[str, str] | None:
    # Alıcıya özel parametreler (e-posta, belirteç) ilan kaydına yazılmaz; ilan yolu parça kimliğinde
    # olabildiği için ("#/jobs/12") tanıma temizlenmiş adresin tamamında yapılır.
    url = normalize.strip_private_params(href)
    if not url:
        return None
    parts = urlsplit(url)
    path = f"{parts.path}#{parts.fragment}?{parts.query}"
    if not _JOB_PATH_RE.search(path) or _NOT_JOB_PATH_RE.search(path):
        return None
    return normalize.stable_id(url), url


def _isinolsun_link(href: str) -> tuple[str, str] | None:
    # İlan adresi biçimi doğrulanamadı: sitenin kendi alan adındaki bağlantılara genel kural uygulanır.
    parts = _split(href)
    if parts is None or not _on_site(parts[0], "isinolsun.com"):
        return None
    return _generic_link(href)


_MATCHERS: dict[str, Matcher] = {
    "linkedin": _linkedin_link,
    "indeed": _indeed_link,
    "kariyernet": _kariyernet_link,
    "glassdoor": _glassdoor_link,
    "yenibiris": _yenibiris_link,
    "eleman": _eleman_link,
    "youthall": _youthall_link,
    "toptalent": _toptalent_link,
    "secretcv": _secretcv_link,
    "isinolsun": _isinolsun_link,
    "generic": _generic_link,
}


# --- Satırlar ve çıkarım -------------------------------------------------------------------------


def _html_body(html: str | None) -> _Body:
    if not html or not html.strip():
        return _Body()
    clipped = html[:MAX_BODY_CHARS]
    parser = _LineParser()
    tail = ""
    # Bozuk HTML'de o ana dek toplanan satırlarla yetinilir.
    with contextlib.suppress(ValueError, AssertionError):
        parser.feed(clipped)
        tail = parser.rawdata[:3].lower()
        parser.close()
    # Tam bir belge (`<html>` ile açılmış) kapanmadan bitiyorsa okuma sınırında kesilmiştir. Kesinti yeni
    # bir bağlantının içindeyse (metni ya da adresi yarım) ondan önceki kart tamdır; değilse son kartın
    # satırları eksik olabilir.
    folded_head, folded_tail = clipped[:2000].lower(), clipped[-2000:].lower()
    unfinished = ("<html" in folded_head or "<body" in folded_head) and not (
        "</html" in folded_tail or "</body" in folded_tail
    )
    next_link_started = parser.cut_in_anchor or tail in ("<a ", "<a\n", "<a\t", "<a\r")
    return _Body(parser.lines, truncated=unfinished and not next_link_started)


def _text_body(text: str | None) -> _Body:
    return _Body([_text_line(raw) for raw in (text or "")[:MAX_BODY_CHARS].splitlines()])


def _text_line(raw: str) -> _Line:
    links = [(url.rstrip(".,;"), "") for url in _URL_RE.findall(raw)]
    raw = raw[:_MAX_TEXT_LINE_CHARS]
    rest = normalize_ws(_URL_RE.sub(" ", raw)).rstrip(_LABEL_TAIL_CHARS)
    return _Line(rest, links)


def _extract(
    body: _Body, kind: str, received_at: datetime | None, subject: str | None = None
) -> list[NormalizedJob]:
    lines = body.lines
    matcher = _MATCHERS[kind]
    hits: dict[str, _Hit] = {}
    owners: dict[int, set[str]] = {}
    for index, line in enumerate(lines):
        for href, anchor in line.links:
            found = _match(matcher, href)
            if found is None:
                continue
            job_id, url = found
            owners.setdefault(index, set()).add(job_id)
            hit = hits.setdefault(job_id, _Hit(url=url, index=index))
            hit.last = index
            if not hit.title and _usable_title(anchor):
                hit.title, hit.index = anchor, index
    if body.truncated and hits:
        _drop_cut_card(lines, hits)
    search = _search_phrase(subject, lines) if kind == "linkedin" and hits else ""
    jobs: list[NormalizedJob | None] = []
    for job_id, hit in list(hits.items())[:MAX_JOBS]:
        card = _card(lines, hit, job_id, owners)
        if not card.title:
            continue
        company, location = _company_location(card.details)
        workplace, employment, easy_apply = _labels(card.lines)
        tags = [EASY_APPLY_TAG] if easy_apply else []
        if search:
            tags.append(f"Uyarı: {search}")
        jobs.append(
            common.build_job(
                ALERT_SOURCES[kind],
                job_id=job_id,
                url=hit.url,
                title=card.title,
                company=company,
                location=location,
                remote=True if workplace == "remote" else None,
                hybrid=True if workplace == "hybrid" else None,
                onsite=True if workplace == "onsite" else None,
                employment_hints=employment,
                salary=_salary(card.lines),
                # Genel eşleşmede kartın sınırı belirsizdir; iletinin başka satırları ilana yazılmasın.
                text="" if kind == "generic" else _card_text(card.lines),
                is_snippet=True,
                tags=tags,
                posted_at=received_at,
                attribution=_ATTRIBUTION[kind],
                raw={"alert": {"search": search}} if search else None,
            )
        )
    return common.collect(jobs)


def _drop_cut_card(lines: list[_Line], hits: dict[str, _Hit]) -> None:
    """Kesilmiş gövdede son kart eksik olabilir (şirketi, konumu yazılmadan bitmiş); yarım kayıt
    üretmek yerine atılır. Karttan sonra başka bir bağlantı (altbilgi) geliyorsa kart tamdır."""
    job_id, hit = max(hits.items(), key=lambda item: item[1].last)
    if not any(line.links for line in lines[hit.last + 1 :]):
        del hits[job_id]


def _card(lines: list[_Line], hit: _Hit, job_id: str, owners: dict[int, set[str]]) -> _Card:
    """İlan kartının unvanı, şirket/konum adayı satırları ve bütün satırları."""
    own = lines[hit.index].text
    if hit.title:
        rest = normalize_ws(own.replace(hit.title, " ", 1)) if own != hit.title else ""
        card = _Card(hit.title)
        _add_line(card, rest)
        for index in range(hit.index + 1, min(len(lines), hit.index + _CARD_WINDOW)):
            if owners.get(index, {job_id}) - {job_id} or _ends_card(lines[index], index in owners, card):
                break
            _add_line(card, lines[index].text)
        return card
    # Bağlantının kendi metni yoksa (düz metin gövde, yalnız düğme) unvan bağlantıdan önceki satırlardadır.
    block: list[tuple[str, bool]] = []
    usable = 0
    for index in range(hit.index - 1, max(-1, hit.index - _CARD_WINDOW), -1):
        text = lines[index].text
        if owners.get(index, {job_id}) - {job_id}:
            break
        if not text:
            if usable:
                break
            continue
        ok = _usable_detail(text)
        block.insert(0, (text, ok))
        usable += ok
        if usable > _MAX_DETAILS:
            break
    block.append((own, _usable_title(own)))
    first = next((position for position, (_text, ok) in enumerate(block) if ok), None)
    if first is None:
        return _Card()
    card = _Card(block[first][0])
    for text, _ok in block[first + 1 :]:
        _add_line(card, text)
    return card


def _ends_card(line: _Line, is_job_line: bool, card: _Card) -> bool:
    """İlan olmayan bir bağlantı taşıyan satır (altbilgi, "tüm ilanlar", abonelik) kartı bitirir.

    Tek istisna unvanın hemen altındaki bağlantılı satırdır: şirket adı şirket sayfasına bağlanmış olabilir.
    """
    if is_job_line or not line.links:
        return False
    if any(_NOT_JOB_PATH_RE.search(href) for href, _anchor in line.links):
        return True
    return bool(card.details) or not _usable_detail(line.text)


def _add_line(card: _Card, text: str) -> None:
    """Satırı karta ekler; şirket ya da konum olabilecek ilk birkaç satır ayrıca `details`'e girer."""
    if not text or not any(ch.isalnum() for ch in text):
        return
    card.lines.append(text)
    if len(card.details) < _MAX_DETAILS and _usable_detail(text) and not _is_employment_label(text):
        card.details.append(text)


def _usable_title(value: str) -> bool:
    return 3 <= len(value) <= 160 and _usable_detail(value)


def _usable_detail(value: str) -> bool:
    if not value or len(value) > _MAX_LINE or not any(ch.isalpha() for ch in value):
        return False
    return not (_NOISE_RE.match(fold(value)) or _SALARY_LINE_RE.search(value) or _URL_RE.search(value))


def _is_employment_label(value: str) -> bool:
    return bool(_EMPLOYMENT_LABEL_RE.fullmatch(fold(value).strip(" ()")))


def _workplace_label(value: str) -> str | None:
    folded = fold(value).strip(" ()")
    return next((kind for kind, pattern in _WORKPLACE_LABELS if pattern.fullmatch(folded)), None)


def _tokens(line: str) -> list[str]:
    """Satırın etiket olabilecek parçaları: ayraçla ayrılmış bölümler ve parantez içleri."""
    if len(line) > _MAX_LINE:
        return []
    inner = _PAREN_RE.findall(line)
    return [*inner, *(part for part in _TOKEN_SPLIT_RE.split(_PAREN_RE.sub(" ", line)) if part.strip())]


def _labels(lines: list[str]) -> tuple[str | None, list[str], bool]:
    """Kart satırlarından (çalışma biçimi, çalışma türü ipuçları, kolay başvuru var mı)."""
    workplace: str | None = None
    employment: list[str] = []
    easy_apply = False
    for line in lines:
        for token in _tokens(line):
            workplace = workplace or _workplace_label(token)
            if _is_employment_label(token):
                employment.append(token)
            easy_apply = easy_apply or bool(_EASY_APPLY_RE.match(fold(token).strip()))
    return workplace, employment, easy_apply


def _salary(lines: list[str]) -> normalize.Salary | None:
    for line in lines:
        if len(line) <= _MAX_LINE * 2 and _SALARY_LINE_RE.search(line) and not _URL_RE.search(line):
            salary = normalize.parse_salary(line)
            if not salary.is_empty:
                return salary
    return None


def _is_prose(line: str) -> bool:
    """Satır kısa bir kart satırı değil de cümle mi? (uzun ya da noktalama ile bitiyor)"""
    return len(line) > 100 or len(line.split()) > 10 or line.rstrip().endswith((".", "!", "?"))


def _card_text(lines: list[str]) -> str:
    """Kartta yazanların kısa dökümü (düğme metinleri hariç): ilanın e-postadaki hâli."""
    kept: list[str] = []
    size = 0
    had_prose = False
    for line in lines:
        if _BUTTON_RE.match(fold(line)) or _URL_RE.search(line) or line in kept:
            continue
        prose = _is_prose(line)
        if "@" in line or (prose and had_prose):
            # Kart kısa satırlardan ve en çok bir özet cümlesinden oluşur; ikinci cümle ya da e-posta
            # adresi kartın bittiğini, iletinin düz yazısının başladığını gösterir.
            break
        had_prose = had_prose or prose
        clipped = line[:_MAX_CARD_LINE_CHARS]
        if len(kept) >= _MAX_CARD_LINES or size + len(clipped) > _MAX_CARD_CHARS:
            break
        kept.append(clipped)
        size += len(clipped)
    return "\n".join(kept)


def _search_phrase(subject: str | None, lines: list[_Line]) -> str:
    """Uyarının arama ifadesi: konu satırından ya da gövdenin başındaki başlıktan; yoksa boş."""
    candidates = [subject or "", *(line.text for line in lines[:15])]
    for candidate in candidates:
        value = normalize_ws(candidate)
        if not value or len(value) > 200 or _URL_RE.search(value):
            continue
        for pattern in _SEARCH_RES:
            match = pattern.search(value)
            if not match:
                continue
            phrase = normalize_ws(match.group("q")).strip(_QUOTES + " .:–-")
            if 2 <= len(phrase) <= _MAX_SEARCH_CHARS:
                return phrase
    return ""


def _company_location(details: list[str]) -> tuple[str, str]:
    """Ayrıntı satırlarından (şirket, konum): `"Acme · İstanbul"`, `"Acme - Ankara"` ya da iki ayrı satır."""
    if not details:
        return "", ""
    first = details[0]
    for separator in (" · ", " • ", " | "):
        if separator in first:
            company, *rest = (part.strip() for part in first.split(separator))
            # "Acme · İstanbul · Hibrit · Tam zamanlı": etiketler konum değildir (ayrıca okunurlar).
            places = [part for part in rest if part and not _is_employment_label(part)]
            named = [part for part in places if not _workplace_label(part)]
            return company, next(iter(named or places), "")
    company, dash, tail = first.rpartition(" - ")
    if dash and _is_place(tail):
        return company.strip(), tail.strip()
    second = details[1] if len(details) > 1 else ""
    return first, second if _is_place(second) or (second and len(second) <= 60) else ""


def _is_place(value: str) -> bool:
    place = normalize.parse_location(value)
    return bool(place.country or place.city or place.remote)

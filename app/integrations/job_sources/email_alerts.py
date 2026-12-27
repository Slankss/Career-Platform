"""İş uyarısı e-postalarını ilan kayıtlarına çevirir (LinkedIn, Indeed, kariyer.net ve genel yedek).

Girdi, posta kutusundan ZATEN alınmış ileti gövdesidir. Bu dosya hiçbir bağlantıyı açmaz ya da izlemez:
bağlantıyı sunucudan açmak o siteye otomatik erişim olurdu. İletiden yalnız unvan, şirket, konum ve
bağlantı çıkarılır; izleme parametreleri atılır. Şablonlar sık değiştiği için kurallar hoşgörülüdür:
tanınmayan düzen hata değil boş sonuçtur.
"""

from __future__ import annotations

import contextlib
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from html.parser import HTMLParser
from urllib.parse import parse_qs, urlsplit

from app.core.text import email_domain, fold, normalize_ws
from app.integrations.job_sources import _common as common
from app.integrations.job_sources import normalize
from app.integrations.job_sources.base import NormalizedJob

#: Uyarı türü -> `JobPosting.source` değeri.
ALERT_SOURCES: dict[str, str] = {
    "linkedin": "linkedin_alert",
    "indeed": "indeed_alert",
    "kariyernet": "kariyernet_alert",
    "generic": "email_alert",
}
#: Tanınan uyarı gönderenlerinin alan adları (alt alan adları da sayılır) -> uyarı türü. Posta kutusu
#: taranırken yalnız bu alan adlarından (ve kullanıcının eklediklerinden) gelen iletiler istenir.
ALERT_DOMAINS: dict[str, str] = {
    "linkedin.com": "linkedin",
    "indeed.com": "indeed",
    "kariyer.net": "kariyernet",
}
_ATTRIBUTION: dict[str, str] = {
    "linkedin": "LinkedIn iş uyarısı e-postası",
    "indeed": "Indeed iş uyarısı e-postası",
    "kariyernet": "kariyer.net iş uyarısı e-postası",
    "generic": "İş uyarısı e-postası",
}
MAX_BODY_CHARS = 2_000_000
MAX_JOBS = 100
_MAX_DETAILS = 3
_MAX_LINE = 120

_BLOCK_TAGS = frozenset(
    {"p", "div", "td", "th", "tr", "table", "li", "ul", "ol", "h1", "h2", "h3", "h4", "h5", "h6", "br", "hr",
     "section", "article", "header", "footer", "blockquote", "center"}
)  # fmt: skip
_SKIP_TAGS = frozenset({"script", "style", "head", "title"})
_URL_RE = re.compile(r"https?://[^\s<>\"')\]]+", re.I)
_LABEL_TAIL_RE = re.compile(r"[\s:：\-–>»]+$")
_NOISE_RE = re.compile(
    r"^(view job|see job|view details|apply|apply now|easily apply|easy apply|quick apply|hemen basvur|"
    r"basvur|ilani gor|ilani goruntule|ilani incele|ilana git|incele|detaylar?|detayli bilgi|new|yeni|"
    r"promoted|sponsored|sponsorlu|actively recruiting|be an early applicant|just posted|today|bugun|"
    r"view all jobs|see all jobs|tum ilanlari gor|\d+ (school )?alum\w*|\d+ connections?|"
    r"\d+\+? (days?|gun|saat|hours?|weeks?|hafta) (ago|once))$"
)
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


class _LineParser(HTMLParser):
    """HTML gövdeyi blok öğe sınırlarında satırlara böler; bağlantıları satırlarıyla eşler."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.lines: list[_Line] = []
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
        text = normalize_ws("".join(self._parts))
        if text or self._links:
            self.lines.append(_Line(text, self._links))
        self._parts, self._links = [], []

    def close(self) -> None:
        super().close()
        self._flush()


# --- Genel arayüz --------------------------------------------------------------------------------


def detect_alert_kind(sender: str | None, subject: str | None = None) -> str:
    """Gönderen adresinden uyarı türünü bulur: `linkedin`, `indeed`, `kariyernet` ya da `generic`."""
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
    çalışır. Kayıtlar özettir (`is_snippet=True`): yalnız unvan, şirket, konum ve bağlantı içerir.
    """
    kind = detect_alert_kind(sender, subject)
    lines = _lines(html, text)
    jobs = _extract(lines, kind, received_at) if kind != "generic" else []
    return jobs or _extract(lines, "generic", received_at)


def parse_linkedin(
    html: str | None = None, text: str | None = None, received_at: datetime | None = None
) -> list[NormalizedJob]:
    return _extract(_lines(html, text), "linkedin", received_at)


def parse_indeed(
    html: str | None = None, text: str | None = None, received_at: datetime | None = None
) -> list[NormalizedJob]:
    return _extract(_lines(html, text), "indeed", received_at)


def parse_kariyernet(
    html: str | None = None, text: str | None = None, received_at: datetime | None = None
) -> list[NormalizedJob]:
    return _extract(_lines(html, text), "kariyernet", received_at)


def parse_generic(
    html: str | None = None, text: str | None = None, received_at: datetime | None = None
) -> list[NormalizedJob]:
    return _extract(_lines(html, text), "generic", received_at)


# --- Bağlantı tanıma -----------------------------------------------------------------------------


def _split(href: str) -> tuple[str, str, str] | None:
    """Bağlantıyı (ana makine, yol, sorgu) olarak ayırır; http(s) değilse None."""
    try:
        parts = urlsplit(href.strip())
    except ValueError:
        return None
    if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
        return None
    return parts.hostname.lower(), parts.path, parts.query


def _linkedin_link(href: str) -> tuple[str, str] | None:
    parts = _split(href)
    if parts is None or not (parts[0] == "linkedin.com" or parts[0].endswith(".linkedin.com")):
        return None
    match = _LINKEDIN_PATH_RE.match(parts[1])
    if not match:
        return None
    job_id = match.group(1)
    return job_id, f"https://www.linkedin.com/jobs/view/{job_id}/"


def _indeed_link(href: str) -> tuple[str, str] | None:
    parts = _split(href)
    if parts is None or not (parts[0] == "indeed.com" or parts[0].endswith(".indeed.com")):
        return None
    key = (parse_qs(parts[2]).get("jk") or [""])[0]
    if not _INDEED_KEY_RE.fullmatch(key):
        return None
    # İzleme alt alan adları (ör. tıklama sayacı) yerine sitenin kendi ilan adresi yazılır.
    host = parts[0] if _INDEED_HOST_RE.fullmatch(parts[0]) else "www.indeed.com"
    return key.lower(), f"https://{host}/viewjob?jk={key.lower()}"


def _kariyernet_link(href: str) -> tuple[str, str] | None:
    parts = _split(href)
    if parts is None or not (parts[0] == "kariyer.net" or parts[0].endswith(".kariyer.net")):
        return None
    match = _KARIYERNET_PATH_RE.match(parts[1].lower())
    if not match:
        return None
    return match.group(2), f"https://www.kariyer.net/is-ilani/{match.group(1)}-{match.group(2)}"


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


_MATCHERS: dict[str, Matcher] = {
    "linkedin": _linkedin_link,
    "indeed": _indeed_link,
    "kariyernet": _kariyernet_link,
    "generic": _generic_link,
}


# --- Satırlar ve çıkarım -------------------------------------------------------------------------


def _lines(html: str | None, text: str | None) -> list[_Line]:
    """HTML gövde varsa onu, yoksa düz metin gövdeyi satırlara çevirir."""
    if html and html.strip():
        parser = _LineParser()
        # Bozuk HTML'de o ana dek toplanan satırlarla yetinilir.
        with contextlib.suppress(ValueError, AssertionError):
            parser.feed(html[:MAX_BODY_CHARS])
            parser.close()
        if parser.lines:
            return parser.lines
    return [_text_line(raw) for raw in (text or "")[:MAX_BODY_CHARS].splitlines()]


def _text_line(raw: str) -> _Line:
    links = [(url.rstrip(".,;"), "") for url in _URL_RE.findall(raw)]
    rest = _LABEL_TAIL_RE.sub("", normalize_ws(_URL_RE.sub(" ", raw)))
    return _Line(rest, links)


def _extract(lines: list[_Line], kind: str, received_at: datetime | None) -> list[NormalizedJob]:
    matcher = _MATCHERS[kind]
    hits: dict[str, _Hit] = {}
    owners: dict[int, set[str]] = {}
    for index, line in enumerate(lines):
        for href, anchor in line.links:
            found = matcher(href)
            if found is None:
                continue
            job_id, url = found
            owners.setdefault(index, set()).add(job_id)
            hit = hits.setdefault(job_id, _Hit(url=url, index=index))
            if not hit.title and _usable_title(anchor):
                hit.title, hit.index = anchor, index
    jobs: list[NormalizedJob | None] = []
    for job_id, hit in list(hits.items())[:MAX_JOBS]:
        title, details = _card(lines, hit, job_id, owners)
        if not title:
            continue
        company, location = _company_location(details)
        jobs.append(
            common.build_job(
                ALERT_SOURCES[kind],
                job_id=job_id,
                url=hit.url,
                title=title,
                company=company,
                location=location,
                is_snippet=True,
                posted_at=received_at,
                attribution=_ATTRIBUTION[kind],
            )
        )
    return common.collect(jobs)


def _card(lines: list[_Line], hit: _Hit, job_id: str, owners: dict[int, set[str]]) -> tuple[str, list[str]]:
    """İlan kartının unvanını ve ayrıntı satırlarını (şirket, konum) döndürür."""
    if hit.title:
        own = lines[hit.index].text
        rest = normalize_ws(own.replace(hit.title, " ", 1)) if own != hit.title else ""
        details = [rest] if _usable_detail(rest) else []
        return hit.title, details + _following(lines, hit.index, job_id, owners, _MAX_DETAILS - len(details))
    # Bağlantının kendi metni yoksa (düz metin gövde, yalnız düğme) unvan bağlantıdan önceki satırlardadır.
    own = lines[hit.index].text
    block = _preceding(lines, hit.index, job_id, owners)
    if _usable_title(own):
        block.append(own)
    return (block[0], block[1:]) if block else ("", [])


def _following(
    lines: list[_Line], start: int, job_id: str, owners: dict[int, set[str]], limit: int
) -> list[str]:
    details: list[str] = []
    for index in range(start + 1, min(len(lines), start + 8)):
        if len(details) >= limit or owners.get(index, {job_id}) - {job_id}:
            break
        if _usable_detail(lines[index].text):
            details.append(lines[index].text)
    return details


def _preceding(lines: list[_Line], start: int, job_id: str, owners: dict[int, set[str]]) -> list[str]:
    block: list[str] = []
    for index in range(start - 1, max(-1, start - 8), -1):
        text = lines[index].text
        if owners.get(index, {job_id}) - {job_id}:
            break
        if not text:
            if block:
                break
            continue
        if _usable_detail(text):
            block.insert(0, text)
        if len(block) > _MAX_DETAILS:
            break
    return block[-(_MAX_DETAILS + 1) :]


def _usable_title(value: str) -> bool:
    return 3 <= len(value) <= 160 and _usable_detail(value)


def _usable_detail(value: str) -> bool:
    if not value or len(value) > _MAX_LINE or not any(ch.isalpha() for ch in value):
        return False
    return not (_NOISE_RE.match(fold(value)) or _SALARY_LINE_RE.search(value) or _URL_RE.search(value))


def _company_location(details: list[str]) -> tuple[str, str]:
    """Ayrıntı satırlarından (şirket, konum): `"Acme · İstanbul"`, `"Acme - Ankara"` ya da iki ayrı satır."""
    if not details:
        return "", ""
    first = details[0]
    for separator in (" · ", " • ", " | "):
        if separator in first:
            company, _, location = first.partition(separator)
            return company.strip(), location.strip()
    company, dash, tail = first.rpartition(" - ")
    if dash and _is_place(tail):
        return company.strip(), tail.strip()
    second = details[1] if len(details) > 1 else ""
    return first, second if _is_place(second) or (second and len(second) <= 60) else ""


def _is_place(value: str) -> bool:
    place = normalize.parse_location(value)
    return bool(place.country or place.city or place.remote)

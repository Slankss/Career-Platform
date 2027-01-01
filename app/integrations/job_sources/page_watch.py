"""Kariyer sayfası takibi: bir sayfayı çekip üzerindeki ilan bağlantılarını çıkarır.

Bilinen bir başvuru sistemi (Greenhouse, Lever ...) kullanmayan kurumların kendi kariyer sayfaları
içindir. Sayfa `core.http` ile bir kez çekilir, robots.txt'e uyulur; kullanım koşulları otomatik erişimi
yasaklayan siteler (`url_import.BLOCKED_SITES`) çekilmez.

Dört tür içerik tanınır:

- **HTML bağlantıları**: sayfadaki her `<a href>` bir aday öğedir. Hangisinin ilan olduğu burada
  kestirilmez; çağıran ilk denetimde gördüğü bağlantıları "bilinen" sayar ve sonraki denetimlerde yalnız
  yeni çıkanları bildirir (menü ve alt bilgi bağlantıları sabit kaldığı için elenir).
- **Gömülü veri**: ilanlarını tarayıcıda JavaScript ile çizen sayfaların çoğu veriyi HTML'in içinde de
  taşır. Şunlar okunur: schema.org JSON-LD (`JobPosting`, `ItemList`), `__NEXT_DATA__`,
  `<script type="application/json">` durum blokları (Nuxt 3 `__NUXT_DATA__` dahil) ve düz JSON olan
  `window.__NUXT__ = {...}` türü atamalar. Betik **çalıştırılmaz**, ek adres **çekilmez**; yalnız JSON
  olarak çözümlenebilen veri, düğüm ve boyut bütçesiyle gezilir. Bulunan ilanlar sayfadaki
  bağlantılarla birleştirilir (aynı adres bir kez sayılır).
- **JSON**: adres bir JSON ucu ise başlığı olan nesnelerin listesi öğe sayılır.
- **Düz metin**: bağlantı yoksa görünür metnin özeti (`text_hash`) karşılaştırılır; yalnız "sayfa
  değişti" denebilir.

Sayfa bilinen bir başvuru sisteminin panosunu gömüyorsa (`detect.detect_in_text`) pano buradan
**çekilmez**; `PageSnapshot.board_hint` ile bildirilir ki arayüz kullanıcıyı "Şirket panoları"na
yönlendirebilsin.

Gömülü verisi de olmayan (ilanları ayrı bir istekle yükleyen) sayfalarda sunucudan boş bir iskelet gelir;
böyle sayfa `readable=False` döner ve izlenemez. Başsız tarayıcı kullanılmaz.
"""

from __future__ import annotations

import hashlib
import html as htmllib
import json
import logging
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from html.parser import HTMLParser
from itertools import islice
from typing import Any
from urllib.parse import unquote, urljoin, urlsplit

from app.core import http
from app.core.errors import DomainError
from app.core.text import normalize_ws
from app.integrations.job_sources import _common as common
from app.integrations.job_sources import detect, normalize, url_import

logger = logging.getLogger(__name__)

PAGE_MAX_BYTES = 3 * 1024 * 1024
PAGE_TIMEOUT: tuple[float, float] = (5.0, 12.0)
#: Yönlendirmeler ve yeniden deneme dahil bir sayfa için toplam süre; yavaş sayfa işçiyi tutmasın.
PAGE_MAX_SECONDS = 20.0
MAX_ITEMS = 2000
TITLE_MIN_CHARS = 3
TITLE_MAX_CHARS = 200
URL_MAX_CHARS = 1000
#: Bağlantısı olmayan sayfanın "okunabilir" sayılması için gereken en az görünür metin.
MIN_TEXT_CHARS = 200

_SKIP_TEXT_TAGS = frozenset({"script", "style", "noscript", "template", "svg"})
_JSON_TITLE_KEYS = ("title", "jobTitle", "positionName", "position", "name", "text")
_JSON_URL_KEYS = ("url", "absolute_url", "hostedUrl", "applyUrl", "jobUrl", "detailUrl", "link")
_JSON_ID_KEYS = ("id", "jobId", "slug", "code", "refNumber", "reference")
_JSON_MAX_DEPTH = 6

# --- Gömülü veri sınırları. Sayfa içeriği güvenilmezdir: her adım sayıyla ya da boyutla sınırlıdır. ---
#: Tek bir gömülü veri bloğunun (betik içeriği) en çok boyutu; aşan blok okunmaz.
EMBED_MAX_BLOCK_CHARS = 2_500_000
#: Bir sayfada JSON olarak çözümlenecek toplam içerik.
EMBED_MAX_TOTAL_CHARS = 4_000_000
#: Bir sayfada çözümlenecek en çok gömülü veri bloğu.
EMBED_MAX_BLOCKS = 60
#: Gömülü veride gezilecek en çok düğüm (nesne/liste öğesi) ve en çok iç içelik.
EMBED_MAX_NODES = 250_000
EMBED_MAX_DEPTH = 48
#: Bir listedeki nesneler ancak en az bu kadarı "ilan gibi" ise ilan sayılır (tek tük başlıklı nesne,
#: sayfa başlığı ya da menü grubu olabilir).
EMBED_MIN_SIBLINGS = 3
_MAX_VALUE_CHARS = 2000

_LD_TYPE_RE = re.compile(r"\btype\s*=\s*[\"']?application/ld\+json\b", re.I)
_JSON_TYPE_RE = re.compile(r"\btype\s*=\s*[\"']?application/json\b", re.I)
_SCRIPT_TYPE_RE = re.compile(r"\btype\s*=\s*[\"']?([A-Za-z0-9/+.\-]{1,60})", re.I)
_SCRIPT_SRC_RE = re.compile(r"\bsrc\s*=", re.I)
_NUXT_DATA_RE = re.compile(r"\bid\s*=\s*[\"']?__NUXT_DATA__", re.I)
_JS_TYPES = frozenset({"", "text/javascript", "application/javascript", "module"})
# `window.__NUXT__ = {...}` türü atamalar: yalnız `=` işaretine kadar eşlenir; değer `raw_decode` ile
# JSON olarak çözümlenir (JSON değilse atlanır). Desen geri izleme yapmaz.
_ASSIGN_RE = re.compile(
    r"__(?:NUXT|NEXT_DATA|INITIAL_STATE|PRELOADED_STATE|APOLLO_STATE|INITIAL_DATA|INITIAL_PROPS|APP_STATE)__"
    r"\s{0,20}=\s{0,20}"
)
_ASSIGN_MAX_PER_SCRIPT = 4
_JSON_PARSE_PREFIX = "JSON.parse("
_DECODER = json.JSONDecoder(strict=False)

_EMBED_TITLE_KEYS = (
    "title", "jobTitle", "job_title", "positionName", "position_name", "positionTitle", "position_title",
    "postingTitle", "name", "position", "displayName",
)  # fmt: skip
_EMBED_URL_KEYS = (
    "url", "absolute_url", "absoluteUrl", "hostedUrl", "jobUrl", "job_url", "detailUrl", "detail_url",
    "publicUrl", "canonicalUrl", "permalink", "link", "href", "applyUrl", "apply_url", "path", "uri",
)  # fmt: skip
_EMBED_ID_KEYS = (
    "id", "jobId", "job_id", "slug", "code", "refNumber", "reference", "requisitionId", "req_id",
    "shortcode", "uid", "uuid", "_id", "key",
)  # fmt: skip
#: Başlığı iç nesnede taşıyan yaygın sarmalayıcılar (GraphQL `edges[].node`, Strapi `attributes` ...).
_EMBED_WRAPPER_KEYS = ("node", "attributes", "fields", "item", "job", "posting", "data")
#: Bir nesnenin ilan olduğuna işaret eden alan adları (küçük harfe çevrilmiş, ayraçsız).
_JOB_FIELD_HINTS = frozenset(
    {
        "location", "locations", "city", "country", "office", "offices", "department", "departments", "team",
        "employmenttype", "jobtype", "contracttype", "worktype", "workplacetype", "workplace", "commitment",
        "remote", "isremote", "seniority", "experiencelevel", "postedat", "publishedat", "dateposted",
        "posteddate", "publisheddate", "firstpublished", "requisitionid", "reqid", "jobid", "positionid",
        "applyurl", "hostedurl", "absoluteurl", "joburl", "jobtitle", "positionname", "positiontitle",
        "postingtitle", "hiringorganization", "validthrough",
    }
)  # fmt: skip
_JOB_NAME_RE = re.compile(
    r"job|position|opening|vacanc|posting|opportunit|requisition|career|(?<![a-z])ilan|pozisyon|kariyer", re.I
)
#: Listeyi saran, kendisi bir şey söylemeyen adlar (`jobs: {edges: [...]}`): bir üstteki ada bakılır.
_CONTAINER_NAMES = frozenset(
    {"edges", "nodes", "items", "results", "data", "list", "records", "hits", "content", "docs", "rows"}
)
_HINT_SCAN_KEYS = 64
#: İlan listesinin yanında duran süzgeç/menü listeleri ("jobCategories", "careerMenu") ilan değildir.
_NOT_JOB_NAME_RE = re.compile(
    r"categor|filter|facet|type|location|department|team|tag|alert|search|nav|menu|link|footer|header|"
    r"benefit|faq|step|locale|lang|countr|cit(?:y|ies)|office|level|function|famil|stor(?:y|ies)|path|"
    r"site|board|hour|testimonial|setting|page|seeker",
    re.I,
)


@dataclass(frozen=True, slots=True)
class PageItem:
    key: str
    title: str
    url: str


@dataclass(slots=True)
class PageSnapshot:
    url: str
    #: "links" | "embedded" | "json" | "text"
    kind: str
    items: list[PageItem] = field(default_factory=list)
    text_hash: str = ""
    text_chars: int = 0
    #: Sayfaya gömülü veriden (JSON-LD, `__NEXT_DATA__` ...) okunan öğe sayısı; `kind == "embedded"` ise > 0.
    embedded_count: int = 0
    #: Sayfa bilinen bir başvuru sisteminin panosunu kullanıyorsa `(ats_type, slug)`. Pano buradan
    #: çekilmez; arayüz kullanıcıya "Şirket panoları"nı önerir.
    board_hint: tuple[str, str] | None = None

    @property
    def readable(self) -> bool:
        """Sayfadan karşılaştırılabilir bir şey çıktı mı? (Boş JavaScript iskeleti False döner.)"""
        return bool(self.items) or self.text_chars >= MIN_TEXT_CHARS


def item_key(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8", "replace")).hexdigest()[:40]


def checked_url(url: str) -> str:
    """İzlenebilir adres: http(s), herkese açık, otomatik erişimi yasaklamayan bir site."""
    cleaned = normalize.strip_tracking((url or "").strip())
    if not cleaned or urlsplit(cleaned).scheme not in ("http", "https"):
        raise DomainError("Geçerli bir sayfa adresi girin (https:// ile başlamalı).", code="url_invalid")
    if len(cleaned) > URL_MAX_CHARS:
        raise DomainError("Adres çok uzun.", code="url_invalid")
    if url_import.is_blocked(cleaned):
        raise DomainError(
            "Bu site otomatik okumaya izin vermiyor; sayfaları takip edilemez. "
            "Bu sitenin kendi e-posta uyarılarını açıp “E-posta uyarıları” sayfasını kullanabilirsiniz.",
            code="watch_blocked_site",
        )
    try:
        http.validate_url(cleaned)
    except http.BlockedUrlError:
        raise DomainError("Bu adrese istek yapılamaz.", code="url_blocked") from None
    return cleaned


def fetch_snapshot(url: str, *, robots_cache: dict[str, Any] | None = None) -> PageSnapshot:
    """Sayfayı çekip anlık görüntüsünü döndürür; olmazsa Türkçe iletili `DomainError`."""
    target = checked_url(url)
    try:
        if not common.robots_allows(target, cache=robots_cache):
            raise DomainError(
                "Bu site bu sayfanın otomatik okunmasına izin vermiyor (robots.txt).", code="watch_robots"
            )
        response = http.get(
            target,
            headers={"Accept": "text/html,application/xhtml+xml,application/json;q=0.9"},
            timeout=PAGE_TIMEOUT,
            max_bytes=PAGE_MAX_BYTES,
            retries=1,
            max_seconds=PAGE_MAX_SECONDS,
        )
    except http.BlockedUrlError:
        raise DomainError("Bu adrese istek yapılamaz.", code="url_blocked") from None
    except http.ResponseTooLargeError:
        raise DomainError("Sayfa okunamayacak kadar büyük.", code="watch_too_large") from None
    except http.HttpError:
        raise DomainError("Sayfaya ulaşılamadı.", code="watch_unreachable") from None
    if url_import.is_blocked(response.url):
        raise DomainError(
            "Sayfa otomatik okumaya izin vermeyen bir siteye yönleniyor.", code="watch_blocked_site"
        )
    if response.status_code != 200:
        raise DomainError(f"Sayfa açılamadı (HTTP {response.status_code}).", code="watch_http_status")
    content_type = str(response.headers.get("Content-Type") or "").lower()
    try:
        return snapshot_from(response.text, response.url, is_json="json" in content_type)
    except Exception:
        logger.warning("Takip edilen sayfa çözümlenemedi.", exc_info=True)
        raise DomainError("Sayfanın içeriği çözümlenemedi.", code="watch_parse") from None


def snapshot_from(body: str, base_url: str, *, is_json: bool = False) -> PageSnapshot:
    """Ham yanıttan anlık görüntü (ağ kullanmaz; testler ve `fetch_snapshot` bunu çağırır)."""
    stripped = body.lstrip()
    if is_json or stripped[:1] in ("{", "["):
        try:
            data = json.loads(stripped)
        except (ValueError, RecursionError):  # bozuk ya da aşırı iç içe JSON: HTML gibi okunur
            data = None
        if data is not None:
            canonical = json.dumps(data, sort_keys=True, ensure_ascii=False)
            return PageSnapshot(
                url=base_url,
                kind="json",
                items=_json_items(data, base_url),
                text_hash=_digest(canonical),
                text_chars=len(canonical),
            )
    parser = _PageParser(base_url)
    try:
        parser.feed(body)
        parser.close()
    except Exception:
        parser.flush_link()
    text = normalize_ws(" ".join(parser.text))
    links = parser.items()
    try:
        embedded = _embedded_items(body, parser.base_url)
    except Exception:  # gömülü veri ek bir kaynaktır; bozukluğu sayfanın bağlantılarını düşürmemeli
        logger.warning("Sayfadaki gömülü veri okunamadı.", exc_info=True)
        embedded = []
    items = _merge(links, embedded)
    return PageSnapshot(
        url=base_url,
        kind="embedded" if embedded else "links" if items else "text",
        items=items,
        text_hash=_digest(text),
        text_chars=len(text),
        embedded_count=len(embedded),
        board_hint=_board_hint(base_url, body),
    )


def _board_hint(base_url: str, body: str) -> tuple[str, str] | None:
    """Sayfanın kullandığı bilinen başvuru sistemi panosu; ağ isteği yapılmaz, pano çekilmez."""
    try:
        match = detect.detect_in_text(base_url) or detect.detect_in_text(body)
    except Exception:
        logger.warning("Sayfada pano aranırken hata oluştu.", exc_info=True)
        return None
    return (match.ats_type, match.slug) if match is not None else None


def _merge(links: list[PageItem], embedded: list[PageItem]) -> list[PageItem]:
    """Bağlantılarla gömülü ilanları birleştirir; aynı anahtarda gömülü verinin (gerçek) başlığı kalır."""
    merged = {item.key: item for item in links}
    for item in embedded:
        if item.key in merged or len(merged) < MAX_ITEMS:
            merged[item.key] = item
    return list(merged.values())


def _digest(value: str) -> str:
    # Sayfadan gelen metin yarım kalmış bir karakter (tek başına vekil kod) taşıyabilir.
    return hashlib.sha256(value.encode("utf-8", "replace")).hexdigest()


def _clean_title(value: str) -> str:
    title = normalize_ws("".join(ch for ch in value if ch.isprintable() or ch.isspace()))
    return title[:TITLE_MAX_CHARS]


def _absolute(base_url: str, href: str) -> str:
    href = href.strip()
    if not href or href.startswith("#"):
        return ""
    try:
        absolute = urljoin(base_url, href)
        parts = urlsplit(absolute)
    except ValueError:
        return ""
    if parts.scheme not in ("http", "https") or not parts.netloc:
        return ""
    cleaned = normalize.strip_tracking(absolute)
    return cleaned if len(cleaned) <= URL_MAX_CHARS else ""


class _PageParser(HTMLParser):
    """Bağlantıları (adres + görünen metin) ve görünür metni tek geçişte toplar."""

    def __init__(self, base_url: str) -> None:
        super().__init__(convert_charrefs=True)
        self._base = base_url
        self._page = _absolute(base_url, base_url)
        self._skip = 0
        self._href: str | None = None
        self._label = ""
        self._parts: list[str] = []
        self._found: dict[str, str] = {}
        self.text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _SKIP_TEXT_TAGS:
            self._skip += 1
            return
        if tag == "base":
            href = dict(attrs).get("href")
            if href:
                self._base = urljoin(self._base, href)
            return
        if tag != "a":
            return
        self.flush_link()
        values = dict(attrs)
        url = _absolute(self._base, values.get("href") or "")
        if url and url != self._page:
            self._href = url
            self._label = values.get("title") or values.get("aria-label") or ""
            self._parts = []

    def handle_endtag(self, tag: str) -> None:
        if tag in _SKIP_TEXT_TAGS:
            self._skip = max(0, self._skip - 1)
        elif tag == "a":
            self.flush_link()

    def handle_data(self, data: str) -> None:
        if self._skip:
            return
        self.text.append(data)
        if self._href is not None:
            self._parts.append(data)

    def flush_link(self) -> None:
        if self._href is None:
            return
        title = _clean_title(" ".join(self._parts)) or _clean_title(self._label)
        # Aynı adrese giden birkaç bağlantıdan en açıklayıcı (en uzun) metin tutulur.
        known = self._found.get(self._href)
        fits = known is not None or len(self._found) < MAX_ITEMS
        if len(title) >= TITLE_MIN_CHARS and fits and (known is None or len(title) > len(known)):
            self._found[self._href] = title
        self._href = None

    def close(self) -> None:
        super().close()
        self.flush_link()

    @property
    def base_url(self) -> str:
        """Göreli adreslerin çözüleceği adres (`<base href>` varsa o)."""
        return self._base

    def items(self) -> list[PageItem]:
        return [PageItem(key=item_key(url), title=title, url=url) for url, title in self._found.items()]


def _first_text(node: dict[str, Any], keys: tuple[str, ...]) -> str:
    for key in keys:
        value = node.get(key)
        if isinstance(value, str) and value[:_MAX_VALUE_CHARS].strip():
            # Dev bir dizgi başlık/adres olamaz; pahalı temizlikten önce kesilir.
            return value[:_MAX_VALUE_CHARS].strip()
        if isinstance(value, int) and not isinstance(value, bool):
            return str(value)
    return ""


def _json_lists(data: Any, depth: int = 0) -> list[list[dict[str, Any]]]:
    if depth > _JSON_MAX_DEPTH:
        return []
    found: list[list[dict[str, Any]]] = []
    if isinstance(data, list):
        rows = [row for row in data if isinstance(row, dict)]
        if rows:
            found.append(rows)
        for row in rows[:50]:
            found.extend(_json_lists(row, depth + 1))
    elif isinstance(data, dict):
        for value in data.values():
            found.extend(_json_lists(value, depth + 1))
    return found


def _json_items(data: Any, base_url: str) -> list[PageItem]:
    """JSON yanıtındaki en uzun "başlıklı nesne" listesini öğelere çevirir."""
    best: list[PageItem] = []
    for rows in _json_lists(data):
        items: dict[str, PageItem] = {}
        for row in rows[:MAX_ITEMS]:
            title = _clean_title(_first_text(row, _JSON_TITLE_KEYS))
            if len(title) < TITLE_MIN_CHARS:
                continue
            url = _absolute(base_url, _first_text(row, _JSON_URL_KEYS))
            identity = _first_text(row, _JSON_ID_KEYS) or url or title
            key = item_key(identity)
            items.setdefault(key, PageItem(key=key, title=title, url=url))
        if len(items) > len(best):
            best = list(items.values())
    return best


# --- Gömülü veri (JSON-LD, __NEXT_DATA__, durum blokları) -------------------------------------------


class _Budget:
    """Güvenilmez veride harcanabilecek iş: çözümlenecek karakter, blok ve gezilecek düğüm sayısı."""

    __slots__ = ("blocks", "chars", "nodes")

    def __init__(self) -> None:
        self.chars = EMBED_MAX_TOTAL_CHARS
        self.blocks = EMBED_MAX_BLOCKS
        self.nodes = EMBED_MAX_NODES

    def take_block(self, size: int) -> bool:
        if self.blocks <= 0 or size > self.chars or size > EMBED_MAX_BLOCK_CHARS:
            return False
        self.blocks -= 1
        self.chars -= size
        return True


def _embedded_items(body: str, base_url: str) -> list[PageItem]:
    """Sayfanın HTML'ine gömülü ilan verisi. Betik çalıştırılmaz; yalnız JSON çözümlenir."""
    budget = _Budget()
    postings: dict[str, PageItem] = {}  # JSON-LD: kesin ilan
    strong: dict[str, PageItem] = {}  # durum verisi: ilan olduğu alan adlarından anlaşılan listeler
    for attrs, content in url_import.iter_scripts(body, max_chars=EMBED_MAX_BLOCK_CHARS):
        if budget.blocks <= 0 or budget.nodes <= 0:
            break
        if _SCRIPT_SRC_RE.search(attrs):
            continue
        if _LD_TYPE_RE.search(attrs):
            data = _loads(htmllib.unescape(content), budget)
            if data is not None:
                _ld_items(data, base_url, budget, postings)
        elif _JSON_TYPE_RE.search(attrs):
            data = _loads(content, budget)
            if data is not None and _NUXT_DATA_RE.search(attrs):
                data = _unflatten(data, budget)
            if data is not None:
                _state_items(data, base_url, budget, strong)
        elif _script_type(attrs) in _JS_TYPES:
            for data in _assigned_values(content, budget):
                _state_items(data, base_url, budget, strong)
    found = dict(postings)
    for key, item in strong.items():
        found.setdefault(key, item)
    return list(found.values())[:MAX_ITEMS]


def _script_type(attrs: str) -> str:
    found = _SCRIPT_TYPE_RE.search(attrs)
    return found.group(1).lower() if found else ""


def _loads(text: str, budget: _Budget) -> Any:
    """Bloğu JSON olarak çözümler; JSON değilse, çok büyükse ya da aşırı iç içeyse None."""
    text = text.strip()
    if text[:1] not in ("{", "[") or not budget.take_block(len(text)):
        return None
    try:
        return json.loads(text, strict=False)
    except (ValueError, RecursionError):
        return None


def _assigned_values(script: str, budget: _Budget) -> list[Any]:
    """Betikteki `window.__NUXT__ = {...}` türü atamaların değeri; yalnız düz JSON olanlar.

    `= JSON.parse("...")` biçimi de okunur (tırnaklı metin JSON metni olarak çözülür, sonra içeriği).
    İşlev çağrısı ya da nesne ifadesi (tırnaksız anahtar) JSON değildir ve atlanır.
    """
    if "__" not in script:
        return []
    values: list[Any] = []
    for count, found in enumerate(_ASSIGN_RE.finditer(script)):
        if count >= _ASSIGN_MAX_PER_SCRIPT:
            break
        start = found.end()
        wrapped = script.startswith(_JSON_PARSE_PREFIX, start)
        if wrapped:
            start += len(_JSON_PARSE_PREFIX)
        first = script[start : start + 1]
        if first not in (('"',) if wrapped else ("{", "[")) or not budget.take_block(len(script) - start):
            continue
        try:
            value, _end = _DECODER.raw_decode(script, start)
            if wrapped:
                value = json.loads(value, strict=False) if isinstance(value, str) else None
        except (ValueError, RecursionError):
            continue
        if isinstance(value, (dict, list)):
            values.append(value)
    return values


def _unflatten(data: Any, budget: _Budget) -> Any:
    """Nuxt 3 `__NUXT_DATA__` (devalue) dizisini olağan iç içe yapıya açar.

    Bu biçimde veri tek bir düz dizidir; nesne ve listelerin değerleri dizideki sıra numaralarıdır.
    Aynı öğe birkaç yerden gösterilebildiği için açılım düğüm bütçesi ve derinlikle sınırlıdır; bütçe
    biterse o ana dek açılan kısım döner.
    """
    if not isinstance(data, list) or not data or not isinstance(data[0], (dict, list)):
        return data
    size = len(data)
    done: dict[int, Any] = {}

    def resolve(index: Any, depth: int) -> Any:
        if isinstance(index, bool) or not isinstance(index, int) or not 0 <= index < size:
            return None
        if index in done:
            return done[index]
        value = data[index]
        if not isinstance(value, (dict, list)):
            done[index] = value
            return value
        if depth >= EMBED_MAX_DEPTH or budget.nodes <= 0:
            return None
        budget.nodes -= 1 + len(value)
        if isinstance(value, dict):
            opened: dict[str, Any] = {}
            done[index] = opened
            for key, ref in value.items():
                opened[key] = resolve(ref, depth + 1)
            return opened
        if value and isinstance(value[0], str):
            # Etiketli değer: ["Reactive", 5], ["Ref", 5], ["Date", "2026-..."], ["Set", 1, 2] ...
            tag = value[0]
            if tag == "Set":
                items: list[Any] = []
                done[index] = items
                items.extend(resolve(ref, depth + 1) for ref in value[1:])
                return items
            target = value[1] if len(value) > 1 else None
            result = target if isinstance(target, str) else resolve(target, depth + 1)
            done[index] = result
            return result
        listed: list[Any] = []
        done[index] = listed
        listed.extend(resolve(ref, depth + 1) for ref in value)
        return listed

    try:
        return resolve(0, 0)
    except RecursionError:
        return None


def _nodes(data: Any, budget: _Budget) -> Iterator[tuple[Any, str, str]]:
    """Veriyi özyinelemesiz gezer: (düğüm, bulunduğu anahtar, bir üstteki anahtar). Bütçe bitince durur."""
    if not isinstance(data, (dict, list)):
        return
    stack: list[tuple[Any, str, str, int]] = [(data, "", "", 0)]
    while stack and budget.nodes > 0:
        node, name, parent, depth = stack.pop()
        budget.nodes -= 1 + len(node)
        yield node, name, parent
        if depth >= EMBED_MAX_DEPTH:
            continue
        if isinstance(node, dict):
            stack.extend(
                (value, str(key), name, depth + 1)
                for key, value in node.items()
                if isinstance(value, (dict, list))
            )
        else:
            stack.extend(
                (value, name, parent, depth + 1) for value in node if isinstance(value, (dict, list))
            )


def _text_value(node: dict[str, Any], keys: tuple[str, ...], *, numbers: bool = False) -> str:
    for key in keys:
        value = node.get(key)
        if isinstance(value, str) and value[:_MAX_VALUE_CHARS].strip():
            # Dev bir dizgi başlık/adres olamaz; pahalı temizlikten önce kesilir.
            return value[:_MAX_VALUE_CHARS].strip()
        if numbers and isinstance(value, int) and not isinstance(value, bool):
            return str(value)
    return ""


def _title_from_url(url: str) -> str:
    """Başlığı olmayan liste öğesi için adresin son parçasından okunur bir ad ("/ilan/kredi-analisti")."""
    segments = [part for part in urlsplit(url).path.split("/") if part]
    if not segments:
        return ""
    words = _clean_title(re.sub(r"[-_+.]+", " ", unquote(segments[-1][:TITLE_MAX_CHARS])))
    return words if sum(ch.isalpha() for ch in words) >= TITLE_MIN_CHARS else ""


def _embedded_item(title: str, url: str, identity: str) -> PageItem | None:
    """Adresi olan öğe sayfadaki aynı bağlantıyla aynı anahtarı alır; böylece iki kez sayılmaz."""
    title = _clean_title(title)
    if len(title) < TITLE_MIN_CHARS:
        return None
    return PageItem(key=item_key(url or identity or title), title=title, url=url)


def _ld_types(node: dict[str, Any]) -> list[Any]:
    kinds = node.get("@type")
    return kinds if isinstance(kinds, list) else [kinds]


def _ld_url(node: dict[str, Any], base_url: str) -> str:
    for key in ("url", "@id", "sameAs"):
        value = node.get(key)
        if isinstance(value, str) and not value.startswith(("_:", "#")):
            url = _absolute(base_url, value)
            if url:
                return url
    return ""


def _ld_items(data: Any, base_url: str, budget: _Budget, found: dict[str, PageItem]) -> None:
    """JSON-LD içindeki her `JobPosting` ve `ItemList` öğesi (`@graph` ve iç içe listeler dahil)."""
    for node, _name, _parent in _nodes(data, budget):
        if not isinstance(node, dict):
            continue
        kinds = _ld_types(node)
        if "JobPosting" in kinds:
            _add(found, _ld_posting(node, base_url))
        elif "ItemList" in kinds:
            elements = node.get("itemListElement")
            for element in (elements if isinstance(elements, list) else [elements])[:MAX_ITEMS]:
                _add(found, _ld_list_item(element, base_url))


def _add(found: dict[str, PageItem], item: PageItem | None) -> None:
    if item is not None and len(found) < MAX_ITEMS:
        found.setdefault(item.key, item)


def _ld_posting(node: dict[str, Any], base_url: str) -> PageItem | None:
    identifier = node.get("identifier")
    if isinstance(identifier, dict):
        identifier = identifier.get("value")
    identity = str(identifier).strip() if isinstance(identifier, (str, int)) else ""
    return _embedded_item(_text_value(node, ("title", "name")), _ld_url(node, base_url), identity)


def _ld_list_item(element: Any, base_url: str) -> PageItem | None:
    if isinstance(element, str):
        element = {"url": element}
    if not isinstance(element, dict):
        return None
    inner = element.get("item")
    if isinstance(inner, str):
        inner = {"url": inner}
    target = inner if isinstance(inner, dict) else element
    if "JobPosting" in _ld_types(target):
        return None  # gezinti bu nesneyi ilan olarak ayrıca bulur
    url = _ld_url(target, base_url) or _ld_url(element, base_url)
    title = _text_value(target, ("title", "name")) or _text_value(element, ("name",))
    return _embedded_item(title or _title_from_url(url), url, "")


def _state_items(data: Any, base_url: str, budget: _Budget, strong: dict[str, PageItem]) -> None:
    """Durum verisinde (Next/Nuxt/Apollo ...) ilan listesi gibi duran kardeş nesneleri toplar.

    Yalnız ilan olduğu alan adlarından anlaşılan nesneler alınır: adı ilan listesi olan bir listenin
    (`jobs: [...]`, `ilanlar`) satırları ya da çoğu ilan alanı (`location`, `department`) taşıyan en az
    `EMBED_MIN_SIBLINGS` kardeş nesne. Yalnız "başlık + adres" taşıyan listeler (menüler, süzgeç seçenekleri)
    hiç alınmaz: ilan listesi küçülünce onların "yeni ilan" diye bildirilmesi böyle önlenir.
    """
    memo: dict[int, tuple[PageItem | None, bool]] = {}
    for node, name, parent in _nodes(data, budget):
        if len(strong) >= MAX_ITEMS:
            return
        keyed = isinstance(node, dict)
        rows = [row for row in (node.values() if keyed else node) if isinstance(row, dict)]
        # Yalnız listenin kendisi adından tanınır; satırın alt nesneleri (konum, bölüm) adı devralmaz.
        named = not keyed and _job_name(parent if name.lower() in _CONTAINER_NAMES else name)
        if len(rows) < (1 if named else EMBED_MIN_SIBLINGS):
            continue
        items: list[PageItem] = []
        hinted = 0
        for row in rows[:MAX_ITEMS]:
            # Nuxt verisinde aynı satır nesnesi binlerce yerden gösterilebilir; her nesne bir kez işlenir.
            if id(row) not in memo:
                source = _unwrapped(row)
                item = _state_item(source, row, base_url)
                memo[id(row)] = (item, item is not None and _looks_like_job(source))
            item, job_like = memo[id(row)]
            if item is not None:
                items.append(item)
                hinted += job_like
        looks = hinted * 2 >= len(items)
        # Adı ilan listesi olan liste az ilanla da okunur (sayfa 2 ilandan 3'e çıkınca okuma biçimi
        # değişmesin), ama o zaman satırların ilan alanı taşıması gerekir.
        if not items or not (looks if len(items) < EMBED_MIN_SIBLINGS else named or looks):
            continue
        for item in items:
            _add(strong, item)


def _job_name(name: str) -> bool:
    return bool(_JOB_NAME_RE.search(name)) and not _NOT_JOB_NAME_RE.search(name)


def _unwrapped(row: dict[str, Any]) -> dict[str, Any]:
    if _text_value(row, _EMBED_TITLE_KEYS):
        return row
    for key in _EMBED_WRAPPER_KEYS:
        inner = row.get(key)
        if isinstance(inner, dict) and _text_value(inner, _EMBED_TITLE_KEYS):
            return inner
    return row


def _state_item(source: dict[str, Any], row: dict[str, Any], base_url: str) -> PageItem | None:
    title = _text_value(source, _EMBED_TITLE_KEYS)
    if not title:
        return None
    url = _absolute(base_url, _text_value(source, _EMBED_URL_KEYS))
    identity = _text_value(source, _EMBED_ID_KEYS, numbers=True) or _text_value(
        row, _EMBED_ID_KEYS, numbers=True
    )
    if not url and not identity:
        return None
    return _embedded_item(title, url, identity)


def _looks_like_job(source: dict[str, Any]) -> bool:
    typename = source.get("__typename")
    if isinstance(typename, str) and _job_name(typename):
        return True
    # Yalnız ilk alanlara bakılır: tek bir dev nesne, onu gösteren her satır için baştan sona taranmasın.
    return any(
        isinstance(key, str) and key.replace("_", "").replace("-", "").lower() in _JOB_FIELD_HINTS
        for key in islice(source, _HINT_SCAN_KEYS)
    )

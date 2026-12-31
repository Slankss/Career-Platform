"""Kariyer sayfası takibi: bir sayfayı çekip üzerindeki ilan bağlantılarını çıkarır.

Bilinen bir başvuru sistemi (Greenhouse, Lever ...) kullanmayan kurumların kendi kariyer sayfaları
içindir. Sayfa `core.http` ile bir kez çekilir, robots.txt'e uyulur; kullanım koşulları otomatik erişimi
yasaklayan siteler (`url_import.BLOCKED_SITES`) çekilmez.

Üç tür içerik tanınır:

- **HTML bağlantıları**: sayfadaki her `<a href>` bir aday öğedir. Hangisinin ilan olduğu burada
  kestirilmez; çağıran ilk denetimde gördüğü bağlantıları "bilinen" sayar ve sonraki denetimlerde yalnız
  yeni çıkanları bildirir (menü ve alt bilgi bağlantıları sabit kaldığı için elenir).
- **JSON**: adres bir JSON ucu ise başlığı olan nesnelerin listesi öğe sayılır.
- **Düz metin**: bağlantı yoksa görünür metnin özeti (`text_hash`) karşılaştırılır; yalnız "sayfa
  değişti" denebilir.

İçeriğini tarayıcıda JavaScript ile oluşturan sayfalarda sunucudan boş bir iskelet gelir; böyle sayfa
`readable=False` döner ve izlenemez.
"""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urljoin, urlsplit

from app.core import http
from app.core.errors import DomainError
from app.core.text import normalize_ws
from app.integrations.job_sources import _common as common
from app.integrations.job_sources import normalize, url_import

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


@dataclass(frozen=True, slots=True)
class PageItem:
    key: str
    title: str
    url: str


@dataclass(slots=True)
class PageSnapshot:
    url: str
    #: "links" | "json" | "text"
    kind: str
    items: list[PageItem] = field(default_factory=list)
    text_hash: str = ""
    text_chars: int = 0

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
    items = parser.items()
    return PageSnapshot(
        url=base_url,
        kind="links" if items else "text",
        items=items,
        text_hash=_digest(text),
        text_chars=len(text),
    )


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

    def items(self) -> list[PageItem]:
        return [PageItem(key=item_key(url), title=title, url=url) for url, title in self._found.items()]


def _first_text(node: dict[str, Any], keys: tuple[str, ...]) -> str:
    for key in keys:
        value = node.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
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

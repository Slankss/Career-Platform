"""SAP SuccessFactors kariyer sitesi ilanları (anahtarsız). Hedef: `{"slug": "<kariyer alan adı>"}`.

SuccessFactors'ın markalı kariyer siteleri şirketin kendi alan adındadır (ör. `kariyer.ornek.com.tr`);
bu yüzden hedef bir pano adı değil alan adıdır. Sitenin herkese açık arama sayfası (`/search/`, sayfa
başına 25 satır) okunur: unvan, konum ve tarih oradan gelir. Açıklama ilan sayfasındadır; her taramada en
çok `detail_limit` ilan sayfası çekilir, `known_ids` içindekiler atlanır. Sayfası çekilmeyen ilan özet
sayılır.

Sitenin robots.txt dosyasına uyulur. Aynı dosyanın yasakladığı RSS ucu ve SAP'nin kullanımdan kaldırdığı
eski XML beslemesi kullanılmaz.
"""

from __future__ import annotations

import contextlib
import html as htmllib
import re
from collections.abc import Mapping
from datetime import UTC, datetime
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urlencode, urljoin, urlsplit

from app.core import http
from app.core.text import fold, normalize_ws
from app.integrations.job_sources import _common as common
from app.integrations.job_sources import normalize, url_import
from app.integrations.job_sources.base import JobQuery, NormalizedJob

SEARCH_URL = "https://{host}/search/"
PAGE_SIZE = 25
#: Tarama başına en çok arama sayfası (20 x 25 = en yeni 500 ilan).
MAX_PAGES = 20
DEFAULT_DETAIL_LIMIT = 40
PAGE_MAX_BYTES = 5 * 1024 * 1024
#: Bir arama sayfasından okunacak en çok satır ve bir açıklamadan alınacak en çok karakter.
MAX_ROWS = 200
MAX_BODY_CHARS = 300_000
_MAX_TEXT = 300
_HEADERS = {"Accept": "text/html,application/xhtml+xml"}
_HOST_RE = re.compile(r"(?=.{4,100}$)(?:[a-z0-9](?:[a-z0-9\-]{0,61}[a-z0-9])?\.)+[a-z]{2,24}")
#: `/job/<ad>/<kimlik>/`: kimlik sayısaldır.
_JOB_PATH_RE = re.compile(r"/job/(?:[^/?#\s]{1,300}/)?(\d{1,20})/?")
#: Sayfanın bir SuccessFactors kariyer sitesinden geldiğini gösteren izler.
_SITE_MARK_RE = re.compile(r"ssoCompanyId|jobs2web\.com|rmkcdn\.|/j2w/|searchresults|jobTitle-link", re.I)
_ROW_CLASSES = frozenset({"data-row", "job-tile"})
_HIDDEN_TAGS = frozenset({"script", "style"})
_DMY_RE = re.compile(r"(\d{1,2})\.?\s+([^\W\d_]{3,12})\.?,?\s+(\d{4})")
_MDY_RE = re.compile(r"([^\W\d_]{3,12})\.?\s+(\d{1,2}),?\s+(\d{4})")
# Ay adlarının (Türkçe ve İngilizce, katlanmış) ilk üç harfi.
_MONTHS = {
    "oca": 1, "jan": 1, "sub": 2, "feb": 2, "mar": 3, "nis": 4, "apr": 4, "may": 5, "haz": 6, "jun": 6,
    "tem": 7, "jul": 7, "agu": 8, "aug": 8, "eyl": 9, "sep": 9, "eki": 10, "oct": 10, "kas": 11, "nov": 11,
    "ara": 12, "dec": 12,
}  # fmt: skip


def _search_url(host: str, offset: int) -> str:
    """Arama sayfasının tam adresi (robots.txt denetimi ve istek aynı adresi kullanır)."""
    query = urlencode({"q": "", "sortColumn": "referencedate", "sortDirection": "desc", "startrow": offset})
    return f"{SEARCH_URL.format(host=host)}?{query}"


class SuccessFactors(common.BaseSource):
    name = "successfactors"
    label = "SAP SuccessFactors"
    kind = "ats"
    requires_target = True
    min_interval_minutes = 720
    homepage = "https://www.sap.com/products/hcm/recruiting-software.html"
    description = (
        "Şirketin SAP SuccessFactors kariyer sitesindeki ilanlar. Hedef, kariyer sitesinin alan adıdır "
        "(ör. kariyer.ornek.com.tr); sitenin herkese açık arama sayfası okunur."
    )

    def fetch(
        self,
        *,
        query: JobQuery | None = None,
        credentials: Mapping[str, Any] | None = None,
        target: Mapping[str, Any] | None = None,
    ) -> list[NormalizedJob]:
        host = self._host(target)
        robots: dict[str, common.RobotsRules] = {}
        # Özel ağ adresi robots.txt isteğinden önce reddedilir.
        http.validate_url(SEARCH_URL.format(host=host))
        # robots.txt kuralları sorgu dizgisini de kapsayabilir: istenen adresin tamamı denetlenir.
        if not common.robots_allows(_search_url(host, 0), cache=robots):
            raise common.SourceError(
                "Bu kariyer sitesi ilan sayfalarının otomatik okunmasına izin vermiyor (robots.txt).",
                code="blocked",
            )
        deadline = common.Deadline()
        rows, truncated = self._rows(host, deadline)
        known = _known_ids(target)
        budget = _detail_limit(target)
        pages: dict[str, dict[str, str]] = {}
        for row in rows:
            if budget <= 0 or deadline.passed:
                break
            if row["id"] in known or not common.robots_allows(row["url"], cache=robots):
                continue
            pages[row["id"]], budget = self._page(row["url"], budget)
        # Şirket adı yalnız ilan sayfasında yazar; sayfası çekilmeyen ilanlar için de o ad kullanılır.
        site_company = next((page["company"] for page in pages.values() if page.get("company")), "")
        company = common.company_name(target) or site_company or host
        jobs = common.collect(self._job(row, pages.get(row["id"], {}), company) for row in rows)
        return common.job_list(common.apply_query(jobs, query), truncated=truncated)

    def _host(self, target: Mapping[str, Any] | None) -> str:
        host = self.slug(target).lower()
        if not _HOST_RE.fullmatch(host):
            raise common.TargetRequired("SAP SuccessFactors için kariyer sitesinin alan adı gerekli.")
        if url_import.is_blocked(f"https://{host}/"):
            raise common.SourceError("Bu sitenin sayfaları otomatik okunmaz.", code="blocked")
        return host

    def _rows(self, host: str, deadline: common.Deadline) -> tuple[list[dict[str, str]], bool]:
        """İlan satırları ve listenin üst sınırda kesilip kesilmediği."""
        rows: dict[str, dict[str, str]] = {}
        base = SEARCH_URL.format(host=host)
        offset = 0
        complete = False
        for _ in range(MAX_PAGES):
            deadline.check()
            text = _text(
                common.request(
                    _search_url(host, offset),
                    headers=_HEADERS,
                    max_bytes=PAGE_MAX_BYTES,
                    retries=1,
                    max_seconds=common.BOARD_REQUEST_SECONDS,
                )
            )
            parser = _SearchParser()
            _feed(parser, text)
            found = {row["id"]: row for row in (_row(host, base, raw) for raw in parser.rows) if row}
            if offset == 0 and not found and not _SITE_MARK_RE.search(text):
                # İlanı olmayan site ile SuccessFactors olmayan site ayrılır: ikincisi "ilan yok" sayılmaz.
                raise common.BadResponse("Bu adres bir SuccessFactors kariyer sitesi gibi yanıt vermedi.")
            fresh = {job_id: row for job_id, row in found.items() if job_id not in rows}
            rows.update(fresh)
            offset += len(found)
            total = _total(parser.total_text)
            # Yeni satır gelmiyorsa site `startrow` değerini yok sayıyordur; aynı sayfa yeniden istenmez.
            if total is not None and len(rows) >= total:
                complete = True
                break
            if not found:
                # Toplam bilinmiyorsa liste ancak boş sayfa görülünce bitmiş sayılır (kısa sayfa yetmez:
                # site sayfa başına 25'ten az satır veriyor olabilir).
                complete = total is None
                break
            if not fresh:
                break
        return list(rows.values()), not complete

    def _page(self, url: str, budget: int) -> tuple[dict[str, str], int]:
        """İlan sayfası. Tek ilanın hatası taramayı bozmaz; sınır ya da engelde kalan sayfalar bırakılır."""
        try:
            text = _text(
                common.request(
                    url,
                    headers=_HEADERS,
                    max_bytes=PAGE_MAX_BYTES,
                    retries=0,
                    max_seconds=common.BOARD_REQUEST_SECONDS,
                )
            )
        except common.RateLimited:
            return {}, 0
        except common.SourceError as error:
            return {}, 0 if error.code == "unauthorized" else budget - 1
        except http.HttpError:
            return {}, budget - 1
        parser = _JobParser()
        _feed(parser, text)
        return {
            "html": "".join(parser.body),
            "posted": parser.meta.get("datePosted", ""),
            "company": normalize_ws(parser.meta.get("hiringOrganization", "")),
            "location": normalize_ws(parser.meta.get("streetAddress", "")),
        }, budget - 1

    def _job(self, row: dict[str, str], page: dict[str, str], company: str) -> NormalizedJob | None:
        html = page.get("html", "")
        return self.job(
            job_id=row["id"],
            url=row["url"],
            title=row["title"],
            company=company,
            location=row["location"] or page.get("location", ""),
            html=html,
            is_snippet=not normalize.html_to_text(html),
            posted_at=normalize.parse_date(page.get("posted")) or _listed_date(row["date"]),
            raw={"listedDate": row["date"]},
        )


class _SearchParser(HTMLParser):
    """Arama sayfasındaki ilan satırlarını toplar: unvan bağlantısı, konum, tarih ve toplam sayı metni.

    Düzenli ifade yerine ayrıştırıcı kullanılır: kapanmayan etiketlerle dolu bir sayfada düzenli ifade
    karesel süre harcar. Satır dışında kalan unvan bağlantıları da (farklı şablonlar) tek başına satır
    sayılır.
    """

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.rows: list[dict[str, str]] = []
        self.total_text = ""
        self._row: dict[str, str] | None = None
        self._loose = False
        self._field: tuple[str, str] | None = None
        self._buffer: list[str] = []
        self._size = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        classes = _classes(attrs)
        if tag in ("tr", "li"):
            self._close_row()
            if classes & _ROW_CLASSES and len(self.rows) < MAX_ROWS:
                self._row = {}
            return
        if self._field is not None:
            return
        if tag == "span" and "paginationLabel" in classes and not self.total_text:
            self._field = ("total", tag)
        elif tag == "a" and "jobTitle-link" in classes:
            if self._row is None and len(self.rows) < MAX_ROWS:
                self._row, self._loose = {}, True
            if self._row is not None and "title" not in self._row:
                self._row["href"] = next((value for key, value in attrs if key == "href" and value), "")
                self._field = ("title", tag)
        elif self._row is not None and tag == "span":
            for name, mark in (("location", "jobLocation"), ("date", "jobDate")):
                if mark in classes and name not in self._row:
                    self._field = (name, tag)

    def handle_endtag(self, tag: str) -> None:
        if self._field is not None and tag == self._field[1]:
            name = self._field[0]
            value = normalize_ws("".join(self._buffer))[:_MAX_TEXT]
            self._field, self._buffer, self._size = None, [], 0
            if name == "total":
                self.total_text = value
            elif self._row is not None:
                self._row[name] = value
                if self._loose:
                    self._close_row()
        elif tag in ("tr", "li"):
            self._close_row()

    def handle_data(self, data: str) -> None:
        if self._field is not None and self._size < _MAX_TEXT:
            self._buffer.append(data[:_MAX_TEXT])
            self._size += len(data)

    def _close_row(self) -> None:
        if self._row and self._row.get("href") and self._row.get("title"):
            self.rows.append(self._row)
        self._row, self._loose = None, False
        self._field, self._buffer, self._size = None, [], 0

    def close(self) -> None:
        super().close()
        self._close_row()


class _JobParser(HTMLParser):
    """İlan sayfasından açıklamayı (`span.jobdescription` içeriği) ve `meta itemprop` değerlerini alır."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.meta: dict[str, str] = {}
        self.body: list[str] = []
        self._depth = 0
        self._size = 0
        self._done = False
        self._hidden = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if self._depth:
            if tag in _HIDDEN_TAGS:
                # Biçim ve betik içeriği açıklama metni değildir.
                self._hidden = True
                return
            if tag == "span":
                self._depth += 1
            self._emit(self.get_starttag_text() or "")
        elif tag == "meta":
            values = {key: value or "" for key, value in attrs}
            if values.get("itemprop") and values.get("content"):
                self.meta.setdefault(values["itemprop"], values["content"][:_MAX_TEXT])
        elif tag == "span" and not self._done and "jobdescription" in _classes(attrs):
            self._depth = 1

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if self._depth:
            self._emit(self.get_starttag_text() or "")
        else:
            self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag: str) -> None:
        if not self._depth:
            return
        if tag in _HIDDEN_TAGS:
            self._hidden = False
            return
        if tag == "span":
            self._depth -= 1
            if not self._depth:
                self._done = True
                return
        self._emit(f"</{tag}>")

    def handle_data(self, data: str) -> None:
        if self._depth:
            self._emit(htmllib.escape(data, quote=False))

    def _emit(self, text: str) -> None:
        if not self._hidden and self._size < MAX_BODY_CHARS:
            self.body.append(text)
            self._size += len(text)


def _text(response: http.HttpResponse) -> str:
    """Sayfa metni. Karakter kümesi bildirilmemişse UTF-8 denenir (varsayılan Latin-1 Türkçe harfi bozar)."""
    declared = any(
        key.lower() == "content-type" and "charset=" in value.lower()
        for key, value in response.headers.items()
    )
    if not declared:
        with contextlib.suppress(UnicodeDecodeError):
            return response.content.decode("utf-8")
    return response.text


def _feed(parser: HTMLParser, text: str) -> None:
    # Bozuk HTML'de o ana dek toplananla yetinilir.
    with contextlib.suppress(ValueError, AssertionError):
        parser.feed(text)
        parser.close()


def _classes(attrs: list[tuple[str, str | None]]) -> frozenset[str]:
    return frozenset(next((value for key, value in attrs if key == "class" and value), "").split())


def _row(host: str, base: str, raw: dict[str, str]) -> dict[str, str] | None:
    """Satırı doğrular: bağlantı aynı sitede bir ilan sayfası olmalı; değilse satır atlanır."""
    try:
        parts = urlsplit(urljoin(base, raw.get("href", "").strip()))
        # Adres yeniden kurulduğu için yalnız yol alınır; yine de kullanıcı bilgisi ya da kapı içeren
        # bağlantı bu sitenin ilan bağlantısı sayılmaz.
        same_site = parts.scheme == "https" and parts.netloc.lower() == host and parts.port is None
    except ValueError:
        return None
    found = _JOB_PATH_RE.fullmatch(parts.path)
    if not same_site or not found or ".." in parts.path:
        return None
    return {
        "id": found.group(1),
        "url": f"https://{host}{parts.path}",
        "title": raw.get("title", ""),
        "location": raw.get("location", ""),
        "date": raw.get("date", ""),
    }


def _total(text: str) -> int | None:
    """ "Sonuçlar 1 – 25 - 50" metnindeki toplam. Sözcükler dile göre değişir; en büyük sayı toplamdır."""
    # Binlik ayırıcılar (nokta, virgül, boşluk) atılır. Toplam yalnız "başlangıç – bitiş – toplam" üçlüsü
    # varsa güvenilirdir: yalnız aralık yazan etiketteki en büyük sayı toplam değildir.
    joined = re.sub(r"(?<=\d)[.,\s\u00a0\u202f](?=\d{3}(?!\d))", "", text)
    numbers = [int(number) for number in re.findall(r"\d{1,7}", joined)]
    return max(numbers) if len(numbers) >= 3 else None


def _listed_date(text: str) -> datetime | None:
    """Arama satırındaki yerelleştirilmiş tarih ("1 Oca 2027", "Jan 1, 2027"); çözülemezse None."""
    folded = fold(text)
    if found := _DMY_RE.fullmatch(folded):
        day, month, year = found.group(1), found.group(2), found.group(3)
    elif found := _MDY_RE.fullmatch(folded):
        month, day, year = found.group(1), found.group(2), found.group(3)
    else:
        return None
    number = _MONTHS.get(month[:3])
    if number is None:
        return None
    try:
        return normalize.parse_date(datetime(int(year), number, int(day), tzinfo=UTC))
    except ValueError:
        return None


def _known_ids(target: Mapping[str, Any] | None) -> set[str]:
    value = (target or {}).get("known_ids")
    return {str(item) for item in value} if isinstance(value, list | tuple | set | frozenset) else set()


def _detail_limit(target: Mapping[str, Any] | None) -> int:
    value = (target or {}).get("detail_limit", DEFAULT_DETAIL_LIMIT)
    return max(0, min(int(value), 200)) if isinstance(value, int) and not isinstance(value, bool) else 0


PROVIDERS = (SuccessFactors(),)

"""Tek bir ilan adresinden içe aktarma.

Sayfa `core.http` ile bir kez çekilir; önce schema.org `JobPosting` JSON-LD verisi okunur, yoksa
sayfanın ana metni trafilatura ile çıkarılır. Kullanım koşulları otomatik erişimi yasaklayan siteler
(LinkedIn, Indeed, kariyer.net ...) çekilmez: kullanıcı ilan metnini yapıştırmaya yönlendirilir.
"""

from __future__ import annotations

import html as htmllib
import json
import re
import warnings
from collections.abc import Iterator
from typing import Any

from app.core import http
from app.core.errors import DomainError
from app.core.text import normalize_ws, registrable_domain
from app.integrations.job_sources import _common as common
from app.integrations.job_sources import normalize
from app.integrations.job_sources.base import NormalizedJob

SOURCE = "url_import"
PAGE_MAX_BYTES = 3 * 1024 * 1024
PAGE_TIMEOUT: tuple[float, float] = (5.0, 10.0)
MIN_TEXT_CHARS = 200
PASTE_CODE = "paste_required"

#: Otomatik erişimi yasaklayan ya da koşulu belirsiz siteler (kayıtlı alan adının ilk etiketi).
BLOCKED_SITES: frozenset[str] = frozenset(
    {
        "linkedin", "indeed", "kariyer", "glassdoor", "youthall", "secretcv", "eleman", "yenibiris",
        "techcareer", "kodilan", "iskur", "xing", "ziprecruiter", "monster", "facebook", "instagram", "lnkd",
    }
)  # fmt: skip
# Sayfa içeriği güvenilmezdir. Açılış etiketleri `[^<>]` ve üst sınırla eşlenir, kapanış etiketi düz
# metin aramasıyla bulunur: `(.*?)</script>` gibi desenler kapanmayan etiketlerle dolu bir sayfada her
# deneme için belgenin sonuna dek tarar (karesel süre) ve işçiyi kilitler.
_SCRIPT_OPEN_RE = re.compile(r"<script\b([^<>]{0,500})>", re.I)
_LD_TYPE_RE = re.compile(r"\btype\s*=\s*[\"']?application/ld\+json\b", re.I)
_TITLE_OPEN_RE = re.compile(r"<title\b[^<>]{0,200}>", re.I)
_META_RE = re.compile(r"<meta\b[^<>]{0,2000}>", re.I)
_ATTR_RE = re.compile(r"([a-zA-Z:_-]+)\s*=\s*(?:\"([^\"]*)\"|'([^']*)')")
_SCRIPT_CLOSE_RE = re.compile(r"</script", re.I)
_TITLE_CLOSE_RE = re.compile(r"</title", re.I)
#: Bir sayfada bakılacak en çok betik etiketi (JSON-LD olmayanlar dahil).
MAX_SCRIPTS = 1000
_MAX_LD_CHARS = 500_000
_MAX_TITLE_CHARS = 500
_EMPLOYMENT = {
    "FULL_TIME": "full time", "PART_TIME": "part time", "CONTRACTOR": "contract", "TEMPORARY": "temporary",
    "INTERN": "internship", "VOLUNTEER": "", "PER_DIEM": "temporary", "OTHER": "",
}  # fmt: skip


def is_blocked(url: str) -> bool:
    """Bu sitenin sayfaları otomatik çekilmez mi? (LinkedIn, Indeed, kariyer.net ...)"""
    domain = registrable_domain(url)
    return bool(domain) and domain.split(".")[0] in BLOCKED_SITES


def import_from_url(url: str) -> NormalizedJob:
    """İlan sayfasını çekip `NormalizedJob` döndürür; olmazsa Türkçe iletili `DomainError`.

    `code="paste_required"` olan hatalarda arayüz kullanıcıyı metin yapıştırma ekranına yönlendirir.
    """
    target = _checked_url(url)
    page_url, html = _fetch(target)
    posting = find_job_posting(html)
    job = job_from_json_ld(posting, page_url) if posting else None
    if job is None:
        job = job_from_page_text(html, page_url)
    if job is None:
        raise DomainError(
            "Bu sayfadan ilan metni çıkarılamadı. İlan metnini kopyalayıp yapıştırın.", code=PASTE_CODE
        )
    return job


def _checked_url(url: str) -> str:
    cleaned = normalize.strip_tracking(url)
    if not cleaned:
        raise DomainError("Geçerli bir ilan adresi girin (https:// ile başlamalı).", code="url_invalid")
    if is_blocked(cleaned):
        raise DomainError(
            "Bu site otomatik içe aktarmaya izin vermiyor. İlan metnini kopyalayıp metni yapıştırın.",
            code=PASTE_CODE,
        )
    return cleaned


def _fetch(url: str) -> tuple[str, str]:
    try:
        # Özel/yerel adres robots.txt denemesinden önce reddedilir; yoksa "site izin vermiyor" diye
        # yanlış bir gerekçe gösterilirdi.
        http.validate_url(url)
        if not common.robots_allows(url):
            raise DomainError(
                "Bu site sayfalarının otomatik okunmasına izin vermiyor. İlan metnini yapıştırın.",
                code=PASTE_CODE,
            )
        response = http.get(
            url,
            headers={"Accept": "text/html,application/xhtml+xml"},
            timeout=PAGE_TIMEOUT,
            max_bytes=PAGE_MAX_BYTES,
            retries=1,
        )
    except http.BlockedUrlError:
        raise DomainError("Bu adrese istek yapılamaz.", code="url_blocked") from None
    except http.ResponseTooLargeError:
        raise DomainError("Sayfa çok büyük. İlan metnini kopyalayıp yapıştırın.", code=PASTE_CODE) from None
    except http.HttpError:
        raise DomainError(
            "Sayfaya ulaşılamadı. İlan metnini kopyalayıp yapıştırın.", code=PASTE_CODE
        ) from None
    # Yönlendirme yasaklı bir siteye çıkarsa (kısaltılmış bağlantı) içerik kullanılmaz.
    if is_blocked(response.url):
        raise DomainError(
            "Bu site otomatik içe aktarmaya izin vermiyor. İlan metnini kopyalayıp metni yapıştırın.",
            code=PASTE_CODE,
        )
    if response.status_code != 200:
        raise DomainError(
            f"Sayfa açılamadı (HTTP {response.status_code}). İlan metnini kopyalayıp yapıştırın.",
            code=PASTE_CODE,
        )
    return response.url, response.text


# --- JSON-LD -------------------------------------------------------------------------------------


def find_job_posting(html: str) -> dict[str, Any] | None:
    """Sayfadaki ilk schema.org `JobPosting` nesnesini döndürür (`@graph` ve listeler dahil)."""
    for block in _ld_json_blocks(html):
        try:
            data = json.loads(htmllib.unescape(block).strip(), strict=False)
        except ValueError:
            continue
        found = _search_posting(data, depth=0)
        if found is not None:
            return found
    return None


def iter_scripts(html: str, *, max_chars: int = _MAX_LD_CHARS) -> Iterator[tuple[str, str]]:
    """Sayfadaki `<script>` etiketleri: (açılış etiketinin öznitelik metni, içerik).

    Belge bir kez, baştan sona taranır (süre belge boyuyla doğrusal); en çok `MAX_SCRIPTS` etikete
    bakılır ve içeriği `max_chars` değerini aşan betik atlanır. İçerik çalıştırılmaz, çözümlenmez.
    """
    position = 0
    for _ in range(MAX_SCRIPTS):
        opening = _SCRIPT_OPEN_RE.search(html, position)
        if opening is None:
            return
        closing = _SCRIPT_CLOSE_RE.search(html, opening.end())
        if closing is None:
            return
        if closing.start() - opening.end() <= max_chars:
            yield opening.group(1), html[opening.end() : closing.start()]
        position = closing.end()


def _ld_json_blocks(html: str) -> Iterator[str]:
    """`<script type="application/ld+json">` bloklarının içeriği; belge bir kez, baştan sona taranır."""
    position = 0
    for _ in range(MAX_SCRIPTS):
        opening = _SCRIPT_OPEN_RE.search(html, position)
        if opening is None:
            return
        closing = _SCRIPT_CLOSE_RE.search(html, opening.end())
        if closing is None:
            return
        if _LD_TYPE_RE.search(opening.group(1)) and closing.start() - opening.end() <= _MAX_LD_CHARS:
            yield html[opening.end() : closing.start()]
        position = closing.end()


def _search_posting(node: Any, depth: int) -> dict[str, Any] | None:
    if depth > 6:
        return None
    if isinstance(node, list):
        for item in node[:200]:
            found = _search_posting(item, depth + 1)
            if found is not None:
                return found
        return None
    if not isinstance(node, dict):
        return None
    kinds = node.get("@type")
    kinds = kinds if isinstance(kinds, list) else [kinds]
    if "JobPosting" in kinds:
        return node
    return _search_posting(node.get("@graph"), depth + 1)


def job_from_json_ld(posting: dict[str, Any], page_url: str) -> NormalizedJob | None:
    """`JobPosting` nesnesinden ilan; unvan yoksa None."""
    places = [_place(item) for item in _as_list(posting.get("jobLocation"))]
    address = _address(_first(posting.get("jobLocation")))
    requirements = [_name(item) for item in _as_list(posting.get("applicantLocationRequirements"))]
    remote = "TELECOMMUTE" in common.as_text(posting.get("jobLocationType")).upper()
    location = "; ".join(dict.fromkeys(place for place in places if place))
    employment = [
        _EMPLOYMENT.get(str(value).upper(), str(value)) for value in _as_list(posting.get("employmentType"))
    ]
    return common.build_job(
        SOURCE,
        job_id=normalize.stable_id(page_url),
        url=page_url,
        title=posting.get("title") or posting.get("name"),
        company=_name(posting.get("hiringOrganization")),
        location=location or ", ".join(requirement for requirement in requirements if requirement),
        country=_name(address.get("addressCountry")),
        city=common.as_text(address.get("addressLocality")),
        remote=True if remote else None,
        regions=[location, *requirements] if remote else None,
        employment_hints=employment,
        salary=_salary(posting.get("baseSalary")),
        html=normalize.unescape_if_escaped(common.as_text(posting.get("description"))),
        posted_at=normalize.parse_date(posting.get("datePosted")),
        expires_at=normalize.parse_date(posting.get("validThrough")),
        raw={"import": "json_ld"},
    )


def _as_list(value: Any) -> list[Any]:
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def _first(value: Any) -> Any:
    items = _as_list(value)
    return items[0] if items else None


def _name(value: Any) -> str:
    """schema.org değerleri düz metin ya da `{"name": ...}` nesnesi olabilir."""
    if isinstance(value, dict):
        return common.as_text(value.get("name"))
    return common.as_text(value)


def _address(place: Any) -> dict[str, Any]:
    address = common.as_dict(place).get("address")
    return address if isinstance(address, dict) else {}


def _place(place: Any) -> str:
    address = _address(place)
    parts = [
        common.as_text(address.get("addressLocality")),
        common.as_text(address.get("addressRegion")),
        _name(address.get("addressCountry")),
    ]
    joined = ", ".join(dict.fromkeys(part for part in parts if part))
    return joined or common.as_text(common.as_dict(place).get("address")) or _name(place)


def _salary(base: Any) -> normalize.Salary:
    data = common.as_dict(base)
    value = data.get("value")
    currency = common.as_text(data.get("currency"))
    if isinstance(value, dict):
        low = value.get("minValue") if value.get("minValue") is not None else value.get("value")
        return normalize.salary_from_numbers(
            low, value.get("maxValue"), currency=currency, period=common.as_text(value.get("unitText"))
        )
    return normalize.salary_from_numbers(value, None, currency=currency)


# --- Düz metin yedeği ----------------------------------------------------------------------------


def job_from_page_text(html: str, page_url: str) -> NormalizedJob | None:
    """JSON-LD yoksa sayfanın ana metnini çıkarır; anlamlı metin bulunamazsa None."""
    text = _main_text(html)
    if len(text) < MIN_TEXT_CHARS:
        return None
    meta = _meta(html)
    title = meta.get("og:title") or _page_title(html)
    return common.build_job(
        SOURCE,
        job_id=normalize.stable_id(page_url),
        url=page_url,
        title=title,
        company=meta.get("og:site_name") or "",
        text=text,
        **common.free_text_hints(title, text),
        raw={"import": "page_text"},
    )


def _main_text(html: str) -> str:
    # trafilatura ağır bir kitaplıktır; yalnız bu yola girildiğinde yüklenir. Yüklenirken kullanılmayan
    # isteğe bağlı SOCKS desteği için uyarı üretir; sayfayı o çekmediği için uyarı susturulur.
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        import trafilatura

    try:
        extracted = trafilatura.extract(
            html, include_comments=False, include_tables=False, favor_precision=True
        )
    except Exception:  # bozuk HTML kitaplığın içinden çok türde hata çıkarabilir; yedek yol çökmemeli
        extracted = None
    return normalize.squeeze_lines(extracted or "")


def _meta(html: str) -> dict[str, str]:
    values: dict[str, str] = {}
    for tag in _META_RE.findall(html[:200_000]):
        attrs = {name.lower(): (double or single) for name, double, single in _ATTR_RE.findall(tag)}
        key = (attrs.get("property") or attrs.get("name") or "").lower()
        if key in ("og:title", "og:site_name") and attrs.get("content"):
            values.setdefault(key, normalize_ws(htmllib.unescape(attrs["content"])))
    return values


def _page_title(html: str) -> str:
    head = html[:200_000]
    opening = _TITLE_OPEN_RE.search(head)
    if opening is None:
        return ""
    closing = _TITLE_CLOSE_RE.search(head, opening.end(), opening.end() + _MAX_TITLE_CHARS)
    return normalize_ws(htmllib.unescape(head[opening.end() : closing.start()])) if closing else ""

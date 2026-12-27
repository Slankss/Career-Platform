"""Kaynaklardan gelen ham alanları ortak biçime çeviren saf yardımcılar (ağ ve veritabanı yok).

Kurallar meslekten bağımsızdır: kıdem ve çalışma türü sözlükleri Türkçe ve İngilizce genel
unvanları (uzman yardımcısı, şef, müdür, hemşire, stajyer ...) kapsar, yalnız mühendislik unvanlarını değil.
"""

from __future__ import annotations

import hashlib
import html as htmllib
import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import SplitResult, unquote, urlsplit, urlunsplit

import nh3

from app.core import skills as skill_dictionary
from app.core.enums import EmploymentType, SalaryPeriod, Seniority, TrEligible, WorkplaceType
from app.core.text import fold, normalize_company_name, normalize_ws
from app.core.timeutil import ensure_utc, parse_iso, utcnow

# --- HTML ----------------------------------------------------------------------------------------

#: İlan açıklamasında bırakılan etiketler. Görsel yoktur: besleme görselleri çoğunlukla izleme pikselidir.
ALLOWED_TAGS: frozenset[str] = frozenset(
    {
        "p", "br", "hr", "div", "span", "ul", "ol", "li", "strong", "b", "em", "i", "u", "s",
        "h1", "h2", "h3", "h4", "h5", "h6", "a", "blockquote", "code", "pre",
        "table", "thead", "tbody", "tr", "td", "th",
    }
)  # fmt: skip
_ALLOWED_ATTRIBUTES: dict[str, set[str]] = {"a": {"href"}}
_URL_SCHEMES: set[str] = {"http", "https", "mailto"}
_BLOCK_END_RE = re.compile(r"<\s*(?:br\s*/?|hr\s*/?|/(?:p|div|h[1-6]|tr|ul|ol|blockquote|table))\s*>", re.I)
# `[^<>]`: kapanmayan "<li " dizilerinde her deneme bir sonraki "<" işaretinde durur (doğrusal süre).
_LIST_ITEM_RE = re.compile(r"<\s*li(?:\s[^<>]*)?>", re.I)
MAX_DESCRIPTION_CHARS = 60_000
#: Gerçek ilan açıklamaları birkaç on düzeyi geçmez.
MAX_HTML_DEPTH = 200
_TAG_NAME_RE = re.compile(r"<(/?)([a-zA-Z][a-zA-Z0-9]*)")
_ANY_TAG_RE = re.compile(r"<[^<>]*>")
#: Derinliğe katılmayan etiketler: içeriksiz olanlar ve kapanışı yazılmasa da kendiliğinden kapananlar
#: (kapanışsız `<li>` ya da `<p>` dizileri geçerli HTML'dir ve iç içe sayılmaz).
_FLAT_TAGS: frozenset[str] = frozenset(
    {"br", "hr", "img", "input", "meta", "link", "wbr", "col", "area", "p", "li", "dt", "dd", "tr", "td",
     "th", "thead", "tbody", "tfoot", "option", "optgroup", "colgroup", "caption"}
)  # fmt: skip


def clean_html(value: str | None) -> str:
    """Açıklama HTML'ini nh3 ile temizler (betik, stil, olay öznitelikleri, görseller atılır)."""
    if not value:
        return ""
    if _too_deep(value[: MAX_DESCRIPTION_CHARS * 2]):
        return text_to_html(html_to_text(value))
    return nh3.clean(
        value[: MAX_DESCRIPTION_CHARS * 2],
        tags=set(ALLOWED_TAGS),
        attributes=_ALLOWED_ATTRIBUTES,
        url_schemes=_URL_SCHEMES,
        link_rel="noopener noreferrer nofollow",
    )


def html_to_text(value: str | None) -> str:
    """HTML'i satırları koruyarak düz metne çevirir."""
    if not value:
        return ""
    marked = _LIST_ITEM_RE.sub("\n- ", _BLOCK_END_RE.sub("\n", value[: MAX_DESCRIPTION_CHARS * 2]))
    # Sonuç düz metindir ve gösterilirken kaçışlanır; aşırı iç içe girdide etiketler düz desenle atılır.
    stripped = _ANY_TAG_RE.sub(" ", marked) if _too_deep(marked) else nh3.clean(marked, tags=set())
    return squeeze_lines(htmllib.unescape(stripped))


def _too_deep(value: str) -> bool:
    """Etiketler `MAX_HTML_DEPTH` düzeyden derin iç içe mi?

    nh3 iç içe derinliğe göre karesel süre harcar: kapanmayan on binlerce `<div>` taşıyan tek bir
    açıklama saniyeler alır, böyle yüzlerce ilan veren bir pano görevi dakikalarca kilitler.
    """
    depth = 0
    for closing, name in _TAG_NAME_RE.findall(value):
        if name.lower() in _FLAT_TAGS:
            continue
        if closing:
            depth = max(0, depth - 1)
        else:
            depth += 1
            if depth > MAX_HTML_DEPTH:
                return True
    return False


def squeeze_lines(value: str | None) -> str:
    """Satır içi boşlukları teke indirir, art arda boş satırları tek boş satıra düşürür."""
    lines: list[str] = []
    for raw in (value or "").replace("\r", "\n").split("\n"):
        line = normalize_ws(raw)
        if line or (lines and lines[-1]):
            lines.append(line)
    return "\n".join(lines).strip()[:MAX_DESCRIPTION_CHARS]


def unescape_if_escaped(value: str | None) -> str:
    """`&lt;p&gt;` biçiminde kaçışlı gelen HTML'i açar (Greenhouse, bazı JSON-LD kayıtları)."""
    text = value or ""
    if "&lt;" in text and "<" not in text:
        return htmllib.unescape(text)
    return text


def escape(value: str | None) -> str:
    """Metni HTML içinde güvenle kullanmak için kaçışlar."""
    return htmllib.escape(value or "")


def unescape(value: str | None) -> str:
    """`&amp;` gibi HTML varlıklarını açar (besleme başlıklarında sık görülür)."""
    return htmllib.unescape(value or "")


def text_to_html(value: str | None) -> str:
    """Düz metni paragraflara böler; içerik kaçışlanır."""
    paragraphs = [p for p in re.split(r"\n\s*\n", (value or "").strip()) if p.strip()]
    return "".join(
        "<p>"
        + "<br>".join(htmllib.escape(normalize_ws(line)) for line in p.splitlines() if line.strip())
        + "</p>"
        for p in paragraphs
    )


# --- Konum ---------------------------------------------------------------------------------------

_COUNTRY_NAMES: dict[str, tuple[str, ...]] = {
    "TR": ("turkey", "turkiye", "türkiye", "republic of turkiye", "turkei", "türkei"),
    "US": ("united states", "united states of america", "usa", "u.s.", "u.s.a.", "abd",
           "amerika birleşik devletleri"),
    "GB": ("united kingdom", "uk", "u.k.", "great britain", "england", "scotland", "wales",
           "birleşik krallık", "ingiltere"),
    "DE": ("germany", "deutschland", "almanya"),
    "FR": ("france", "fransa"),
    "NL": ("netherlands", "the netherlands", "holland", "hollanda", "nederland"),
    "ES": ("spain", "ispanya", "españa"),
    "IT": ("italy", "italya", "italia"),
    "PT": ("portugal", "portekiz"),
    "IE": ("ireland", "irlanda"),
    "BE": ("belgium", "belçika"),
    "LU": ("luxembourg", "lüksemburg"),
    "CH": ("switzerland", "isviçre", "schweiz"),
    "AT": ("austria", "avusturya", "österreich"),
    "SE": ("sweden", "isveç"),
    "NO": ("norway", "norveç"),
    "DK": ("denmark", "danimarka"),
    "FI": ("finland", "finlandiya"),
    "PL": ("poland", "polonya"),
    "CZ": ("czech republic", "czechia", "çekya", "çek cumhuriyeti"),
    "SK": ("slovakia", "slovakya"),
    "HU": ("hungary", "macaristan"),
    "RO": ("romania", "romanya"),
    "BG": ("bulgaria", "bulgaristan"),
    "GR": ("greece", "yunanistan"),
    "HR": ("croatia", "hırvatistan"),
    "SI": ("slovenia", "slovenya"),
    "RS": ("serbia", "sırbistan"),
    "EE": ("estonia", "estonya"),
    "LV": ("latvia", "letonya"),
    "LT": ("lithuania", "litvanya"),
    "UA": ("ukraine", "ukrayna"),
    "RU": ("russia", "russian federation", "rusya"),
    "GE": ("gürcistan", "sakartvelo"),
    "AZ": ("azerbaijan", "azerbaycan"),
    "KZ": ("kazakhstan", "kazakistan"),
    "CY": ("cyprus", "kıbrıs"),
    "MT": ("malta",),
    "IL": ("israel", "israil"),
    "AE": ("united arab emirates", "uae", "birleşik arap emirlikleri", "bae"),
    "SA": ("saudi arabia", "suudi arabistan"),
    "QA": ("qatar", "katar"),
    "KW": ("kuwait", "kuveyt"),
    "BH": ("bahrain", "bahreyn"),
    "EG": ("egypt", "mısır"),
    "MA": ("morocco", "fas"),
    "ZA": ("south africa", "güney afrika"),
    "NG": ("nigeria", "nijerya"),
    "KE": ("kenya",),
    "IN": ("india", "hindistan"),
    "PK": ("pakistan",),
    "CN": ("china", "çin"),
    "JP": ("japan", "japonya"),
    "KR": ("south korea", "korea", "güney kore"),
    "SG": ("singapore", "singapur"),
    "MY": ("malaysia", "malezya"),
    "ID": ("indonesia", "endonezya"),
    "PH": ("philippines", "filipinler"),
    "VN": ("vietnam",),
    "TH": ("thailand", "tayland"),
    "AU": ("australia", "avustralya"),
    "NZ": ("new zealand", "yeni zelanda"),
    "CA": ("canada", "kanada"),
    "MX": ("mexico", "meksika"),
    "BR": ("brazil", "brezilya", "brasil"),
    "AR": ("argentina", "arjantin"),
    "CL": ("chile", "şili"),
    "CO": ("colombia", "kolombiya"),
}  # fmt: skip
_COUNTRY_BY_NAME: dict[str, str] = {
    fold(name): code for code, names in _COUNTRY_NAMES.items() for name in names
}

#: Tek başına güvenle ülke sayılabilecek iki harfli kodlar (ABD eyalet kodlarıyla çakışanlar yok).
_SAFE_CODES: frozenset[str] = frozenset(
    {"TR", "US", "GB", "UK", "FR", "NL", "ES", "PL", "SE", "CH", "AT", "BE", "IE", "RO", "BG", "GR",
     "CZ", "HU", "UA", "AE", "SA", "QA", "JP", "SG", "AU", "NZ", "BR", "MX", "DK", "FI", "NO", "IT"}
)  # fmt: skip
_US_STATES: frozenset[str] = frozenset(
    {"AL", "AK", "AZ", "AR", "CA", "CO", "CT", "DE", "FL", "GA", "HI", "ID", "IL", "IN", "IA", "KS", "KY",
     "LA", "ME", "MD", "MA", "MI", "MN", "MS", "MO", "MT", "NE", "NV", "NH", "NJ", "NM", "NY", "NC", "ND",
     "OH", "OK", "OR", "PA", "RI", "SC", "SD", "TN", "TX", "UT", "VT", "VA", "WA", "WV", "WI", "WY", "DC"}
)  # fmt: skip

_TR_PROVINCES: tuple[str, ...] = (
    "Adana", "Adıyaman", "Afyonkarahisar", "Ağrı", "Aksaray", "Amasya", "Ankara", "Antalya", "Ardahan",
    "Artvin", "Aydın", "Balıkesir", "Bartın", "Batman", "Bayburt", "Bilecik", "Bingöl", "Bitlis", "Bolu",
    "Burdur", "Bursa", "Çanakkale", "Çankırı", "Çorum", "Denizli", "Diyarbakır", "Düzce", "Edirne",
    "Elazığ", "Erzincan", "Erzurum", "Eskişehir", "Gaziantep", "Giresun", "Gümüşhane", "Hakkari", "Hatay",
    "Iğdır", "Isparta", "İstanbul", "İzmir", "Kahramanmaraş", "Karabük", "Karaman", "Kars", "Kastamonu",
    "Kayseri", "Kırıkkale", "Kırklareli", "Kırşehir", "Kilis", "Kocaeli", "Konya", "Kütahya", "Malatya",
    "Manisa", "Mardin", "Mersin", "Muğla", "Muş", "Nevşehir", "Niğde", "Ordu", "Osmaniye", "Rize",
    "Sakarya", "Samsun", "Siirt", "Sinop", "Sivas", "Şanlıurfa", "Şırnak", "Tekirdağ", "Tokat", "Trabzon",
    "Tunceli", "Uşak", "Van", "Yalova", "Yozgat", "Zonguldak",
)  # fmt: skip
_TR_CITY_BY_NAME: dict[str, str] = {fold(name): name for name in _TR_PROVINCES}
_TR_CITY_BY_NAME.update({"izmit": "Kocaeli", "gebze": "Kocaeli", "adapazari": "Sakarya", "antakya": "Hatay"})

_WORLD_CITIES: dict[str, tuple[str, str]] = {
    fold(name): (name, code)
    for name, code in (
        ("London", "GB"), ("Manchester", "GB"), ("Berlin", "DE"), ("Munich", "DE"), ("München", "DE"),
        ("Hamburg", "DE"), ("Frankfurt", "DE"), ("Cologne", "DE"), ("Köln", "DE"), ("Paris", "FR"),
        ("Amsterdam", "NL"), ("Rotterdam", "NL"), ("Madrid", "ES"), ("Barcelona", "ES"), ("Lisbon", "PT"),
        ("Dublin", "IE"), ("Brussels", "BE"), ("Zurich", "CH"), ("Zürich", "CH"), ("Geneva", "CH"),
        ("Vienna", "AT"), ("Wien", "AT"), ("Stockholm", "SE"), ("Oslo", "NO"), ("Copenhagen", "DK"),
        ("Helsinki", "FI"), ("Warsaw", "PL"), ("Krakow", "PL"), ("Prague", "CZ"), ("Budapest", "HU"),
        ("Bucharest", "RO"), ("Sofia", "BG"), ("Athens", "GR"), ("Milan", "IT"), ("Rome", "IT"),
        ("Dubai", "AE"), ("Abu Dhabi", "AE"), ("Riyadh", "SA"), ("Doha", "QA"), ("Tel Aviv", "IL"),
        ("New York", "US"), ("New York City", "US"), ("NYC", "US"), ("San Francisco", "US"),
        ("Los Angeles", "US"), ("Seattle", "US"),
        ("Chicago", "US"), ("Boston", "US"), ("Austin", "US"), ("Toronto", "CA"), ("Vancouver", "CA"),
        ("Montreal", "CA"), ("Singapore", "SG"), ("Tokyo", "JP"), ("Sydney", "AU"), ("Melbourne", "AU"),
        ("Bangalore", "IN"), ("Bengaluru", "IN"), ("Mumbai", "IN"), ("São Paulo", "BR"),
        ("Mexico City", "MX"),
        ("Baku", "AZ"), ("Tbilisi", "GE"), ("Kyiv", "UA"), ("Tallinn", "EE"), ("Riga", "LV"),
        ("Vilnius", "LT"),
    )
}  # fmt: skip
#: Şehirlerin Türkçe adları; aynı şehir tek adla kaydedilsin diye yukarıdaki ada bağlanır.
_WORLD_CITIES.update(
    {
        fold(alias): _WORLD_CITIES[fold(name)]
        for alias, name in (
            ("Londra", "London"), ("Münih", "Munich"), ("Viyana", "Vienna"), ("Brüksel", "Brussels"),
            ("Lizbon", "Lisbon"), ("Atina", "Athens"), ("Roma", "Rome"), ("Milano", "Milan"),
            ("Varşova", "Warsaw"), ("Prag", "Prague"), ("Budapeşte", "Budapest"), ("Bükreş", "Bucharest"),
            ("Sofya", "Sofia"), ("Kopenhag", "Copenhagen"), ("Stokholm", "Stockholm"), ("Cenevre", "Geneva"),
            ("Zürih", "Zurich"), ("Bakü", "Baku"), ("Tiflis", "Tbilisi"), ("Kiev", "Kyiv"),
            ("Riyad", "Riyadh"),
        )
    }
)  # fmt: skip

_REMOTE_RE = re.compile(
    r"\b(remote|remotely|uzaktan|telecommut\w*|work from home|wfh|home ?office|evden|anywhere|"
    r"distributed|worldwide|fully remote)\b"
)
_HYBRID_RE = re.compile(r"\b(hybrid|hibrit)\b")
_ONSITE_RE = re.compile(r"\b(on-?site|on site|in-?office|in office|ofisten|ofiste|yerinde|sahada)\b")
_LOCATION_SPLIT_RE = re.compile(r"\s*(?:,|/|\||;|·|•|\s[-–—]\s|\bor\b|\bveya\b)\s*")
_LOCATION_NOISE_RE = re.compile(
    r"\b(remote|remotely|uzaktan|hybrid|hibrit|on-?site|onsite|only|based|office|ofis|fully|"
    r"anywhere in|within|in the|the)\b|[()\[\]]",
    re.I,
)


@dataclass(frozen=True, slots=True)
class Location:
    """Çözülmüş konum: ISO ülke kodu, şehir ve metinde uzaktan çalışma izi olup olmadığı."""

    country: str | None = None
    city: str | None = None
    remote: bool = False


def _plain(value: Any) -> str:
    """Kaynaktan gelen değer metin değilse (sayı, liste, nesne) boş sayılır: alan beklenen türde değildir."""
    return normalize_ws(value) if isinstance(value, str) else ""


def country_code(value: str | None) -> str | None:
    """Ülke adını (TR/EN) ya da kodunu ISO 3166-1 alpha-2'ye çevirir; bilinmiyorsa None."""
    text = _plain(value)
    if not text:
        return None
    upper = text.upper()
    if len(text) == 2 and upper.isalpha():
        if upper == "UK":
            return "GB"
        if upper in _COUNTRY_NAMES or upper in _SAFE_CODES:
            return upper
        return None
    return _COUNTRY_BY_NAME.get(fold(text))


def _token_place(token: str, *, alone: bool) -> tuple[str | None, str | None]:
    """Konum parçasından (ülke, şehir) çıkarır."""
    folded = fold(token)
    if not folded:
        return None, None
    if folded in _TR_CITY_BY_NAME:
        return "TR", _TR_CITY_BY_NAME[folded]
    if folded in _COUNTRY_BY_NAME:
        return _COUNTRY_BY_NAME[folded], None
    if folded in _WORLD_CITIES:
        name, code = _WORLD_CITIES[folded]
        return code, name
    stripped = token.strip()
    if len(stripped) == 2 and stripped.isupper():
        if stripped in _SAFE_CODES:
            return ("GB" if stripped == "UK" else stripped), None
        # "CA" tek başına Kanada mı Kaliforniya mı bilinemez; şehirle birlikteyse ABD eyaletidir.
        if stripped in _US_STATES and not alone:
            return "US", None
    return None, None


_PAREN_NOTE_RE = re.compile(r"\([^)]*\)")


_LEADING_IN_RE = re.compile(r"^in\s+(?=\S)")


def _location_token(part: str) -> str:
    # "Remote in Turkey": gürültü atıldıktan sonra başta kalan "in" konumun parçası değildir.
    return _LEADING_IN_RE.sub("", normalize_ws(_LOCATION_NOISE_RE.sub(" ", part)))


def parse_location(raw: str | None) -> Location:
    """Serbest konum metninden ülke ve şehir çıkarır: `"İstanbul, Türkiye"` -> `TR`, `İstanbul`."""
    text = normalize_ws(raw)
    if not text:
        return Location()
    remote = bool(_REMOTE_RE.search(fold(text)))
    parts = [(_location_token(part), part) for part in _LOCATION_SPLIT_RE.split(text)]
    parts = [(token, part) for token, part in parts if token]
    tokens = [token for token, _part in parts]
    countries: list[str] = []
    city: str | None = None
    unknown: list[str] = []
    for token, part in parts:
        if fold(token) in _REGION_WORDS:
            continue
        # "Tel Aviv, IL": şehirden bulunan ülkenin kodu yinelenmiş; eyalet kodu (Illinois) sanılmasın.
        if len(token) == 2 and token in countries:
            continue
        token_country, token_city = _token_place(token, alone=len(tokens) == 1)
        if token_country is None and token_city is None and "(" in part:
            # "New York City (Flatiron)" gibi semt notu taşıyan parça, not atılarak yeniden denenir.
            bare = _location_token(_PAREN_NOTE_RE.sub(" ", part))
            token_country, token_city = _token_place(bare, alone=len(tokens) == 1)
        if token_country and token_country not in countries:
            countries.append(token_country)
        if token_city and city is None:
            city = token_city
        if token_country is None and token_city is None:
            unknown.append(token)
    # Birden çok ülke sayan ilanın ("USA, Canada") tek bir ülkesi ya da şehri yoktur.
    if len(countries) > 1:
        return Location(remote=remote)
    country = countries[0] if countries else None
    # Bilinen bir ülkenin önündeki tanınmayan ilk parça şehirdir ("Eskisehir Organize, Türkiye" gibi).
    if city is None and country and unknown and len(tokens) > 1 and _looks_like_city(unknown[0]):
        first_word = fold(unknown[0]).split(" ")[0]
        city = _TR_CITY_BY_NAME.get(first_word, unknown[0]) if country == "TR" else unknown[0]
    return Location(country=country, city=city[:100] if city else None, remote=remote)


_REGION_WORDS: frozenset[str] = frozenset(
    {"emea", "apac", "latam", "mena", "dach", "europe", "avrupa", "asia", "asya", "africa", "afrika",
     "americas", "north america", "south america", "latin america", "middle east", "orta dogu",
     "oceania", "worldwide", "global", "world", "international", "eu", "european union", "nordics"}
)  # fmt: skip


def _looks_like_city(token: str) -> bool:
    return 3 <= len(token) <= 40 and not any(ch.isdigit() for ch in token) and len(token.split()) <= 4


def workplace_type(
    *texts: str | None, remote: bool | None = None, hybrid: bool | None = None, onsite: bool | None = None
) -> str:
    """Çalışma biçimi. Kaynağın açık bayrakları önceliklidir; yoksa metinden çıkarılır."""
    if hybrid:
        return WorkplaceType.HYBRID.value
    if remote:
        return WorkplaceType.REMOTE.value
    if onsite:
        return WorkplaceType.ONSITE.value
    folded = fold(" | ".join(text for text in texts if isinstance(text, str) and text))
    if folded:
        if _HYBRID_RE.search(folded):
            return WorkplaceType.HYBRID.value
        if _REMOTE_RE.search(folded):
            return WorkplaceType.REMOTE.value
        if _ONSITE_RE.search(folded):
            return WorkplaceType.ONSITE.value
    if remote is False and hybrid is False:
        return WorkplaceType.ONSITE.value
    return WorkplaceType.UNKNOWN.value


#: Serbest metinde yalnız açık ifadeler sayılır: "remote ekiplerle çalışır", "distributed systems",
#: "hybrid cloud" gibi geçişler ilanın çalışma biçimini anlatmaz.
def _label(words: str) -> str:
    """Sözcüğün etiket gibi durduğu yerler: metnin başında ya da sonunda, ayraçla ayrılmış ("- Remote",
    "(Hibrit)", "Remote | ..."). Cümle içindeki ", remote teams" gibi geçişler eşleşmez."""
    edge = r"[-–—/,|(:]"
    return rf"^(?:{words})(?:\s*{edge}|$)|{edge}\s*(?:{words})(?=\s*(?:[).;|/]|$))"


_TEXT_WORKPLACE_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        WorkplaceType.HYBRID.value,
        re.compile(
            r"\bhibrit (?:calis\w*|model\w*|duzen\w*)|\bhybrid (?:work\w*|model|role|position|schedule|setup|"
            r"arrangement)|\b(?:role|position|job) is hybrid\b|" + _label("hybrid|hibrit")
        ),
    ),
    (
        WorkplaceType.REMOTE.value,
        re.compile(
            r"\b(?:fully|100%|completely|tamamen|tam) (?:remote|uzaktan)\b"
            r"|\bremote[- ](?:first|position|role|job|work\w*|opportunity)\b"
            r"|\bwork(?:s|ing)? (?:fully )?(?:remotely|from home)\b|\b(?:role|position|job) is remote\b"
            r"|\b(?:uzaktan|evden) calis\w*|\bhome[- ]?office\b|" + _label("remote|uzaktan")
        ),
    ),
    (
        WorkplaceType.ONSITE.value,
        re.compile(
            r"\bon[- ]?site (?:role|position|job|work\w*)\b|\b(?:role|position|job) is on[- ]?site\b"
            r"|\bin[- ]office (?:role|position)\b|\b(?:ofisten|ofiste|yerinde|sahada) calis\w*|"
            + _label("on[- ]?site|ofisten|yerinde")
        ),
    ),
)


def workplace_type_in_text(*texts: str | None) -> str:
    """Serbest metinden (unvan, ilan gövdesi) çalışma biçimi; açık bir ifade yoksa `unknown`.

    Birden çok ifade varsa metinde ilk geçen belirler. Konum alanı gibi kısa ve yapılı metinler için
    `workplace_type` kullanılır; bu işlev uzun gövdelerde yanlış alarm vermemek için tutucudur.
    """
    return _earliest(_TEXT_WORKPLACE_RULES, texts) or WorkplaceType.UNKNOWN.value


def _earliest(rules: Sequence[tuple[str, re.Pattern[str]]], texts: Iterable[str | None]) -> str | None:
    """Kurallardan metinde en önce eşleşenin değeri; metinler sırayla, her biri kendi içinde aranır."""
    for text in texts:
        folded = fold(text)
        if not folded:
            continue
        hits = [(found.start(), value) for value, rule in rules if (found := rule.search(folded))]
        if hits:
            return min(hits)[1]
    return None


_TR_HINT_RE = re.compile(r"\b(turkey|turkiye|turkei|istanbul|ankara|izmir)\b")
#: "Worldwide, excluding Turkey" / "Türkiye hariç": Türkiye adının geçmesi uygunluk demek değildir.
_TR_EXCLUDED_RE = re.compile(
    r"\b(?:exclud\w+|except(?: for)?|not (?:available |open )?(?:in|to)|haric)\b[^|]{0,30}?"
    r"\b(?:turkey|turkiye)\b|\b(?:turkey|turkiye)\b[^|]{0,15}?\b(?:excluded|haric|disinda)\b"
)
_WORLDWIDE_RE = re.compile(
    r"\b(worldwide|world wide|anywhere(?! in (?!the world))|global|globally|international|any country|"
    r"all countries|"
    r"dunya geneli|her yerden|tum dunya|no restrictions?)\b"
)
_TR_REGION_RE = re.compile(r"\b(emea|middle east|mena|orta dogu|europe,? middle east)\b")
_OTHER_REGION_RE = re.compile(
    r"\b(us|usa|u\.s\.|united states|north america|americas?|latam|latin america|south america|canada|"
    r"apac|asia|asia pacific|oceania|australia|africa|uk|united kingdom|european union|eu|eea|dach|"
    r"nordics?|benelux|india)\b"
)
_EUROPE_RE = re.compile(r"\b(europe|avrupa|european timezones?|cet)\b")
_ONLY_RE = re.compile(
    r"\b(only|must be (?:based|located)|residents?|authorized to work|work authorization)\b"
)


def tr_eligible(
    country: str | None, workplace: str | None, restrictions: Sequence[str] | str | None = None
) -> str:
    """Türkiye'den başvurulabilir mi?

    - Türkiye'deki ilan ya da Türkiye'yi/dünyanın tamamını kapsayan uzaktan ilan: `yes`.
    - Başka bölgeyle sınırlı uzaktan ilan (yalnız ABD, yalnız AB ...): `no`.
    - Yurt dışında ofisten ya da hibrit ilan ve belirsiz kalan her durum: `unknown`.
    """
    if isinstance(restrictions, str):
        restrictions = [restrictions]
    parts = [fold(part) for part in (restrictions or ()) if part]
    codes = {code for part in parts if (code := country_code(part))}
    text = " | ".join(parts)
    if country == "TR" or "TR" in codes:
        return TrEligible.YES.value
    if _TR_EXCLUDED_RE.search(text):
        return TrEligible.NO.value
    if _TR_HINT_RE.search(text):
        return TrEligible.YES.value
    if workplace != WorkplaceType.REMOTE.value:
        return TrEligible.UNKNOWN.value
    if _WORLDWIDE_RE.search(text) and not _ONLY_RE.search(text):
        return TrEligible.YES.value
    if _TR_REGION_RE.search(text):
        return TrEligible.YES.value
    if codes or country:
        return TrEligible.NO.value
    # "Avrupa" Türkiye'yi kapsayabilir de kapsamayabilir de; kaynak açık yazmadıkça karar verilmez.
    if _EUROPE_RE.search(text):
        return TrEligible.UNKNOWN.value
    if _OTHER_REGION_RE.search(text):
        return TrEligible.NO.value
    return TrEligible.UNKNOWN.value


# --- Kıdem ve çalışma türü -----------------------------------------------------------------------

_SENIORITY_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        Seniority.EXECUTIVE.value,
        re.compile(
            # Tek başına "chief" yönetim kurulu düzeyi değildir ("Chief Accountant" bir ekip başıdır).
            r"\b(c[efiotms]o|chief (?:[\w&]+ ){1,4}officer|chief executive|chief of staff|"
            r"vice president|vp|svp|evp|president|genel mudur|baskan|"
            r"yonetim kurulu|managing director|managing partner|senior partner|executive director|"
            r"icra kurulu)\b"
        ),
    ),
    (
        Seniority.MANAGER.value,
        re.compile(
            r"\b(manager|mudur|muduru|mudurlugu|yonetici|yoneticisi|direktor|direktoru|director|"
            r"head of|head|bolum baskani|bashekim|principal investigator)\b"
        ),
    ),
    (
        Seniority.LEAD.value,
        re.compile(
            r"\b(lead(?! gen| qualif| nurtur)|leader|lider|lideri|sef|sefi|supervisor|supervizor|"
            r"sorumlu hemsire|ustabasi|foreman|amir|amiri|chief|"
            r"bas ?(?:asci|muhasebeci|hemsire|editor|ogretmen|denetci|mufettis|muhendis|teknisyen|usta|"
            r"kasiyer|garson|danisman|avukat|eczaci|mimar|kaptan|antrenor))\b"
        ),
    ),
    (
        Seniority.INTERN.value,
        re.compile(
            r"\b(intern|internship|stajyer|staj|stajyeri|trainee|working student|werkstudent|"
            r"apprentice|apprenticeship|cirak|praktikum|praktikant\w*)\b"
        ),
    ),
    (
        Seniority.SENIOR.value,
        re.compile(
            r"\b(senior|sr|kidemli|uzman hekim|uzman doktor|basuzman|bas uzman|"
            r"(?:staff|principal) (?:engineer|software|developer|scientist|designer|consultant|architect|"
            r"analyst))\b"
        ),
    ),
    (
        Seniority.JUNIOR.value,
        re.compile(
            r"\b(junior|jr|entry level|entry-level|graduate|new grad|yeni mezun|uzman yardimcisi|"
            # "Asistan/assistant" bir kademe değil görevin adıdır (tıbbi asistan, öğretim asistanı).
            r"yetistirilmek uzere|management trainee)\b"
        ),
    ),
    (
        Seniority.MID.value,
        re.compile(
            r"\b(mid|mid-level|mid level|intermediate|orta duzey|orta seviye|uzman|uzmani|experienced)\b"
        ),
    ),
)
#: "Müşteri yöneticisi", "Proje yöneticisi" gibi unvanlarda "yönetici/manager" kademe değil görevin adıdır.
_ROLE_MANAGER_RE = re.compile(
    r"\b(account|product|project|program|programme|community|case|customer success|key account|"
    r"social media|content|category|relationship|property|office|proje|urun|musteri|icerik|"
    r"sosyal medya|kategori|ofis|portfoy|program)\s+(?:\w+\s+)?(manager|yonetici|yoneticisi)\b"
)
#: "Yönetici asistanı" bir kademe değil görevdir; içindeki "yönetici" sözcüğü yanıltmasın.
_ASSISTANT_ROLE_RE = re.compile(
    r"\b(?:yonetici|mudur|genel mudur|executive|personal|kisisel)\s+(?:asistani?|assistant)\b"
    r"|\bassistant to\b"
)
_SOURCE_LEVELS: dict[str, str] = {
    "internship": Seniority.INTERN.value,
    "student": Seniority.INTERN.value,
    "entry level": Seniority.JUNIOR.value,
    "entry-level": Seniority.JUNIOR.value,
    "entry_level": Seniority.JUNIOR.value,
    "associate": Seniority.JUNIOR.value,
    "mid level": Seniority.MID.value,
    "mid-level": Seniority.MID.value,
    "mid_senior_level": Seniority.SENIOR.value,
    "mid-senior level": Seniority.SENIOR.value,
    "experienced": Seniority.MID.value,
    "senior": Seniority.SENIOR.value,
    "lead": Seniority.LEAD.value,
    "manager": Seniority.MANAGER.value,
    "director": Seniority.MANAGER.value,
    "executive": Seniority.EXECUTIVE.value,
}
_YEARS_RE = re.compile(
    r"(?:en az |minimum |min\.? |at least )?(\d{1,2})\s*\+?\s*(?:[-–]\s*\d{1,2}\s*)?"
    r"(?:years?|yrs?|yil|yillik)\b(?:\s+\w+){0,4}?\s*(?:experience|deneyim\w*|tecrube\w*)"
)


def seniority(
    title: str | None, hint: str | Iterable[str] | None = None, text: str | None = None
) -> str | None:
    """Kıdem düzeyi: önce unvan, sonra kaynağın düzey etiketi, en son metindeki deneyim yılı."""
    folded_title = fold(title)
    if _ASSISTANT_ROLE_RE.search(folded_title):
        return None
    for level, pattern in _SENIORITY_RULES:
        if not pattern.search(folded_title):
            continue
        if level == Seniority.MANAGER.value and _ROLE_MANAGER_RE.search(folded_title):
            continue
        return level
    hints = [hint] if isinstance(hint, str) else list(hint or ())
    for value in hints:
        folded = fold(value)
        if folded in _SOURCE_LEVELS:
            return _SOURCE_LEVELS[folded]
        for level, pattern in _SENIORITY_RULES:
            if pattern.search(folded):
                return level
    return _seniority_from_years(text)


def _seniority_from_years(text: str | None) -> str | None:
    match = _YEARS_RE.search(fold((text or "")[:6000]))
    if not match:
        return None
    years = int(match.group(1))
    if years <= 1:
        return Seniority.JUNIOR.value
    if years <= 4:
        return Seniority.MID.value
    return Seniority.SENIOR.value if years <= 20 else None


_EMPLOYMENT_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        EmploymentType.INTERNSHIP.value,
        re.compile(r"\b(intern|internship|stajyer|staj|trainee|working student|werkstudent|praktikum)\b"),
    ),
    (
        EmploymentType.FREELANCE.value,
        # Tek başına "serbest" tür değildir: "Serbest Muhasebeci Mali Müşavir", "serbest bölge".
        re.compile(
            r"\b(freelance|freelancer|serbest (?:calisan|calisma|zamanli)|proje bazli|self-employed|"
            r"freiberuf\w*)\b"
        ),
    ),
    (
        EmploymentType.TEMPORARY.value,
        re.compile(r"\b(temporary|temp|gecici|donemsel|seasonal|sezonluk|befristet)\b"),
    ),
    (
        EmploymentType.CONTRACT.value,
        re.compile(r"\b(contract|contractor|sozlesmeli|fixed[- ]term|belirli sureli|b2b)\b"),
    ),
    (
        EmploymentType.PART_TIME.value,
        re.compile(r"\b(part[- _]?time|yari zamanli|kismi zamanli|teilzeit|parttime)\b"),
    ),
    (
        EmploymentType.FULL_TIME.value,
        # "Sürekli iyileştirme uzmanı" bir unvandır; "sürekli" yalnız kadro/iş ile birlikte tür bildirir.
        re.compile(
            r"\b(full[- _]?time|tam zamanli|vollzeit|permanent|fulltime|kadrolu|"
            r"surekli (?:kadro\w*|is|calisma|pozisyon))\b"
        ),
    ),
)
#: Uzun gövdelerde yalnız iki anlama gelmeyen ifadeler sayılır: "contract görüşmeleri", "stajyerlere
#: destek" ya da "permanent makeup" ilanın çalışma türünü anlatmaz.
_TEXT_EMPLOYMENT_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    (EmploymentType.FULL_TIME.value, re.compile(r"\b(?:full[- ]?time|tam zamanli|vollzeit)\b")),
    (
        EmploymentType.PART_TIME.value,
        re.compile(r"\b(?:part[- ]?time|yari zamanli|kismi zamanli|teilzeit)\b"),
    ),
    (
        EmploymentType.INTERNSHIP.value,
        re.compile(
            r"\b(?:internship|(?:zorunlu|uzun donem|kisa donem|yaz|kis) staj\w*|staj (?:program\w*|ilani)|"
            r"stajyer (?:araniyor|alinacak|alimi|pozisyon\w*))"
        ),
    ),
    (EmploymentType.FREELANCE.value, re.compile(r"\b(?:freelance|freelancer|serbest calisan)\b")),
    (
        EmploymentType.CONTRACT.value,
        re.compile(r"\b(?:fixed[- ]term|belirli sureli|contract (?:position|role|basis)|sozlesmeli)\b"),
    ),
    (
        EmploymentType.TEMPORARY.value,
        re.compile(r"\b(?:temporary (?:position|role|job|contract)|gecici sureli|sezonluk|seasonal)\b"),
    ),
)


def employment_type(*texts: str | Iterable[str] | None) -> str | None:
    """Çalışma türü; birden çok iz varsa en belirleyici olan (staj > serbest > geçici > ...) seçilir."""
    parts: list[str] = []
    for value in texts:
        if isinstance(value, str):
            parts.append(value)
        elif isinstance(value, list | tuple | set | frozenset):
            parts.extend(item for item in value if isinstance(item, str))
    folded = fold(" | ".join(parts).replace("_", " "))
    if not folded:
        return None
    for kind, pattern in _EMPLOYMENT_RULES:
        if pattern.search(folded):
            return kind
    return None


def employment_type_in_text(*texts: str | None) -> str | None:
    """Serbest metinden (ilan gövdesi) çalışma türü; açık bir ifade yoksa None.

    Kaynağın tür alanı ya da unvan gibi kısa metinler için `employment_type` kullanılır. Gövdede birden
    çok ifade varsa ilk geçen belirler.
    """
    return _earliest(_TEXT_EMPLOYMENT_RULES, texts)


# --- Maaş ----------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Salary:
    minimum: float | None = None
    maximum: float | None = None
    currency: str | None = None
    period: str | None = None

    @property
    def is_empty(self) -> bool:
        return self.minimum is None and self.maximum is None


_CURRENCY_SYMBOLS: tuple[tuple[str, str], ...] = (
    ("₺", "TRY"), ("€", "EUR"), ("£", "GBP"), ("₹", "INR"), ("¥", "JPY"), ("zł", "PLN"),
    ("CA$", "CAD"), ("C$", "CAD"), ("A$", "AUD"), ("US$", "USD"), ("$", "USD"),
)  # fmt: skip
_CURRENCY_CODES: frozenset[str] = frozenset(
    {"TRY", "USD", "EUR", "GBP", "CHF", "PLN", "SEK", "NOK", "DKK", "CAD", "AUD", "NZD", "INR", "JPY",
     "AED", "SAR", "QAR", "BRL", "MXN", "SGD", "CZK", "HUF", "RON", "BGN", "ZAR", "ILS"}
)  # fmt: skip
_CURRENCY_WORD_RE = re.compile(r"\b([A-Za-z]{2,3})\b")
_PERIOD_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    (SalaryPeriod.HOUR.value, re.compile(r"\b(hour|hourly|hr|saat|saatlik|stunde)\b|/\s*h\b")),
    (SalaryPeriod.DAY.value, re.compile(r"\b(day|daily|gun|gunluk)\b|/\s*d\b")),
    (SalaryPeriod.MONTH.value, re.compile(r"\b(month|monthly|mo|ay|aylik|monat)\b|/\s*m\b")),
    (SalaryPeriod.YEAR.value,
     re.compile(r"\b(year|yearly|yr|annual|annually|annum|yil|yillik|jahr|pa|p\.a\.)\b|/\s*y\b")),
)  # fmt: skip
_AMOUNT_RE = re.compile(
    r"(?<![\w.,])(\d{1,3}(?:[.,\s'’]\d{3})+(?:[.,]\d{1,2}(?!\d))?|\d+(?:[.,]\d{1,2})?)\s*([kKmM](?![A-Za-z]))?"
)
_CURRENCY_NAMES: dict[str, str] = {
    "euro": "EUR", "euros": "EUR", "avro": "EUR", "dolar": "USD", "dollar": "USD", "dollars": "USD",
    "lira": "TRY", "pound": "GBP", "pounds": "GBP", "sterlin": "GBP", "sterling": "GBP",
}  # fmt: skip
_CURRENCY_NAME_RE = re.compile(r"\b(" + "|".join(_CURRENCY_NAMES) + r")\b", re.I)
#: Aynı aralığın iki ucu arasında bundan büyük oran olmaz; küçük sayı süre ya da adettir ("12 ay, 50.000 TL").
_MAX_RANGE_RATIO = 20
_GROUPED_AMOUNT_RE = re.compile(r"(\d{1,3}(?:[.,]\d{3})+)(?:[.,](\d{1,2}))?")
_MAX_SALARY = 1_000_000_000


def salary_period(value: str | None) -> str | None:
    """Kaynağın dönem etiketini (`annual`, `1 YEAR`, `Y`, `aylık` ...) `SalaryPeriod` değerine çevirir."""
    folded = fold(_plain(value))
    if not folded:
        return None
    single = {"y": "year", "m": "month", "w": None, "d": "day", "h": "hour"}
    if folded in single:
        return single[folded]
    for period, pattern in _PERIOD_RULES:
        if pattern.search(folded):
            return period
    return None


def currency_code(value: str | None) -> str | None:
    """Para birimi simgesini ya da kodunu ISO 4217 koduna çevirir."""
    text = _plain(value)
    if not text:
        return None
    for symbol, code in _CURRENCY_SYMBOLS:
        if symbol in text:
            return code
    # Kodlar yalnız büyük harfle kabul edilir: İngilizce "try" sözcüğü TRY sayılmasın.
    for match in _CURRENCY_WORD_RE.finditer(text):
        word = match.group(1)
        if word.upper() == "TL":
            return "TRY"
        if word in _CURRENCY_CODES or word.lower() in ("usd", "eur", "gbp"):
            return word.upper()
    named = _CURRENCY_NAME_RE.search(text)
    return _CURRENCY_NAMES[named.group(1).lower()] if named else None


def _amount(number: str, suffix: str | None) -> float | None:
    digits = re.sub(r"[\s'’]", "", number)
    grouped = _GROUPED_AMOUNT_RE.fullmatch(digits)
    if grouped:
        # "45.000", "1,500.50", "45.000,00": binlik ayraçlar atılır, sondaki iki hane kuruştur.
        value = float(re.sub(r"[.,]", "", grouped.group(1)) + "." + (grouped.group(2) or "0"))
    else:
        try:
            value = float(digits.replace(",", "."))
        except ValueError:
            return None
    if suffix:
        value *= 1_000 if suffix.lower() == "k" else 1_000_000
    return value if 0 < value < _MAX_SALARY else None


def parse_salary(text: str | None, *, currency: str | None = None, period: str | None = None) -> Salary:
    """Serbest maaş metnini çözer: `"$50k - $70k"`, `"45.000 - 60.000 TL / ay"`, `"£30,000 per year"`.

    Para birimi, dönem ya da "k" eki gibi bir maaş izi yoksa (çıplak sayı) boş `Salary` döner.
    """
    raw = normalize_ws(text)
    if not raw:
        return Salary()
    found_currency = currency_code(raw) or currency_code(currency)
    found_period = salary_period(raw) or salary_period(period)
    amounts: list[float] = []
    has_suffix = False
    for match in _AMOUNT_RE.finditer(raw):
        value = _amount(match.group(1), match.group(2))
        if value is not None:
            amounts.append(value)
            has_suffix = has_suffix or bool(match.group(2))
        if len(amounts) == 2:
            break
    if not amounts or not (found_currency or found_period or has_suffix):
        return Salary()
    # "50 - 70k" yazımında ek yalnız ikinci sayıdadır; ilk sayı aynı ölçektedir.
    if len(amounts) == 2 and has_suffix and amounts[0] < 1000 <= amounts[1]:
        amounts[0] *= 1000
    if len(amounts) == 2 and min(amounts) * _MAX_RANGE_RATIO < max(amounts):
        amounts = [max(amounts)]
    high = max(amounts) if len(amounts) == 2 else None
    return Salary(minimum=min(amounts), maximum=high, currency=found_currency, period=found_period)


def salary_from_numbers(
    minimum: Any, maximum: Any, *, currency: str | None = None, period: str | None = None
) -> Salary:
    """Kaynağın sayısal maaş alanlarından `Salary`; 0 ve geçersiz değerler boş sayılır."""
    low, high = _positive(minimum), _positive(maximum)
    if low is None and high is None:
        return Salary()
    if low is not None and high is not None and low > high:
        low, high = high, low
    # Kaynağın ayrı para birimi alanı küçük harfle de gelebilir ("try"); serbest metindeki gibi elenmez.
    code = currency.strip().upper() if isinstance(currency, str) and len(currency.strip()) == 3 else currency
    return Salary(low, high, currency_code(code), salary_period(period))


def _positive(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if 0 < number < _MAX_SALARY else None


# --- Tarih ---------------------------------------------------------------------------------------

_EARLIEST = datetime(2000, 1, 1, tzinfo=UTC)
_DMY_RE = re.compile(r"(\d{1,2})[./](\d{1,2})[./](\d{4})")
_FRACTION_RE = re.compile(r"(\.\d{6})\d+")


def parse_date(value: Any) -> datetime | None:
    """ISO 8601, RFC 2822, epoch (sn/ms), `gg/aa/yyyy` ve `"2026-01-05 10:00:00 UTC"` biçimlerini çözer.

    Sonuç UTC ve dilimlidir; çözülemeyen ya da akıl dışı (2000 öncesi, 5 yıldan ileri) değer None olur.
    """
    moment = _parse_moment(value)
    if moment is None:
        return None
    if moment < _EARLIEST or moment > utcnow() + timedelta(days=5 * 365):
        return None
    return moment


def _parse_moment(value: Any) -> datetime | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, datetime):
        return ensure_utc(value)
    if isinstance(value, int | float):
        return _from_epoch(float(value))
    text = normalize_ws(str(value))
    if not text:
        return None
    if re.fullmatch(r"\d{9,13}(?:\.\d+)?", text):
        return _from_epoch(float(text))
    candidate = _FRACTION_RE.sub(r"\1", re.sub(r"\s+(?:UTC|GMT)$", "+00:00", text))
    if re.match(r"\d{4}-\d{2}-\d{2} \d", candidate):
        candidate = candidate.replace(" ", "T", 1)
    iso = parse_iso(candidate)
    if iso is not None:
        return iso
    match = _DMY_RE.fullmatch(text)
    if match:
        day, month, year = (int(part) for part in match.groups())
        try:
            return datetime(year, month, day, tzinfo=UTC)
        except ValueError:
            return None
    try:
        return ensure_utc(parsedate_to_datetime(text))
    except (TypeError, ValueError, IndexError):
        return None


def _from_epoch(number: float) -> datetime | None:
    if number > 100_000_000_000:  # milisaniye
        number /= 1000
    try:
        return datetime.fromtimestamp(number, tz=UTC)
    except (OverflowError, OSError, ValueError):
        return None


# --- Kimlik, bağlantı ve beceri ------------------------------------------------------------------

_TITLE_NOISE_RE = re.compile(
    r"\((?:[mfwdxh]\s*/\s*){1,3}[mfwdxh]\)|\b(?:m/f/d|m/w/d|f/m/d|w/m/d|all genders)\b", re.I
)
_NON_WORD_RE = re.compile(r"[^a-z0-9+#]+")
_TRACKING_PARAMS: frozenset[str] = frozenset(
    {"trk", "trkemail", "trackingid", "refid", "lipi", "midtoken", "midsig", "otptoken", "tsid",
     "ssid", "alid", "rgtk", "gclid", "fbclid", "msclkid", "mc_cid", "mc_eid", "_hsenc", "_hsmi", "igshid",
     "gh_src", "lever-source", "lever-origin", "ebp", "mkt_tok", "oly_enc_id", "oly_anon_id", "ref_src"}
)  # fmt: skip


def normalize_title(title: str | None) -> str:
    """Unvan eşleştirme anahtarı: katlanır, "(m/w/d)" gibi ekler ve noktalama atılır."""
    text = _TITLE_NOISE_RE.sub(" ", fold(title))
    return normalize_ws(_NON_WORD_RE.sub(" ", text))


def dedupe_hash(
    company: str | None, title: str | None, city: str | None = None, workplace: str | None = None
) -> str | None:
    """Aynı ilanın farklı kaynaklardaki kopyalarını eşleyen özet: `sha1(şirket | unvan | şehir ya da remote)`.

    Şirket ya da unvan yoksa None döner (farklı şirketlerin aynı unvanlı ilanları birleşmesin).
    """
    company_norm, title_norm = normalize_company_name(company), normalize_title(title)
    if not company_norm or not title_norm:
        return None
    place = fold(city) or ("remote" if workplace == WorkplaceType.REMOTE.value else "")
    return hashlib.sha1(f"{company_norm}|{title_norm}|{place}".encode(), usedforsecurity=False).hexdigest()


def stable_id(*parts: str | None) -> str:
    """Kaynağın kimlik vermediği kayıtlar için kararlı kısa kimlik."""
    joined = "|".join(normalize_ws(part) for part in parts)
    return hashlib.sha1(joined.encode(), usedforsecurity=False).hexdigest()[:24]


#: Alıcıya özel değer taşıyan sorgu parametreleri (e-posta bağlantılarında sık görülür).
_PRIVATE_PARAMS: frozenset[str] = frozenset(
    {"email", "e-mail", "mail", "token", "access_token", "id_token", "auth", "sig", "signature", "uid",
     "user", "userid", "user_id", "username", "session", "sessionid", "sid", "otp", "password", "pwd",
     "secret", "recipient", "subscriber", "member", "memberid", "member_id", "hash"}
)  # fmt: skip
#: Bundan uzun değer ilan kimliği değil kişiye özel belirteçtir (UUID 36 karakterdir).
_MAX_PUBLIC_VALUE = 40
MAX_URL_CHARS = 1000
_MAX_RAW_URL_CHARS = 4000
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")


def strip_tracking(url: str | None) -> str:
    """Adresteki izleme parametrelerini (utm_*, trk, gclid ...) ve parça kimliğini atar."""
    return _without_params(url, _is_tracking)


def strip_private_params(url: str | None) -> str:
    """`strip_tracking` + alıcıya özel parametreleri (e-posta, belirteç, üye kimliği) atar.

    E-postadan çıkarılan bağlantılar ilan kaydına yazılır; kişiye özel değerler kayıtta kalmamalıdır.
    """
    return _without_params(url, lambda key, value: _is_tracking(key, value) or _is_private(key, value))


def _is_tracking(key: str, _value: str = "") -> bool:
    return key.startswith("utm_") or key in _TRACKING_PARAMS


def _is_private(key: str, value: str) -> bool:
    decoded = unquote(value)
    return key in _PRIVATE_PARAMS or "@" in decoded or len(decoded) > _MAX_PUBLIC_VALUE


def _without_params(url: str | None, drop: Callable[[str, str], bool]) -> str:
    """Sorgu parçalarını ham haliyle süzer: kalanların kodlaması ve sırası değişmez (imzalı adresler
    bozulmaz, `?12345` gibi anahtarsız kimlikler korunur)."""
    parts = _http_parts(_url_text(url, _MAX_RAW_URL_CHARS))
    if parts is None:
        return ""
    kept: list[str] = []
    for piece in parts.query.split("&"):
        key, _, value = piece.partition("=")
        if piece and not drop(unquote(key).lower(), value):
            kept.append(piece)
    # Tek sayfa uygulamalarında ilan yolu parça kimliğindedir ("#/ilan/123"); sayfa içi çapalar atılır.
    fragment = parts.fragment if parts.fragment.startswith(("/", "!")) else ""
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path, "&".join(kept), fragment))


def _url_text(value: Any, limit: int) -> str:
    """Adres metni: kenar boşlukları atılır, iç boşluklar kodlanır; çok uzun ya da metin değilse boş."""
    text = value.strip().replace(" ", "%20") if isinstance(value, str) else ""
    return text if len(text) <= limit else ""


def _http_parts(text: str) -> SplitResult | None:
    """Güvenle bağlantı yapılabilecek http(s) adresinin parçaları; değilse None.

    Kullanıcı bilgisi taşıyan adres (`https://banka.com@kotu.example`) yanıltıcıdır, denetim karakteri
    taşıyan adres başlığa ya da günlüğe satır ekleyebilir; ikisi de reddedilir.
    """
    if not text or _CONTROL_RE.search(text):
        return None
    try:
        parts = urlsplit(text)
        _port = parts.port  # geçersiz kapı numarası burada ValueError verir
    except ValueError:
        return None
    if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
        return None
    if parts.username is not None or parts.password is not None:
        return None
    return parts


def http_url(value: Any) -> str:
    """Yalnız http(s) adresini döndürür; başka şema (javascript:, data:) ya da geçersiz değer boş olur."""
    text = _url_text(value, MAX_URL_CHARS)
    return text if _http_parts(text) is not None else ""


def skill_names(*texts: str | None, tags: Iterable[str] = (), limit: int = 60) -> list[str]:
    """Kanonik beceri adları: kaynağın etiketleri ve metin `core.skills` sözlüğünden geçirilir."""
    names: list[str] = []
    for tag in tags:
        name = skill_dictionary.canonical(str(tag))
        if name and name not in names:
            names.append(name)
    body = "\n".join(text for text in texts if text)
    for hit in skill_dictionary.extract_skills(body[:MAX_DESCRIPTION_CHARS]):
        if hit.name not in names:
            names.append(hit.name)
    return names[:limit]


def clean_tags(values: Any, limit: int = 30) -> list[str]:
    """Kaynağın etiket listesini (liste ya da virgüllü metin) temiz, yinelenmeyen kısa metinlere çevirir."""
    if isinstance(values, str):
        values = values.split(",")
    if not isinstance(values, Iterable):
        return []
    tags: list[str] = []
    seen: set[str] = set()
    for value in values:
        if not isinstance(value, str):
            continue
        tag = normalize_ws(htmllib.unescape(value))[:60]
        key = fold(tag)
        if tag and key not in seen:
            seen.add(key)
            tags.append(tag)
    return tags[:limit]

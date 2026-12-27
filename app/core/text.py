"""Türkçe duyarlı metin yardımcıları: katlama, normalleştirme, alan adı, slug."""

from __future__ import annotations

import re
import unicodedata

from email_validator import EmailNotValidError, validate_email

# Python'da "İ".lower() birleşik noktalı "i̇" üretir, "I".lower() ise "i" verir; Türkçede
# I -> ı ve İ -> i olmalıdır. Bu yüzden büyük/küçük dönüşümü elle yapılır.
_TR_LOWER = str.maketrans({"I": "ı", "İ": "i"})
_TR_UPPER = str.maketrans({"i": "İ", "ı": "I"})
_TR_FOLD = str.maketrans(
    {
        "ı": "i", "İ": "i", "I": "i",
        "ş": "s", "Ş": "s", "ğ": "g", "Ğ": "g",
        "ü": "u", "Ü": "u", "ö": "o", "Ö": "o", "ç": "c", "Ç": "c",
        "â": "a", "Â": "a", "î": "i", "Î": "i", "û": "u", "Û": "u",
    }
)  # fmt: skip

_WS_RE = re.compile(r"\s+")
_NON_SLUG_RE = re.compile(r"[^a-z0-9]+")

#: Şirket adı çıkarmanın anlamsız olduğu genel posta sağlayıcıları.
FREE_MAIL_DOMAINS: frozenset[str] = frozenset(
    {
        "gmail.com", "googlemail.com", "hotmail.com", "hotmail.com.tr", "outlook.com", "outlook.com.tr",
        "live.com", "windowslive.com", "msn.com", "yahoo.com", "yahoo.com.tr", "ymail.com",
        "yandex.com", "yandex.com.tr", "yandex.ru", "icloud.com", "me.com", "mac.com", "aol.com",
        "mail.com", "mail.ru", "gmx.com", "gmx.de", "gmx.net", "web.de", "zoho.com",
        "protonmail.com", "proton.me", "pm.me", "tutanota.com", "tuta.io", "fastmail.com",
        "mynet.com", "superonline.com", "ttmail.com", "turk.net", "e-kolay.net",
    }
)  # fmt: skip

_NOREPLY_RE = re.compile(
    r"(^|[.\-_+])(no-?reply|do-?not-?reply|bounces?|mailer-daemon|postmaster|notifications?)([.\-_+]|$)", re.I
)

# Şirket unvanı ekleri; karşılaştırma katlanmış (fold) ve noktasız metin üzerinde yapılır.
_COMPANY_SUFFIXES: tuple[str, ...] = (
    "anonim sirketi", "anonim sti", "a s", "as",
    "limited sirketi", "limited sti", "ltd sti", "ltd", "limited", "sti", "sirketi",
    "sanayi ve ticaret", "sanayi ve tic", "san ve tic", "san tic", "sanayi ticaret",
    "ticaret ve sanayi", "tic ve san", "tic", "san", "ticaret", "sanayi",
    "inc", "incorporated", "llc", "llp", "lp", "corp", "corporation", "co", "company", "plc",
    "gmbh", "ag", "kg", "ug", "se", "bv", "b v", "nv", "n v", "sa", "s a", "sarl", "sas", "srl", "spa",
    "oy", "ab", "aps", "pty", "pte", "kk",
)  # fmt: skip
_COMPANY_SUFFIX_WORDS: frozenset[tuple[str, ...]] = frozenset(tuple(s.split(" ")) for s in _COMPANY_SUFFIXES)
_MAX_SUFFIX_WORDS = max(len(words) for words in _COMPANY_SUFFIX_WORDS)
_NAME_TOKEN_RE = re.compile(r"[\s,]+|[^\s,]+")
#: Eşleştirme anahtarı adın yalnız bu kadar başından üretilir (gelen e-postadaki ad sınırsız olabilir).
COMPANY_NAME_KEY_MAX = 300
_SECOND_LEVEL = frozenset(
    {"com", "net", "org", "gov", "edu", "co", "ac", "gen", "web", "info", "biz", "k12", "bel"}
)


def tr_lower(value: str) -> str:
    """Türkçe kurallarıyla küçük harf (I -> ı, İ -> i)."""
    return value.translate(_TR_LOWER).lower()


def tr_upper(value: str) -> str:
    """Türkçe kurallarıyla büyük harf (i -> İ, ı -> I)."""
    return value.translate(_TR_UPPER).upper()


def tr_title(value: str) -> str:
    """Her sözcüğün ilk harfini Türkçe kurallarıyla büyütür."""
    return " ".join(tr_upper(w[:1]) + tr_lower(w[1:]) for w in value.split())


def tr_capitalize(value: str | None) -> str:
    """Yalnız ilk harfi Türkçe kurallarıyla büyütür, gerisine dokunmaz: `"ilan"` -> `"İlan"`.

    Jinja'nın `capitalize` süzgeci "ilan"ı "Ilan" yapar ve kalan harfleri küçültür ("CV" -> "Cv");
    şablonlarda onun yerine `|tr_capitalize` kullanılır.
    """
    text = str(value or "")
    return tr_upper(text[:1]) + text[1:]


_TR_ALPHABET = "abcçdefgğhıijklmnoöprsştuüvyz"
_TR_ORDER = {ch: index for index, ch in enumerate(_TR_ALPHABET)}


def tr_sort_key(value: str | None) -> tuple[tuple[int, int], ...]:
    """Türk alfabesi sırasıyla sıralama anahtarı: `sorted(adlar, key=tr_sort_key)`.

    Kod noktası sıralaması "Çankaya", "İzmir", "Şişli" gibi adları sona atar; bu anahtar ç'yi c'den,
    ı'yı i'den önce/sonra doğru yere koyar. Rakamlar ve noktalama harflerden önce gelir.
    """
    key: list[tuple[int, int]] = []
    for ch in tr_lower(value or ""):
        position = _TR_ORDER.get(ch)
        if position is not None:
            key.append((1, position))
        elif ch.isalpha():
            # Türk alfabesinde olmayan harfler (q, w, x, â ...) katlanmış karşılığının yanında sıralanır.
            folded = fold(ch)[:1]
            key.append((1, _TR_ORDER[folded]) if folded in _TR_ORDER else (2, ord(ch)))
        else:
            key.append((0, ord(ch)))
    return tuple(key)


def normalize_ws(value: str | None) -> str:
    """Baştaki/sondaki boşlukları atar, ardışık boşlukları teke indirir."""
    return _WS_RE.sub(" ", value or "").strip()


def fold(value: str | None) -> str:
    """Arama ve karşılaştırma için katlama: küçük harf, Türkçe harfler ASCII karşılığına
    (ı/İ/I -> i, ş -> s, ğ -> g, ö -> o, ü -> u, ç -> c), diğer aksanlar ayıklanır.

    `fold("İSTANBUL Şişli") == fold("istanbul sisli") == "istanbul sisli"`
    """
    if not value:
        return ""
    text = unicodedata.normalize("NFKC", str(value)).translate(_TR_FOLD).lower()
    text = unicodedata.normalize("NFKD", text)
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    return normalize_ws(text)


def fold_contains(haystack: str | None, needle: str | None) -> bool:
    """Türkçe duyarsız alt dizgi araması."""
    return fold(needle) in fold(haystack)


def slugify(value: str | None, max_length: int = 80) -> str:
    """URL parçası: `"Şirket Adı A.Ş."` -> `"sirket-adi-a-s"`."""
    slug = _NON_SLUG_RE.sub("-", fold(value)).strip("-")
    if max_length and len(slug) > max_length:
        slug = slug[:max_length].rstrip("-")
    return slug


def truncate(value: str | None, length: int = 120, suffix: str = "…") -> str:
    """Metni sözcük sınırında kısaltır."""
    text = normalize_ws(value)
    if len(text) <= length:
        return text
    cut = text[: max(1, length - len(suffix))]
    if " " in cut[length // 2 :]:
        cut = cut[: cut.rindex(" ")]
    return cut.rstrip(" ,.;:-") + suffix


_FORMULA_PREFIXES = ("=", "+", "-", "@")


def formula_safe(value: str) -> str:
    """CSV / XLSX hücresi: tablo programında formül olarak çalışabilecek metnin başına kesme işareti koyar.

    Kural (bütün dışa aktarımlar için tek yer): metin sekme ya da satır başı ile başlıyorsa, ya da baştaki
    boşluklar atlandığında `= + - @` ile başlıyorsa korunur (tablo programları " =1+1" hücresini de
    formül sayabilir). Başka metin olduğu gibi döner.
    """
    if value[:1] in ("\t", "\r") or value.lstrip().startswith(_FORMULA_PREFIXES):
        return "'" + value
    return value


def normalize_email(value: str | None) -> str:
    """Karşılaştırma anahtarı: boşluksuz, küçük harf. Geçerlilik denetimi yapmaz."""
    return (value or "").strip().strip("<>").lower()


def is_valid_email(value: str | None) -> bool:
    """Sözdizimi denetimi (DNS sorgusu yapılmaz)."""
    if not value:
        return False
    try:
        validate_email(value.strip(), check_deliverability=False)
    except EmailNotValidError:
        return False
    return True


def email_domain(value: str | None) -> str:
    """`"Ad <kisi@Acme.com>"` -> `"acme.com"`; adres değilse boş metin."""
    email = normalize_email(value)
    if "<" in email:
        email = email.rsplit("<", 1)[-1].strip(">")
    return email.rpartition("@")[2] if "@" in email else ""


def is_free_mail(value: str | None) -> bool:
    """Adres ya da alan adı genel bir posta sağlayıcısına mı ait?"""
    text = normalize_email(value)
    domain = email_domain(text) if "@" in text else text
    return domain in FREE_MAIL_DOMAINS


def is_noreply(value: str | None) -> bool:
    """`no-reply@`, `bounce@`, `mailer-daemon@` gibi yanıt alınamayan adresler."""
    local = normalize_email(value).partition("@")[0]
    return bool(local and _NOREPLY_RE.search(local))


def extract_domain(value: str | None) -> str:
    """`"acme.com"`, `"https://www.acme.com/kariyer"`, `"info@acme.com"` -> `"acme.com"`."""
    text = (value or "").strip().lower()
    if not text:
        return ""
    if "@" in text and "/" not in text.split("@", 1)[0]:
        text = text.rsplit("@", 1)[-1]
    text = re.sub(r"^[a-z][a-z0-9+.\-]*://", "", text)
    text = text.split("/", 1)[0].split("?", 1)[0].split("#", 1)[0]
    text = text.rsplit("@", 1)[-1]
    if text.startswith("["):
        return ""
    text = text.split(":", 1)[0].strip(".")
    if text.startswith("www."):
        text = text[4:]
    if "." not in text:
        return ""
    try:
        ascii_host = text.encode("idna").decode("ascii")
    except UnicodeError:  # boş ya da 63 karakterden uzun etiket ("a..b.com"); kullanıcı girdisi, hata değil
        return ""
    if not re.fullmatch(r"[a-z0-9\-.]+", ascii_host):
        return ""
    return text


def registrable_domain(value: str | None) -> str:
    """Alt alan adlarını atar: `"kariyer.acme.com.tr"` -> `"acme.com.tr"` (basit sezgisel)."""
    domain = extract_domain(value)
    parts = domain.split(".")
    if len(parts) <= 2:
        return domain
    if len(parts[-1]) == 2 and parts[-2] in _SECOND_LEVEL:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:])


def derive_company_name(domain: str | None) -> str:
    """`"acme-corp.com.tr"` -> `"Acme Corp"`. Genel posta sağlayıcıları için boş döner."""
    base = registrable_domain(domain)
    if not base or base in FREE_MAIL_DOMAINS:
        return ""
    label = base.split(".")[0].replace("-", " ").replace("_", " ").strip()
    return tr_title(label)


def normalize_website(value: str | None) -> str:
    """Şema ekler (`"acme.com"` -> `"https://acme.com"`); http(s) dışı şemalar boş döner."""
    website = (value or "").strip()
    if not website:
        return ""
    lowered = website.lower()
    if lowered.startswith(("http://", "https://")):
        return website
    if re.match(r"^[a-z][a-z0-9+.\-]*:", lowered) and not re.match(r"^[a-z0-9.\-]+:\d", lowered):
        return ""
    return "https://" + website.lstrip("/")


def _strip_company_suffixes(text: str) -> str:
    """Sondaki unvan eki zincirini atar: `"acme san ve tic a s"` -> `"acme"`.

    Ek yalnız bir ayırıcıdan (boşluk/virgül) sonra ve metnin sonuna kadar kesintisiz ek zinciri varsa
    ayıklanır; çok sözcüklü eklerin sözcükleri arasında tek boşluk olmalıdır. Metin bir kez sözcüklere
    bölünür ve sondan başa tek geçişte taranır: süre uzunlukla doğrusal artar (geri izlemeli düzenli
    ifade uzun girdide karesel sürüyordu).
    """
    tokens = _NAME_TOKEN_RE.findall(text)
    # Sözcükler ve her sözcükten önceki ayırıcı ("" ise sözcük metnin en başındadır).
    words: list[str] = []
    before: list[str] = []
    starts: list[int] = []
    position = 0
    separator = ""
    for token in tokens:
        if token[0] == "," or token[0].isspace():
            separator = token
        else:
            words.append(token)
            before.append(separator)
            starts.append(position - len(separator))
            separator = ""
        position += len(token)
    if not words or separator:  # metin ayırıcıyla bitiyorsa son sözcük "sonda" sayılmaz
        return text

    count = len(words)
    # chain[i]: i. sözcükten metnin sonuna kadar yalnız ekler var mı?
    chain = [False] * (count + 1)
    chain[count] = True
    cut = count
    for index in range(count - 1, -1, -1):
        if not before[index]:
            continue
        for size in range(1, min(_MAX_SUFFIX_WORDS, count - index) + 1):
            if not chain[index + size]:
                continue
            if any(before[index + offset] != " " for offset in range(1, size)):
                continue
            if tuple(words[index : index + size]) in _COMPANY_SUFFIX_WORDS:
                chain[index] = True
                cut = index
                break
        if not any(chain[index : index + _MAX_SUFFIX_WORDS]):
            break  # bundan önceki hiçbir sözcük zincire bağlanamaz
    return text if cut == count else text[: starts[cut]]


def normalize_company_name(value: str | None) -> str:
    """Şirket eşleştirme anahtarı: katlanır, noktalama atılır, unvan ekleri (A.Ş., Ltd. Şti.,
    Inc., GmbH ...) sondan ayıklanır.

    `"ACME Yazılım San. ve Tic. A.Ş."` -> `"acme yazilim"`
    """
    text = fold(str(value)[:COMPANY_NAME_KEY_MAX] if value else value)
    if not text:
        return ""
    text = text.replace("&", " ve ")
    text = re.sub(r"[.'’`\"“”()\[\]]", " ", text)
    text = re.sub(r"[^a-z0-9\s,+#]", " ", text)
    text = normalize_ws(text)[:COMPANY_NAME_KEY_MAX].rstrip()
    stripped = _strip_company_suffixes(text).strip(" ,")
    # Ad yalnızca eklerden oluşuyorsa (ör. "AS") tümünü silmek yerine özgün katlanmış metni koru.
    result = stripped or text
    return normalize_ws(result.replace(",", " "))


def initials(value: str | None, limit: int = 2) -> str:
    """Avatar için baş harfler: `"Şule Işık"` -> `"Şİ"` yerine Türkçe kuralla `"ŞI"`."""
    words = [w for w in normalize_ws(value).split(" ") if w]
    return "".join(tr_upper(w[0]) for w in words[:limit])

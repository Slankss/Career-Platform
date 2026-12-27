"""CV bölümlerinin tanımı: düzenleyici alanları, CV dilindeki başlıklar ve tarih biçimi.

Arayüz etiketleri her zaman Türkçedir; CV'nin kendi başlıkları ve tarihleri `Resume.language` ile seçilir.
"""

from __future__ import annotations

from dataclasses import dataclass

from app.modules.cv.schema import CUSTOM_PREFIX, DATE_RE

LANGUAGES: dict[str, str] = {"tr": "Türkçe", "en": "İngilizce"}


@dataclass(frozen=True, slots=True)
class FieldSpec:
    """Düzenleyicideki tek alan. `kind`: line, text, date, lines (satır başına bir madde), tags (virgüllü)."""

    name: str
    label: str
    kind: str = "line"
    help: str = ""
    placeholder: str = ""
    wide: bool = False


@dataclass(frozen=True, slots=True)
class SectionSpec:
    key: str
    label: str
    icon: str
    item_label: str
    fields: tuple[FieldSpec, ...]
    #: Kayıt başlığında gösterilecek alanlar (ilk dolu olan kullanılır).
    title_fields: tuple[str, ...] = ()
    hint: str = ""


_START = FieldSpec("startDate", "Başlangıç", "date", placeholder="2022-03")
_END = FieldSpec("endDate", "Bitiş", "date", help="Sürüyorsa boş bırakın.", placeholder="2024-06")
_URL = FieldSpec("url", "Bağlantı", "url", placeholder="https://")
_HIGHLIGHTS = FieldSpec(
    "highlights",
    "Maddeler",
    "lines",
    help="Her satır bir madde. Yaptığınız işi ve sonucunu, varsa sayıyla yazın.",
    wide=True,
)

SECTIONS: dict[str, SectionSpec] = {
    spec.key: spec
    for spec in (
        SectionSpec(
            "work",
            "Deneyim",
            "briefcase",
            "Deneyim",
            (
                FieldSpec("position", "Unvan"),
                FieldSpec("name", "Kurum"),
                FieldSpec("location", "Konum"),
                _URL,
                _START,
                _END,
                FieldSpec("summary", "Kısa açıklama", "text", wide=True),
                _HIGHLIGHTS,
            ),
            ("position", "name"),
            "En yeni deneyim en üstte olsun.",
        ),
        SectionSpec(
            "education",
            "Eğitim",
            "graduation-cap",
            "Eğitim",
            (
                FieldSpec("institution", "Kurum"),
                FieldSpec("studyType", "Derece", placeholder="Lisans"),
                FieldSpec("area", "Bölüm ya da alan"),
                FieldSpec("score", "Not ortalaması", placeholder="3,40 / 4,00"),
                _START,
                _END,
                _URL,
                FieldSpec("courses", "Öne çıkan dersler", "lines", help="Her satır bir ders.", wide=True),
            ),
            ("institution", "area"),
        ),
        SectionSpec(
            "skills",
            "Beceriler",
            "list-checks",
            "Beceri grubu",
            (
                FieldSpec("name", "Grup adı", placeholder="Araçlar"),
                FieldSpec("level", "Düzey", placeholder="İleri"),
                FieldSpec(
                    "keywords",
                    "Beceriler",
                    "tags",
                    help="Virgülle ayırın. İlandaki yazımı kullanmak eşleşmeyi kolaylaştırır.",
                    wide=True,
                ),
            ),
            ("name",),
            "Becerileri gruplayın: araçlar, yöntemler, mevzuat, diller gibi.",
        ),
        SectionSpec(
            "certificates",
            "Sertifikalar",
            "award",
            "Sertifika",
            (
                FieldSpec("name", "Sertifika adı"),
                FieldSpec("issuer", "Veren kurum"),
                FieldSpec("date", "Alınma tarihi", "date", placeholder="2023-05"),
                FieldSpec("expires", "Geçerlilik sonu", "date", help="Süresizse boş bırakın."),
                FieldSpec("credentialId", "Belge numarası"),
                _URL,
            ),
            ("name", "issuer"),
        ),
        SectionSpec(
            "projects",
            "Projeler",
            "folder-open",
            "Proje",
            (
                FieldSpec("name", "Proje adı"),
                FieldSpec("entity", "Kurum ya da ekip"),
                FieldSpec("roles", "Rolünüz", "tags", help="Birden fazlaysa virgülle ayırın."),
                FieldSpec("type", "Proje türü", placeholder="Gönüllü çalışma, bitirme projesi ..."),
                _URL,
                _START,
                _END,
                FieldSpec("description", "Açıklama", "text", wide=True),
                _HIGHLIGHTS,
                FieldSpec("keywords", "Anahtar sözcükler", "tags", help="Virgülle ayırın.", wide=True),
            ),
            ("name", "entity"),
        ),
        SectionSpec(
            "publications",
            "Yayınlar",
            "book-open",
            "Yayın",
            (
                FieldSpec("name", "Başlık"),
                FieldSpec("publisher", "Yayıncı ya da dergi"),
                FieldSpec("releaseDate", "Yayın tarihi", "date", placeholder="2021"),
                _URL,
                FieldSpec("summary", "Özet", "text", wide=True),
            ),
            ("name", "publisher"),
        ),
        SectionSpec(
            "languages",
            "Diller",
            "languages",
            "Dil",
            (
                FieldSpec("language", "Dil", placeholder="İngilizce"),
                FieldSpec("fluency", "Düzey", placeholder="C1"),
            ),
            ("language",),
        ),
        SectionSpec(
            "volunteer",
            "Gönüllülük",
            "heart",
            "Gönüllü çalışma",
            (
                FieldSpec("position", "Görev"),
                FieldSpec("organization", "Kuruluş"),
                _URL,
                _START,
                _END,
                FieldSpec("summary", "Kısa açıklama", "text", wide=True),
                _HIGHLIGHTS,
            ),
            ("position", "organization"),
        ),
        SectionSpec(
            "awards",
            "Ödüller",
            "trophy",
            "Ödül",
            (
                FieldSpec("title", "Ödül adı"),
                FieldSpec("awarder", "Veren kurum"),
                FieldSpec("date", "Tarih", "date", placeholder="2020"),
                FieldSpec("summary", "Açıklama", "text", wide=True),
            ),
            ("title", "awarder"),
        ),
        SectionSpec(
            "references",
            "Referanslar",
            "users",
            "Referans",
            (
                FieldSpec("name", "Ad ve unvan"),
                FieldSpec(
                    "reference",
                    "Not ya da iletişim bilgisi",
                    "text",
                    help="Kişinin izni olmadan iletişim bilgisi yazmayın.",
                    wide=True,
                ),
            ),
            ("name",),
        ),
    )
}

CUSTOM_FIELDS: tuple[FieldSpec, ...] = (
    FieldSpec("title", "Başlık"),
    FieldSpec("subtitle", "Alt başlık"),
    FieldSpec("date", "Tarih ya da dönem", placeholder="2021 bahar dönemi"),
    FieldSpec("summary", "Açıklama", "text", wide=True),
    FieldSpec("highlights", "Maddeler", "lines", help="Her satır bir madde.", wide=True),
)

BASICS_FIELDS: tuple[FieldSpec, ...] = (
    FieldSpec("name", "Ad soyad"),
    FieldSpec("label", "Unvan", help="CV'nin en üstünde, adınızın altında görünür."),
    FieldSpec("email", "E-posta", "email"),
    FieldSpec("phone", "Telefon", "tel", placeholder="+90 5xx xxx xx xx"),
    FieldSpec("url", "Kişisel sayfa", "url", placeholder="https://"),
)
LOCATION_FIELDS: tuple[FieldSpec, ...] = (
    FieldSpec("city", "Şehir"),
    FieldSpec("region", "İlçe ya da bölge"),
    FieldSpec("countryCode", "Ülke", placeholder="Türkiye"),
)
PROFILE_FIELDS: tuple[FieldSpec, ...] = (
    FieldSpec("network", "Ağ", placeholder="LinkedIn"),
    FieldSpec("username", "Kullanıcı adı"),
    FieldSpec("url", "Bağlantı", "url", placeholder="https://"),
)

#: Düzenleyicide veri bölümü olmayan iki sabit sekme.
BASICS_KEY = "basics"
SUMMARY_KEY = "summary"

UI_LABELS: dict[str, str] = {
    BASICS_KEY: "Kişisel bilgiler",
    SUMMARY_KEY: "Özet",
    **{key: spec.label for key, spec in SECTIONS.items()},
}
UI_ICONS: dict[str, str] = {
    BASICS_KEY: "id-card",
    SUMMARY_KEY: "text",
    **{key: spec.icon for key, spec in SECTIONS.items()},
}
CUSTOM_ICON = "puzzle"

HEADINGS: dict[str, dict[str, str]] = {
    "tr": {
        "summary": "Özet",
        "work": "Deneyim",
        "education": "Eğitim",
        "skills": "Beceriler",
        "certificates": "Sertifikalar",
        "projects": "Projeler",
        "publications": "Yayınlar",
        "languages": "Diller",
        "volunteer": "Gönüllülük",
        "awards": "Ödüller",
        "references": "Referanslar",
    },
    "en": {
        "summary": "Summary",
        "work": "Experience",
        "education": "Education",
        "skills": "Skills",
        "certificates": "Certifications",
        "projects": "Projects",
        "publications": "Publications",
        "languages": "Languages",
        "volunteer": "Volunteering",
        "awards": "Awards",
        "references": "References",
    },
}

WORDS: dict[str, dict[str, str]] = {
    "tr": {
        "present": "Devam ediyor",
        "expires": "Geçerlilik",
        "credential": "Belge no",
        "score": "Not ortalaması",
        "courses": "Dersler",
        "email": "E-posta",
        "phone": "Telefon",
    },
    "en": {
        "present": "Present",
        "expires": "Valid until",
        "credential": "Credential ID",
        "score": "GPA",
        "courses": "Courses",
        "email": "Email",
        "phone": "Phone",
    },
}

MONTHS: dict[str, tuple[str, ...]] = {
    "tr": ("Oca", "Şub", "Mar", "Nis", "May", "Haz", "Tem", "Ağu", "Eyl", "Eki", "Kas", "Ara"),
    "en": ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"),
}


def normalize_language(value: object) -> str:
    text = str(value or "").lower()
    return text if text in LANGUAGES else "tr"


def is_custom(key: str) -> bool:
    return key.startswith(CUSTOM_PREFIX)


def custom_id(key: str) -> str:
    return key[len(CUSTOM_PREFIX) :]


def heading(key: str, language: str) -> str:
    """Bölümün CV dilindeki başlığı (özel bölümlerde başlığı çağıran verir)."""
    return HEADINGS[normalize_language(language)].get(key, "")


def word(name: str, language: str) -> str:
    return WORDS[normalize_language(language)][name]


def format_date(value: str, language: str) -> str:
    """`2022-03` -> `Mar 2022`; yalnız yıl ise yıl. Biçime uymayan değer olduğu gibi döner."""
    value = (value or "").strip()
    if not value or not DATE_RE.match(value):
        return value
    parts = value.split("-")
    if len(parts) == 1:
        return parts[0]
    month = MONTHS[normalize_language(language)][int(parts[1]) - 1]
    return f"{month} {parts[0]}"


def format_range(start: str, end: str, language: str, *, open_ended: bool = True) -> str:
    """Tarih aralığı. Başlangıcı olup bitişi olmayan kayıt `open_ended` ise "Devam ediyor" sayılır."""
    first, last = format_date(start, language), format_date(end, language)
    if first and last:
        return first if first == last else f"{first} – {last}"
    if first:
        return f"{first} – {word('present', language)}" if open_ended else first
    return last

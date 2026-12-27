"""ATS denetim kuralları: dosyanın otomatik okunabilirliği (ATS-001…012) ve içerik (ATS-020…026).

Her kuralın kimliği sabittir; rapor karşılaştırması ve kullanıcının "bu uyarı neydi" sorusu ona dayanır.
Kurallar saf işlevlerdir: girdi `Subject`, çıktı bulgu listesi. Veritabanına ve isteğe dokunmazlar.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from typing import Any

from app.core import skills as skill_dictionary
from app.core.text import fold
from app.modules.cv import dates, parser
from app.modules.cv.completeness import bullets_of, without_numbers
from app.modules.cv.extract import EMAIL_RE, PHONE_RE
from app.modules.cv.schema import ResumeData

LEVEL_ERROR = "error"
LEVEL_WARN = "warn"
LEVEL_INFO = "info"
LEVEL_OK = "ok"

MAX_FILE_BYTES = int(2.5 * 1024 * 1024)
MAX_PAGES = 2
MIN_WORDS = 150
MAX_WORDS = 1100
MAX_BULLET_CHARS = 220
GAP_MONTHS = 6
_SAMPLE = 3

_GARBLED = ("\ufffd", "(cid:")
_LIGATURES = frozenset("ﬀﬁﬂﬃﬄ")
_ACRONYM_RE = re.compile(r"(?<![\w&])[A-ZÇĞİÖŞÜ]{2,6}(?![\w&])")
#: Açıklama gerektirmeyen, herkesin bildiği kısaltmalar (unvan, ülke, belge, şirket türü).
_COMMON_ACRONYMS = frozenset(
    [
        "CV",
        "TC",
        "TR",
        "EN",
        "AB",
        "ABD",
        "UK",
        "USA",
        "EU",
        "GPA",
        "GSM",
        "TEL",
        "PDF",
        "MBA",
        "BSC",
        "MSC",
        "PHD",
        "MD",
        "CEO",
        "CFO",
        "CTO",
        "COO",
        "HR",
        "IK",
        "İK",
        "LTD",
        "ŞTİ",
        "AŞ",
        "INC",
        "LLC",
        "GMBH",
        "KDV",
        "SGK",
        "TL",
        "USD",
        "EUR",
        "KVKK",
        "GDPR",
        "ISO",
        "OK",
        "VE",
        "VEYA",
        "AND",
        "OR",
        "THE",
    ]
)


@dataclass(frozen=True, slots=True)
class Finding:
    """Tek bulgu. `section`, kullanıcıyı düzenleyicide ilgili bölüme götürmek içindir."""

    ref: str
    level: str
    message: str
    detail: str = ""
    section: str = ""

    def to_dict(self) -> dict[str, str]:
        return asdict(self)


@dataclass(slots=True)
class Subject:
    """Denetlenen CV: düz metni, (varsa) yapısal verisi ve (dosyaysa) düzen bilgisi."""

    text: str
    model: ResumeData
    #: Dosyadan mı geldi; değilse düzeni bu uygulamanın şablonları üretir ve dosya kuralları geçerli sayılır.
    is_file: bool = False
    facts: dict[str, Any] = field(default_factory=dict)
    unknown_headings: list[str] = field(default_factory=list)
    found_sections: list[str] = field(default_factory=list)


Rule = Callable[[Subject], Finding | None]


def _sample(values: list[str], limit: int = _SAMPLE) -> str:
    shown = [f"«{value[:80]}»" for value in values[:limit]]
    rest = len(values) - len(shown)
    return ", ".join(shown) + (f" ve {rest} tane daha" if rest > 0 else "")


# --- Okunabilirlik kuralları ----------------------------------------------------------------------


def rule_text(subject: Subject) -> Finding | None:
    if len(subject.text.strip()) >= parser.MIN_TEXT_CHARS:
        return None
    reason = "PDF parola korumalı." if subject.facts.get("encrypted") else ""
    return Finding(
        "ATS-001",
        LEVEL_ERROR,
        "Dosyadan metin çıkarılamıyor",
        (reason + " " if reason else "")
        + "Taranmış ya da görüntü olarak kaydedilmiş bir CV'yi başvuru sistemleri okuyamaz. "
        "Metni seçilebilen bir PDF ya da DOCX kullanın.",
    )


def rule_columns(subject: Subject) -> Finding | None:
    columns = int(subject.facts.get("columns") or 1)
    if not subject.is_file or columns < 2:
        return None
    return Finding(
        "ATS-002",
        LEVEL_WARN,
        f"Sayfa {columns} sütunlu görünüyor",
        "Çok sütunlu düzende satırlar soldan sağa karışık okunabilir; deneyim ve tarihleriniz "
        "birbirine girebilir. Tek sütunlu bir düzen daha güvenlidir.",
    )


def rule_tables(subject: Subject) -> Finding | None:
    tables = int(subject.facts.get("tables") or 0)
    if not subject.is_file or not tables:
        return None
    return Finding(
        "ATS-003",
        LEVEL_WARN,
        f"Dosyada {tables} tablo var",
        "Tablo hücreleri bazı sistemlerde atlanır ya da sırası bozulur. "
        "İçeriği düz paragraf ve madde olarak yazın.",
    )


def rule_header_footer(subject: Subject) -> Finding | None:
    lines = [str(line) for line in subject.facts.get("header_footer_text") or [] if str(line).strip()]
    if not subject.is_file or not lines:
        return None
    # PDF üstbilgiyi ayrı bir alan olarak saklamaz; konumdan tahmin edildiği açıkça söylenir.
    guess = (
        " (PDF'te bu, metnin sayfa kenarındaki konumundan tahmin edilir.)"
        if subject.facts.get("type") == "pdf"
        else ""
    )
    if subject.facts.get("contact_in_header_footer"):
        return Finding(
            "ATS-004",
            LEVEL_ERROR,
            "İletişim bilgisi üstbilgi ya da altbilgide",
            "Birçok sistem üstbilgi ve altbilgiyi okumaz; e-posta ve telefonunuz kaybolabilir. "
            f"Sayfa gövdesine taşıyın. Bulunan metin: {_sample(lines)}{guess}",
        )
    return Finding(
        "ATS-004",
        LEVEL_WARN,
        "Üstbilgi ya da altbilgide metin var",
        f"Bu alanlardaki metin okunmayabilir: {_sample(lines)}{guess}",
    )


def rule_images(subject: Subject) -> Finding | None:
    images = int(subject.facts.get("images") or 0)
    if not subject.is_file or not images:
        return None
    return Finding(
        "ATS-005",
        LEVEL_WARN,
        f"Dosyada {images} görsel ya da simge var",
        "Görseldeki yazı okunmaz; simgeyle gösterilen telefon, e-posta ya da beceri düzeyi sisteme ulaşmaz. "
        "Bilgiyi metin olarak da yazın.",
    )


def rule_contact(subject: Subject) -> Finding | None:
    basics = subject.model.basics
    text = subject.text
    missing: list[str] = []
    if not (basics.name.strip() or (subject.is_file and text.strip())):
        missing.append("ad soyad")
    if not (basics.email.strip() or EMAIL_RE.search(text)):
        missing.append("e-posta")
    if not (basics.phone.strip() or PHONE_RE.search(text)):
        missing.append("telefon")
    if not missing:
        return None
    level = LEVEL_ERROR if "e-posta" in missing or "ad soyad" in missing else LEVEL_WARN
    return Finding(
        "ATS-006",
        level,
        "İletişim bilgisi eksik: " + ", ".join(missing),
        "İşe alım ekibi size bu bilgilerle ulaşır; sistemler aday kaydını çoğunlukla e-postayla eşler.",
        section="basics",
    )


def rule_headings(subject: Subject) -> Finding | None:
    unusual = [heading for heading in subject.unknown_headings if heading.strip()]
    unusual += [section.title for section in subject.model.custom if section.title.strip() and section.items]
    has_work = bool(subject.model.work) or "work" in subject.found_sections
    has_education = bool(subject.model.education) or "education" in subject.found_sections
    missing = [label for label, present in (("Deneyim", has_work), ("Eğitim", has_education)) if not present]
    if subject.is_file and missing:
        return Finding(
            "ATS-007",
            LEVEL_WARN,
            "Standart bölüm başlığı bulunamadı: " + ", ".join(missing),
            "Sistemler içeriği başlığa göre sınıflandırır. «Deneyim», «Eğitim», «Beceriler» gibi "
            "yaygın başlıklar kullanın." + (f" Tanınmayan başlıklar: {_sample(unusual)}" if unusual else ""),
        )
    if unusual:
        return Finding(
            "ATS-007",
            LEVEL_INFO,
            f"{len(unusual)} alışılmadık bölüm başlığı var",
            f"{_sample(unusual)}. Bu bölümlerin içeriği bazı sistemlerde sınıflandırılmadan kalabilir; "
            "önemli bilgiyi standart bir bölümde de geçirin.",
        )
    return None


def rule_date_formats(subject: Subject) -> Finding | None:
    if not subject.is_file:
        return None  # düzenleyicide tarihler tek biçimde tutulur ve şablon tek biçimde yazar
    styles = dates.range_styles(subject.text)
    used = [style for style, count in styles.items() if count]
    if len(used) < 2:
        return None
    labels = [f"{dates.STYLE_LABELS.get(style, style)} ({styles[style]})" for style in used]
    return Finding(
        "ATS-008",
        LEVEL_WARN,
        "Tarihler farklı biçimlerde yazılmış",
        "Karışık biçimler deneyim süresinin yanlış hesaplanmasına yol açabilir. Tek biçim seçin "
        f"(örnek: «Mart 2021 – Haziran 2023»). Bulunan biçimler: {', '.join(labels)}.",
    )


def rule_length(subject: Subject) -> Finding | None:
    words = len(subject.text.split())
    pages = subject.facts.get("pages")
    if words < parser.MIN_TEXT_CHARS // 4:
        return None  # metin yoksa ATS-001 zaten söyler
    if isinstance(pages, int) and pages > MAX_PAGES:
        return Finding(
            "ATS-009",
            LEVEL_WARN,
            f"CV {pages} sayfa",
            f"Çoğu başvuruda {MAX_PAGES} sayfa yeterlidir. Akademik ve uzman CV'leri bu sınırın "
            "dışındadır; değilse eski ve ilgisiz içeriği kısaltın.",
        )
    if words > MAX_WORDS:
        return Finding(
            "ATS-009",
            LEVEL_WARN,
            f"CV uzun: yaklaşık {words} sözcük",
            f"{MAX_WORDS} sözcüğün üstü çoğunlukla iki sayfayı aşar. "
            "İlanla ilgisi az olan maddeleri çıkarın.",
        )
    if words < MIN_WORDS:
        return Finding(
            "ATS-009",
            LEVEL_WARN,
            f"CV kısa: yaklaşık {words} sözcük",
            "Bu kadar az metinde ilanın aradığı beceriler geçmeyebilir. Deneyimlerinize yaptığınız işi "
            "anlatan maddeler ekleyin.",
            section="work",
        )
    return None


def rule_file(subject: Subject) -> Finding | None:
    if not subject.is_file:
        return None
    size = int(subject.facts.get("size") or 0)
    file_type = str(subject.facts.get("type") or "")
    if size > MAX_FILE_BYTES:
        return Finding(
            "ATS-010",
            LEVEL_WARN,
            f"Dosya büyük: {size / (1024 * 1024):.1f} MB",
            "Birçok başvuru formu 2–2,5 MB üstünü kabul etmez. "
            "Görselleri çıkarın ya da PDF'i yeniden dışa aktarın.",
        )
    if file_type == "txt":
        return Finding(
            "ATS-010",
            LEVEL_INFO,
            "Dosya düz metin (TXT)",
            "Her sistem okur ama biçim taşımaz; başvuruda çoğunlukla PDF ya da DOCX istenir.",
        )
    return None


def rule_characters(subject: Subject) -> Finding | None:
    text = subject.text
    garbled = sum(text.count(marker) for marker in _GARBLED)
    private = [ch for ch in text if "\ue000" <= ch <= "\uf8ff"]
    ligatures = [ch for ch in text if ch in _LIGATURES]
    if garbled:
        return Finding(
            "ATS-011",
            LEVEL_ERROR,
            f"Metinde okunamayan {garbled} karakter var",
            "Yazı tipi dosyaya doğru gömülmemiş; bazı sözcükler bozuk çıkıyor. Yaygın bir yazı tipiyle PDF'i "
            "yeniden oluşturun.",
        )
    if private:
        return Finding(
            "ATS-011",
            LEVEL_WARN,
            f"Metinde {len(private)} simge karakteri var",
            "Simge yazı tipleri (telefon, zarf, yıldız simgeleri) metin olarak anlamsız karakterlere "
            "dönüşür. Yerlerine sözcük kullanın.",
        )
    if ligatures:
        return Finding(
            "ATS-011",
            LEVEL_INFO,
            f"Metinde {len(ligatures)} birleşik harf (ﬁ, ﬂ) var",
            "Bazı sistemler birleşik harfi tanımaz ve sözcüğü aramada bulamaz. "
            "PDF'i birleşik harf kapalı dışa aktarın.",
        )
    return None


def rule_text_boxes(subject: Subject) -> Finding | None:
    boxes = int(subject.facts.get("text_boxes") or 0)
    if not subject.is_file or not boxes:
        return None
    return Finding(
        "ATS-012",
        LEVEL_WARN,
        f"Dosyada {boxes} metin kutusu ya da şekil var",
        "Metin kutusunun içindeki yazı gövde metninden ayrı tutulur ve çoğu sistemde okunmaz. "
        "İçeriği normal paragrafa taşıyın.",
    )


# --- İçerik kuralları -----------------------------------------------------------------------------


def rule_summary(subject: Subject) -> Finding | None:
    if subject.model.basics.summary.strip() or "summary" in subject.found_sections:
        return None
    return Finding(
        "ATS-020",
        LEVEL_WARN,
        "Özet bölümü yok",
        "Üç dört cümlelik bir özet, ilanın aradığı ana becerileri CV'nin başında geçirmenin "
        "en kolay yoludur.",
        section="summary",
    )


def rule_numbers(subject: Subject) -> Finding | None:
    bullets = bullets_of(subject.model)
    plain = without_numbers(bullets)
    if len(bullets) < 2 or len(plain) * 2 <= len(bullets):
        return None
    return Finding(
        "ATS-021",
        LEVEL_INFO,
        f"{len(bullets)} maddenin {len(plain)} tanesinde sayı yok",
        "Sonucu sayıyla anlatan maddeler daha inandırıcıdır (kaç kişi, ne kadar süre, yüzde kaç). "
        f"Gerçek bir rakam bildiğiniz maddeleri güncelleyin. Örnek: {_sample(plain, 2)}",
        section="work",
    )


def rule_long_bullets(subject: Subject) -> Finding | None:
    long = [bullet for bullet in bullets_of(subject.model) if len(bullet) > MAX_BULLET_CHARS]
    if not long:
        return None
    return Finding(
        "ATS-022",
        LEVEL_WARN,
        f"{len(long)} madde çok uzun",
        f"{MAX_BULLET_CHARS} karakteri aşan maddeler okunmadan geçilir; ikiye bölün. "
        f"Örnek: {_sample(long, 2)}",
        section="work",
    )


def _work_spans(model: ResumeData) -> list[tuple[str, str, str]]:
    """(başlangıç, bitiş, etiket); başlangıcı olmayan kayıtlar hesaba girmez."""
    spans = []
    for item in model.work:
        if item.startDate:
            label = " · ".join(part for part in (item.position, item.name) if part) or "Deneyim"
            spans.append((item.startDate, item.endDate or "9999-12", label))
    return spans


def rule_gaps(subject: Subject) -> Finding | None:
    spans = sorted(_work_spans(subject.model))
    gaps: list[str] = []
    latest_end = ""
    for start, end, label in spans:
        if latest_end and latest_end != "9999-12":
            months = dates.months_between(latest_end, start)
            if months is not None and months > GAP_MONTHS:
                gaps.append(f"{label} öncesinde {months} ay")
        latest_end = max(latest_end, end)
    if not gaps:
        return None
    return Finding(
        "ATS-023",
        LEVEL_INFO,
        f"Deneyimler arasında {len(gaps)} boşluk var",
        f"{GAP_MONTHS} aydan uzun boşluklar sorulur: {'; '.join(gaps[:_SAMPLE])}. Eğitim, serbest "
        "çalışma ya da bakım dönemi gibi bir açıklamanız varsa CV'de bir satırla belirtin.",
        section="work",
    )


def rule_acronyms(subject: Subject) -> Finding | None:
    text = subject.text
    folded = fold(text)
    found: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped == stripped.upper():
            continue  # tümü büyük harfli satır başlıktır
        for match in _ACRONYM_RE.finditer(stripped):
            token = match.group()
            if token in _COMMON_ACRONYMS or token in found or skill_dictionary.canonical(token):
                continue
            needle = fold(token)
            # Açılımı yanında verilmişse («Toplam Kalite Yönetimi (TKY)» ya da «TKY (Toplam…)») sorun yok.
            if f"({needle})" in folded or f"{needle} (" in folded:
                continue
            found.append(token)
    if len(found) < 2:
        return None
    return Finding(
        "ATS-024",
        LEVEL_INFO,
        f"Açılımı verilmemiş {len(found)} kısaltma var",
        f"{', '.join(found[:8])}. İlan açık adı kullanıyorsa kısaltma eşleşmez; ilk geçtiği yerde "
        "açılımıyla birlikte yazın.",
    )


def rule_empty_entries(subject: Subject) -> Finding | None:
    empty = [
        " · ".join(part for part in (item.position, item.name) if part) or "Adsız deneyim"
        for item in subject.model.work
        if not item.highlights and not item.summary.strip()
    ]
    if not empty:
        return None
    return Finding(
        "ATS-025",
        LEVEL_WARN,
        f"{len(empty)} deneyimde ne yaptığınız yazmıyor",
        f"Yalnız unvan ve kurum, ilanın aradığı becerileri taşımaz: {_sample(empty)}. Her deneyime en az "
        "iki madde ekleyin.",
        section="work",
    )


def rule_order(subject: Subject) -> Finding | None:
    starts = [item.startDate for item in subject.model.work if item.startDate]
    if len(starts) < 2 or starts == sorted(starts, reverse=True):
        return None
    return Finding(
        "ATS-026",
        LEVEL_WARN,
        "Deneyimler yeniden eskiye sıralı değil",
        "Sistemler ve okuyan kişi ilk sıradaki deneyimi güncel işiniz sayar. En yeni deneyimi en üste alın.",
        section="work",
    )


PARSE_RULES: tuple[tuple[str, str, Rule], ...] = (
    ("ATS-001", "Metin çıkarılabiliyor", rule_text),
    ("ATS-002", "Tek sütunlu düzen", rule_columns),
    ("ATS-003", "Tablo yok", rule_tables),
    ("ATS-004", "Üstbilgi ve altbilgi boş", rule_header_footer),
    ("ATS-005", "Görsel ya da simge yok", rule_images),
    ("ATS-006", "İletişim bilgileri tam", rule_contact),
    ("ATS-007", "Bölüm başlıkları standart", rule_headings),
    ("ATS-008", "Tarih biçimi tutarlı", rule_date_formats),
    ("ATS-009", "Uzunluk uygun", rule_length),
    ("ATS-010", "Dosya türü ve boyutu uygun", rule_file),
    ("ATS-011", "Özel karakter sorunu yok", rule_characters),
    ("ATS-012", "Metin kutusu yok", rule_text_boxes),
)

CONTENT_RULES: tuple[tuple[str, str, Rule], ...] = (
    ("ATS-020", "Özet var", rule_summary),
    ("ATS-021", "Maddelerde sayısal sonuç var", rule_numbers),
    ("ATS-022", "Madde uzunlukları uygun", rule_long_bullets),
    ("ATS-023", "Deneyimler arasında uzun boşluk yok", rule_gaps),
    ("ATS-024", "Kısaltmalar açıklanmış", rule_acronyms),
    ("ATS-025", "Her deneyimde açıklama var", rule_empty_entries),
    ("ATS-026", "Deneyimler yeniden eskiye sıralı", rule_order),
)

_LEVEL_ORDER = {LEVEL_ERROR: 0, LEVEL_WARN: 1, LEVEL_INFO: 2, LEVEL_OK: 3}


def _run(rules: tuple[tuple[str, str, Rule], ...], subject: Subject) -> list[Finding]:
    findings = [rule(subject) or Finding(ref, LEVEL_OK, ok_message) for ref, ok_message, rule in rules]
    # Sorunlar önce, geçen denetimler sonda; aynı düzeyde kural numarası sırası korunur.
    return sorted(findings, key=lambda finding: (_LEVEL_ORDER.get(finding.level, 9), finding.ref))


def lint_parseability(subject: Subject) -> list[Finding]:
    """Dosyanın otomatik okunabilirliği. Metin yoksa öteki kurallar anlamsızdır; yalnız ATS-001 döner."""
    first = rule_text(subject)
    if first is not None:
        return [first]
    return _run(PARSE_RULES, subject)


def lint_content(subject: Subject) -> list[Finding]:
    """İçerik denetimi. Okunabilir metin yoksa boş döner."""
    if len(subject.text.strip()) < parser.MIN_TEXT_CHARS:
        return []
    return _run(CONTENT_RULES, subject)


def issue_count(findings: list[dict[str, Any]] | list[Finding]) -> dict[str, int]:
    """Düzeye göre bulgu sayısı (`ok` dahil)."""
    counts = {LEVEL_ERROR: 0, LEVEL_WARN: 0, LEVEL_INFO: 0, LEVEL_OK: 0}
    for finding in findings:
        level = finding.level if isinstance(finding, Finding) else str(finding.get("level"))
        if level in counts:
            counts[level] += 1
    return counts

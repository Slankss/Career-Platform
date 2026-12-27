"""Düz CV metnini sezgisel olarak şemaya ayrıştırır (Türkçe ve İngilizce başlıklar).

Sonuç bir öneridir: kullanıcı inceleme ekranında görür, CV olarak kaydettikten sonra düzenler.
Emin olunamayan her tahmin için uyarı üretilir; hiçbir şey sessizce uydurulmaz.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from app.core import skills
from app.core.text import fold
from app.modules.cv import dates, schema
from app.modules.cv.extract import EMAIL_RE, PHONE_RE

MIN_TEXT_CHARS = 80
_MAX_HEADING_CHARS = 40
_MAX_HEAD_LINE = 90

_HEADING_WORDS: dict[str, tuple[str, ...]] = {
    "summary": (
        "özet",
        "hakkımda",
        "profil",
        "kişisel özet",
        "kariyer özeti",
        "kariyer hedefi",
        "profesyonel özet",
        "ön yazı",
        "summary",
        "professional summary",
        "profile",
        "about",
        "about me",
        "objective",
        "career objective",
    ),
    "work": (
        "deneyim",
        "deneyimler",
        "iş deneyimi",
        "iş deneyimleri",
        "iş tecrübesi",
        "çalışma deneyimi",
        "profesyonel deneyim",
        "mesleki deneyim",
        "tecrübe",
        "experience",
        "work experience",
        "professional experience",
        "employment",
        "employment history",
        "work history",
    ),
    "education": (
        "eğitim",
        "eğitim bilgileri",
        "öğrenim",
        "öğrenim bilgileri",
        "education",
        "academic background",
    ),
    "skills": (
        "beceriler",
        "yetenekler",
        "yetkinlikler",
        "teknik beceriler",
        "teknik yetkinlikler",
        "temel yetkinlikler",
        "uzmanlık alanları",
        "bilgisayar bilgisi",
        "skills",
        "technical skills",
        "core competencies",
        "key skills",
        "competencies",
    ),
    "certificates": (
        "sertifikalar",
        "sertifika",
        "sertifikalar ve belgeler",
        "belgeler",
        "kurslar ve sertifikalar",
        "kurslar",
        "certificates",
        "certifications",
        "licenses",
        "licenses and certifications",
        "courses",
        "training",
    ),
    "projects": ("projeler", "proje deneyimi", "projects", "selected projects"),
    "publications": ("yayınlar", "makaleler", "publications", "papers"),
    "languages": ("diller", "yabancı dil", "yabancı diller", "dil bilgisi", "languages"),
    "volunteer": (
        "gönüllülük",
        "gönüllü çalışmalar",
        "sosyal sorumluluk",
        "volunteer",
        "volunteering",
        "volunteer experience",
    ),
    "awards": ("ödüller", "başarılar", "ödüller ve başarılar", "awards", "honors", "achievements"),
    "references": ("referanslar", "references"),
}
HEADING_INDEX: dict[str, str] = {fold(word): key for key, words in _HEADING_WORDS.items() for word in words}
#: Kayıtlarında büyük harfli kurum adı satırları sık görülen bölümler; bunlarda bilinmeyen başlık aranmaz.
_ENTRY_SECTIONS = frozenset({"work", "education", "volunteer", "projects"})

_BULLET_RE = re.compile(r"^\s*(?:[•·▪■●○◦‣⁃∙*»›✓✔➢➤►▶]|[-–—](?=\s)|\d{1,2}[.)](?=\s))\s*")
_URL_RE = re.compile(
    r"(?:https?://|www\.)[^\s<>()]+|(?:linkedin\.com|github\.com|gitlab\.com)/[^\s<>()]+", re.I
)
_NETWORKS: dict[str, str] = {
    "linkedin.com": "LinkedIn",
    "github.com": "GitHub",
    "gitlab.com": "GitLab",
    "behance.net": "Behance",
    "medium.com": "Medium",
    "orcid.org": "ORCID",
    "scholar.google": "Google Scholar",
}
_SPLIT_RE = re.compile(r"\s+[—–|@]\s+|\s+-\s+|\s*\|\s*|\s+at\s+|,\s+")
_LIST_SPLIT_RE = re.compile(r"\s*[,;•·|]\s*|\s{3,}")
_ORG_RE = re.compile(
    r"a\.?\s?ş\.?|ltd|şti|inc\b|gmbh|llc|holding|bankası|bank\b|üniversite|university|hastane|hospital|"
    r"belediye|bakanlığı|vakfı|derneği|kurumu|okulu|koleji|school|college",
    re.IGNORECASE,
)
_SCHOOL_RE = re.compile(
    r"üniversite|university|lise|okul|kolej|college|institute|enstitü|akademi|academy|school|fakülte",
    re.IGNORECASE,
)
_DEGREES: tuple[tuple[str, str], ...] = (
    ("yüksek lisans", "Yüksek lisans"),
    ("ön lisans", "Ön lisans"),
    ("önlisans", "Ön lisans"),
    ("doktora", "Doktora"),
    ("lisans", "Lisans"),
    ("master", "Master"),
    ("bachelor", "Bachelor"),
    ("ph.d", "PhD"),
    ("phd", "PhD"),
    ("mba", "MBA"),
    ("m.sc", "MSc"),
    ("msc", "MSc"),
    ("b.sc", "BSc"),
    ("bsc", "BSc"),
    ("lise", "Lise"),
)
_TURKISH_LETTERS = frozenset("çğıöşüÇĞİÖŞÜ")
_GARBLED_MARKERS = ("\ufffd", "(cid:")


@dataclass(slots=True)
class ParseResult:
    data: dict[str, Any]
    warnings: list[dict[str, str]] = field(default_factory=list)
    language: str = "tr"
    #: Tanınan standart bölüm anahtarları ve tanınmayan başlık adayları (ATS denetimi kullanır).
    found_sections: list[str] = field(default_factory=list)
    unknown_headings: list[str] = field(default_factory=list)


@dataclass(slots=True)
class _Block:
    head: list[str] = field(default_factory=list)
    start: str = ""
    end: str = ""
    body: list[str] = field(default_factory=list)
    bullets: list[str] = field(default_factory=list)
    needs_head: int = 0


@dataclass(slots=True)
class _RawSection:
    key: str | None
    title: str
    lines: list[str] = field(default_factory=list)


def warn(warnings: list[dict[str, str]], code: str, message: str, level: str = "warn") -> None:
    warnings.append({"code": code, "level": level, "message": message})


def heading_key(line: str) -> str | None:
    """Satır bilinen bir bölüm başlığıysa bölüm anahtarı."""
    if not line or len(line) > _MAX_HEADING_CHARS:
        return None
    cleaned = re.sub(r"[^\w\s&]", " ", fold(line), flags=re.UNICODE)
    cleaned = re.sub(r"\s+", " ", cleaned.replace("&", " ve ")).strip()
    return HEADING_INDEX.get(cleaned) or HEADING_INDEX.get(cleaned.replace(" and ", " ve "))


def _looks_like_heading(line: str, previous_blank: bool) -> bool:
    """Tanınmayan başlık adayı: kısa, rakamsız ve ya büyük harfli ya da iki noktayla biten satır."""
    text = line.rstrip(":").strip()
    if not text or len(text) > 35 or len(text.split()) > 4 or any(ch.isdigit() for ch in text):
        return False
    if re.search(r"[@,.;/()]", text):
        return False
    letters = [ch for ch in text if ch.isalpha()]
    if len(letters) < 3:
        return False
    return line.endswith(":") or (previous_blank and all(ch.isupper() for ch in letters))


def is_bullet(line: str) -> bool:
    return bool(_BULLET_RE.match(line))


def strip_bullet(line: str) -> str:
    return _BULLET_RE.sub("", line, count=1).strip()


def bullet_lines(text: str) -> list[str]:
    """Metindeki madde işaretli satırlar (işaretsiz olarak)."""
    return [strip_bullet(line) for line in text.splitlines() if is_bullet(line) and strip_bullet(line)]


def _split_sections(lines: list[str]) -> tuple[list[str], list[_RawSection], list[str]]:
    header: list[str] = []
    found: list[_RawSection] = []
    unknown: list[str] = []
    current: _RawSection | None = None
    previous_blank = True
    for line in lines:
        key = heading_key(line)
        if key is not None:
            current = _RawSection(key, line.rstrip(":").strip())
            found.append(current)
        elif (
            current is not None
            and current.key not in _ENTRY_SECTIONS
            and _looks_like_heading(line, previous_blank)
        ):
            current = _RawSection(None, line.rstrip(":").strip())
            found.append(current)
            unknown.append(current.title)
        elif current is None:
            header.append(line)
        else:
            current.lines.append(line)
        previous_blank = not line
    return header, found, unknown


def _is_short_head(line: str) -> bool:
    if len(line) > _MAX_HEAD_LINE or line.endswith(";"):
        return False
    # "Ltd. Şti." ya da "A.Ş." gibi kısaltmayla biten kurum adı cümle değildir.
    return not line.endswith(".") or len(line.split()[-1]) <= 5


def _starts_lower(line: str) -> bool:
    return bool(line) and line[0].isalpha() and line[0].islower()


def _without_span(line: str, span: tuple[int, int]) -> str:
    rest = f"{line[: span[0]]} {line[span[1] :]}"
    return re.sub(r"\s+", " ", rest).strip(" |,;:-–—()[]·•")


def _dated_blocks(lines: list[str]) -> list[_Block]:
    """Tarih aralığı içeren satırları kayıt başlangıcı sayarak bölümü kayıtlara böler."""
    blocks: list[_Block] = []
    current: _Block | None = None
    pending: list[str] = []
    for line in filter(None, lines):
        found = dates.find_range(line)
        if found is not None:
            rest = _without_span(line, found.span)
            if current is None:
                head, pending = pending[-3:], []
            else:
                keep = len(pending)
                while keep > 0 and len(pending) - keep < 2 and _is_short_head(pending[keep - 1]):
                    keep -= 1
                current.body.extend(pending[:keep])
                head, pending = pending[keep:], []
            if rest:
                head = [*head, rest]
            current = _Block(head=head, start=found.start, end=found.end, needs_head=0 if head else 2)
            blocks.append(current)
        elif is_bullet(line):
            if current is None:
                current = _Block(head=pending[-2:])
                blocks.append(current)
            else:
                current.body.extend(pending)
            pending = []
            current.needs_head = 0
            current.bullets.append(strip_bullet(line))
        elif current is not None and current.needs_head and _is_short_head(line):
            current.head.append(line)
            current.needs_head -= 1
        elif current is not None and current.bullets and not pending and _starts_lower(line):
            # PDF'ten gelen metinde uzun madde alt satıra kırılır; küçük harfle başlayan satır devamıdır.
            current.bullets[-1] = f"{current.bullets[-1]} {line}"
        else:
            pending.append(line)
    if current is not None:
        current.body.extend(pending)
    elif pending:
        blocks.append(_Block(head=pending[:2], body=pending[2:]))
    return blocks


def _undated_blocks(lines: list[str]) -> list[_Block]:
    """Tarihe dayanmayan bölümler: madde olmayan her kısa satır yeni kayıttır."""
    blocks: list[_Block] = []
    current: _Block | None = None
    for line in filter(None, lines):
        if is_bullet(line):
            text = strip_bullet(line)
            if current is None or (not current.head and not current.bullets):
                current = _Block()
                blocks.append(current)
            current.bullets.append(text)
            continue
        found = dates.find_range(line)
        single = None if found else next(iter(dates.find_dates(line)), None)
        span = found.span if found else ((single.start, single.end) if single else None)
        text = _without_span(line, span) if span else line
        if not text and current is not None:
            current.start = found.start if found else (single.value if single else "")
            current.end = found.end if found else ""
            continue
        continues = current is not None and (
            _starts_lower(text) or (not current.bullets and not current.body and not _is_short_head(text))
        )
        if continues and current is not None:
            if current.bullets:
                current.bullets[-1] = f"{current.bullets[-1]} {text}"
            else:
                current.body.append(text)
            continue
        current = _Block(head=[text] if text else [])
        if found:
            current.start, current.end = found.start, found.end
        elif single:
            current.start = single.value
        blocks.append(current)
    return blocks


def _head_parts(block: _Block) -> list[str]:
    parts: list[str] = []
    for line in block.head:
        parts.extend(part.strip() for part in _SPLIT_RE.split(line) if part and part.strip())
    return parts


def _work_items(lines: list[str]) -> list[dict[str, Any]]:
    items = []
    for block in _dated_blocks(lines):
        parts = _head_parts(block)
        position = parts[0] if parts else ""
        name = parts[1] if len(parts) > 1 else ""
        if position and name and _ORG_RE.search(position) and not _ORG_RE.search(name):
            position, name = name, position
        items.append(
            {
                "position": position,
                "name": name,
                "location": parts[2] if len(parts) > 2 else "",
                "startDate": block.start,
                "endDate": block.end,
                "summary": "\n".join(block.body),
                "highlights": block.bullets,
            }
        )
    return [item for item in items if item["position"] or item["name"] or item["highlights"]]


def _volunteer_items(lines: list[str]) -> list[dict[str, Any]]:
    return [
        {
            "position": item["position"],
            "organization": item["name"],
            "startDate": item["startDate"],
            "endDate": item["endDate"],
            "summary": item["summary"],
            "highlights": item["highlights"],
        }
        for item in _work_items(lines)
    ]


def _degree(text: str) -> str:
    folded = fold(text)
    return next((label for needle, label in _DEGREES if fold(needle) in folded), "")


def _education_items(lines: list[str]) -> list[dict[str, Any]]:
    items = []
    for block in _dated_blocks(lines):
        parts = _head_parts(block)
        institution = next((part for part in parts if _SCHOOL_RE.search(part)), parts[0] if parts else "")
        others = [part for part in parts if part != institution]
        degree = _degree(" ".join(parts))
        area = next((part for part in others if fold(part) != fold(degree)), "")
        if degree and area:
            area = re.sub(rf"\(?\b{re.escape(degree)}\b\)?", "", area, flags=re.IGNORECASE).strip(" ,-–()")
        items.append(
            {
                "institution": institution,
                "studyType": degree,
                "area": area,
                "startDate": block.start,
                "endDate": block.end,
                "courses": block.bullets,
            }
        )
    return [item for item in items if item["institution"] or item["area"]]


def _skill_groups(lines: list[str], language: str) -> list[dict[str, Any]]:
    groups: list[dict[str, Any]] = []
    loose: list[str] = []
    for line in filter(None, (strip_bullet(line) if is_bullet(line) else line for line in lines)):
        name, colon, rest = line.partition(":")
        if colon and rest.strip() and len(name) <= _MAX_HEADING_CHARS:
            keywords = [part.strip() for part in _LIST_SPLIT_RE.split(rest) if part.strip()]
            groups.append({"name": name.strip(), "keywords": keywords})
        else:
            loose.extend(part.strip() for part in _LIST_SPLIT_RE.split(line) if part.strip())
    loose = [item for item in dict.fromkeys(loose) if len(item) <= 60]
    if loose:
        groups.insert(0, {"name": "Skills" if language == "en" else "Beceriler", "keywords": loose})
    return groups


def _certificate_items(lines: list[str]) -> list[dict[str, Any]]:
    items = []
    for block in _undated_blocks(lines):
        for text in [*block.head, *block.bullets]:
            single = next(iter(dates.find_dates(text)), None)
            date = block.start or (single.value if single else "")
            clean = _without_span(text, (single.start, single.end)) if single else text
            parts = [part.strip() for part in _SPLIT_RE.split(clean) if part.strip()]
            if parts:
                items.append({"name": parts[0], "issuer": parts[1] if len(parts) > 1 else "", "date": date})
    return items


def _language_items(lines: list[str]) -> list[dict[str, Any]]:
    items = []
    for line in filter(None, (strip_bullet(line) if is_bullet(line) else line for line in lines)):
        for token in re.split(r"\s*[,;•|]\s*", line):
            match = re.match(r"^(.+?)\s*(?:[(:]|\s[-–—]\s)\s*(.+?)\)?$", token.strip())
            if match:
                items.append({"language": match.group(1).strip(), "fluency": match.group(2).strip()})
            elif token.strip():
                items.append({"language": token.strip(), "fluency": ""})
    return [item for item in items if len(item["language"]) <= 40]


def _generic_items(lines: list[str]) -> list[_Block]:
    return [block for block in _undated_blocks(lines) if block.head or block.bullets]


def _first(block: _Block) -> str:
    return block.head[0] if block.head else (block.bullets[0] if block.bullets else "")


def _project_items(lines: list[str]) -> list[dict[str, Any]]:
    return [
        {
            "name": _first(block),
            "description": "\n".join(block.body),
            "highlights": block.bullets if block.head else block.bullets[1:],
            "startDate": block.start,
            "endDate": block.end,
        }
        for block in _generic_items(lines)
    ]


def _flat_entries(lines: list[str]) -> list[tuple[str, str, str]]:
    """(başlık, tarih, açıklama) üçlüleri: madde ya da satır başına bir kayıt."""
    entries = []
    for block in _generic_items(lines):
        titles = block.head or block.bullets[:1]
        extra = block.bullets if block.head else block.bullets[1:]
        entries.append((titles[0], block.start, "\n".join([*block.body, *extra])))
    return entries


def _publication_items(lines: list[str]) -> list[dict[str, Any]]:
    return [
        {"name": title, "releaseDate": date, "summary": text} for title, date, text in _flat_entries(lines)
    ]


def _award_items(lines: list[str]) -> list[dict[str, Any]]:
    return [{"title": title, "date": date, "summary": text} for title, date, text in _flat_entries(lines)]


def _reference_items(lines: list[str]) -> list[dict[str, Any]]:
    return [{"name": title, "reference": text} for title, _date, text in _flat_entries(lines)]


def _custom_items(lines: list[str]) -> list[dict[str, Any]]:
    return [
        {
            "title": _first(block),
            "date": block.start,
            "summary": "\n".join(block.body),
            "highlights": block.bullets if block.head else block.bullets[1:],
        }
        for block in _generic_items(lines)
    ]


_SECTION_PARSERS = {
    "work": _work_items,
    "volunteer": _volunteer_items,
    "education": _education_items,
    "certificates": _certificate_items,
    "languages": _language_items,
    "projects": _project_items,
    "publications": _publication_items,
    "awards": _award_items,
    "references": _reference_items,
}


def _looks_like_name(line: str) -> bool:
    words = line.split()
    if not 2 <= len(words) <= 5 or len(line) > 60:
        return False
    if any(ch.isdigit() for ch in line) or re.search(r"[@:/|,]", line):
        return False
    return all(word[0].isalpha() and word[0].isupper() for word in words) and heading_key(line) is None


def _profiles(text: str) -> tuple[list[dict[str, str]], str]:
    profiles: list[dict[str, str]] = []
    website = ""
    for raw in dict.fromkeys(match.group(0).rstrip(".,;") for match in _URL_RE.finditer(text)):
        url = raw if raw.lower().startswith("http") else f"https://{raw}"
        network = next((label for needle, label in _NETWORKS.items() if needle in url.lower()), "")
        if network:
            username = url.rstrip("/").rsplit("/", 1)[-1]
            profiles.append({"network": network, "username": username, "url": url})
        elif not website:
            website = url
    return profiles[:12], website


def _basics(header: list[str], text: str) -> dict[str, Any]:
    email = EMAIL_RE.search(text)
    phone = PHONE_RE.search(text)
    profiles, website = _profiles(text)
    candidates = [line for line in header if line]
    name_index = next((i for i, line in enumerate(candidates[:6]) if _looks_like_name(line)), None)
    name = candidates[name_index] if name_index is not None else ""
    label = ""
    if name_index is not None and name_index + 1 < len(candidates):
        following = candidates[name_index + 1]
        if len(following) <= 80 and not re.search(r"[@\d]|https?:|www\.", following):
            label = following
    return {
        "name": name,
        "label": label,
        "email": email.group(0) if email else "",
        "phone": re.sub(r"\s+", " ", phone.group(0)).strip() if phone else "",
        "url": website,
        "profiles": profiles,
    }


def detect_language(text: str, found: list[_RawSection]) -> str:
    turkish_headings = sum(1 for section in found if _TURKISH_LETTERS.intersection(section.title))
    turkish_letters = sum(1 for ch in text[:6000] if ch in _TURKISH_LETTERS)
    return "tr" if turkish_headings or turkish_letters >= 5 else "en"


def _content_warnings(result: ParseResult, basics: dict[str, Any], text: str) -> None:
    warnings = result.warnings
    if any(marker in text for marker in _GARBLED_MARKERS):
        warn(
            warnings,
            "garbled",
            "Bazı karakterler okunamadı; dosyanın yazı tipi metni bozuk veriyor olabilir.",
        )
    if not basics["name"]:
        warn(warnings, "no_name", "Ad soyad bulunamadı; kişisel bilgileri elle doldurun.")
    if not basics["email"]:
        warn(warnings, "no_email", "E-posta adresi bulunamadı.")
    if not basics["phone"]:
        warn(warnings, "no_phone", "Telefon numarası bulunamadı.", "info")
    if not result.found_sections:
        warn(
            warnings,
            "no_sections",
            "Bölüm başlıkları tanınamadı; metin bölümlere ayrılamadı. İçeriği düzenleyicide elle ekleyin.",
        )
    if result.unknown_headings:
        names = ", ".join(result.unknown_headings[:6])
        warn(warnings, "unknown_headings", f"Tanınmayan başlıklar özel bölüm olarak alındı: {names}.", "info")
    if result.data.get("work"):
        warn(
            warnings,
            "check_work",
            "Deneyimlerde unvan ve kurum sırası tahmin edildi; kaydetmeden önce gözden geçirin.",
            "info",
        )


def _apply_section(data: dict[str, Any], section: _RawSection, language: str, custom_count: int) -> None:
    if section.key == "summary":
        summary = "\n".join(line for line in section.lines if line)
        data["basics"]["summary"] = "\n".join(
            part for part in (data["basics"].get("summary"), summary) if part
        )
    elif section.key == "skills":
        data.setdefault("skills", []).extend(_skill_groups(section.lines, language))
    elif section.key is None:
        items = _custom_items(section.lines)
        if items and custom_count < schema.MAX_CUSTOM_SECTIONS:
            data.setdefault("custom", []).append(
                {"id": f"x{custom_count + 1}", "title": section.title, "items": items}
            )
    else:
        data.setdefault(section.key, []).extend(_SECTION_PARSERS[section.key](section.lines))


def parse_resume_text(text: str) -> ParseResult:
    """Metni şemaya ayrıştırır; sonuç `schema.load` ile doğrulanmış sözlüktür."""
    text = text or ""
    result = ParseResult(data=schema.dump(schema.ResumeData()))
    if len(text.strip()) < MIN_TEXT_CHARS:
        warn(
            result.warnings,
            "no_text",
            "Dosyadan metin çıkarılamadı. Taranmış bir görüntü olabilir; "
            "metin içeren bir PDF ya da DOCX yükleyin.",
            "error",
        )
        return result
    lines = [line.strip() for line in text.splitlines()]
    header, found, unknown = _split_sections(lines)
    result.language = detect_language(text, found)
    result.found_sections = list(dict.fromkeys(section.key for section in found if section.key))
    result.unknown_headings = unknown

    basics = _basics(header if found else lines[:8], text)
    data: dict[str, Any] = {"basics": dict(basics)}
    for section in found:
        _apply_section(data, section, result.language, len(data.get("custom", [])))
    if not data.get("skills"):
        names = skills.skill_names(text)
        if names:
            label = "Skills" if result.language == "en" else "Beceriler"
            data["skills"] = [{"name": label, "keywords": names[:40]}]
            warn(
                result.warnings,
                "skills_from_text",
                f"Beceri bölümü bulunamadı; metinde geçen {len(names[:40])} beceri listelendi.",
                "info",
            )
    data["meta"] = {"language": result.language}
    # `load` sınırı aşan listeyi tümüyle atar; `repair` ilk kayıtları korur.
    model, problem = schema.repair(data)
    result.data = schema.dump(model)
    if problem:
        warn(
            result.warnings,
            "truncated",
            f"Bazı değerler sınıra sığmadığı için kısaltıldı ya da alınmadı: {problem} "
            "Eksik kalanları düzenleyicide ekleyin.",
        )
    _content_warnings(result, basics, text)
    return result

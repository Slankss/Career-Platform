"""CV verisinden çıktıya hazır belge modeli.

PDF (Typst), DOCX, düz metin ve HTML önizleme aynı `Document` nesnesinden üretilir; böylece bölüm sırası,
gizlenen bölümler, CV dilindeki başlıklar ve tarih biçimi tek yerde hesaplanır.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

from app.modules.cv import schema, sections
from app.modules.cv.schema import ResumeData

SAFE_URL_PREFIXES = ("https://", "http://", "mailto:")


@dataclass(slots=True)
class Contact:
    text: str
    url: str = ""


@dataclass(slots=True)
class Entry:
    title: str = ""
    subtitle: str = ""
    date: str = ""
    location: str = ""
    url: str = ""
    summary: str = ""
    bullets: list[str] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)

    @property
    def is_empty(self) -> bool:
        return not (self.title or self.subtitle or self.summary or self.bullets or self.tags)


@dataclass(slots=True)
class Row:
    label: str
    value: str = ""


@dataclass(slots=True)
class Section:
    key: str
    title: str
    paragraphs: list[str] = field(default_factory=list)
    entries: list[Entry] = field(default_factory=list)
    rows: list[Row] = field(default_factory=list)

    @property
    def is_empty(self) -> bool:
        return not (self.paragraphs or self.entries or self.rows)


@dataclass(slots=True)
class Document:
    language: str
    name: str = ""
    label: str = ""
    contacts: list[Contact] = field(default_factory=list)
    sections: list[Section] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def safe_url(value: str) -> str:
    """Yalnız http(s) ve mailto bağlantıları tıklanabilir olur; diğerleri düz metin kalır."""
    value = (value or "").strip()
    return value if value.lower().startswith(SAFE_URL_PREFIXES) else ""


def _join(parts: list[str], separator: str = ", ") -> str:
    return separator.join(part for part in parts if part)


def _contacts(model: ResumeData) -> list[Contact]:
    basics = model.basics
    location = _join([basics.location.region, basics.location.city, basics.location.countryCode])
    contacts = [
        Contact(basics.email, safe_url(f"mailto:{basics.email}") if "@" in basics.email else ""),
        Contact(basics.phone),
        Contact(location),
        Contact(basics.url, safe_url(basics.url)),
    ]
    for profile in basics.profiles:
        text = profile.url or _join([profile.network, profile.username], ": ")
        contacts.append(Contact(text, safe_url(profile.url)))
    return [contact for contact in contacts if contact.text]


def _dated(start: str, end: str, language: str) -> str:
    return sections.format_range(start, end, language)


def _work(model: ResumeData, language: str) -> list[Entry]:
    return [
        Entry(
            title=item.position,
            subtitle=item.name,
            date=_dated(item.startDate, item.endDate, language),
            location=item.location,
            url=safe_url(item.url),
            summary=item.summary,
            bullets=list(item.highlights),
        )
        for item in model.work
    ]


def _volunteer(model: ResumeData, language: str) -> list[Entry]:
    return [
        Entry(
            title=item.position,
            subtitle=item.organization,
            date=_dated(item.startDate, item.endDate, language),
            url=safe_url(item.url),
            summary=item.summary,
            bullets=list(item.highlights),
        )
        for item in model.volunteer
    ]


def _education(model: ResumeData, language: str) -> list[Entry]:
    entries = []
    for item in model.education:
        score = f"{sections.word('score', language)}: {item.score}" if item.score else ""
        courses = f"{sections.word('courses', language)}: {', '.join(item.courses)}" if item.courses else ""
        entries.append(
            Entry(
                title=_join([item.studyType, item.area]),
                subtitle=item.institution,
                date=_dated(item.startDate, item.endDate, language),
                url=safe_url(item.url),
                summary=_join([score, courses], "\n"),
            )
        )
    return entries


def _certificates(model: ResumeData, language: str) -> list[Entry]:
    entries = []
    for item in model.certificates:
        expires = sections.format_date(item.expires, language)
        details = [
            f"{sections.word('expires', language)}: {expires}" if expires else "",
            f"{sections.word('credential', language)}: {item.credentialId}" if item.credentialId else "",
        ]
        entries.append(
            Entry(
                title=item.name,
                subtitle=item.issuer,
                date=sections.format_date(item.date, language),
                url=safe_url(item.url),
                summary=_join(details, " · "),
            )
        )
    return entries


def _projects(model: ResumeData, language: str) -> list[Entry]:
    return [
        Entry(
            title=item.name,
            subtitle=_join([_join(list(item.roles)), item.entity, item.type], " · "),
            date=sections.format_range(item.startDate, item.endDate, language, open_ended=False),
            url=safe_url(item.url),
            summary=item.description,
            bullets=list(item.highlights),
            tags=list(item.keywords),
        )
        for item in model.projects
    ]


def _publications(model: ResumeData, language: str) -> list[Entry]:
    return [
        Entry(
            title=item.name,
            subtitle=item.publisher,
            date=sections.format_date(item.releaseDate, language),
            url=safe_url(item.url),
            summary=item.summary,
        )
        for item in model.publications
    ]


def _awards(model: ResumeData, language: str) -> list[Entry]:
    return [
        Entry(
            title=item.title,
            subtitle=item.awarder,
            date=sections.format_date(item.date, language),
            summary=item.summary,
        )
        for item in model.awards
    ]


def _references(model: ResumeData, language: str) -> list[Entry]:
    return [Entry(title=item.name, summary=item.reference) for item in model.references]


_ENTRY_BUILDERS = {
    "work": _work,
    "volunteer": _volunteer,
    "education": _education,
    "certificates": _certificates,
    "projects": _projects,
    "publications": _publications,
    "awards": _awards,
    "references": _references,
}


def _section(model: ResumeData, key: str, language: str) -> Section | None:
    if sections.is_custom(key):
        custom = model.custom_section(sections.custom_id(key))
        if custom is None:
            return None
        entries = [
            Entry(
                title=item.title,
                subtitle=item.subtitle,
                date=item.date,
                summary=item.summary,
                bullets=list(item.highlights),
            )
            for item in custom.items
        ]
        return Section(key, custom.title, entries=[entry for entry in entries if not entry.is_empty])
    title = sections.heading(key, language)
    if key == "summary":
        return Section(key, title, paragraphs=[model.basics.summary] if model.basics.summary else [])
    if key == "skills":
        rows = [
            Row(
                _join([group.name, f"({group.level})" if group.level else ""], " "), ", ".join(group.keywords)
            )
            for group in model.skills
            if group.name or group.keywords
        ]
        return Section(key, title, rows=rows)
    if key == "languages":
        rows = [Row(item.language, item.fluency) for item in model.languages if item.language]
        return Section(key, title, rows=rows)
    builder = _ENTRY_BUILDERS.get(key)
    if builder is None:
        return None
    return Section(key, title, entries=[entry for entry in builder(model, language) if not entry.is_empty])


def build_document(
    data: dict[str, Any] | ResumeData,
    *,
    language: str | None = None,
    default_order: tuple[str, ...] = schema.SECTION_KEYS,
    include_hidden: bool = False,
) -> Document:
    """Görünür ve dolu bölümleri CV'nin sırasıyla içeren belge."""
    model = data if isinstance(data, ResumeData) else schema.load(data)
    lang = sections.normalize_language(language or model.meta.language)
    document = Document(
        language=lang, name=model.basics.name, label=model.basics.label, contacts=_contacts(model)
    )
    for key in model.ordered_sections(default_order):
        if model.is_hidden(key) and not include_hidden:
            continue
        section = _section(model, key, lang)
        if section is not None and not section.is_empty:
            document.sections.append(section)
    return document


def entry_lines(entry: Entry) -> list[str]:
    head = " — ".join(part for part in (entry.title, entry.subtitle) if part)
    meta = " | ".join(part for part in (entry.date, entry.location) if part)
    lines = [part for part in (head, meta, entry.url) if part]
    lines.extend(line for line in entry.summary.splitlines() if line.strip())
    lines.extend(f"- {bullet}" for bullet in entry.bullets)
    if entry.tags:
        lines.append(", ".join(entry.tags))
    return lines


def head_lines(document: Document) -> list[str]:
    head = [part for part in (document.name, document.label) if part]
    head.extend(contact.text for contact in document.contacts)
    return head


def section_lines(section: Section, *, spaced: bool = False) -> list[str]:
    """Bölümün başlıksız metin satırları; `spaced` kayıtlar arasına boş satır koyar."""
    lines = list(section.paragraphs)
    for index, entry in enumerate(section.entries):
        if spaced and index:
            lines.append("")
        lines.extend(entry_lines(entry))
    lines.extend(f"{row.label}: {row.value}" if row.value else row.label for row in section.rows)
    return lines


def plain_text(document: Document) -> str:
    """Tek sütunlu, süssüz düz metin (ATS denetimi, LLM girdisi ve `.txt` dışa aktarımı)."""
    blocks: list[str] = []
    head = head_lines(document)
    if head:
        blocks.append("\n".join(head))
    for section in document.sections:
        blocks.append("\n".join([section.title, *section_lines(section, spaced=True)]))
    return "\n\n".join(blocks).strip()

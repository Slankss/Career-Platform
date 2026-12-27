"""Ön yazının dışa aktarımı: düz metin, DOCX ve PDF (Typst).

PDF güvenliği: şablon kaynağı (`typst/letter.typ`) sabittir ve içine kullanıcı metni yazılmaz. Veri
derleyiciye `sys.inputs` üzerinden JSON olarak verilir ve dizge olarak basılır; derleyicinin kökü şablon
klasörüdür, başka dosya okunamaz. Renk ve yazı tipi CV modülünün güvenli listesinden gelir.
"""

from __future__ import annotations

import io
import json
import logging
import re
from dataclasses import dataclass, replace
from pathlib import Path

from app.core.errors import DomainError
from app.core.text import slugify

log = logging.getLogger(__name__)

TYPST_DIR = Path(__file__).resolve().parent / "typst"
TEMPLATE_PATH = TYPST_DIR / "letter.typ"
FONT_DIR = Path(__file__).resolve().parents[2] / "static" / "fonts"
DEFAULT_FILENAME = "on-yazi"
DOCX_FONT = "Calibri"
DOCX_FONT_SIZE = 11

FORMATS: dict[str, tuple[str, str]] = {
    "txt": ("Düz metin (TXT)", "text/plain; charset=utf-8"),
    "docx": (
        "Word belgesi (DOCX)",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ),
    "pdf": ("PDF", "application/pdf"),
}
_PDF_ERROR = "PDF oluşturulamadı. Lütfen yeniden deneyin."
#: Sekme ve satır sonu dışındaki denetim karakterleri (eski kayıtlarda ve CV verisinde bulunabilir).
_CONTROL_RE = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\ufffe\uffff]")


@dataclass(frozen=True, slots=True)
class LetterDocument:
    """Biçimden bağımsız belge: üst bilgi, tarih, alıcı ve paragraflar."""

    title: str
    body: str
    name: str = ""
    contacts: tuple[str, ...] = ()
    date: str = ""
    recipient: str = ""
    language: str = "tr"
    accent: str = "#111111"
    fonts: tuple[str, ...] = ("Libertinus Serif",)

    @property
    def paragraphs(self) -> list[list[str]]:
        """Boş satırla ayrılmış paragraflar; her paragraf kendi satırlarının listesidir."""
        blocks: list[list[str]] = []
        current: list[str] = []
        for line in self.body.replace("\r\n", "\n").split("\n"):
            if line.strip():
                current.append(line.strip())
            elif current:
                blocks.append(current)
                current = []
        if current:
            blocks.append(current)
        return blocks


def filename(title: str | None, extension: str) -> str:
    return f"{slugify(title, 60) or DEFAULT_FILENAME}.{extension}"


def render_text(document: LetterDocument) -> bytes:
    """Yalnız ön yazının metni: başvuru formlarına yapıştırmak için üst bilgi eklenmez."""
    return (document.body.strip() + "\n").encode("utf-8")


def render_docx(document: LetterDocument) -> bytes:
    from docx import Document as new_docx
    from docx.shared import Pt

    docx = new_docx()
    normal = docx.styles["Normal"]
    normal.font.name = DOCX_FONT
    normal.font.size = Pt(DOCX_FONT_SIZE)
    docx.core_properties.title = document.title
    docx.core_properties.author = document.name
    docx.core_properties.language = document.language

    if document.name:
        docx.add_paragraph().add_run(document.name).bold = True
    if document.contacts:
        docx.add_paragraph(" · ".join(document.contacts))
    for line in (document.date, document.recipient):
        if line:
            docx.add_paragraph(line)
    for lines in document.paragraphs:
        paragraph = docx.add_paragraph()
        for index, line in enumerate(lines):
            run = paragraph.add_run(line)
            if index < len(lines) - 1:
                run.add_break()
    buffer = io.BytesIO()
    docx.save(buffer)
    return buffer.getvalue()


def _payload(document: LetterDocument) -> dict[str, object]:
    return {
        "title": document.title,
        "name": document.name,
        "contacts": list(document.contacts),
        "date": document.date,
        "recipient": document.recipient,
        "paragraphs": document.paragraphs,
        "language": document.language,
        "accent": document.accent,
        "fonts": list(document.fonts),
    }


def render_pdf(document: LetterDocument) -> bytes:
    """Typst ile PDF baytları. Derleme hatası kullanıcıya genel bir iletiyle bildirilir."""
    import typst

    try:
        result = typst.compile(
            str(TEMPLATE_PATH),
            root=str(TYPST_DIR),
            font_paths=[str(FONT_DIR)] if FONT_DIR.is_dir() else [],
            sys_inputs={"data": json.dumps(_payload(document), ensure_ascii=False)},
            format="pdf",
        )
    except Exception as exc:
        # Hata metni kullanıcı verisinden parça içerebilir; günlüğe yalnız türü yazılır.
        log.error("Ön yazı PDF derlemesi başarısız (%s)", type(exc).__name__)
        raise DomainError(_PDF_ERROR, code="cover_letter_pdf_failed") from None
    if not isinstance(result, bytes) or not result.startswith(b"%PDF-"):
        raise DomainError(_PDF_ERROR, code="cover_letter_pdf_failed")
    return result


def _printable(text: str) -> str:
    return _CONTROL_RE.sub("", text)


def _sanitised(document: LetterDocument) -> LetterDocument:
    """Denetim karakterlerinden arındırılmış belge: XML (DOCX) bu karakterleri kabul etmez."""
    return replace(
        document,
        title=_printable(document.title),
        body=_printable(document.body),
        name=_printable(document.name),
        contacts=tuple(_printable(item) for item in document.contacts),
        date=_printable(document.date),
        recipient=_printable(document.recipient),
    )


def render(document: LetterDocument, fmt: str) -> bytes:
    document = _sanitised(document)
    if fmt == "txt":
        return render_text(document)
    if fmt == "docx":
        return render_docx(document)
    if fmt == "pdf":
        return render_pdf(document)
    raise DomainError("Bu biçim desteklenmiyor.", code="cover_letter_format", status_code=404)

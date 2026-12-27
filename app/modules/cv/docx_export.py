"""CV'nin DOCX dışa aktarımı: tek sütun, gerçek başlık stilleri, tablo ve görsel yok.

Başvuru sistemlerinin en kolay okuduğu biçim hedeflenir; görsel düzen bilerek sadedir.
"""

from __future__ import annotations

import io

from docx import Document as new_docx
from docx.document import Document as DocxDocument
from docx.shared import Pt

from app.modules.cv.document import Document, Entry

_BODY_FONT = "Calibri"


def _entry(docx: DocxDocument, entry: Entry) -> None:
    head = docx.add_paragraph()
    if entry.title:
        head.add_run(entry.title).bold = True
    if entry.subtitle:
        head.add_run(f" — {entry.subtitle}" if entry.title else entry.subtitle)
    meta = " | ".join(part for part in (entry.date, entry.location) if part)
    if meta:
        docx.add_paragraph(meta)
    if entry.url:
        docx.add_paragraph(entry.url)
    for line in entry.summary.splitlines():
        if line.strip():
            docx.add_paragraph(line.strip())
    for bullet in entry.bullets:
        docx.add_paragraph(bullet, style="List Bullet")
    if entry.tags:
        docx.add_paragraph(", ".join(entry.tags))


def render_docx_bytes(document: Document) -> bytes:
    docx = new_docx()
    normal = docx.styles["Normal"]
    normal.font.name = _BODY_FONT
    normal.font.size = Pt(11)
    docx.core_properties.title = document.name
    docx.core_properties.author = document.name
    docx.core_properties.language = document.language

    if document.name:
        docx.add_heading(document.name, level=0)
    if document.label:
        docx.add_paragraph(document.label)
    for contact in document.contacts:
        docx.add_paragraph(contact.text)
    for section in document.sections:
        docx.add_heading(section.title, level=1)
        for paragraph in section.paragraphs:
            for line in paragraph.splitlines():
                if line.strip():
                    docx.add_paragraph(line.strip())
        for entry in section.entries:
            _entry(docx, entry)
        for row in section.rows:
            paragraph = docx.add_paragraph()
            if row.value:
                paragraph.add_run(f"{row.label}: ").bold = True
                paragraph.add_run(row.value)
            else:
                paragraph.add_run(row.label)
    buffer = io.BytesIO()
    docx.save(buffer)
    return buffer.getvalue()

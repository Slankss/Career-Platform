"""Yüklenen CV dosyasından (PDF, DOCX, TXT) metin ve düzen bilgisi çıkarır.

Düzen bilgisi (sütun, tablo, görsel, üst/alt bilgi) ATS denetiminin okunabilirlik kurallarını besler.
Hepsi sezgiseldir: emin olunamayan durumda uyarı üretilmez.
"""

from __future__ import annotations

import logging
import re
import zipfile
from dataclasses import asdict, dataclass, field
from itertools import pairwise
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

MAX_PAGES = 30
MAX_TEXT_CHARS = 200_000
#: Sütun ve tablo taraması yalnız ilk sayfalarda yapılır (hız ve yeterlilik).
LAYOUT_PAGES = 4
#: DOCX bir zip arşividir; 5 MB'lık dosya açıldığında belleği doldurabilir (sıkıştırma bombası).
MAX_DOCX_UNPACKED_BYTES = 60 * 1024 * 1024
#: Sayfa yüksekliğinin oranı: Word'ün varsayılan üstbilgisi ~%4–6'da, gövde ~%8,5'te başlar.
_MARGIN_ZONE = 0.075
_MARGIN_GAP = 0.02
#: Sayfa genişliğinin oranı: sözcük aralığı ~%0,5, tipik sütun arası %3–6.
_COLUMN_GAP = 0.022
_COLUMN_LINE_SHARE = 0.4

# Baştaki geriye bakış eşleşmeyi değiştirmez; tek uzun sözcükte aramanın karesel süreye çıkmasını önler.
EMAIL_RE = re.compile(r"(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
PHONE_RE = re.compile(r"(?<![\w.])(?:\+|00)?\d[\d\s().-]{8,16}\d(?![\w.])")


@dataclass(slots=True)
class Layout:
    columns: int = 1
    tables: int = 0
    images: int = 0
    text_boxes: int = 0
    header_footer_text: list[str] = field(default_factory=list)
    contact_in_header_footer: bool = False
    encrypted: bool = False


@dataclass(slots=True)
class Extraction:
    text: str = ""
    file_type: str = ""
    size: int = 0
    pages: int | None = None
    layout: Layout = field(default_factory=Layout)
    #: Dosya hiç okunamadıysa kullanıcıya gösterilecek neden.
    error: str = ""

    def facts(self) -> dict[str, Any]:
        """Veritabanına yazılacak dosya ve düzen özeti (`ResumeUpload.parsed["file"]`)."""
        return {"type": self.file_type, "size": self.size, "pages": self.pages, **asdict(self.layout)}


def has_contact(text: str) -> bool:
    return bool(EMAIL_RE.search(text) or PHONE_RE.search(text))


def _clean(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\x00", "")
    text = re.sub(r"[ \t\u00a0]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()[:MAX_TEXT_CHARS]


def _middle_gaps(words: list[dict[str, Any]], width: float) -> list[tuple[float, float]]:
    """Satırda, sayfanın orta yarısına düşen ve sözcük aralığından belirgin geniş boşluklar."""
    ordered = sorted(words, key=lambda word: word["x0"])
    gaps = []
    for left, right in pairwise(ordered):
        start, end = left["x1"], right["x0"]
        if end - start > width * _COLUMN_GAP and width * 0.25 < (start + end) / 2 < width * 0.75:
            gaps.append((start, end))
    return gaps


def _page_columns(page: Any) -> int:
    """Sütun sayısı tahmini: satırların çoğunda AYNI yatay konuma düşen bir boşluk (sütun arası) aranır.

    Tek sütunlu metindeki rastgele geniş boşluklar ve sağa yaslı tarihler satırdan satıra kaydığı için
    ortak bir konumda birikmez; gerçek sütun arası birikir.
    """
    words = page.extract_words() or []
    width = float(page.width)
    lines: dict[int, list[dict[str, Any]]] = {}
    for word in words:
        lines.setdefault(round(word["top"] / 3), []).append(word)
    multi = [line for line in lines.values() if len(line) >= 4]
    if len(multi) < 8:
        return 1
    gaps = [_middle_gaps(line, width) for line in multi]
    needed = len(multi) * _COLUMN_LINE_SHARE
    steps = 100
    for step in range(steps + 1):
        x = width * (0.25 + 0.5 * step / steps)
        if sum(1 for line_gaps in gaps if any(start <= x <= end for start, end in line_gaps)) >= needed:
            return 2
    return 1


def _zone_text(words: list[dict[str, Any]], height: float, *, top: bool) -> str:
    """Kenar bölgesindeki metin, gövdeden belirgin bir boşlukla ayrılıyorsa üstbilgi/altbilgi sayılır."""
    if top:
        inside = [w for w in words if w["bottom"] < height * _MARGIN_ZONE]
        outside = [w["top"] for w in words if w["bottom"] >= height * _MARGIN_ZONE]
        gap = (min(outside) - max(w["bottom"] for w in inside)) if inside and outside else 0.0
    else:
        inside = [w for w in words if w["top"] > height * (1 - _MARGIN_ZONE)]
        outside = [w["bottom"] for w in words if w["top"] <= height * (1 - _MARGIN_ZONE)]
        gap = (min(w["top"] for w in inside) - max(outside)) if inside and outside else 0.0
    # Dar kenar boşluklu sayfada gövdenin ilk satırı da bu bölgeye düşer; onu ayıran şey boşluktur.
    if not inside or gap < height * _MARGIN_GAP:
        return ""
    return " ".join(w["text"] for w in inside)


def _margin_text(page: Any) -> list[str]:
    height = float(page.height)
    words = page.extract_words() or []
    return [
        text for text in (_zone_text(words, height, top=True), _zone_text(words, height, top=False)) if text
    ]


def _pdf_layout(path: Path, layout: Layout) -> None:
    import pdfplumber

    with pdfplumber.open(path) as pdf:
        for page in pdf.pages[:LAYOUT_PAGES]:
            layout.tables += len(page.find_tables())
            layout.images += len(page.images)
            layout.columns = max(layout.columns, _page_columns(page))
            layout.header_footer_text.extend(_margin_text(page))
    layout.contact_in_header_footer = has_contact(" ".join(layout.header_footer_text))


def _extract_pdf(path: Path, result: Extraction) -> None:
    from pypdf import PdfReader

    reader = PdfReader(str(path))
    if reader.is_encrypted:
        result.layout.encrypted = True
        try:
            unlocked = reader.decrypt("")
        except Exception:
            unlocked = 0
        if not unlocked:
            result.error = "Dosya parolayla korunuyor; metni okunamadı."
            return
    result.pages = len(reader.pages)
    parts = [page.extract_text() or "" for page in reader.pages[:MAX_PAGES]]
    result.text = _clean("\n\n".join(parts))
    try:
        _pdf_layout(path, result.layout)
    except Exception as exc:
        # Düzen taraması yardımcı bilgidir; başarısızlığı metin çıkarımını engellemez.
        log.warning("PDF düzen taraması başarısız (%s)", type(exc).__name__)


def _docx_blocks(document: Any) -> list[str]:
    from docx.table import Table

    blocks: list[str] = []
    for item in document.iter_inner_content():
        if isinstance(item, Table):
            for row in item.rows:
                cells = [cell.text.strip() for cell in row.cells]
                # Birleştirilmiş hücreler aynı metni yineler.
                blocks.append(" | ".join(dict.fromkeys(cell for cell in cells if cell)))
        else:
            blocks.append(item.text)
    return blocks


def _docx_unpacked_size(path: Path) -> int:
    with zipfile.ZipFile(path) as archive:
        return sum(entry.file_size for entry in archive.infolist())


def _extract_docx(path: Path, result: Extraction) -> None:
    from docx import Document

    document = Document(str(path))
    result.text = _clean("\n".join(_docx_blocks(document)))
    layout = result.layout
    layout.tables = len(document.tables)
    layout.images = len(document.element.xpath(".//w:drawing")) + len(document.element.xpath(".//w:pict"))
    layout.text_boxes = len(document.element.xpath(".//w:txbxContent"))
    for section in document.sections:
        for count in section._sectPr.xpath("./w:cols/@w:num"):
            if str(count).isdigit():
                layout.columns = max(layout.columns, int(count))
        for part in (section.header, section.footer):
            if part.is_linked_to_previous:
                continue
            text = " ".join(p.text.strip() for p in part.paragraphs if p.text.strip())
            if text:
                layout.header_footer_text.append(text)
    layout.contact_in_header_footer = has_contact(" ".join(layout.header_footer_text))


def extract(path: Path) -> Extraction:
    """Dosyayı okur. Okunamayan dosyada istisna yerine `error` dolu sonuç döner."""
    suffix = path.suffix.lower().lstrip(".")
    result = Extraction(file_type=suffix, size=path.stat().st_size)
    try:
        if suffix == "pdf":
            _extract_pdf(path, result)
        elif suffix == "docx":
            if _docx_unpacked_size(path) > MAX_DOCX_UNPACKED_BYTES:
                result.error = "Dosya açıldığında çok büyük; okunmadı. Belgeyi sadeleştirip yeniden kaydedin."
            else:
                _extract_docx(path, result)
        elif suffix == "txt":
            result.text = _clean(path.read_bytes().decode("utf-8", errors="replace"))
        else:
            result.error = "Bu dosya türü okunamıyor."
    except Exception as exc:
        log.warning("CV dosyası okunamadı (%s, tür=%s)", type(exc).__name__, suffix)
        result.error = "Dosya okunamadı; bozuk ya da desteklenmeyen bir biçimde olabilir."
    return result

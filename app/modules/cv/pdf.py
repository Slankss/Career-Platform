"""CV'nin Typst ile PDF'e dönüştürülmesi.

Güvenlik: şablon kaynakları (`typst/*.typ`) sabittir ve içlerine kullanıcı metni yazılmaz. Veri, derleyiciye
`sys.inputs` üzerinden JSON olarak verilir ve şablonda dizge olarak basılır; Typst dizgeleri işaretleme,
içe aktarma ya da dosya yolu olarak yorumlamaz. Derleyicinin kökü şablon klasörüdür: şablon dışındaki
dosyalar okunamaz. Şablon, vurgu rengi ve yazı tipi yalnız aşağıdaki güvenli listelerden seçilir.
"""

from __future__ import annotations

import base64
import json
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.core.errors import DomainError
from app.modules.cv import schema
from app.modules.cv.document import Document, build_document

log = logging.getLogger(__name__)

TYPST_DIR = Path(__file__).resolve().parent / "typst"
#: Depodaki yazı tipleri; içine TTF/OTF konursa Typst kendiliğinden kullanır (WOFF2 okunmaz).
FONT_DIR = Path(__file__).resolve().parents[2] / "static" / "fonts"

_EXPERT_ORDER: tuple[str, ...] = (
    "summary",
    "certificates",
    "publications",
    "work",
    "education",
    "projects",
    "skills",
    "awards",
    "languages",
    "volunteer",
    "references",
)


@dataclass(frozen=True, slots=True)
class TemplateSpec:
    key: str
    label: str
    description: str
    default_order: tuple[str, ...] = schema.SECTION_KEYS
    #: Tek sütun, tablo ve ızgara yok: otomatik okuyan sistemler için en güvenli düzen.
    ats_safe: bool = False

    @property
    def path(self) -> Path:
        return TYPST_DIR / f"{self.key}.typ"


TEMPLATES: dict[str, TemplateSpec] = {
    spec.key: spec
    for spec in (
        TemplateSpec(
            "classic",
            "Klasik",
            "Tek sütun, sade başlıklar. Başvuru sistemlerinin en rahat okuduğu düzen.",
            ats_safe=True,
        ),
        TemplateSpec("modern", "Modern", "Vurgu renkli başlıklar, tarihler satırın sağında."),
        TemplateSpec(
            "compact", "Kompakt", "Küçük punto ve dar kenar boşluğu; uzun geçmişi az sayfaya sığdırır."
        ),
        TemplateSpec(
            "expert",
            "Akademik / Uzman",
            "Sertifikalar ve yayınlar en üstte; yayınlar numaralanır.",
            default_order=_EXPERT_ORDER,
        ),
    )
}
DEFAULT_TEMPLATE = "classic"

#: Anahtar -> (etiket, onaltılık renk). Renk yalnız bu listeden gelir, kullanıcıdan alınmaz.
ACCENTS: dict[str, tuple[str, str]] = {
    "black": ("Siyah", "#111111"),
    "navy": ("Lacivert", "#1f3a5f"),
    "teal": ("Petrol yeşili", "#0f5c5c"),
    "forest": ("Koyu yeşil", "#22543d"),
    "burgundy": ("Bordo", "#6b1f2a"),
    "slate": ("Arduvaz", "#3b4657"),
}
DEFAULT_ACCENT = "black"

_SERIF = "Libertinus Serif"


@dataclass(frozen=True, slots=True)
class FontSpec:
    key: str
    label: str
    families: tuple[str, ...]
    #: Yalnız Typst'e gömülü yazı tipleri kullanılır; çıktı her sunucuda aynıdır.
    embedded_only: bool = True


FONTS: dict[str, FontSpec] = {
    spec.key: spec
    for spec in (
        FontSpec("serif", "Serifli (Libertinus Serif)", (_SERIF,)),
        FontSpec("academic", "Akademik (New Computer Modern)", ("New Computer Modern", _SERIF)),
        FontSpec(
            "sans",
            "Serifsiz (sunucuda varsa Inter ya da Arial)",
            ("Inter", "Helvetica Neue", "Arial", "Liberation Sans", "DejaVu Sans", _SERIF),
            embedded_only=False,
        ),
    )
}
DEFAULT_FONT = "serif"


def template_for(key: str | None) -> TemplateSpec:
    return TEMPLATES.get(key or "", TEMPLATES[DEFAULT_TEMPLATE])


def accent_for(key: str | None) -> str:
    return ACCENTS.get(key or "", ACCENTS[DEFAULT_ACCENT])[1]


def font_for(key: str | None) -> FontSpec:
    return FONTS.get(key or "", FONTS[DEFAULT_FONT])


def document_for(data: dict[str, Any], *, include_hidden: bool = False) -> Document:
    """Verideki şablonun varsayılan bölüm sırasıyla belge modeli (önizleme ve tüm çıktılar için)."""
    model = schema.load(data)
    template = template_for(model.meta.template)
    return build_document(model, default_order=template.default_order, include_hidden=include_hidden)


def payload_for(data: dict[str, Any]) -> dict[str, Any]:
    """Şablona verilecek JSON: belge + güvenli listeden çözülmüş renk ve yazı tipleri."""
    model = schema.load(data)
    payload = document_for(data).to_dict()
    payload["accent"] = accent_for(model.meta.accent)
    payload["fonts"] = list(font_for(model.meta.font).families)
    return payload


def _compile(data: dict[str, Any], output_format: str) -> Any:
    """Şablonu derler; hata kullanıcıya genel bir iletiyle bildirilir."""
    import typst

    model = schema.load(data)
    template = template_for(model.meta.template)
    font = font_for(model.meta.font)
    try:
        return typst.compile(
            str(template.path),
            root=str(TYPST_DIR),
            font_paths=[str(FONT_DIR)] if FONT_DIR.is_dir() else [],
            ignore_system_fonts=font.embedded_only,
            sys_inputs={"data": json.dumps(payload_for(data), ensure_ascii=False)},
            format=output_format,
        )
    except Exception as exc:
        # Hata metni kullanıcı verisinden parça içerebilir; günlüğe yalnız türü yazılır.
        log.error(
            "CV derlemesi başarısız (%s, şablon=%s, biçim=%s)",
            type(exc).__name__,
            template.key,
            output_format,
        )
        raise DomainError("PDF oluşturulamadı. Lütfen yeniden deneyin.", code="cv_pdf_failed") from None


def render_pdf_bytes(data: dict[str, Any]) -> bytes:
    """CV verisinden PDF baytları."""
    result = _compile(data, "pdf")
    if not isinstance(result, bytes) or not result.startswith(b"%PDF-"):
        raise DomainError("PDF oluşturulamadı. Lütfen yeniden deneyin.", code="cv_pdf_failed")
    return result


def render_preview_pages(data: dict[str, Any]) -> list[str]:
    """PDF ile aynı şablondan üretilen sayfalar; `<img src>` için SVG veri adresleri."""
    result = _compile(data, "svg")
    pages = result if isinstance(result, list) else [result]
    return ["data:image/svg+xml;base64," + base64.b64encode(page).decode("ascii") for page in pages]

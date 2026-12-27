"""Ön yazı: ilana ve şirkete göre ön yazı yazma, şablondan ya da LLM ile taslak üretme."""

from __future__ import annotations

from collections.abc import Iterable

from flask import Blueprint, Flask, url_for

from app.core import nav
from app.core.nav import Command, NavEntry, NavLink, SearchResult
from app.core.text import truncate

bp = Blueprint("cover_letters", __name__, url_prefix="/cover-letters", template_folder="templates")

SUMMARY_LENGTH = 160

NAV = NavEntry(
    key="cover_letters",
    label="Ön yazı",
    icon="pen-line",
    endpoint="cover_letters.index",
    group="apply",
    order=30,
    links=(
        NavLink("Ön yazılarım", "cover_letters.index", icon="pen-line", match=("cover_letters.detail",)),
        NavLink("Şablonlar", "cover_letters.templates", icon="file-text"),
        NavLink("Yeni ön yazı", "cover_letters.new", icon="plus"),
    ),
)

COMMANDS = (
    Command(
        id="cover_letters.index",
        label="Git: Ön yazılar",
        endpoint="cover_letters.index",
        group="Git",
        icon="pen-line",
        keywords=("niyet mektubu", "cover letter"),
    ),
    Command(
        id="cover_letters.templates",
        label="Git: Ön yazı şablonları",
        endpoint="cover_letters.templates",
        group="Git",
        icon="file-text",
        keywords=("şablon", "niyet mektubu"),
    ),
    Command(
        id="cover_letters.new",
        label="Ön yazı oluştur",
        endpoint="cover_letters.new",
        group="Oluştur",
        icon="plus",
        keywords=("niyet mektubu yaz",),
    ),
)


def _summary(letter: object) -> str:
    """Topluluk listesindeki kısa özet: metnin başı."""
    return truncate(" ".join(str(getattr(letter, "body", "") or "").split()), SUMMARY_LENGTH)


def _preview(letter: object) -> list[tuple[str, str]]:
    """Topluluk önizlemesi: yalnız yayınlanan metin ve biçim ayarları.

    Bağlı ilan, şirket ve başvuru, sürüm geçmişi ve bekleyen yapay zekâ önerisi sahibine özeldir;
    önizlemeye girmez.
    """
    from app.modules.cover_letters.generator import LENGTH_LABELS, TONE_LABELS, parse_length, parse_tone

    languages = {"tr": "Türkçe", "en": "İngilizce"}
    return [
        ("Tür", "Şablon" if getattr(letter, "is_template", False) else "Ön yazı"),
        ("Dil", languages.get(str(getattr(letter, "language", "")), "Türkçe")),
        ("Ton", TONE_LABELS[parse_tone(getattr(letter, "tone", None))]),
        ("Uzunluk", LENGTH_LABELS[parse_length(getattr(letter, "length", None))]),
        ("Metin", str(getattr(letter, "body", "") or "")),
    ]


def _search(user_id: int, query: str, limit: int) -> Iterable[SearchResult]:
    from app.modules.cover_letters import service

    for letter in service.search_letters(user_id, query, limit):
        yield SearchResult(
            label=letter.title,
            url=url_for("cover_letters.detail", id=letter.id),
            kind="Ön yazı şablonu" if letter.is_template else "Ön yazı",
            icon="file-text" if letter.is_template else "pen-line",
        )


def init_app(app: Flask) -> None:
    from app.models.cover_letter import CoverLetter
    from app.modules.community.registry import register_publishable
    from app.modules.cover_letters import service

    register_publishable(
        kind="cover_letter",
        model=CoverLetter,
        label="Ön yazı",
        label_plural="Ön yazılar",
        icon="pen-line",
        title_attr="title",
        summary_fn=_summary,
        detail_endpoint="cover_letters.detail",
        detail_arg="id",
        clone_fn=service.clone_letter,
        preview_fn=_preview,
    )
    nav.register_search_provider("cover_letters", _search, label="Ön yazılar", icon="pen-line")


from app.modules.cover_letters import routes  # noqa: E402, F401

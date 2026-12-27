"""CV: özgeçmiş düzenleme, sürümler, PDF/DOCX üretimi ve yüklenen dosyaların ayrıştırılması."""

from __future__ import annotations

from flask import Blueprint, Flask

from app.core import nav
from app.core.nav import Command, NavEntry, NavLink, SearchResult

bp = Blueprint("cv", __name__, url_prefix="/cv", template_folder="templates")

NAV = NavEntry(
    key="cv",
    label="CV",
    icon="file-text",
    endpoint="cv.index",
    group="apply",
    order=20,
    shortcut="g c",
    links=(
        NavLink(
            "CV'lerim",
            "cv.index",
            icon="file-text",
            match=("cv.edit", "cv.new", "cv.preview", "cv.diff", "cv.tailor"),
        ),
        NavLink("Sürümler", "cv.versions", icon="history", match=("cv.version_detail",)),
        NavLink("Dosyadan içe aktar", "cv.uploads", icon="upload", match=("cv.upload_detail",)),
        NavLink(
            "ATS denetimi",
            "ats.index",
            icon="scan-search",
            match=("ats.new", "ats.detail", "ats.compare"),
        ),
    ),
)

COMMANDS = (
    Command(
        id="cv.index",
        label="Git: CV",
        endpoint="cv.index",
        group="Git",
        icon="file-text",
        shortcut="g c",
        keywords=("özgeçmiş", "resume"),
    ),
    Command(
        id="cv.new",
        label="Yeni CV oluştur",
        endpoint="cv.new",
        group="Oluştur",
        icon="plus",
        keywords=("özgeçmiş oluştur",),
    ),
    Command(
        id="cv.uploads",
        label="CV dosyası içe aktar",
        endpoint="cv.uploads",
        group="Oluştur",
        icon="upload",
        keywords=("pdf yükle", "docx yükle", "özgeçmiş yükle"),
    ),
    Command(
        id="cv.versions",
        label="Git: CV sürümleri",
        endpoint="cv.versions",
        group="Git",
        icon="history",
        keywords=("pdf", "sürüm"),
    ),
)


def search_resumes(user_id: int, query: str, limit: int) -> list[SearchResult]:
    """Komut paleti araması: yalnız kullanıcının kendi CV'leri."""
    from flask import url_for

    from app.extensions import db
    from app.modules.cv import service

    rows = db.session.scalars(service.list_query(user_id, query).limit(limit))
    return [
        SearchResult(
            label=resume.name,
            url=url_for("cv.edit", id=resume.id),
            kind="CV",
            icon="file-text",
            detail="Temel CV" if resume.is_base else None,
        )
        for resume in rows
    ]


def init_app(app: Flask) -> None:
    """Palet araması kaydedilir. CV asla yayınlanmaz: yayınlanabilir tür kaydı yoktur."""
    nav.register_search_provider("cv", search_resumes, label="CV'ler", icon="file-text")


from app.modules.cv import routes  # noqa: E402, F401

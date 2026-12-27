"""CV iş kuralları. İlk beş işlevin imzası modüller arası sözleşmedir (docs/ARCHITECTURE.md bölüm 8).

CV'ler asla yayınlanmaz: her sorgu `core.tenancy.owned` ile sahibine sınırlanır.
"""

from __future__ import annotations

import copy
import re
import secrets
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy import Select, func, select
from sqlalchemy.orm import contains_eager

from app.core import events, files, skills
from app.core.enums import SavedJobState
from app.core.errors import DomainError
from app.core.search import fold_match
from app.core.tenancy import MAX_ID, get_owned_or_404, get_visible_or_404, owned, visible
from app.core.text import fold, normalize_ws, slugify, truncate
from app.extensions import db
from app.models.application import Application
from app.models.cv import AtsReport, Resume, ResumeVersion
from app.models.job import JobPosting, SavedJob
from app.models.user import User
from app.modules.cv import completeness, diffing, docx_export, pdf, schema, sections
from app.modules.cv import document as doc
from app.modules.cv.schema import ResumeData
from app.modules.cv.sections import FieldSpec

PDF_AREA = "resume_pdf"
NAME_MAX = 120
_ITEM_KEY_RE = re.compile(r"^(items|profiles)-(\d{1,3})-([A-Za-z]+)$")
_TAG_SPLIT_RE = re.compile(r"\s*[,;\n]\s*")
_OPS = frozenset({"add", "remove", "up", "down"})


# --- Sözleşme işlevleri ---------------------------------------------------------------------------


def resume_plain_text(data: dict[str, Any]) -> str:
    """JSON Resume verisinden düz metin üretir (ATS denetimi ve LLM girdisi için)."""
    return doc.plain_text(pdf.document_for(data or {}))


def resume_skills(data: dict[str, Any]) -> list[str]:
    """CV'deki beceri adları: sözlükte olanlar kanonik adıyla, olmayanlar kullanıcının yazdığı gibi.

    Önce beceri bölümündeki terimler, sonra metnin geri kalanında geçen sözlük becerileri gelir.
    """
    model = schema.load(data or {})
    names: dict[str, str] = {}
    for group in model.skills:
        for keyword in group.keywords:
            name = skills.canonical(keyword) or keyword
            names.setdefault(fold(name), name)
    for name in skills.skill_names(resume_plain_text(data or {})):
        names.setdefault(fold(name), name)
    return list(names.values())


def create_version(user_id: int, resume_id: int, label: str | None = None) -> ResumeVersion:
    """CV'nin değişmez bir sürümünü kaydeder, `resume_version_created` olayını yayar."""
    resume = get_owned_or_404(Resume, resume_id, user_id)
    count = db.session.scalar(
        select(func.count()).select_from(
            owned(ResumeVersion, user_id).where(ResumeVersion.resume_id == resume.id).subquery()
        )
    )
    text = normalize_ws(label or "")[:NAME_MAX] or f"v{(count or 0) + 1}"
    version = ResumeVersion(
        user_id=user_id, resume_id=resume.id, label=text, data=schema.dump(_model_of(resume))
    )
    db.session.add(version)
    db.session.commit()
    events.emit(events.resume_version_created, user_id=user_id, resume_version_id=version.id)
    return version


def render_pdf(user_id: int, resume_version_id: int) -> Path:
    """Sürümün PDF'ini typst ile üretir; dosya sahibinin alanında saklanır ve yolu döner."""
    version = get_owned_or_404(ResumeVersion, resume_version_id, user_id)
    stored = files.save_bytes(user_id, PDF_AREA, pdf.render_pdf_bytes(dict(version.data or {})), "cv.pdf")
    previous, version.pdf_file = version.pdf_file, stored.stored_name
    db.session.commit()
    if previous and previous != stored.stored_name:
        files.delete(user_id, PDF_AREA, previous)
    return stored.path


def default_resume(user_id: int) -> Resume | None:
    """Kullanıcının temel CV'si; işaretli yoksa en son güncellenen ana CV, hiç CV yoksa None."""
    stmt = owned(Resume, user_id).order_by(
        Resume.is_base.desc(), Resume.parent_id.is_(None).desc(), Resume.updated_at.desc(), Resume.id.desc()
    )
    return db.session.scalars(stmt.limit(1)).first()


# --- Okuma ----------------------------------------------------------------------------------------


def _model_of(resume: Resume) -> ResumeData:
    """Kayıttaki veriden model; dil ve şablon sütunları veriye yansıtılır."""
    model = schema.load(dict(resume.data or {}))
    model.meta.language = str(resume.language)
    model.meta.template = resume.template_key
    return model


def model_of(resume: Resume) -> ResumeData:
    return _model_of(resume)


def data_of(resume: Resume) -> dict[str, Any]:
    """Çıktı üretiminde kullanılacak, sütunlarla eşitlenmiş veri."""
    return schema.dump(_model_of(resume))


def id_in_range(value: object) -> bool:
    """Değer bir kimlik gibi görünüyorsa veritabanının taşıyabileceği aralıkta mı.

    Kimlik olmayan değerler (boş, metin) için True döner; onları formun kendi doğrulaması ele alır.
    Adresteki ve sorgudaki kimlikleri `core.tenancy` zaten 404'e çevirir; bu işlev yalnız seçim
    listesi alanlarında (form "geçersiz seçim" deyip 400 dönmeden önce) aynı yanıtı vermek içindir.
    """
    if isinstance(value, int):
        return -MAX_ID <= value <= MAX_ID
    text = str(value or "")
    if not (text.isascii() and text.isdigit()):
        return True
    return len(text) <= 19 and int(text) <= MAX_ID


def get_resume(user_id: int, resume_id: int) -> Resume:
    return get_owned_or_404(Resume, resume_id, user_id)


def get_version(user_id: int, version_id: int) -> ResumeVersion:
    return get_owned_or_404(ResumeVersion, version_id, user_id)


def list_query(user_id: int, q: str | None = None) -> Select[tuple[Resume]]:
    """Kullanıcının CV'leri; arama Türkçe harflerde de büyük/küçük ve aksan farkı gözetmez."""
    stmt = owned(Resume, user_id)
    if q and q.strip():
        stmt = stmt.where(fold_match(Resume.name, q.strip()))
    return stmt.order_by(Resume.is_base.desc(), Resume.updated_at.desc(), Resume.id.desc())


def all_resumes(user_id: int, limit: int = 200) -> list[Resume]:
    """Seçim listeleri için kullanıcının CV'leri (temel CV başta)."""
    return list(db.session.scalars(list_query(user_id).limit(limit)))


def versions_query(
    user_id: int, q: str | None = None, resume_id: int | None = None
) -> Select[tuple[ResumeVersion]]:
    # Liste her satırda CV adını gösterir; birleştirilen satırdan doldurulur (satır başına sorgu olmasın).
    stmt = (
        owned(ResumeVersion, user_id)
        .join(Resume, Resume.id == ResumeVersion.resume_id)
        .options(contains_eager(ResumeVersion.resume))
    )
    if resume_id is not None:
        stmt = stmt.where(ResumeVersion.resume_id == resume_id)
    if q and q.strip():
        needle = q.strip()
        stmt = stmt.where(fold_match(ResumeVersion.label, needle) | fold_match(Resume.name, needle))
    return stmt.order_by(ResumeVersion.created_at.desc(), ResumeVersion.id.desc())


def recent_versions(user_id: int, resume_id: int, limit: int = 5) -> list[ResumeVersion]:
    return list(db.session.scalars(versions_query(user_id, resume_id=resume_id).limit(limit)))


def saved_job_choices(user_id: int, limit: int = 50) -> list[tuple[str, str]]:
    """Uyarlanmış kopya formu için kullanıcının kaydettiği ve hâlâ görebildiği ilanlar."""
    stmt = (
        visible(JobPosting, user_id)
        .join(SavedJob, SavedJob.job_id == JobPosting.id)
        .where(SavedJob.user_id == user_id, SavedJob.state != SavedJobState.HIDDEN)
        .order_by(SavedJob.id.desc())
        .limit(limit)
    )
    return [
        (str(job.id), truncate(" · ".join(part for part in (job.title, job.company_name) if part), 140))
        for job in db.session.scalars(stmt)
    ]


def tailored_copies(user_id: int, resume_id: int) -> list[Resume]:
    stmt = owned(Resume, user_id).where(Resume.parent_id == resume_id).order_by(Resume.updated_at.desc())
    return list(db.session.scalars(stmt))


def _count(stmt: Select[Any]) -> int:
    return int(db.session.scalar(select(func.count()).select_from(stmt.subquery())) or 0)


@dataclass(frozen=True, slots=True)
class DeleteCounts:
    versions: int
    tailored: int
    reports: int
    #: Sürümlerinden birini kullanan başvuru sayısı; sıfır değilse CV silinemez.
    applications: int = 0


def delete_counts(user_id: int, resume: Resume) -> DeleteCounts:
    """Silme onayında sayıyla söylenecekler."""
    return DeleteCounts(
        versions=_count(owned(ResumeVersion, user_id).where(ResumeVersion.resume_id == resume.id)),
        tailored=_count(owned(Resume, user_id).where(Resume.parent_id == resume.id)),
        reports=_count(owned(AtsReport, user_id).where(AtsReport.resume_id == resume.id)),
        applications=resume_usage(user_id, resume.id),
    )


def version_usage(user_id: int, version_id: int) -> int:
    """Sürümü kullanan başvuru sayısı (başvurular modülünün tablosu yalnız okunur)."""
    return _count(owned(Application, user_id).where(Application.resume_version_id == version_id))


def resume_usage(user_id: int, resume_id: int) -> int:
    """CV'nin herhangi bir sürümünü kullanan başvuru sayısı."""
    version_ids = select(ResumeVersion.id).where(
        ResumeVersion.user_id == user_id, ResumeVersion.resume_id == resume_id
    )
    return _count(owned(Application, user_id).where(Application.resume_version_id.in_(version_ids)))


def hints_for(resume: Resume) -> completeness.Completeness:
    return completeness.evaluate(_model_of(resume))


def template_order(resume: Resume) -> tuple[str, ...]:
    return pdf.template_for(resume.template_key).default_order


def section_keys(resume: Resume) -> list[str]:
    """Düzenleyicideki bölüm sırası (özel bölümler dahil)."""
    return _model_of(resume).ordered_sections(template_order(resume))


# --- Oluşturma, kopyalama, silme ------------------------------------------------------------------


def _clean_name(name: str | None) -> str:
    text = normalize_ws(name or "")[:NAME_MAX]
    if not text:
        raise DomainError("CV adı boş olamaz.", code="cv_name_empty")
    return text


def _store(resume: Resume, model: ResumeData) -> Resume:
    model.meta.language = str(resume.language)
    model.meta.template = resume.template_key
    # JSON sütununda iç içe değişiklik izlenmez; her yazışta yeni sözlük atanır.
    resume.data = schema.dump(model)
    db.session.commit()
    return resume


def default_language(user_id: int) -> str:
    """Yeni CV'nin varsayılan dili: Ayarlar > Genel'deki belge dili (`settings.service`)."""
    from app.modules.settings import service as settings_service

    return sections.normalize_language(settings_service.document_language(user_id))


def _has_any(user_id: int) -> bool:
    return db.session.scalar(owned(Resume, user_id).limit(1)) is not None


def create_resume(
    user_id: int,
    *,
    name: str,
    language: str | None = None,
    template_key: str = pdf.DEFAULT_TEMPLATE,
    data: dict[str, Any] | None = None,
) -> Resume:
    """Yeni CV. Kullanıcının ilk CV'si temel CV olur; boş CV'de ad ve e-posta hesaptan gelir.

    Dil verilmezse kullanıcının Ayarlar'da seçtiği belge dili kullanılır.
    """
    if language is None:
        language = default_language(user_id)
    model = schema.load(data or {})
    if data is None:
        user = db.session.get(User, user_id)
        if user is not None:
            model.basics.name = user.display_name or ""
            model.basics.email = user.email
    resume = Resume(
        user_id=user_id,
        name=_clean_name(name),
        language=sections.normalize_language(language),
        template_key=pdf.template_for(template_key).key,
        is_base=not _has_any(user_id),
        data={},
    )
    db.session.add(resume)
    return _store(resume, model)


def _copy(resume: Resume, *, name: str, parent_id: int | None) -> Resume:
    clone = Resume(
        user_id=resume.user_id,
        name=name,
        language=resume.language,
        template_key=resume.template_key,
        is_base=False,
        parent_id=parent_id,
        data=copy.deepcopy(dict(resume.data or {})),
    )
    db.session.add(clone)
    return clone


def duplicate_resume(user_id: int, resume_id: int) -> Resume:
    resume = get_owned_or_404(Resume, resume_id, user_id)
    clone = _copy(resume, name=truncate(f"{resume.name} (kopya)", NAME_MAX), parent_id=resume.parent_id)
    return _store(clone, _model_of(resume))


def create_tailored(
    user_id: int,
    resume_id: int,
    *,
    job_id: int | None = None,
    job_title: str = "",
    company: str = "",
    name: str | None = None,
) -> Resume:
    """Temel CV'den bir ilana özel kopya üretir; kopya `parent_id` ile temeline bağlanır."""
    resume = get_owned_or_404(Resume, resume_id, user_id)
    if job_id is not None:
        job = get_visible_or_404(JobPosting, job_id, user_id)
        job_title, company = job.title, job.company_name
    target = normalize_ws(company) or normalize_ws(job_title) or "uyarlanmış"
    clone = _copy(
        resume,
        name=_clean_name(name) if name else truncate(f"{resume.name} · {target}", NAME_MAX),
        # Kopyanın kopyası da aynı temele bağlanır; fark hep temel CV'ye göre gösterilir.
        parent_id=resume.parent_id or resume.id,
    )
    model = _model_of(resume)
    model.meta.target = schema.Target(jobId=job_id, title=job_title or "", company=company or "")
    return _store(clone, model)


def delete_resume(user_id: int, resume_id: int) -> None:
    """CV'yi sürümleri ve PDF dosyalarıyla siler; uyarlanmış kopyalar ve ATS raporları kalır.

    Sürümlerinden biri bir başvuruda kullanılıyorsa silinmez: sürüm tek başına silinemiyorken CV'si
    silinerek başvurunun "hangi CV gitti" bilgisi yok edilememeli.
    """
    resume = get_owned_or_404(Resume, resume_id, user_id)
    used = resume_usage(user_id, resume.id)
    if used:
        raise DomainError(
            f"Bu CV'nin sürümleri {used} başvuruda kullanılıyor; başvuru kaydı bozulmasın diye silinemez.",
            code="cv_in_use",
            status_code=409,
        )
    stored = [version.pdf_file for version in resume.versions if version.pdf_file]
    was_base = resume.is_base
    db.session.delete(resume)
    db.session.commit()
    for name in stored:
        files.delete(user_id, PDF_AREA, name)
    if was_base:
        replacement = default_resume(user_id)
        if replacement is not None:
            replacement.is_base = True
            db.session.commit()


def make_base(user_id: int, resume_id: int) -> Resume:
    resume = get_owned_or_404(Resume, resume_id, user_id)
    for other in db.session.scalars(owned(Resume, user_id).where(Resume.is_base.is_(True))):
        other.is_base = False
    resume.is_base = True
    db.session.commit()
    return resume


def update_settings(
    user_id: int,
    resume_id: int,
    *,
    name: str,
    language: str,
    template_key: str,
    accent: str = "",
    font: str = "",
) -> Resume:
    resume = get_owned_or_404(Resume, resume_id, user_id)
    if template_key not in pdf.TEMPLATES:
        raise DomainError("Bu şablon bulunamadı.", code="cv_template_unknown")
    if language not in sections.LANGUAGES:
        raise DomainError("CV dili Türkçe ya da İngilizce olabilir.", code="cv_language_unknown")
    resume.name = _clean_name(name)
    resume.language = language
    resume.template_key = template_key
    model = _model_of(resume)
    model.meta.accent = accent if accent in pdf.ACCENTS else ""
    model.meta.font = font if font in pdf.FONTS else ""
    return _store(resume, model)


# --- Bölüm düzenleme ------------------------------------------------------------------------------


def _field_value(spec: FieldSpec, raw: str) -> Any:
    if spec.kind == "lines":
        return [line.strip() for line in raw.splitlines() if line.strip()]
    if spec.kind == "tags":
        return [part for part in _TAG_SPLIT_RE.split(raw.strip()) if part]
    return raw


def _indexed(form: Mapping[str, str], prefix: str, fields: tuple[FieldSpec, ...]) -> list[dict[str, Any]]:
    """`items-0-name` biçimindeki alanlardan sıralı kayıt listesi."""
    specs = {spec.name: spec for spec in fields}
    rows: dict[int, dict[str, Any]] = {}
    for key, value in form.items():
        match = _ITEM_KEY_RE.match(key)
        if match is None or match.group(1) != prefix or match.group(3) not in specs:
            continue
        spec = specs[match.group(3)]
        rows.setdefault(int(match.group(2)), {})[spec.name] = _field_value(spec, value or "")
    # Elle hazırlanmış bir istek binlerce satır göndererek kaydı şişiremesin.
    return [rows[index] for index in sorted(rows)][: schema.MAX_ENTRIES]


def _flat(form: Mapping[str, str], fields: tuple[FieldSpec, ...]) -> dict[str, Any]:
    return {spec.name: _field_value(spec, form.get(spec.name, "") or "") for spec in fields}


def _apply_op(rows: list[dict[str, Any]], op: str | None) -> list[dict[str, Any]]:
    """`add`, `remove:2`, `up:2`, `down:2`: kayıt ekler, siler ya da yerini değiştirir."""
    if not op:
        return rows
    name, _, raw_index = op.partition(":")
    if name not in _OPS:
        raise DomainError("Bu işlem tanınmıyor.", code="cv_op_unknown")
    if name == "add":
        if len(rows) >= schema.MAX_ENTRIES:
            raise DomainError(f"En fazla {schema.MAX_ENTRIES} kayıt eklenebilir.", code="cv_too_many")
        return [*rows, {}]
    if not raw_index.isdigit() or int(raw_index) >= len(rows):
        raise DomainError("Kayıt bulunamadı; sayfayı yenileyip yeniden deneyin.", code="cv_item_missing")
    index = int(raw_index)
    if name == "remove":
        return rows[:index] + rows[index + 1 :]
    other = index - 1 if name == "up" else index + 1
    if 0 <= other < len(rows):
        rows[index], rows[other] = rows[other], rows[index]
    return rows


def _section_payload(raw: dict[str, Any], key: str, form: Mapping[str, str], op: str | None) -> None:
    """Formdaki bölümü ham veriye yazar (doğrulama çağırana aittir)."""
    basics = dict(raw.get("basics") or {})
    if key == sections.BASICS_KEY:
        basics.update(_flat(form, sections.BASICS_FIELDS))
        basics["location"] = {**(basics.get("location") or {}), **_flat(form, sections.LOCATION_FIELDS)}
        basics["profiles"] = _apply_op(_indexed(form, "profiles", sections.PROFILE_FIELDS), op)
        raw["basics"] = basics
    elif key == sections.SUMMARY_KEY:
        basics["summary"] = form.get("summary", "") or ""
        raw["basics"] = basics
    elif key in sections.SECTIONS:
        raw[key] = _apply_op(_indexed(form, "items", sections.SECTIONS[key].fields), op)
    elif sections.is_custom(key):
        custom = [dict(section) for section in raw.get("custom") or []]
        target = next((s for s in custom if s.get("id") == sections.custom_id(key)), None)
        if target is None:
            raise DomainError("Bu bölüm bulunamadı.", code="cv_section_missing", status_code=404)
        target["title"] = form.get("title", "") or ""
        target["items"] = _apply_op(_indexed(form, "items", sections.CUSTOM_FIELDS), op)
        raw["custom"] = custom
    else:
        raise DomainError("Bu bölüm bulunamadı.", code="cv_section_missing", status_code=404)


def update_section(
    user_id: int, resume_id: int, key: str, form: Mapping[str, str], op: str | None = None
) -> tuple[Resume, str | None]:
    """Düzenleyicideki bir bölümü kaydeder; `op` verilirse kayıt ekler, siler ya da taşır.

    Otomatik kayıt yazarken çalışır: geçersiz tek bir değer (ör. yarım yazılmış tarih) diğer alanların
    kaydını engellemez. Geçersiz değer atılır ve nedeni ikinci değer olarak döner.
    """
    resume = get_owned_or_404(Resume, resume_id, user_id)
    raw = schema.dump(_model_of(resume))
    _section_payload(raw, key, form, op)
    model, problem = schema.repair(raw)
    return _store(resume, model), problem


def move_section(user_id: int, resume_id: int, key: str, direction: str) -> Resume:
    resume = get_owned_or_404(Resume, resume_id, user_id)
    model = _model_of(resume)
    order = model.ordered_sections(template_order(resume))
    if key not in order or direction not in ("up", "down"):
        raise DomainError("Bu bölüm bulunamadı.", code="cv_section_missing", status_code=404)
    index = order.index(key)
    other = index - 1 if direction == "up" else index + 1
    if 0 <= other < len(order):
        order[index], order[other] = order[other], order[index]
    model.meta.sectionOrder = order
    return _store(resume, model)


def set_section_order(user_id: int, resume_id: int, keys: list[str]) -> Resume:
    """Sürükle-bırak sonucu: bilinen anahtarlar verilen sırayla, eksikler sonda."""
    resume = get_owned_or_404(Resume, resume_id, user_id)
    model = _model_of(resume)
    known = model.ordered_sections(template_order(resume))
    wanted = [key for key in dict.fromkeys(keys) if key in known]
    model.meta.sectionOrder = [*wanted, *(key for key in known if key not in wanted)]
    return _store(resume, model)


def toggle_section(user_id: int, resume_id: int, key: str) -> Resume:
    """Bölümü CV çıktısında gizler ya da yeniden gösterir (veri silinmez)."""
    resume = get_owned_or_404(Resume, resume_id, user_id)
    model = _model_of(resume)
    if key not in model.section_keys():
        raise DomainError("Bu bölüm bulunamadı.", code="cv_section_missing", status_code=404)
    hidden = [item for item in model.meta.hidden if item in model.section_keys()]
    model.meta.hidden = [item for item in hidden if item != key] if key in hidden else [*hidden, key]
    return _store(resume, model)


def add_custom_section(user_id: int, resume_id: int, title: str) -> tuple[Resume, str]:
    resume = get_owned_or_404(Resume, resume_id, user_id)
    model = _model_of(resume)
    text = normalize_ws(title)[:80]
    if not text:
        raise DomainError("Bölüm adı boş olamaz.", code="cv_section_title_empty")
    if len(model.custom) >= schema.MAX_CUSTOM_SECTIONS:
        raise DomainError(
            f"En fazla {schema.MAX_CUSTOM_SECTIONS} özel bölüm eklenebilir.", code="cv_too_many_sections"
        )
    section = schema.CustomSection(id=secrets.token_hex(4), title=text, items=[schema.CustomItem()])
    model.custom = [*model.custom, section]
    return _store(resume, model), f"{schema.CUSTOM_PREFIX}{section.id}"


def remove_custom_section(user_id: int, resume_id: int, key: str) -> Resume:
    resume = get_owned_or_404(Resume, resume_id, user_id)
    model = _model_of(resume)
    if not sections.is_custom(key) or model.custom_section(sections.custom_id(key)) is None:
        raise DomainError("Bu bölüm bulunamadı.", code="cv_section_missing", status_code=404)
    model.custom = [section for section in model.custom if section.id != sections.custom_id(key)]
    model.meta.sectionOrder = [item for item in model.meta.sectionOrder if item != key]
    model.meta.hidden = [item for item in model.meta.hidden if item != key]
    return _store(resume, model)


# --- Sürümler ve dışa aktarım ---------------------------------------------------------------------


def delete_version(user_id: int, version_id: int) -> None:
    version = get_owned_or_404(ResumeVersion, version_id, user_id)
    used = version_usage(user_id, version.id)
    if used:
        raise DomainError(
            f"Bu sürüm {used} başvuruda kullanılıyor; başvuru kaydı bozulmasın diye silinemez.",
            code="cv_version_in_use",
            status_code=409,
        )
    stored = version.pdf_file
    db.session.delete(version)
    db.session.commit()
    if stored:
        files.delete(user_id, PDF_AREA, stored)


def version_pdf_path(user_id: int, version: ResumeVersion) -> Path | None:
    """Üretilmiş PDF'in yolu; henüz üretilmediyse ya da dosya kaybolduysa None."""
    if not version.pdf_file or not files.exists(user_id, PDF_AREA, version.pdf_file):
        return None
    return files.resolve(user_id, PDF_AREA, version.pdf_file)


def download_name(data: dict[str, Any], fallback: str, extension: str) -> str:
    """İndirilen dosyanın adı: `ayse-yilmaz-cv.pdf`."""
    name = schema.load(data).basics.name or fallback
    return f"{slugify(name, max_length=60) or 'cv'}-cv.{extension}"


def export_docx(user_id: int, resume_id: int) -> tuple[bytes, str]:
    resume = get_owned_or_404(Resume, resume_id, user_id)
    data = data_of(resume)
    return docx_export.render_docx_bytes(pdf.document_for(data)), download_name(data, resume.name, "docx")


def export_text(user_id: int, resume_id: int) -> tuple[str, str]:
    resume = get_owned_or_404(Resume, resume_id, user_id)
    data = data_of(resume)
    return resume_plain_text(data), download_name(data, resume.name, "txt")


def export_json(user_id: int, resume_id: int) -> tuple[dict[str, Any], str]:
    """JSON Resume biçiminde dışa aktarım (uzantı alanları dahil)."""
    resume = get_owned_or_404(Resume, resume_id, user_id)
    data = data_of(resume)
    return data, download_name(data, resume.name, "json")


def diff_with_parent(user_id: int, resume_id: int) -> tuple[Resume, Resume, diffing.ResumeDiff]:
    """Uyarlanmış kopyanın temel CV'ye göre farkı."""
    resume = get_owned_or_404(Resume, resume_id, user_id)
    if resume.parent_id is None:
        raise DomainError(
            "Bu CV bir temel CV'den türetilmemiş; karşılaştırılacak sürüm yok.", code="cv_no_parent"
        )
    parent = get_owned_or_404(Resume, resume.parent_id, user_id)
    return parent, resume, diffing.diff_resumes(data_of(parent), data_of(resume))

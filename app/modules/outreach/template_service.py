"""E-posta şablonları ve ekleri: CRUD, varsayılan, çoğaltma, önizleme, alıcıya göre şablon seçimi."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from flask import g
from sqlalchemy import Select, or_, select, update
from sqlalchemy.orm import selectinload
from werkzeug.datastructures import FileStorage

from app.core import files
from app.core.enums import Language
from app.core.errors import DomainError
from app.core.search import text_match
from app.core.tenancy import get_owned_or_404, get_visible_or_404, owned, owned_ids
from app.core.text import normalize_ws, tr_lower
from app.extensions import db
from app.integrations.mail import MailAttachment
from app.models.company import Company, Contact, Tag
from app.models.outreach import Attachment, Campaign, MailTemplate
from app.modules.companies import service as companies_service
from app.modules.outreach import rendering

ATTACHMENT_AREA = "attachments"
MAX_ATTACHMENTS_PER_TEMPLATE = 5


class AttachmentMissingError(DomainError):
    """Şablonun eki diskte yok: ileti eksiz gönderilmez."""


@dataclass(frozen=True, slots=True)
class TemplateInput:
    name: str
    subject: str
    body: str
    language: str = Language.TR
    is_default: bool = False
    attachment_ids: tuple[int, ...] = ()


@dataclass(frozen=True, slots=True)
class Preview:
    rendered: rendering.Rendered
    company: Company | None
    contact: Contact | None
    #: Kullanıcıya gösterilecek uyarılar (Türkçe, tam cümle).
    warnings: tuple[str, ...] = field(default_factory=tuple)


# --- Sorgular -------------------------------------------------------------------------------------


def templates_query(user_id: int, q: str | None = None) -> Select[tuple[MailTemplate]]:
    stmt = (
        owned(MailTemplate, user_id)
        .options(selectinload(MailTemplate.attachments))
        .order_by(MailTemplate.is_default.desc(), MailTemplate.name, MailTemplate.id)
    )
    needle = (q or "").strip()
    if needle:
        stmt = stmt.where(
            or_(
                text_match(MailTemplate.name, needle),
                text_match(MailTemplate.subject, needle),
            )
        )
    return stmt


def list_templates(user_id: int) -> list[MailTemplate]:
    return list(db.session.scalars(templates_query(user_id)))


def get_template(user_id: int, template_id: int) -> MailTemplate:
    return get_owned_or_404(MailTemplate, template_id, user_id)


def get_visible_template(user_id: int, template_id: int) -> MailTemplate:
    """Kendi şablonu ya da yayınlanmış şablon (salt-okunur gösterim için)."""
    return get_visible_or_404(MailTemplate, template_id, user_id)


def default_template(user_id: int) -> MailTemplate | None:
    return db.session.scalar(owned(MailTemplate, user_id).where(MailTemplate.is_default.is_(True)).limit(1))


def list_attachments(user_id: int) -> list[Attachment]:
    return list(
        db.session.scalars(
            owned(Attachment, user_id)
            .options(selectinload(Attachment.templates))
            .order_by(Attachment.id.desc())
        )
    )


def attachment_exists(attachment: Attachment) -> bool:
    return files.exists(attachment.user_id, ATTACHMENT_AREA, attachment.stored_name)


def missing_attachments(template: MailTemplate) -> list[Attachment]:
    """Şablonun, dosyası diskte bulunmayan ekleri."""
    return [item for item in template.attachments if not attachment_exists(item)]


# --- Şablon CRUD ----------------------------------------------------------------------------------


def _template_values(data: TemplateInput) -> dict[str, Any]:
    name = normalize_ws(data.name)[:120]
    subject = normalize_ws(data.subject)[:300]
    body = (data.body or "").replace("\r\n", "\n").strip()
    if not name:
        raise DomainError("Şablon adı boş olamaz.", code="template_name")
    if not subject:
        raise DomainError("Konu boş olamaz.", code="template_subject")
    if not body:
        raise DomainError("İleti metni boş olamaz.", code="template_body")
    try:
        language = Language(data.language)
    except ValueError as exc:
        raise DomainError("Şablon dili geçersiz.", code="template_language") from exc
    return {"name": name, "subject": subject, "body": body, "language": language}


def _set_attachments(user_id: int, template: MailTemplate, attachment_ids: tuple[int, ...]) -> None:
    ids = owned_ids(Attachment, list(attachment_ids), user_id)
    if len(ids) > MAX_ATTACHMENTS_PER_TEMPLATE:
        raise DomainError(
            f"Bir şablona en fazla {MAX_ATTACHMENTS_PER_TEMPLATE} ek bağlanabilir.",
            code="template_attachments",
        )
    template.attachments = (
        list(
            db.session.scalars(
                owned(Attachment, user_id).where(Attachment.id.in_(ids)).order_by(Attachment.id)
            )
        )
        if ids
        else []
    )


def _make_default(user_id: int, template: MailTemplate) -> None:
    db.session.execute(
        update(MailTemplate)
        .where(MailTemplate.user_id == user_id, MailTemplate.id != template.id)
        .values(is_default=False)
    )
    template.is_default = True


def create_template(user_id: int, data: TemplateInput) -> MailTemplate:
    template = MailTemplate(user_id=user_id, **_template_values(data))
    db.session.add(template)
    db.session.flush()
    _set_attachments(user_id, template, data.attachment_ids)
    # İlk şablon kendiliğinden varsayılandır: kampanya şablonsuz kalmasın.
    if data.is_default or default_template(user_id) is None:
        _make_default(user_id, template)
    db.session.commit()
    return template


def update_template(user_id: int, template_id: int, data: TemplateInput) -> MailTemplate:
    template = get_template(user_id, template_id)
    for name, value in _template_values(data).items():
        setattr(template, name, value)
    _set_attachments(user_id, template, data.attachment_ids)
    if data.is_default:
        _make_default(user_id, template)
    db.session.commit()
    return template


def set_default(user_id: int, template_id: int) -> MailTemplate:
    template = get_template(user_id, template_id)
    _make_default(user_id, template)
    db.session.commit()
    return template


def duplicate_template(user_id: int, template_id: int) -> MailTemplate:
    """Şablonun özel bir kopyasını üretir (ekleriyle birlikte; ekler aynı kullanıcıya aittir)."""
    source = get_template(user_id, template_id)
    copy = MailTemplate(
        user_id=user_id,
        name=f"{source.name} (kopya)"[:120],
        subject=source.subject,
        body=source.body,
        language=source.language,
        is_default=False,
    )
    copy.attachments = list(source.attachments)
    db.session.add(copy)
    db.session.commit()
    return copy


def delete_template(user_id: int, template_id: int) -> None:
    template = get_template(user_id, template_id)
    was_default = template.is_default
    db.session.delete(template)
    db.session.flush()
    if was_default:
        heir = db.session.scalar(owned(MailTemplate, user_id).order_by(MailTemplate.id).limit(1))
        if heir is not None:
            heir.is_default = True
    db.session.commit()


def template_usage(user_id: int, template_id: int) -> dict[str, int]:
    """Şablonu kullanan kampanya ve etiket sayısı (silme onayında sayıyla söylenir)."""
    campaigns = db.session.scalars(owned(Campaign, user_id).where(Campaign.template_id == template_id)).all()
    tags = db.session.scalars(owned(Tag, user_id).where(Tag.template_id == template_id)).all()
    return {"campaigns": len(campaigns), "tags": len(tags)}


def clone_template(source: MailTemplate, user_id: int) -> MailTemplate:
    """Yayınlanmış şablonu kopyalar: yalnız metin. Ekler (kişisel belgeler) asla taşınmaz. Commit etmez."""
    copy = MailTemplate(
        user_id=user_id,
        name=source.name,
        subject=source.subject,
        body=source.body,
        language=source.language,
        is_default=False,
    )
    db.session.add(copy)
    db.session.flush()
    return copy


# --- Ekler ----------------------------------------------------------------------------------------


def upload_attachment(user_id: int, upload: FileStorage | None) -> Attachment:
    """Eki rastgele adla saklar; aynı adlı iki yükleme birbirinin üzerine yazmaz."""
    stored = files.save_upload(user_id, ATTACHMENT_AREA, upload)  # type: ignore[arg-type]
    attachment = Attachment(
        user_id=user_id,
        filename=stored.filename[:255],
        stored_name=stored.stored_name,
        size=stored.size,
        mime=stored.mime,
    )
    db.session.add(attachment)
    try:
        db.session.commit()
    except Exception:
        db.session.rollback()
        files.delete(user_id, ATTACHMENT_AREA, stored.stored_name)
        raise
    return attachment


def get_attachment(user_id: int, attachment_id: int) -> Attachment:
    return get_owned_or_404(Attachment, attachment_id, user_id)


def delete_attachment(user_id: int, attachment_id: int) -> int:
    """Eki ve dosyasını siler; bağlı olduğu şablon sayısını döner (şablonlardan da ayrılır)."""
    attachment = get_attachment(user_id, attachment_id)
    used_by = len(attachment.templates)
    stored_name = attachment.stored_name
    # Bağlantı satırlarını ORM siler (ilişki yüklü); elle silmek aynı satırları iki kez sildirir.
    db.session.delete(attachment)
    db.session.commit()
    # Önce kayıt, sonra dosya: tersi olursa dosyasız kayıt kalır ve iletiler başarısız olur.
    files.delete(user_id, ATTACHMENT_AREA, stored_name)
    return used_by


def load_attachments(template: MailTemplate) -> list[MailAttachment]:
    """Şablonun eklerini okur. Tek bir dosya bile eksikse `AttachmentMissingError`: ileti eksiz gitmez."""
    loaded: list[MailAttachment] = []
    for attachment in template.attachments:
        try:
            content = files.read_bytes(attachment.user_id, ATTACHMENT_AREA, attachment.stored_name)
        except (files.FileError, OSError) as exc:
            raise AttachmentMissingError(
                f"“{attachment.filename}” eki bulunamadı; ileti eksiz gönderilmedi. Eki yeniden yükleyin.",
                code="attachment_missing",
            ) from exc
        loaded.append(MailAttachment(filename=attachment.filename, content=content, mime=attachment.mime))
    return loaded


# --- Alıcıya göre şablon --------------------------------------------------------------------------


def tag_template_id(company: Company | None) -> int | None:
    """Şirketin etiketlerinden gelen şablon. Kural şirketler modülündedir (alfabetik ilk şablonlu etiket)."""
    if company is None:
        return None
    # Toplu biçim kullanılır: tekil işlev bulunamayan şirkette 404 fırlatır, gönderim görevinde ise
    # (şirket o sırada silinmişse) hata değil "etiket şablonu yok" sonucu gerekir.
    return companies_service.template_ids_for_companies(company.user_id, [company.id]).get(company.id)


def resolve_template(user_id: int, company: Company | None, campaign: Campaign | None) -> MailTemplate | None:
    """Alıcı için şablon: şirketin etiket şablonu, yoksa kampanyanın şablonu, yoksa varsayılan şablon."""
    candidates = [tag_template_id(company), campaign.template_id if campaign else None]
    for template_id in candidates:
        if template_id is None:
            continue
        template = db.session.scalar(owned(MailTemplate, user_id).where(MailTemplate.id == template_id))
        if template is not None:
            return template
    return default_template(user_id)


# --- Şirkete özel giriş cümlesi önerisi -----------------------------------------------------------


def suggest_opening(user_id: int, company_id: int, language: str = Language.TR) -> str:
    """Şirkete özel tek cümlelik giriş önerisi (ön yazı modülünün `personalise_snippet` servisi).

    LLM açıksa saniyeler sürebilir: YALNIZ arka plan görevinden çağrılır, istek içinden çağrılırsa hata
    verir. Öneri kullanıcıya gösterilir; şablona ya da giden iletiye kendiliğinden eklenmez (LLM çıktısıyla
    otomatik e-posta gönderilmez).
    """
    if not g.get("_in_task"):
        raise RuntimeError("suggest_opening yalnız arka plan görevinden çağrılır.")
    from app.modules.cover_letters import service as cover_letters_service

    company = get_owned_or_404(Company, company_id, user_id)
    wanted = Language.EN if language == Language.EN else Language.TR
    return cover_letters_service.personalise_snippet(user_id, company.id, language=wanted)


# --- Önizleme -------------------------------------------------------------------------------------

_VARIABLE_LABELS = dict(rendering.VARIABLES)


def describe_problems(result: rendering.Rendered) -> list[str]:
    """Çevrilmiş metindeki sorunları kullanıcı diline çevirir."""
    problems: list[str] = []
    if result.unknown:
        names = ", ".join("{{" + name + "}}" for name in result.unknown)
        problems.append(f"Tanınmayan değişken: {names}. Bu metin olduğu gibi gönderilirdi.")
    for name in result.empty:
        label = _VARIABLE_LABELS.get(name, name)
        if name == "unvan":
            problems.append("{{unvan}} boş: kariyer profilinize bir hedef unvan ekleyin.")
        elif name == "ad_soyad":
            problems.append("{{ad_soyad}} boş: hesap ayarlarınıza adınızı yazın.")
        else:
            problems.append("{{" + name + "}} bu alıcı için boş (" + tr_lower(label) + " kayıtlı değil).")
    return problems


def preview(
    user_id: int, subject: str, body: str, *, company_id: int | None = None, language: str = Language.TR
) -> Preview:
    """Şablonu seçilen şirkete (yoksa örnek değerlere) göre çevirir."""
    company = contact = None
    if company_id:
        company = db.session.scalar(owned(Company, user_id).where(Company.id == company_id))
    if company is not None:
        contact = db.session.scalar(
            owned(Contact, user_id).where(Contact.company_id == company.id).order_by(Contact.id).limit(1)
        )
        context = rendering.build_context(
            rendering.sender_values(user_id), company, contact, language=language
        )
    else:
        context = {
            "sirket": "Örnek Şirket",
            "kisi": "Örnek Şirket ekibi",
            "alan_adi": "ornek.com",
            "sehir": "İzmir",
            **rendering.sender_values(user_id),
        }
    result = rendering.render(subject, body, context)
    return Preview(
        rendered=result, company=company, contact=contact, warnings=tuple(describe_problems(result))
    )


def preview_companies(user_id: int, limit: int = 50) -> list[Company]:
    """Önizlemede seçilebilecek şirketler (öncelik sırasıyla ilk `limit`)."""
    return list(
        db.session.scalars(
            owned(Company, user_id).order_by(Company.priority.desc(), Company.name).limit(limit)
        )
    )


def template_problems(user_id: int, template: MailTemplate) -> list[str]:
    """Gönderim başlamadan düzeltilmesi gereken şablon sorunları (alıcıdan bağımsız olanlar)."""
    problems: list[str] = []
    unknown = rendering.unknown_variables(template.subject, template.body)
    if unknown:
        names = ", ".join("{{" + name + "}}" for name in unknown)
        problems.append(f"“{template.name}” şablonunda tanınmayan değişken var: {names}.")
    used = set(rendering.used_variables(template.subject, template.body))
    sender = rendering.sender_values(user_id)
    if "unvan" in used and not sender["unvan"]:
        problems.append(
            f"“{template.name}” şablonu {{{{unvan}}}} kullanıyor ama kariyer profilinizde hedef unvan yok."
        )
    if "ad_soyad" in used and not sender["ad_soyad"]:
        problems.append(
            f"“{template.name}” şablonu {{{{ad_soyad}}}} kullanıyor ama hesabınızda adınız yazılı değil."
        )
    for attachment in missing_attachments(template):
        problems.append(
            f"“{template.name}” şablonunun “{attachment.filename}” eki bulunamıyor; yeniden yükleyin."
        )
    return problems


def tag_templates(user_id: int) -> list[MailTemplate]:
    """Etiketlere bağlı şablonlar (kampanya başlamadan önce onlar da denetlenir)."""
    ids = select(Tag.template_id).where(Tag.user_id == user_id, Tag.template_id.is_not(None))
    return list(db.session.scalars(owned(MailTemplate, user_id).where(MailTemplate.id.in_(ids))))

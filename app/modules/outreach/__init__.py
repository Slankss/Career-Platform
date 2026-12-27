"""Outreach: şirketlere toplu e-posta kampanyaları, şablonlar, ekler ve yanıt takibi."""

from __future__ import annotations

from typing import Any

from flask import Blueprint, Flask

from app.core.nav import Command, NavEntry, NavLink

bp = Blueprint("outreach", __name__, url_prefix="/outreach", template_folder="templates")

NAV = NavEntry(
    key="outreach",
    label="Outreach",
    icon="send",
    endpoint="outreach.index",
    group="outreach",
    order=10,
    mobile_tab=4,
    shortcut="g o",
    links=(
        NavLink(
            "Kampanyalar",
            "outreach.index",
            icon="send",
            match=("outreach.campaign", "outreach.new_campaign", "outreach.campaign_edit"),
        ),
        NavLink("Alıcılar", "outreach.recipients", icon="users"),
        NavLink("Yanıtlar", "outreach.replies", icon="reply"),
        NavLink(
            "Şablonlar ve ekler",
            "outreach.templates",
            icon="file-stack",
            match=("outreach.template_new", "outreach.template_detail", "outreach.template_edit"),
        ),
        NavLink(
            "Posta hesapları",
            "outreach.accounts",
            icon="at-sign",
            match=("outreach.account_new", "outreach.account_edit"),
        ),
        NavLink("Gönderilmeyecekler", "outreach.suppressions", icon="ban"),
    ),
)

COMMANDS = (
    Command(
        id="outreach.index",
        label="Git: Outreach",
        endpoint="outreach.index",
        group="Git",
        icon="send",
        shortcut="g o",
        keywords=("e-posta", "kampanya", "gönderim"),
    ),
    Command(
        id="outreach.new_campaign",
        label="Outreach: Yeni kampanya",
        endpoint="outreach.new_campaign",
        group="Outreach",
        icon="plus",
        keywords=("toplu e-posta", "gönderim başlat"),
    ),
    Command(
        id="outreach.recipients",
        label="Outreach: Alıcılar ve gönderim geçmişi",
        endpoint="outreach.recipients",
        group="Outreach",
        icon="users",
        keywords=("kuyruk", "gönderilenler", "başarısız"),
    ),
    Command(
        id="outreach.replies",
        label="Outreach: Yanıtlar",
        endpoint="outreach.replies",
        group="Outreach",
        icon="reply",
        keywords=("gelen yanıtlar", "dönüşler"),
    ),
    Command(
        id="outreach.check_replies",
        label="Outreach: Yanıtları şimdi kontrol et",
        endpoint="outreach.check_replies",
        method="POST",
        group="Outreach",
        icon="refresh-cw",
        keywords=("posta kutusu", "gelen kutusu", "tara"),
    ),
    Command(
        id="outreach.templates",
        label="Outreach: Şablonlar ve ekler",
        endpoint="outreach.templates",
        group="Outreach",
        icon="file-stack",
    ),
    Command(
        id="outreach.template_new",
        label="Outreach: Yeni şablon",
        endpoint="outreach.template_new",
        group="Outreach",
        icon="file-plus",
    ),
    Command(
        id="outreach.accounts",
        label="Outreach: Posta hesapları",
        endpoint="outreach.accounts",
        group="Outreach",
        icon="at-sign",
        keywords=("smtp", "gmail", "günlük limit"),
    ),
    Command(
        id="outreach.suppressions",
        label="Outreach: Gönderilmeyecekler listesi",
        endpoint="outreach.suppressions",
        group="Outreach",
        icon="ban",
        keywords=("kara liste", "yazma", "engelle"),
    ),
)


def _template_summary(template: Any) -> str:
    return template.subject or ""


def template_preview(template: Any) -> list[tuple[str, Any]]:
    """Topluluk önizlemesi: yalnız şablonun kendisi. Ekler, posta hesabı ve kullanım bilgisi paylaşılmaz."""
    return [
        ("Dil", "İngilizce" if str(template.language) == "en" else "Türkçe"),
        ("Konu", template.subject),
        ("İleti metni", template.body),
    ]


def init_app(app: Flask) -> None:
    """Yayınlanabilir tür (`mail_template`), palet araması ve durum çubuğu sağlayıcısı burada kaydedilir."""
    from app.core import nav
    from app.models.outreach import MailTemplate
    from app.modules.community.registry import register_publishable
    from app.modules.outreach import service, template_service

    register_publishable(
        kind="mail_template",
        model=MailTemplate,
        label="E-posta şablonu",
        label_plural="E-posta şablonları",
        icon="file-text",
        title_attr="name",
        summary_fn=_template_summary,
        detail_endpoint="outreach.template_detail",
        detail_arg="id",
        clone_fn=template_service.clone_template,
        preview_fn=template_preview,
    )
    nav.register_search_provider("outreach", service.search, label="Outreach", icon="send")
    nav.register_status_provider("outreach", service.status_items, order=20)


from app.modules.outreach import routes  # noqa: E402, F401

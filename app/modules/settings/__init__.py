"""Ayarlar: profil, kariyer profili, özel beceri terimleri, görünüm, bildirimler, yapay zekâ,
entegrasyonlar, güvenlik ve kullanıcının kendi verisi."""

from __future__ import annotations

from flask import Blueprint

from app.core.nav import Command, NavEntry, NavLink

bp = Blueprint("settings", __name__, url_prefix="/settings", template_folder="templates")

NAV = NavEntry(
    key="settings",
    label="Ayarlar",
    icon="settings",
    endpoint="settings.index",
    group="bottom",
    order=10,
    links=(
        NavLink("Profil", "settings.index", icon="user"),
        NavLink("Kariyer profili", "settings.career_profile", icon="target"),
        NavLink("Beceri terimleri", "settings.skills", icon="tags"),
        NavLink("Görünüm", "settings.appearance", icon="palette"),
        NavLink("Bildirimler", "settings.notifications", icon="bell"),
        NavLink("Yapay zekâ", "settings.ai", icon="sparkles"),
        NavLink("Entegrasyonlar", "settings.integrations", icon="plug"),
        NavLink("Güvenlik", "settings.security", icon="lock"),
        NavLink("Verilerim", "settings.data", icon="database"),
    ),
)

COMMANDS = (
    Command(
        id="settings.index",
        label="Git: Ayarlar",
        endpoint="settings.index",
        group="Hesap",
        icon="settings",
        keywords=("tercihler", "hesap", "profil", "saat dilimi"),
    ),
    Command(
        id="settings.career_profile",
        label="Kariyer profilini düzenle",
        endpoint="settings.career_profile",
        group="Hesap",
        icon="target",
        keywords=("hedef unvan", "alan", "beceriler", "konum"),
    ),
    Command(
        id="settings.skills",
        label="Beceri terimi ekle",
        endpoint="settings.skills",
        group="Hesap",
        icon="tags",
        keywords=("özel terim", "anahtar sözcük", "eş anlamlı"),
    ),
    Command(
        id="settings.notifications",
        label="Bildirim tercihleri",
        endpoint="settings.notifications",
        group="Hesap",
        icon="bell",
    ),
    Command(
        id="settings.ai",
        label="Yapay zekâ ayarları",
        endpoint="settings.ai",
        group="Hesap",
        icon="sparkles",
        keywords=("api anahtarı", "model", "bütçe", "llm"),
    ),
    Command(
        id="settings.integrations",
        label="Entegrasyonlar",
        endpoint="settings.integrations",
        group="Hesap",
        icon="plug",
        keywords=("zeruh", "adres doğrulama", "bağlantılar"),
    ),
    Command(
        id="settings.security",
        label="Parolayı değiştir",
        endpoint="settings.security",
        group="Hesap",
        icon="lock",
        keywords=("güvenlik", "oturumlar", "son girişler"),
    ),
    Command(
        id="settings.data",
        label="Verilerimi dışa aktar",
        endpoint="settings.data",
        group="Hesap",
        icon="database",
        keywords=("yedek", "indir", "hesabı sil"),
    ),
)


from app.modules.settings import routes  # noqa: E402, F401

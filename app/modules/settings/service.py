"""Ayarlar iş kuralları. İşlevler `user_id` alır, `current_user`'a bakmaz.

Kariyer profili `core.profile`, kimlik bilgileri `core.credentials`, parola değişimi
`modules.auth.service.set_password` üzerinden yapılır. Veri dışa aktarımı ve hesap silme `data.py` içindedir.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import func, select, update

from app.core import audit, credentials, http, prefs, skills
from app.core import notify as core_notify
from app.core.enums import Language
from app.core.errors import DomainError, NotFoundError
from app.core.notify import MUTED_PREF_KEY
from app.core.pagination import Page
from app.core.profile import CareerProfile, get_career_profile, set_career_profile
from app.core.text import fold, is_valid_email, normalize_email, normalize_ws, tr_lower, tr_sort_key
from app.core.timeutil import is_valid_timezone, month_bounds
from app.extensions import db
from app.integrations.llm import service as llm
from app.models.system import LLMCall
from app.models.user import LoginAttempt, User
from app.modules.auth import service as auth_service
from app.security import crypto, ratelimit

logger = logging.getLogger(__name__)

DOCUMENT_LANGUAGE_PREF = "documents.language"
#: Susturulan bildirim kümeleri; anahtarın tek tanımı çekirdektedir (`core.notify` bildirimi yazarken okur).
MUTED_NOTIFICATIONS_PREF = MUTED_PREF_KEY
#: Yapay zekâ ayar formunun kalıcı adresi: `url_for(AI_SETTINGS_ENDPOINT, _anchor=AI_SETTINGS_ANCHOR)`.
AI_SETTINGS_ENDPOINT = "settings.ai"
AI_SETTINGS_ANCHOR = "ayarlar"
ZERUH_SERVICE = "zeruh"
MAX_CUSTOM_SKILLS = 500
MAX_ALIASES = 12
_TERM_MAX_LENGTH = 120
_SECRET_MAX_LENGTH = 500
SALARY_CURRENCIES = ("TRY", "USD", "EUR", "GBP")


def get_user(user_id: int) -> User:
    user = db.session.get(User, user_id)
    if user is None:
        raise NotFoundError("Kullanıcı bulunamadı.")
    return user


# --- Profil -----------------------------------------------------------------------------------------


def document_language(user_id: int) -> str:
    """Yeni belgelerin (CV, ön yazı) varsayılan dili: "tr" | "en"."""
    value = prefs.get_pref(user_id, DOCUMENT_LANGUAGE_PREF, Language.TR.value)
    return value if value in {item.value for item in Language} else Language.TR.value


def update_profile(user_id: int, *, display_name: str, timezone: str, language: str) -> User:
    user = get_user(user_id)
    if not is_valid_timezone(timezone):
        raise DomainError("Geçerli bir saat dilimi seçin.", code="timezone_invalid")
    if language not in {item.value for item in Language}:
        raise DomainError("Geçerli bir belge dili seçin.", code="language_invalid")
    user.display_name = normalize_ws(display_name)[:120]
    user.timezone = timezone
    prefs.set_pref(user_id, DOCUMENT_LANGUAGE_PREF, language, commit=False)
    db.session.commit()
    return user


def confirm_password(
    user: User, password: str, ip: str | None = None, *, message: str = "Geçerli parolanız hatalı."
) -> None:
    """Parola soran işlemlerde kimliği doğrular; giriş sayfasıyla aynı deneme sınırına bağlıdır.

    Sınır olmasa açık bir oturumu ele geçiren kişi parolayı bu uçlardan sınırsız deneyebilirdi.
    Hatalı deneme kaydedilir (commit eder); çağıran bu yüzden başka değişiklikten önce çağırır.
    """
    state = ratelimit.check(ip, user.email)
    if not state.allowed and not state.soft:
        raise DomainError(
            f"Çok fazla hatalı parola denemesi. {state.retry_after_minutes} dakika sonra yeniden deneyin.",
            code="password_throttled",
            status_code=429,
        )
    if user.check_password(password or ""):
        return
    ratelimit.record(ip, user.email, False)
    raise DomainError(message, code="password_wrong", status_code=403)


def change_email(user_id: int, new_email: str, password: str, ip: str | None = None) -> User:
    """Giriş e-postasını değiştirir; geçerli parola ile doğrulanır."""
    user = get_user(user_id)
    confirm_password(user, password, ip)
    email = normalize_email(new_email)
    if not is_valid_email(email):
        raise DomainError("Geçerli bir e-posta adresi girin.", code="email_invalid")
    if email == user.email:
        return user
    if auth_service.get_user_by_email(email) is not None:
        # Adresin başka bir hesapta olduğu söylenmez (hesap varlığı sızmasın).
        raise DomainError("Bu e-posta adresi kullanılamıyor.", code="email_taken", status_code=409)
    # Giriş denemeleri hesaba değil adrese bağlıdır (`LoginAttempt.user_id` yok). Eski adresle yazılanlar
    # yeni adrese taşınır; yoksa son girişler listesi, dışa aktarım ve hesap silme onları göremezdi.
    db.session.execute(update(LoginAttempt).where(LoginAttempt.email == user.email).values(email=email))
    user.email = email
    audit.record("settings.email_changed", user_id=user.id, target_type="user", target_id=user.id)
    db.session.commit()
    return user


def change_password(user_id: int, current_password: str, new_password: str, ip: str | None = None) -> User:
    """Parolayı değiştirir. Tüm oturumlar düşer; çağıran geçerli oturumu yeniden kurar."""
    user = get_user(user_id)
    confirm_password(user, current_password, ip)
    if current_password == new_password:
        raise DomainError("Yeni parola eskisinden farklı olmalı.", code="password_same")
    auth_service.set_password(user, new_password)
    return user


@dataclass(frozen=True, slots=True)
class MfaStatus:
    enabled: bool
    enabled_at: Any = None
    codes_left: int = 0


def mfa_status(user_id: int) -> MfaStatus:
    user = get_user(user_id)
    if not user.mfa_enabled:
        return MfaStatus(enabled=False)
    return MfaStatus(
        enabled=True, enabled_at=user.mfa_enabled_at, codes_left=auth_service.recovery_codes_left(user)
    )


def renew_recovery_codes(user_id: int, password: str, ip: str | None = None) -> list[str]:
    """Kurtarma kodlarını yeniler (parola ister); eski kodlar geçersiz olur."""
    user = get_user(user_id)
    confirm_password(user, password, ip)
    return auth_service.mfa_regenerate_codes(user, ip)


def reset_own_mfa(user_id: int, password: str, ip: str | None = None) -> User:
    """Doğrulama uygulamasını değiştirmek için kurulumu siler (parola ister); tüm oturumlar kapanır.

    Doğrulama zorunlu olduğundan kullanıcı sonraki girişinde yeniden kurar.
    """
    user = get_user(user_id)
    confirm_password(user, password, ip)
    auth_service.mfa_clear(user)
    audit.record("settings.mfa_reset", user_id=user.id, target_type="user", target_id=user.id, ip=ip)
    db.session.commit()
    return user


def end_all_sessions(user_id: int) -> User:
    """Kullanıcının tüm oturumlarını geçersiz kılar (çağıran isterse geçerli oturumu yeniden kurar)."""
    user = get_user(user_id)
    user.rotate_session_nonce()
    audit.record("settings.sessions_ended", user_id=user.id, target_type="user", target_id=user.id)
    db.session.commit()
    return user


def recent_sign_ins(user_id: int, limit: int = 15) -> list[LoginAttempt]:
    """Bu hesabın e-postasıyla yapılan son giriş denemeleri (başarısızlar dahil)."""
    user = get_user(user_id)
    stmt = (
        select(LoginAttempt)
        .where(LoginAttempt.email == user.email)
        .order_by(LoginAttempt.at.desc(), LoginAttempt.id.desc())
        .limit(limit)
    )
    return list(db.session.scalars(stmt))


# --- Kariyer profili --------------------------------------------------------------------------------


def career_profile(user_id: int) -> CareerProfile:
    return get_career_profile(user_id)


def save_career_profile(user_id: int, data: dict[str, Any]) -> CareerProfile:
    """Form verisinden profili kurar ve kaydeder. Tanınmayan değerleri profil modeli kendisi ayıklar."""
    profile = CareerProfile(**data)
    profile.skills = [skills.canonical(name) or name for name in profile.skills]
    set_career_profile(user_id, profile)
    return profile


@dataclass(frozen=True, slots=True)
class SkillSuggestion:
    name: str
    domain: str


def suggest_skills(user_id: int, query: str, limit: int = 12) -> list[SkillSuggestion]:
    """Otomatik tamamlama: kullanıcının kendi terimleri başta, sonra sözlük."""
    needle = tr_lower(normalize_ws(query))
    if len(needle) < 2:
        return []
    own = [
        SkillSuggestion(item.name, skills.domain_label(skills.CUSTOM_DOMAIN))
        for item in custom_skills(user_id)
        if needle in tr_lower(item.name) or any(needle in tr_lower(alias) for alias in item.aliases)
    ]
    found = [
        SkillSuggestion(s.name, skills.domain_label(s.domain)) for s in skills.search_skills(query, limit)
    ]
    seen: set[str] = set()
    merged = []
    for item in [*own, *found]:
        key = tr_lower(item.name)
        if key not in seen:
            seen.add(key)
            merged.append(item)
    return merged[:limit]


# --- Özel beceri terimleri --------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class CustomSkill:
    name: str
    aliases: list[str] = field(default_factory=list)
    domain: str | None = None

    def to_json(self) -> dict[str, Any]:
        return {"name": self.name, "aliases": list(self.aliases), "domain": self.domain}


def _clean_term(value: Any) -> str:
    return normalize_ws(str(value or ""))[:_TERM_MAX_LENGTH]


def _clean_aliases(raw: Any, name: str) -> list[str]:
    if isinstance(raw, str):
        raw = raw.replace("\n", ",").split(",")
    seen = {tr_lower(name)}
    aliases: list[str] = []
    for item in raw or []:
        alias = _clean_term(item)
        if alias and tr_lower(alias) not in seen:
            seen.add(tr_lower(alias))
            aliases.append(alias)
    return aliases[:MAX_ALIASES]


def custom_skills(user_id: int) -> list[CustomSkill]:
    """Kullanıcının kendi terimleri, ada göre sıralı. Eski biçimli (düz metin) kayıtlar da okunur."""
    raw = prefs.get_pref(user_id, skills.CUSTOM_PREFERENCE_KEY, [])
    items: dict[str, CustomSkill] = {}
    for entry in raw if isinstance(raw, list) else []:
        if isinstance(entry, str):
            name, aliases, domain = _clean_term(entry), [], None
        elif isinstance(entry, dict):
            name = _clean_term(entry.get("name"))
            aliases = _clean_aliases(entry.get("aliases"), name)
            domain = entry.get("domain") if entry.get("domain") in skills.DOMAINS else None
        else:
            continue
        if name:
            items.setdefault(tr_lower(name), CustomSkill(name, aliases, domain))
    return sorted(items.values(), key=lambda item: tr_sort_key(item.name))


def custom_skill_page(
    user_id: int, query: str = "", *, page: int = 1, per_page: int = 50
) -> Page[CustomSkill]:
    """Terim listesinin bir sayfası; `query` terim adında ve eş anlamlılarda (Türkçe duyarsız) aranır.

    Terimler tek bir tercih kaydında durduğu için sayfalama bellekte yapılır (en çok 500 terim).
    """
    items = custom_skills(user_id)
    needle = fold(normalize_ws(query))
    if needle:
        items = [
            item
            for item in items
            if needle in fold(item.name) or any(needle in fold(alias) for alias in item.aliases)
        ]
    page = max(1, page)
    start = (page - 1) * per_page
    args = {"q": normalize_ws(query)} if needle else {}
    return Page(
        items=items[start : start + per_page], page=page, per_page=per_page, total=len(items), args=args
    )


def _write_custom_skills(user_id: int, items: list[CustomSkill]) -> None:
    prefs.set_pref(user_id, skills.CUSTOM_PREFERENCE_KEY, [item.to_json() for item in items])


def save_custom_skill(user_id: int, name: str, aliases: Any = None, domain: str | None = None) -> CustomSkill:
    """Terimi ekler; aynı adla kayıt varsa günceller."""
    name = _clean_term(name)
    if len(name) < 2:
        raise DomainError("Terim en az 2 karakter olmalı.", code="skill_short")
    known = skills.canonical(name)
    if known is not None:
        raise DomainError(
            f"“{known}” beceri sözlüğünde zaten var; ayrıca eklemeniz gerekmez.", code="skill_known"
        )
    item = CustomSkill(name, _clean_aliases(aliases, name), domain if domain in skills.DOMAINS else None)
    current = [row for row in custom_skills(user_id) if tr_lower(row.name) != tr_lower(name)]
    if len(current) >= MAX_CUSTOM_SKILLS:
        raise DomainError(f"En çok {MAX_CUSTOM_SKILLS} terim eklenebilir.", code="skill_limit")
    _write_custom_skills(user_id, [*current, item])
    return item


def delete_custom_skill(user_id: int, name: str) -> bool:
    key = tr_lower(_clean_term(name))
    current = custom_skills(user_id)
    kept = [row for row in current if tr_lower(row.name) != key]
    if len(kept) == len(current):
        return False
    _write_custom_skills(user_id, kept)
    return True


# --- Bildirim tercihleri ----------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class NotificationGroup:
    key: str
    label: str
    description: str
    icon: str


#: Bildirim türü `<küme>.<ad>` biçimindedir (ör. "jobs.saved_search"); tercih küme düzeyinde tutulur.
NOTIFICATION_GROUPS: tuple[NotificationGroup, ...] = (
    NotificationGroup(
        "applications",
        "Başvurular",
        "Bir başvuruya yanıt geldiğinde ya da uzun süre yanıt gelmediğinde.",
        "kanban",
    ),
    NotificationGroup(
        "jobs",
        "İlanlar",
        "Kayıtlı aramalara uyan yeni ilanlar, e-posta uyarıları ve sayfa takibi.",
        "briefcase",
    ),
    NotificationGroup(
        "outreach", "Gönderim", "Kampanya durduğunda ya da bir ileti için kararınız gerektiğinde.", "send"
    ),
    NotificationGroup("reminders", "Hatırlatmalar", "Zamanı gelen hatırlatmalar.", "bell"),
)
_GROUP_KEYS = frozenset(group.key for group in NOTIFICATION_GROUPS)


def muted_notification_groups(user_id: int) -> set[str]:
    raw = prefs.get_pref(user_id, MUTED_NOTIFICATIONS_PREF, [])
    return {item for item in raw if item in _GROUP_KEYS} if isinstance(raw, list) else set()


def set_enabled_notification_groups(user_id: int, enabled: list[str] | set[str]) -> set[str]:
    """Açık kalacak kümeleri alır; diğerleri susturulur. Susturulan kümeleri döner."""
    muted = sorted(_GROUP_KEYS - set(enabled))
    prefs.set_pref(user_id, MUTED_NOTIFICATIONS_PREF, muted)
    return set(muted)


def wants_notification(user_id: int, kind: str) -> bool:
    """Kullanıcı bu türde bildirim istiyor mu? Tanınmayan türler her zaman iletilir.

    Tercihi uygulayan yer `core.notify.notify`'dır: bildirim satırını yalnız o yazar ve susturulmuş
    kümeye satır eklemez. Bu modül tercihi yalnız kaydeder ve gösterir.
    """
    return core_notify.wants_notification(user_id, kind)


# --- Yapay zekâ -------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class LLMSettings:
    configured: bool = False
    #: Kayıt var ama çözülemiyor; yeniden girilmesi gerekir.
    unreadable: bool = False
    #: Kayıtlı sağlayıcı bu kullanıcı için kullanılabilir mi (izne bağlı sağlayıcıda izin kalkmış olabilir).
    usable: bool = True
    #: Sunucudaki Claude oturumu bu kullanıcıya açık mı (yönetici izni + kurulum ayarı).
    terminal_allowed: bool = False
    provider: str = ""
    provider_label: str = ""
    key_mask: str = ""
    base_url: str = ""
    model_fast: str = ""
    model_smart: str = ""
    monthly_budget_usd: float | None = None


#: İzne bağlı sağlayıcının adı (`integrations/llm/claude_cli.py`).
TERMINAL_PROVIDER = "claude_cli"


def _llm_credential(user_id: int) -> dict[str, Any] | None:
    return credentials.get_credential(user_id, llm.CREDENTIAL_SERVICE)


def _provider_spec(name: str, user_id: int | None = None) -> llm.ProviderSpec | None:
    return next((spec for spec in llm.providers(user_id) if spec.name == name), None)


def _budget(raw: Any) -> float | None:
    if raw in (None, ""):
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    return value if value >= 0 else None


def llm_settings(user_id: int) -> LLMSettings:
    """Gösterim için ayarlar. API anahtarı yalnız maskeli döner; düz hali bu işlevden çıkmaz."""
    try:
        stored = _llm_credential(user_id)
    except credentials.CredentialError:
        return LLMSettings(unreadable=True)
    terminal = _provider_spec(TERMINAL_PROVIDER, user_id) is not None
    if not stored:
        return LLMSettings(terminal_allowed=terminal)
    provider = str(stored.get("provider") or "")
    spec = _provider_spec(provider, user_id)
    return LLMSettings(
        configured=True,
        usable=spec is not None,
        terminal_allowed=terminal,
        provider=provider,
        provider_label=spec.label if spec else provider,
        key_mask=crypto.mask_secret(str(stored.get("api_key") or "")),
        base_url=str(stored.get("base_url") or ""),
        model_fast=str(stored.get("model_fast") or ""),
        model_smart=str(stored.get("model_smart") or ""),
        monthly_budget_usd=_budget(stored.get("monthly_budget_usd")),
    )


def save_llm_settings(
    user_id: int,
    *,
    provider: str,
    api_key: str = "",
    base_url: str = "",
    model_fast: str = "",
    model_smart: str = "",
    monthly_budget_usd: float | None = None,
) -> None:
    """Kimlik bilgisini ("llm") sözleşmedeki biçimde yazar. Boş anahtar, sağlayıcı aynıysa korunur."""
    spec = _provider_spec(provider, user_id)
    if spec is None:
        # İzne bağlı sağlayıcı (sunucudaki Claude) izni olmayan kullanıcı için "yok" sayılır.
        raise DomainError("Geçerli bir sağlayıcı seçin.", code="llm_provider")
    try:
        stored = _llm_credential(user_id) or {}
    except credentials.CredentialError:
        stored = {}
    key = (api_key or "").strip()[:_SECRET_MAX_LENGTH]
    address = (base_url or "").strip()[:_SECRET_MAX_LENGTH]
    if not key and stored.get("provider") == provider:
        key = str(stored.get("api_key") or "")
        # Kayıtlı anahtar yeni bir adrese kendiliğinden gönderilmez: oturumu ele geçiren biri adresi
        # kendi sunucusuna çevirip anahtarı okuyamasın.
        if key and address != str(stored.get("base_url") or ""):
            raise DomainError(
                "Uç adresi değiştiği için API anahtarını yeniden girin.", code="llm_key_required"
            )
    if spec.needs_key and not key:
        raise DomainError("Bu sağlayıcı için API anahtarı gerekir.", code="llm_key_missing")
    if address and not (address.lower().startswith("https://") and http.is_public_url(address)):
        # API anahtarı bu adrese gönderilir: şifresiz (http) ya da iç ağdaki adres kabul edilmez.
        raise DomainError(
            "Adres kullanılamıyor. Yalnız herkese açık, https:// ile başlayan adresler kabul edilir.",
            code="llm_base_url",
        )
    if monthly_budget_usd is not None and monthly_budget_usd < 0:
        raise DomainError("Aylık bütçe sıfırdan küçük olamaz.", code="llm_budget")
    fast = normalize_ws(model_fast)[:100] or spec.default_fast
    smart = normalize_ws(model_smart)[:100] or spec.default_smart
    if not fast:
        # Uyumlu (OpenAI biçimli) uçlarda model adı hizmete göre değişir; önerilen bir varsayılan yoktur.
        raise DomainError(
            "Bu sağlayıcının önerilen modeli yok. Hızlı model adını yazın.", code="llm_model_fast"
        )
    if not smart:
        raise DomainError(
            "Bu sağlayıcının önerilen modeli yok. Güçlü model adını yazın.", code="llm_model_smart"
        )
    payload = {
        "provider": provider,
        "api_key": key,
        "base_url": address,
        "model_fast": fast,
        "model_smart": smart,
        "monthly_budget_usd": monthly_budget_usd,
    }
    credentials.set_credential(user_id, llm.CREDENTIAL_SERVICE, payload, commit=False)
    audit.record("settings.llm_saved", user_id=user_id, data={"provider": provider})
    db.session.commit()


def delete_llm_settings(user_id: int) -> bool:
    removed = credentials.delete_credential(user_id, llm.CREDENTIAL_SERVICE, commit=False)
    if removed:
        audit.record("settings.llm_deleted", user_id=user_id)
    db.session.commit()
    return removed


@dataclass(frozen=True, slots=True)
class LLMUsage:
    spend_usd: float
    budget_usd: float | None
    calls: int
    input_tokens: int
    output_tokens: int
    #: (özellik, çağrı sayısı, maliyet) satırları, maliyete göre azalan.
    by_feature: list[tuple[str, int, float]]
    recent: list[LLMCall]


def llm_usage(user_id: int, recent_limit: int = 10) -> LLMUsage:
    """Bu ayın (UTC) kullanım özeti; bütçe hesabıyla aynı pencere."""
    start, end = month_bounds(tz="UTC")
    in_month = (LLMCall.user_id == user_id, LLMCall.created_at >= start, LLMCall.created_at < end)
    calls, tokens_in, tokens_out, spend = db.session.execute(
        select(
            func.count(LLMCall.id),
            func.coalesce(func.sum(LLMCall.input_tokens), 0),
            func.coalesce(func.sum(LLMCall.output_tokens), 0),
            func.coalesce(func.sum(LLMCall.cost_usd), 0.0),
        ).where(*in_month)
    ).one()
    features = db.session.execute(
        select(LLMCall.feature, func.count(LLMCall.id), func.coalesce(func.sum(LLMCall.cost_usd), 0.0))
        .where(*in_month)
        .group_by(LLMCall.feature)
        .order_by(func.sum(LLMCall.cost_usd).desc(), LLMCall.feature)
    ).all()
    recent = db.session.scalars(
        select(LLMCall).where(LLMCall.user_id == user_id).order_by(LLMCall.id.desc()).limit(recent_limit)
    ).all()
    try:
        budget = llm.monthly_budget(user_id)
    except credentials.CredentialError:
        budget = None
    return LLMUsage(
        spend_usd=float(spend or 0.0),
        budget_usd=budget,
        calls=int(calls or 0),
        input_tokens=int(tokens_in or 0),
        output_tokens=int(tokens_out or 0),
        by_feature=[(str(name), int(count), float(cost or 0.0)) for name, count, cost in features],
        recent=list(recent),
    )


# --- Entegrasyonlar ---------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SecretView:
    configured: bool = False
    unreadable: bool = False
    mask: str = ""


def zeruh_key(user_id: int) -> SecretView:
    try:
        stored = credentials.get_credential(user_id, ZERUH_SERVICE)
    except credentials.CredentialError:
        return SecretView(unreadable=True)
    key = str((stored or {}).get("api_key") or "")
    return SecretView(configured=bool(key), mask=crypto.mask_secret(key))


def save_zeruh_key(user_id: int, api_key: str) -> None:
    key = (api_key or "").strip()
    if not key:
        raise DomainError("API anahtarını girin.", code="zeruh_key_missing")
    if len(key) > _SECRET_MAX_LENGTH:
        raise DomainError("API anahtarı çok uzun.", code="zeruh_key_long")
    credentials.set_credential(user_id, ZERUH_SERVICE, {"api_key": key}, commit=False)
    audit.record("settings.zeruh_saved", user_id=user_id)
    db.session.commit()


def delete_zeruh_key(user_id: int) -> bool:
    removed = credentials.delete_credential(user_id, ZERUH_SERVICE, commit=False)
    if removed:
        audit.record("settings.zeruh_deleted", user_id=user_id)
    db.session.commit()
    return removed

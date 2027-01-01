"""Yönetim iş kuralları: kullanıcılar, davetler, ortak ilan kaynağı anahtarları ve salt-okunur genel bakışlar.

Yönetici yalnız hesap durumunu ve sistem düzeyi ayarları yönetir. Buradaki hiçbir işlev başka bir
kullanıcının özel verisini (şirket, başvuru, CV, posta, iş günlüğü ya da sonucu) döndürmez.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from flask import current_app
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from sqlalchemy import Select, func, or_, select

from app.core import audit, credentials, tasks
from app.core.enums import TaskStatus
from app.core.errors import DomainError, NotFoundError
from app.core.search import text_match
from app.core.text import normalize_email, normalize_ws
from app.core.timeutil import utcnow
from app.extensions import db
from app.integrations import job_sources
from app.models.job import JobSourceState
from app.models.system import TaskRun
from app.models.user import AuditLog, Invite, User
from app.modules.auth import service as auth_service
from app.security import crypto

logger = logging.getLogger(__name__)

RESET_TOKEN_SALT = "admin.password-reset"  # noqa: S105 - imza ayırıcı etiketi, parola değil
RESET_TOKEN_MAX_AGE = 24 * 3600
#: Parola sıfırlama bağlantısının açıldığı uç (kimlik modülü sunar; yoksa bağlantı üretilmez).
RESET_ENDPOINT = "auth.reset_password"
MAX_QUERY_LENGTH = 100
_FIELD_MAX_LENGTH = 500


# --- Kullanıcılar -----------------------------------------------------------------------------------


def clean_query(raw: str | None) -> str:
    return normalize_ws(raw or "")[:MAX_QUERY_LENGTH]


def users_query(query: str = "") -> Select[Any]:
    """Kullanıcı listesi; e-posta ya da görünen ada göre aranır."""
    stmt = select(User).order_by(User.is_active.desc(), User.email)
    if query:
        needle = normalize_email(query) or query
        # E-posta küçük harfle saklanır; görünen ad Türkçe duyarlı aranır ("ışık" -> "IŞIK", "Işık").
        stmt = stmt.where(or_(text_match(User.email, needle), text_match(User.display_name, query)))
    return stmt


def user_counts() -> dict[str, int]:
    total, active, admins = db.session.execute(
        select(
            func.count(User.id),
            func.coalesce(func.sum(User.is_active.cast(db.Integer)), 0),
            func.coalesce(func.sum((User.is_admin & User.is_active).cast(db.Integer)), 0),
        )
    ).one()
    return {"total": int(total), "active": int(active), "admins": int(admins)}


def get_user(user_id: int) -> User:
    user = db.session.get(User, user_id)
    if user is None:
        raise NotFoundError("Kullanıcı bulunamadı.")
    return user


def _other_active_admins(user_id: int) -> int:
    stmt = (
        select(func.count())
        .select_from(User)
        .where(User.is_admin.is_(True), User.is_active.is_(True), User.id != user_id)
    )
    return int(db.session.scalar(stmt) or 0)


def _guard_last_admin(user: User) -> None:
    """Etkin son yönetici yetkisini ya da hesabını kaybederse sistemi yönetecek kimse kalmaz."""
    if user.is_admin and user.is_active and _other_active_admins(user.id) == 0:
        raise DomainError(
            "Bu hesap etkin tek yönetici. Önce başka bir kullanıcıyı yönetici yapın.",
            code="last_admin",
            status_code=409,
        )


def set_active(actor_id: int, user_id: int, active: bool) -> User:
    """Hesabı açar ya da kapatır. Kapatılan hesabın oturumları düşer, sıradaki ve çalışan işleri durur."""
    user = get_user(user_id)
    if user.is_active == bool(active):
        return user
    if not active:
        if user.id == actor_id:
            raise DomainError("Kendi hesabınızı buradan kapatamazsınız.", code="self_deactivate")
        _guard_last_admin(user)
        user.rotate_session_nonce()
        # Sıradaki işler hemen iptal olur; çalışan iş bir sonraki `ctx.cancelled` denetiminde durur.
        tasks.cancel_user_runs(user.id, commit=False)
    user.is_active = bool(active)
    audit.record(
        "admin.user_activated" if active else "admin.user_deactivated",
        user_id=actor_id,
        target_type="user",
        target_id=user.id,
    )
    db.session.commit()
    return user


def set_admin(actor_id: int, user_id: int, is_admin: bool) -> User:
    """Yönetici yetkisi verir ya da geri alır (etkin son yöneticinin yetkisi alınamaz)."""
    user = get_user(user_id)
    if user.is_admin == bool(is_admin):
        return user
    if not is_admin:
        _guard_last_admin(user)
    user.is_admin = bool(is_admin)
    audit.record(
        "admin.admin_granted" if is_admin else "admin.admin_revoked",
        user_id=actor_id,
        target_type="user",
        target_id=user.id,
    )
    db.session.commit()
    return user


def end_sessions(actor_id: int, user_id: int) -> User:
    """Kullanıcının tüm açık oturumlarını kapatır (parolası değişmez)."""
    user = get_user(user_id)
    user.rotate_session_nonce()
    audit.record("admin.sessions_ended", user_id=actor_id, target_type="user", target_id=user.id)
    db.session.commit()
    return user


def unlock_account(actor_id: int, user_id: int) -> User:
    """Art arda hatalı giriş yüzünden kilitlenen hesabın kilidini kaldırır."""
    user = get_user(user_id)
    if user.locked_at is None and not user.failed_logins:
        return user
    auth_service.unlock(user)
    audit.record("admin.account_unlocked", user_id=actor_id, target_type="user", target_id=user.id)
    db.session.commit()
    return user


def reset_mfa(actor_id: int, user_id: int) -> User:
    """İki adımlı doğrulamayı sıfırlar (telefonunu kaybeden kullanıcı için); oturumları kapanır.

    Kullanıcı sonraki girişinde doğrulamayı yeniden kurmak zorundadır.
    """
    user = get_user(user_id)
    auth_service.mfa_clear(user)
    audit.record("admin.mfa_reset", user_id=actor_id, target_type="user", target_id=user.id)
    db.session.commit()
    return user


def set_ai_terminal(actor_id: int, user_id: int, allowed: bool) -> User:
    """Kullanıcının sunucudaki Claude oturumunu (abonelik) kullanma iznini verir ya da geri alır."""
    user = get_user(user_id)
    if user.ai_terminal_allowed == bool(allowed):
        return user
    user.ai_terminal_allowed = bool(allowed)
    audit.record(
        "admin.ai_terminal_granted" if allowed else "admin.ai_terminal_revoked",
        user_id=actor_id,
        target_type="user",
        target_id=user.id,
    )
    db.session.commit()
    return user


# --- Parola sıfırlama belirteci ---------------------------------------------------------------------


def _reset_serializer() -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(current_app.config["SECRET_KEY"], salt=RESET_TOKEN_SALT)


def issue_password_reset(actor_id: int, user_id: int) -> str:
    """Kullanıcı için 24 saat geçerli, tek kullanımlık parola sıfırlama belirteci üretir.

    Belirteç oturum damgasını taşır: parola değişince (ya da oturumlar kapatılınca) geçersiz kalır.
    Yönetici parolayı görmez ve belirlemez; bağlantıyı kullanıcıya kendisi iletir.
    """
    user = get_user(user_id)
    if not user.is_active:
        raise DomainError("Kapalı hesap için sıfırlama bağlantısı üretilemez.", code="user_inactive")
    token = _reset_serializer().dumps({"u": user.id, "n": user.session_nonce})
    audit.record("admin.password_reset_issued", user_id=actor_id, target_type="user", target_id=user.id)
    db.session.commit()
    return token


def verify_password_reset(token: str | None) -> User:
    """Belirtecin kullanıcısı; geçersiz, süresi dolmuş ya da kullanılmışsa `DomainError`."""
    invalid = DomainError(
        "Sıfırlama bağlantısı geçersiz ya da süresi dolmuş.", code="reset_invalid", status_code=404
    )
    try:
        payload = _reset_serializer().loads(token or "", max_age=RESET_TOKEN_MAX_AGE)
    except (BadSignature, SignatureExpired) as exc:
        raise invalid from exc
    user = db.session.get(User, payload.get("u")) if isinstance(payload, dict) else None
    if user is None or not user.is_active or user.session_nonce != payload.get("n"):
        raise invalid
    return user


def redeem_password_reset(token: str | None, new_password: str) -> User:
    """Belirteçle yeni parolayı kaydeder; oturum damgası değiştiği için belirteç yeniden kullanılamaz."""
    user = verify_password_reset(token)
    auth_service.set_password(user, new_password)
    return user


# --- Davetler ---------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class InviteRow:
    invite: Invite
    #: "usable" | "used" | "expired"
    state: str
    created_by: str
    used_by: str


def invite_counts(now: datetime | None = None) -> dict[str, int]:
    now = now or utcnow()
    usable = db.session.scalar(
        select(func.count()).select_from(Invite).where(Invite.used_at.is_(None), Invite.expires_at > now)
    )
    used = db.session.scalar(select(func.count()).select_from(Invite).where(Invite.used_at.is_not(None)))
    return {"usable": int(usable or 0), "used": int(used or 0)}


def invites_query() -> Select[Any]:
    return select(Invite).order_by(Invite.id.desc())


def invite_rows(invites: list[Invite], now: datetime | None = None) -> list[InviteRow]:
    """Davetleri durumları ve ilgili kullanıcı adresleriyle birlikte verir (tek ek sorgu)."""
    now = now or utcnow()
    user_ids = {uid for row in invites for uid in (row.created_by_id, row.used_by_id) if uid is not None}
    emails: dict[int, str] = {}
    if user_ids:
        emails = dict(db.session.execute(select(User.id, User.email).where(User.id.in_(user_ids))).all())
    rows = []
    for invite in invites:
        state = "used" if invite.is_used else ("usable" if invite.is_usable(now) else "expired")
        rows.append(
            InviteRow(
                invite=invite,
                state=state,
                created_by=emails.get(invite.created_by_id or 0, ""),
                used_by=emails.get(invite.used_by_id or 0, ""),
            )
        )
    return rows


def create_invite(actor_id: int, *, email: str | None, days: int) -> Invite:
    return auth_service.create_invite(actor_id, email=email or None, days=days)


def revoke_invite(actor_id: int, invite_id: int) -> None:
    """Kullanılmamış daveti siler. Kullanılmış davet, kimin nasıl katıldığının kaydı olarak kalır."""
    invite = db.session.get(Invite, invite_id)
    if invite is None:
        raise NotFoundError("Davet bulunamadı.")
    if invite.is_used:
        raise DomainError("Kullanılmış davet iptal edilemez.", code="invite_used", status_code=409)
    db.session.delete(invite)
    audit.record("admin.invite_revoked", user_id=actor_id, target_type="invite", target_id=invite_id)
    db.session.commit()


# --- Ortak ilan kaynağı anahtarları -----------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class KeyField:
    name: str
    label: str
    secret: bool
    required: bool
    help: str
    #: Gösterilecek değer: gizli alanlarda maskeli, diğerlerinde olduğu gibi; kayıt yoksa boş.
    display: str

    @property
    def key(self) -> str:
        """Anahtar satırındaki ad (`API_KEY`). Alan adı ASCII bir tanımlayıcıdır; Türkçe büyük harf kuralı
        (`i` -> `İ`) burada uygulanmaz."""
        return self.name.upper()


@dataclass(frozen=True, slots=True)
class SourceKey:
    name: str
    label: str
    service: str
    configured: bool
    #: Kayıt var ama çözülemiyor (uygulama anahtarı değişmiş): yeniden girilmesi gerekir.
    unreadable: bool
    fields: list[KeyField] = field(default_factory=list)


def _credential_service(provider: Any) -> str | None:
    explicit = getattr(provider, "credential_service", None)
    if explicit:
        return str(explicit)
    return f"jobs.{provider.name}" if getattr(provider, "needs_key", False) else None


def _key_providers() -> list[tuple[Any, str]]:
    found = []
    for provider in job_sources.list_providers():
        service = _credential_service(provider)
        if service and getattr(provider, "credential_fields", ()):
            found.append((provider, service))
    return sorted(found, key=lambda item: item[1])


def _stored_setting(service: str) -> tuple[dict[str, Any], bool]:
    """(kayıtlı değer, çözülemedi mi). Değer bu modülün dışına çıkmaz."""
    try:
        return credentials.get_system_setting(service) or {}, False
    except credentials.CredentialError:
        logger.warning("Sistem ayarı çözülemedi: %s", service)
        return {}, True


def source_keys() -> list[SourceKey]:
    """Anahtar isteyen kaynaklar ve alanları. Gizli değerler yalnız maskeli döner."""
    rows = []
    for provider, service in _key_providers():
        stored, unreadable = _stored_setting(service)
        fields = []
        for spec in provider.credential_fields:
            value = str(stored.get(spec.name) or "")
            fields.append(
                KeyField(
                    name=spec.name,
                    label=spec.label,
                    secret=bool(spec.secret),
                    required=bool(spec.required),
                    help=spec.help or "",
                    display=crypto.mask_secret(value) if spec.secret else value,
                )
            )
        rows.append(
            SourceKey(
                name=provider.name,
                label=provider.label,
                service=service,
                configured=bool(stored),
                unreadable=unreadable,
                fields=fields,
            )
        )
    return rows


def _key_provider(name: str) -> tuple[Any, str]:
    for provider, service in _key_providers():
        if provider.name == name:
            return provider, service
    raise NotFoundError("Bu kaynak anahtar kullanmıyor.")


def save_source_key(actor_id: int, name: str, values: dict[str, str]) -> None:
    """Kaynağın anahtarını yazar. Boş bırakılan gizli alan kayıtlı değerini korur."""
    provider, service = _key_provider(name)
    stored, _unreadable = _stored_setting(service)
    merged: dict[str, Any] = {}
    for spec in provider.credential_fields:
        submitted = normalize_ws(values.get(spec.name) or "")[:_FIELD_MAX_LENGTH]
        if submitted:
            merged[spec.name] = submitted
        elif spec.secret and stored.get(spec.name):
            merged[spec.name] = stored[spec.name]
        if spec.required and not merged.get(spec.name):
            raise DomainError(f"{spec.label} zorunludur.", code="source_key_missing")
    credentials.set_system_setting(service, merged, commit=False)
    audit.record("admin.source_key_saved", user_id=actor_id, target_type="job_source", data={"source": name})
    db.session.commit()


def delete_source_key(actor_id: int, name: str) -> bool:
    _provider, service = _key_provider(name)
    removed = credentials.delete_system_setting(service, commit=False)
    if removed:
        audit.record(
            "admin.source_key_deleted", user_id=actor_id, target_type="job_source", data={"source": name}
        )
    db.session.commit()
    return removed


@dataclass(frozen=True, slots=True)
class SourceState:
    name: str
    label: str
    audience: str
    needs_key: bool
    state: JobSourceState | None


def source_states() -> list[SourceState]:
    """Kayıtlı tüm ilan kaynakları ve son çalışma durumları (salt-okunur)."""
    states = {row.source: row for row in db.session.scalars(select(JobSourceState))}
    rows = [
        SourceState(
            name=provider.name,
            label=provider.label,
            audience=str(getattr(provider, "audience", "general")),
            needs_key=bool(getattr(provider, "needs_key", False)),
            state=states.get(provider.name),
        )
        for provider in job_sources.list_providers()
    ]
    return sorted(rows, key=lambda row: row.name)


# --- Arka plan işleri, denetim kaydı, sistem --------------------------------------------------------

#: `TaskRun.title` bilerek yok: başlıklar sahibinin verisinden kurulur (şirket adı, kampanya adı,
#: posta adresi, arama sözcüğü). Yönetici yalnız türden türetilen sabit etiketi görür.
TASK_COLUMNS = (
    TaskRun.id,
    TaskRun.kind,
    TaskRun.status,
    TaskRun.created_at,
    TaskRun.started_at,
    TaskRun.finished_at,
    User.email.label("owner_email"),
)

#: İş türü -> yönetim listesinde gösterilen sabit etiket. Listede olmayan tür, tür adıyla görünür.
TASK_KIND_LABELS: dict[str, str] = {
    "ats.analyze": "ATS denetimi",
    "companies.import": "Şirket içe aktarma",
    "companies.verify": "Adres doğrulama",
    "cover_letters.assist": "Ön yazı yardımı",
    "cv.parse_upload": "CV dosyasını okuma",
    "cv.render_pdf": "CV PDF üretimi",
    "cv.structure_upload": "CV içeriğini yapılandırma",
    "interviews.fetch_about": "Kurum bilgisi çekme",
    "interviews.generate": "Mülakat sorusu üretimi",
    "interviews.summarize": "Mülakat hazırlık özeti",
    "jobs.check_watch": "Takip edilen sayfayı denetleme",
    "jobs.detect_ats": "Şirketin başvuru sistemini bulma",
    "jobs.detect_board": "Kariyer sayfasından pano bulma",
    "jobs.fetch": "İlan çekimi",
    "jobs.import_url": "Bağlantıdan ilan alma",
    "jobs.live_search": "Canlı ilan araması",
    "jobs.refresh_trend": "Beceri boşluğu trendi hesaplama",
    "jobs.scan_alerts": "İlan uyarı postalarını tarama",
    "outreach.check_replies": "Yanıt denetimi",
    "outreach.opening": "Giriş cümlesi önerisi",
    "outreach.scan_sent": "Gönderilmiş postaları tarama",
    "outreach.send_now": "E-posta gönderimi",
    "outreach.send_selected": "Seçilenlere e-posta gönderimi",
    "outreach.verify_connection": "Posta hesabı bağlantı sınaması",
    "settings.export": "Veri dışa aktarımı",
    "settings.llm_test": "Yapay zekâ bağlantı sınaması",
}


def task_kind_label(kind: str | None) -> str:
    """Türün sabit etiketi; bilinmeyen tür kendi adıyla, boş tür "İş" olarak görünür."""
    name = str(kind or "")
    return TASK_KIND_LABELS.get(name, name or "İş")


def task_runs_query(status: str | None = None) -> Select[Any]:
    """Tüm kullanıcıların işleri: yalnız tür, durum, zamanlar ve sahibin e-postası.

    Başlık, günlük, sonuç ve hata metni seçilmez; bunlar işin sahibine ait veri içerir (başlık
    örneğin şirket adı ya da arama sözcüğü taşır). Listede `task_kind_label` etiketi gösterilir.
    """
    stmt = select(*TASK_COLUMNS).outerjoin(User, User.id == TaskRun.user_id).order_by(TaskRun.id.desc())
    if status in {item.value for item in TaskStatus}:
        stmt = stmt.where(TaskRun.status == TaskStatus(status))
    return stmt


def task_counts() -> dict[str, int]:
    rows = db.session.execute(select(TaskRun.status, func.count(TaskRun.id)).group_by(TaskRun.status))
    counts = {item.value: 0 for item in TaskStatus}
    counts.update({TaskStatus(status).value: int(total) for status, total in rows})
    return counts


def audit_query(action: str = "", email: str = "") -> Select[Any]:
    """Denetim kaydı, en yeni başta; eylem adına ve kullanıcının e-postasına göre süzülür."""
    stmt = (
        select(AuditLog, User.email.label("actor_email"))
        .outerjoin(User, User.id == AuditLog.user_id)
        .order_by(AuditLog.id.desc())
    )
    if action:
        stmt = stmt.where(text_match(AuditLog.action, action))
    if email:
        stmt = stmt.where(text_match(User.email, normalize_email(email) or email))
    return stmt


def system_overview() -> list[dict[str, Any]]:
    """Yapılandırmadan okunan, arayüzden değiştirilemeyen sistem ayarları (`ui.key_value` satırları)."""
    config = current_app.config
    modes = {
        "invite": "Yalnız davetle",
        "open": "Herkese açık",
        "closed": "Kapalı",
    }
    mode = str(config.get("REGISTRATION_MODE", ""))
    return [
        {
            "key": "KAYIT_KİPİ",
            "value": modes.get(mode, mode),
            "hint": "REGISTRATION_MODE ortam değişkeni; değiştirmek için sunucu yapılandırması düzenlenir.",
        },
        {"key": "ORTAM", "value": str(config.get("APP_ENV", "")), "hint": "APP_ENV"},
        {
            "key": "POSTA",
            "value": "Gerçek gönderim" if config.get("MAIL_BACKEND") == "smtp" else "Sahte (gönderilmez)",
            "hint": "MAIL_BACKEND; gerçek gönderim yalnız üretim ortamında etkindir.",
        },
        {
            "key": "İKİ_ADIMLI_DOĞRULAMA",
            "value": "Zorunlu" if config.get("MFA_REQUIRED") else "Zorunlu değil",
            "hint": "Kurulumu olmayan hesap giriş yapamaz; ortam değişkeniyle kapatılamaz.",
        },
        {
            "key": "TERMİNAL_YAPAY_ZEKÂSI",
            "value": "Açık (izin verilen kullanıcılara)" if config.get("CLAUDE_CLI_ENABLED") else "Kapalı",
            "hint": "CLAUDE_CLI_ENABLED; sunucuda oturumu açık Claude Code. İzinler Kullanıcılar sayfasında.",
        },
        {
            "key": "ARKA_PLAN",
            "value": "İstek içinde" if config.get("TASKS_IMMEDIATE") else "Ayrı işçi süreci",
            "hint": "TASKS_IMMEDIATE",
        },
    ]

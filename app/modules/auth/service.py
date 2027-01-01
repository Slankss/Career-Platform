"""Kimlik iş kuralları: kullanıcı oluşturma, giriş doğrulama, davet ve parola politikası."""

from __future__ import annotations

import logging
from datetime import timedelta
from functools import lru_cache

from sqlalchemy import or_, select, update
from sqlalchemy.exc import IntegrityError
from werkzeug.security import check_password_hash, generate_password_hash

from app.core import audit, files
from app.core.enums import RegistrationMode
from app.core.errors import DomainError
from app.core.text import is_valid_email, normalize_email, normalize_ws
from app.core.timeutil import utcnow
from app.extensions import db
from app.models.user import PASSWORD_MAX_LENGTH, PASSWORD_MIN_LENGTH, Invite, User
from app.security import crypto, mfa, ratelimit

logger = logging.getLogger(__name__)

INVITE_DEFAULT_DAYS = 7
INVITE_MAX_DAYS = 90
_MIN_DISTINCT_CHARS = 5


class InvalidCredentials(DomainError):
    """E-posta ya da parola hatalı (hangisi olduğu söylenmez)."""

    status_code = 401


class AccountLocked(DomainError):
    """Art arda hatalı giriş yüzünden kilitlenen hesap; kilidi yalnız yönetici kaldırır."""

    status_code = 403

    def __init__(self) -> None:
        super().__init__(
            "Bu hesap art arda hatalı giriş denemeleri yüzünden kilitlendi. Kilidi yalnız yönetici "
            "kaldırabilir; yöneticinize başvurun.",
            code="account_locked",
        )


class MfaError(DomainError):
    """Doğrulama kodu hatalı ya da doğrulama bilgisi kullanılamıyor."""

    status_code = 401


class LoginThrottled(DomainError):
    """Çok fazla hatalı deneme; `retry_after` saniye beklenmeli."""

    status_code = 429

    def __init__(self, retry_after: int):
        minutes = max(1, -(-retry_after // 60))
        super().__init__(f"Çok fazla hatalı deneme yapıldı. Yaklaşık {minutes} dakika sonra yeniden deneyin.")
        self.retry_after = retry_after


class ActionThrottled(DomainError):
    """Aynı adresten kısa sürede çok fazla kayıt ya da parola sıfırlama denemesi."""

    status_code = 429

    def __init__(self, retry_after: int):
        minutes = max(1, -(-retry_after // 60))
        super().__init__(
            f"Bu işlem kısa sürede çok kez denendi. Yaklaşık {minutes} dakika sonra yeniden deneyin.",
            code="throttled",
        )
        self.retry_after = retry_after


class RegistrationClosed(DomainError):
    status_code = 403


class InviteInvalid(DomainError):
    status_code = 404


def validate_password(password: str, *, email: str | None = None) -> None:
    """Parola politikasını uygular; uymuyorsa `DomainError` (Türkçe ileti) fırlatır."""
    if len(password or "") < PASSWORD_MIN_LENGTH:
        raise DomainError(f"Parola en az {PASSWORD_MIN_LENGTH} karakter olmalı.", code="password_short")
    if len(password) > PASSWORD_MAX_LENGTH:
        raise DomainError(f"Parola en fazla {PASSWORD_MAX_LENGTH} karakter olabilir.", code="password_long")
    if len(set(password)) < _MIN_DISTINCT_CHARS:
        raise DomainError("Parola çok basit; daha çeşitli karakterler kullanın.", code="password_weak")
    if email:
        email_norm = normalize_email(email)
        if password.lower() in {email_norm, email_norm.partition("@")[0]}:
            raise DomainError("Parola e-posta adresinizle aynı olamaz.", code="password_weak")


def get_user_by_email(email: str | None) -> User | None:
    email_norm = normalize_email(email)
    if not email_norm:
        return None
    return db.session.scalar(select(User).where(User.email == email_norm))


def create_user(
    email: str,
    password: str,
    *,
    display_name: str = "",
    is_admin: bool = False,
    timezone: str | None = None,
    commit: bool = True,
) -> User:
    """Kullanıcı oluşturur. E-posta küçük harfe çevrilip benzersizliği denetlenir."""
    email_norm = normalize_email(email)
    if not is_valid_email(email_norm):
        raise DomainError("Geçerli bir e-posta adresi girin.", code="email_invalid")
    validate_password(password, email=email_norm)
    if get_user_by_email(email_norm) is not None:
        raise DomainError("Bu e-posta adresiyle kayıt yapılamıyor.", code="email_taken")
    user = User(email=email_norm, display_name=normalize_ws(display_name)[:120], is_admin=bool(is_admin))
    if timezone:
        user.timezone = timezone
    user.set_password(password)
    db.session.add(user)
    try:
        db.session.flush()
    except IntegrityError as exc:
        db.session.rollback()
        raise DomainError("Bu e-posta adresiyle kayıt yapılamıyor.", code="email_taken") from exc
    # Bu kimlikte silinmiş bir hesaptan kalma klasör varsa yeni kullanıcıya geçmemeli.
    new_id = user.id
    try:
        files.discard_stale_user_dir(new_id)
    except OSError as exc:
        db.session.rollback()
        logger.exception("Yeni kullanıcı için eski klasör kaldırılamadı (user_id=%s)", new_id)
        raise DomainError(
            "Hesap şu anda oluşturulamıyor. Lütfen yöneticiye haber verin.",
            code="user_dir_unavailable",
            status_code=500,
        ) from exc
    audit.record("auth.user_created", user_id=user.id, target_type="user", target_id=user.id)
    if commit:
        db.session.commit()
    return user


def set_password(user: User, password: str, *, commit: bool = True) -> None:
    """Parolayı değiştirir; kullanıcının açık tüm oturumları geçersiz olur."""
    validate_password(password, email=user.email)
    user.set_password(password)
    audit.record("auth.password_changed", user_id=user.id, target_type="user", target_id=user.id)
    if commit:
        db.session.commit()


@lru_cache(maxsize=1)
def _dummy_hash() -> str:
    return generate_password_hash("kullanılmayan-yer-tutucu-parola", method="scrypt")


#: Art arda bu kadar hatalı denemeden (parola ya da doğrulama kodu) sonra hesap kilitlenir.
MAX_FAILED_LOGINS = 5
_MFA_SECRET_PURPOSE = "mfa-totp"  # noqa: S105 - şifreleme amacı etiketi, parola değil
_MFA_RECOVERY_PURPOSE = "mfa-recovery"


def _count_failure(user: User, ip: str | None) -> bool:
    """Hatalı denemeyi sayar; sınır aşıldıysa hesabı kilitler. Kilitlendiyse True döner."""
    # Sayaç veritabanında artırılır: eşzamanlı denemeler birbirinin sayımını ezmesin.
    db.session.execute(update(User).where(User.id == user.id).values(failed_logins=User.failed_logins + 1))
    db.session.flush()
    db.session.refresh(user)
    if user.failed_logins >= MAX_FAILED_LOGINS and user.locked_at is None:
        user.locked_at = utcnow()
        audit.record(
            "auth.account_locked",
            user_id=user.id,
            target_type="user",
            target_id=user.id,
            ip=ip,
            data={"failed_logins": user.failed_logins},
        )
    db.session.commit()
    return user.locked_at is not None


def check_password_step(email: str, password: str, ip: str | None) -> User:
    """Girişin parola adımı. Oturumu başlatmaz; ardından doğrulama kodu adımı ve `finish_login` gelir.

    Başarısızsa `InvalidCredentials`, çok denemede `LoginThrottled`, hesap kilitliyse `AccountLocked`.
    Yalnız e-posta anahtarı kısıtlıyken (dağıtık deneme) parola yine denetlenir.
    """
    email_norm = normalize_email(email)
    user = get_user_by_email(email_norm)
    if user is not None and user.locked_at is not None:
        # Kilitli hesapta parola denetlenmez; süre harcansın diye boş bir karşılaştırma yapılır.
        check_password_hash(_dummy_hash(), password or "")
        raise AccountLocked
    state = ratelimit.check(ip, email_norm)
    if not state.allowed and not state.soft:
        raise LoginThrottled(state.retry_after)

    if user is None:
        # Var olmayan hesapta da aynı süre harcansın; yanıt süresinden hesap varlığı anlaşılmasın.
        check_password_hash(_dummy_hash(), password or "")
        valid = False
    else:
        valid = user.check_password(password) and user.is_active

    ratelimit.record(ip, email_norm, valid)
    if not valid or user is None:
        if user is not None and user.is_active and _count_failure(user, ip):
            raise AccountLocked
        if state.soft:
            raise LoginThrottled(state.retry_after)
        raise InvalidCredentials("E-posta ya da parola hatalı.")
    return user


def finish_login(user: User, ip: str | None) -> User:
    """Giriş tamamlandı (parola ve gerekiyorsa kod doğru): sayaç sıfırlanır, giriş kaydedilir."""
    user.failed_logins = 0
    user.last_login_at = utcnow()
    audit.record("auth.login", user_id=user.id, ip=ip)
    db.session.commit()
    return user


def authenticate(email: str, password: str, ip: str | None) -> User:
    """Parolayla tek adımda giriş (doğrulama kodu adımı olmayan akışlar için)."""
    return finish_login(check_password_step(email, password, ip), ip)


# --- İki adımlı doğrulama ---------------------------------------------------------------------------


def _mfa_secret(user: User) -> str:
    if not user.mfa_secret_enc:
        raise MfaError("Bu hesapta iki adımlı doğrulama kurulu değil.", code="mfa_missing")
    try:
        return crypto.decrypt_text(user.mfa_secret_enc, _MFA_SECRET_PURPOSE)
    except crypto.CryptoError:
        raise MfaError(
            "Doğrulama bilgisi okunamadı. Yöneticinizden iki adımlı doğrulamanızı sıfırlamasını isteyin.",
            code="mfa_unreadable",
        ) from None


def _recovery_hashes(user: User) -> list[str]:
    if not user.mfa_recovery_enc:
        return []
    try:
        stored = crypto.decrypt_json(user.mfa_recovery_enc, _MFA_RECOVERY_PURPOSE)
    except crypto.CryptoError:
        return []
    codes = stored.get("codes") if isinstance(stored, dict) else None
    return [str(item) for item in codes] if isinstance(codes, list) else []


def _store_recovery(user: User, hashes: list[str]) -> None:
    user.mfa_recovery_enc = crypto.encrypt_json({"codes": hashes}, _MFA_RECOVERY_PURPOSE)


def recovery_codes_left(user: User) -> int:
    return len(_recovery_hashes(user))


def mfa_enroll(user: User, secret: str, code: str, ip: str | None) -> list[str]:
    """Kurulumu tamamlar: uygulamanın ürettiği kod doğruysa anahtarı kaydeder, kurtarma kodlarını döner.

    Kodlar yalnız bu dönüşte düz metindir; veritabanında özetleri durur.
    """
    step = mfa.verify(secret, code)
    if step is None:
        raise MfaError("Kod hatalı ya da süresi dolmuş. Uygulamadaki güncel kodu girin.", code="mfa_code")
    codes = mfa.new_recovery_codes()
    user.mfa_secret_enc = crypto.encrypt_text(secret, _MFA_SECRET_PURPOSE)
    user.mfa_enabled_at = utcnow()
    user.mfa_last_step = step
    _store_recovery(user, [mfa.hash_recovery_code(item) for item in codes])
    audit.record("auth.mfa_enabled", user_id=user.id, target_type="user", target_id=user.id, ip=ip)
    db.session.commit()
    return codes


def mfa_check(user: User, code: str, ip: str | None) -> None:
    """Girişin ikinci adımı: uygulama kodu ya da kurtarma kodu. Hatalı kod hesap kilidine sayılır."""
    # Bekleyen adım başladıktan sonra başka bir istek hesabı kilitlemiş ya da kodu kullanmış olabilir.
    db.session.refresh(user)
    if user.locked_at is not None:
        raise AccountLocked
    secret = _mfa_secret(user)
    state = ratelimit.check(ip, user.email)
    if not state.allowed and not state.soft:
        raise LoginThrottled(state.retry_after)
    step = mfa.verify(secret, code, last_step=user.mfa_last_step)
    if step is not None:
        # Zaman dilimi veritabanında koşullu olarak sahiplenilir: aynı kodu aynı anda gönderen iki
        # istekten yalnız biri geçer.
        claimed = db.session.execute(
            update(User)
            .where(User.id == user.id, or_(User.mfa_last_step.is_(None), User.mfa_last_step < step))
            .values(mfa_last_step=step)
        ).rowcount
        db.session.commit()
        if claimed:
            return
    hashes = _recovery_hashes(user)
    candidate = mfa.hash_recovery_code(code)
    if step is None and not mfa.is_totp_shaped(code) and candidate in hashes:
        hashes.remove(candidate)
        previous = user.mfa_recovery_enc
        # Kurtarma kodu da koşullu yazılır: liste bu arada değiştiyse (kod kullanıldıysa) reddedilir.
        claimed = db.session.execute(
            update(User)
            .where(User.id == user.id, User.mfa_recovery_enc == previous)
            .values(mfa_recovery_enc=crypto.encrypt_json({"codes": hashes}, _MFA_RECOVERY_PURPOSE))
        ).rowcount
        if not claimed:
            db.session.rollback()
            ratelimit.record(ip, user.email, False)
            if _count_failure(user, ip):
                raise AccountLocked
            raise MfaError("Kod hatalı ya da süresi dolmuş.", code="mfa_code")
        audit.record(
            "auth.mfa_recovery_used",
            user_id=user.id,
            target_type="user",
            target_id=user.id,
            ip=ip,
            data={"left": len(hashes)},
        )
        db.session.commit()
        return
    ratelimit.record(ip, user.email, False)
    if _count_failure(user, ip):
        raise AccountLocked
    raise MfaError("Kod hatalı ya da süresi dolmuş.", code="mfa_code")


def mfa_regenerate_codes(user: User, ip: str | None = None) -> list[str]:
    """Kurtarma kodlarını yeniler; eskileri geçersiz olur."""
    _mfa_secret(user)
    codes = mfa.new_recovery_codes()
    _store_recovery(user, [mfa.hash_recovery_code(item) for item in codes])
    audit.record("auth.mfa_codes_renewed", user_id=user.id, target_type="user", target_id=user.id, ip=ip)
    db.session.commit()
    return codes


def mfa_clear(user: User) -> None:
    """Doğrulamayı kaldırır ve tüm oturumları kapatır; sonraki girişte yeniden kurulum istenir.

    Denetim kaydını ve `commit`'i çağıran yapar (kullanıcının kendisi ya da yönetici).
    """
    user.mfa_secret_enc = None
    user.mfa_recovery_enc = None
    user.mfa_enabled_at = None
    user.mfa_last_step = None
    user.rotate_session_nonce()


def unlock(user: User) -> None:
    """Hesap kilidini ve hatalı deneme sayacını sıfırlar (denetim kaydı ve `commit` çağırandadır)."""
    user.locked_at = None
    user.failed_logins = 0


# --- Girişsiz eylemlerde deneme sınırı --------------------------------------------------------------

REGISTER_ACTION = "register"
RESET_ACTION = "reset"


def throttle_action(ip: str | None, action: str) -> None:
    """Bu adres eylemi şu anda yapamıyorsa `ActionThrottled` (429) fırlatır."""
    state = ratelimit.check_action(ip, action)
    if not state.allowed:
        raise ActionThrottled(state.retry_after)


# --- Parola sıfırlama (yöneticinin ürettiği bağlantıyla) -------------------------------------------


def check_password_reset(token: str | None, ip: str | None) -> User:
    """Sıfırlama bağlantısının kullanıcısı. Geçersiz bağlantı denemesi sayılır (belirteç yoklaması)."""
    from app.modules.admin import service as admin_service

    throttle_action(ip, RESET_ACTION)
    try:
        return admin_service.verify_password_reset(token)
    except DomainError:
        db.session.rollback()
        ratelimit.record_action(ip, RESET_ACTION)
        raise


def reset_password(token: str | None, new_password: str, ip: str | None) -> User:
    """Bağlantıyla yeni parolayı kaydeder. Bağlantı tek kullanımlıktır; tüm açık oturumlar kapanır.

    Zayıf parola `DomainError` verir ve bağlantıyı tüketmez (kullanıcı yeniden deneyebilir).
    """
    from app.modules.admin import service as admin_service

    check_password_reset(token, ip)
    user = admin_service.redeem_password_reset(token, new_password)
    audit.record("auth.password_reset", user_id=user.id, target_type="user", target_id=user.id, ip=ip)
    db.session.commit()
    ratelimit.record_action(ip, RESET_ACTION, success=True)
    return user


# --- Davet ve kayıt -------------------------------------------------------------------------------


def create_invite(
    created_by_id: int | None,
    *,
    email: str | None = None,
    days: int = INVITE_DEFAULT_DAYS,
    commit: bool = True,
) -> Invite:
    """Tek kullanımlık davet üretir. `email` verilirse yalnız o adresle kullanılabilir."""
    if not 1 <= int(days) <= INVITE_MAX_DAYS:
        raise DomainError(f"Davet süresi 1 ile {INVITE_MAX_DAYS} gün arasında olmalı.")
    email_norm = normalize_email(email) or None
    if email_norm and not is_valid_email(email_norm):
        raise DomainError("Geçerli bir e-posta adresi girin.", code="email_invalid")
    invite = Invite(
        created_by_id=created_by_id, email=email_norm, expires_at=utcnow() + timedelta(days=int(days))
    )
    db.session.add(invite)
    db.session.flush()
    audit.record("auth.invite_created", user_id=created_by_id, target_type="invite", target_id=invite.id)
    if commit:
        db.session.commit()
    return invite


def get_usable_invite(token: str | None) -> Invite | None:
    if not token or len(token) > 64:
        return None
    invite = db.session.scalar(select(Invite).where(Invite.token == token))
    if invite is None or not invite.is_usable():
        return None
    return invite


def registration_open(mode: str, invite: Invite | None) -> bool:
    """Bu kip ve davetle kayıt yapılabilir mi?"""
    if mode == RegistrationMode.OPEN:
        return True
    if mode == RegistrationMode.INVITE:
        return invite is not None
    return False


def register(
    mode: str,
    *,
    email: str,
    password: str,
    display_name: str = "",
    invite_token: str | None = None,
    ip: str | None = None,
) -> User:
    """Yeni kullanıcı kaydeder (davetle ya da açık kayıt). Daveti aynı işlemde tüketir."""
    invite = get_usable_invite(invite_token)
    if mode == RegistrationMode.CLOSED:
        raise RegistrationClosed("Kayıt kapalı.")
    if mode == RegistrationMode.INVITE and invite is None:
        raise InviteInvalid("Davet bağlantısı geçersiz ya da süresi dolmuş.")
    email_norm = normalize_email(email)
    if invite is not None and invite.email and invite.email != email_norm:
        raise DomainError("Bu davet başka bir e-posta adresi için oluşturulmuş.", code="invite_email")
    if invite is None:
        # Davetsiz (açık) kayıt: aynı adresten art arda hesap açmayı ve "bu e-posta kayıtlı mı"
        # yoklamasını sınırlar. Başarılı ya da başarısız her deneme sayılır.
        throttle_action(ip, REGISTER_ACTION)
        ratelimit.record_action(ip, REGISTER_ACTION)

    user = create_user(email_norm, password, display_name=display_name, commit=False)
    if invite is not None:
        # Aynı davetin iki eşzamanlı kayıtta kullanılmasını önler.
        claimed = db.session.execute(
            update(Invite)
            .where(Invite.id == invite.id, Invite.used_at.is_(None))
            .values(used_at=utcnow(), used_by_id=user.id)
        )
        if not claimed.rowcount:
            db.session.rollback()
            raise InviteInvalid("Davet bağlantısı geçersiz ya da süresi dolmuş.")
    audit.record(
        "auth.register", user_id=user.id, ip=ip, data={"mode": str(mode), "invited": invite is not None}
    )
    db.session.commit()
    return user

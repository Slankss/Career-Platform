"""Giriş denemesi sınırı (veritabanında, `LoginAttempt` üzerinde).

Üç anahtar izlenir: (IP + e-posta) çifti, yalnız IP ve yalnız e-posta. Eşik aşılınca kilit süresi
her yeni hatada ikiye katlanır (üst sınıra kadar). Çift ve IP kilidi kesindir. Yalnız e-posta kilidi
"yumuşaktır" (`ThrottleState.soft`): doğru parola yine kabul edilir; yoksa hedefin adresini bilen
biri, başka IP'lerden ara sıra yanlış parola göndererek hesabı sahibine süresiz kapatabilirdi.
Durum süreçler arasında paylaşılır ve yeniden başlatmada kaybolmaz. Vekil arkasında gerçek istemci
IP'si için `PROXY_FIX` ayarlanmalıdır.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import delete, func, select

from app.core.timeutil import utcnow
from app.extensions import db
from app.models.user import LoginAttempt

LOOKBACK = timedelta(hours=24)
BASE_LOCK = timedelta(seconds=60)
MAX_LOCK = timedelta(minutes=30)
PAIR_THRESHOLD = 5  # aynı IP'den aynı e-postaya
IP_THRESHOLD = 30  # aynı IP'den tüm e-postalara
EMAIL_THRESHOLD = 25  # tüm IP'lerden aynı e-postaya (dağıtık deneme)
RETENTION = timedelta(days=30)


@dataclass(frozen=True, slots=True)
class ThrottleState:
    allowed: bool
    retry_after: int = 0  # saniye
    #: Yalnız e-posta anahtarı kilitli: çağıran parolayı yine doğrular ve doğruysa girişe izin verir.
    soft: bool = False

    @property
    def retry_after_minutes(self) -> int:
        return max(1, -(-self.retry_after // 60))


def _normalize(ip: str | None, email: str | None) -> tuple[str, str]:
    return (ip or "unknown")[:64], (email or "").strip().lower()[:254]


def _lock_remaining(conditions: list, threshold: int, now: datetime, *, reset_on_success: bool) -> int:
    since = now - LOOKBACK
    if reset_on_success:
        last_success = db.session.scalar(
            select(func.max(LoginAttempt.at)).where(
                *conditions, LoginAttempt.success.is_(True), LoginAttempt.at >= since
            )
        )
        if last_success is not None:
            since = max(since, last_success)
    failures, last_failure = db.session.execute(
        select(func.count(LoginAttempt.id), func.max(LoginAttempt.at)).where(
            *conditions, LoginAttempt.success.is_(False), LoginAttempt.at > since
        )
    ).one()
    if not failures or failures < threshold or last_failure is None:
        return 0
    lock = min(MAX_LOCK, BASE_LOCK * (2 ** min(failures - threshold, 10)))
    remaining = (last_failure + lock - now).total_seconds()
    return max(0, int(remaining) + (1 if remaining > int(remaining) else 0))


def check(ip: str | None, email: str | None) -> ThrottleState:
    """Bu IP/e-posta için giriş denemesine izin var mı? Kilitliyse kalan süreyi döner."""
    ip, email = _normalize(ip, email)
    now = utcnow()
    hard = max(
        _lock_remaining(
            [LoginAttempt.ip == ip, LoginAttempt.email == email], PAIR_THRESHOLD, now, reset_on_success=True
        ),
        # Başarılı giriş IP sayacını sıfırlamaz: tek geçerli hesabı olan saldırgan sayacı temizleyemesin.
        _lock_remaining([LoginAttempt.ip == ip], IP_THRESHOLD, now, reset_on_success=False),
    )
    if hard:
        return ThrottleState(allowed=False, retry_after=hard)
    soft = _lock_remaining([LoginAttempt.email == email], EMAIL_THRESHOLD, now, reset_on_success=True)
    return ThrottleState(allowed=soft == 0, retry_after=soft, soft=soft > 0)


def record(ip: str | None, email: str | None, success: bool) -> None:
    """Denemeyi kaydeder (commit eder).

    Kesin kilit altında reddedilen denemeler kaydedilmez (kilit uzamaz). Yumuşak kilitte parola
    denendiği için sonuç kaydedilir; böylece deneyen IP'nin kendi sayaçları işlemeye devam eder.
    """
    ip, email = _normalize(ip, email)
    db.session.add(LoginAttempt(ip=ip, email=email, success=bool(success), at=utcnow()))
    db.session.commit()


def action_key(action: str) -> str:
    """Giriş dışındaki eylemler için sayaç anahtarı (`#register`); gerçek bir e-postayla çakışamaz."""
    return f"#{action}"


def check_action(ip: str | None, action: str) -> ThrottleState:
    """Bu IP, girişsiz bir eylemi (`"register"`, `"reset"`) şu anda yapabilir mi?

    Aynı IP'nin o eylemdeki başarısız/sayılan denemeleri `PAIR_THRESHOLD`'u geçince kilit başlar ve
    her yeni denemede uzar; IP geneli sınır giriş denemeleriyle ortaktır. Eylem anahtarı tüm
    kullanıcılar için ortak olduğundan "yalnız e-posta" (yumuşak) kilidi burada uygulanmaz: yoksa
    dağıtık deneme yapan biri eylemi herkese kapatabilirdi.
    """
    state = check(ip, action_key(action))
    if state.soft:
        return ThrottleState(allowed=True)
    return state


def record_action(ip: str | None, action: str, success: bool = False) -> None:
    """Eylem denemesini sayar (commit eder). `success=True` o IP'nin eylem sayacını sıfırlar."""
    record(ip, action_key(action), success)


def purge(now: datetime | None = None) -> int:
    """Saklama süresini aşan deneme kayıtlarını siler; silinen satır sayısını döner."""
    cutoff = (now or utcnow()) - RETENTION
    result = db.session.execute(delete(LoginAttempt).where(LoginAttempt.at < cutoff))
    db.session.commit()
    return int(result.rowcount or 0)

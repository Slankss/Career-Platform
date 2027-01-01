"""Sayfa takibi: kullanıcının verdiği kariyer sayfalarını aralıklarla denetler, yeni ilanları bildirir.

Akış:

1. Kullanıcı bir sayfa adresi ve denetim aralığı verir (`create_watch`).
2. İlk başarılı denetim sayfadaki bağlantıları "bilinen" olarak kaydeder; bildirim üretmez.
3. Sonraki denetimlerde yalnız yeni çıkan bağlantılar (varsa anahtar sözcük süzgecinden geçenler)
   bildirilir: uygulama içi bildirim her zaman, e-posta `notify_email` açıksa ve kullanıcının parolası
   kayıtlı bir posta hesabı varsa. E-posta o hesaptan yine o hesabın adresine gönderilir.

Bağlantısı olmayan sayfada yalnız "sayfa değişti" denebilir. Sayfa okuma kuralları (robots.txt, yasaklı
siteler) `integrations.job_sources.page_watch` içindedir.

İlanlarını tarayıcıda çizen sayfalarda ilanlar HTML'e gömülü veriden okunur (`page_kind == "embedded"`).
Sayfa bilinen bir başvuru sisteminin panosunu kullanıyorsa pano buradan çekilmez; kullanıcıya "Şirket
panoları" önerilir. Öneri için ayrı bir sütun yoktur: `PageWatch.notice` alanına yazılır ve
`BOARD_HINT_PREFIX` ile başlamasından tanınır (sayfanın kendi notu varsa o önceliklidir).
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from werkzeug.exceptions import HTTPException

from app.core import notify as core_notify
from app.core.errors import DomainError
from app.core.tenancy import get_owned_or_404, owned
from app.core.text import fold, normalize_ws
from app.core.timeutil import utcnow
from app.extensions import db
from app.integrations import job_sources, mail
from app.integrations.job_sources import detect, page_watch
from app.models import MailAccount, User
from app.models.job import AtsBoard, PageWatch, PageWatchItem

logger = logging.getLogger(__name__)

LogFn = Callable[..., None]

#: (dakika, etiket). Değerler periyodik işin aralığının (`tasks.check_page_watches`) katıdır.
INTERVALS: tuple[tuple[int, str], ...] = (
    (30, "30 dakikada bir"),
    (60, "Saatte bir"),
    (180, "3 saatte bir"),
    (360, "6 saatte bir"),
    (720, "12 saatte bir"),
    (1440, "Günde bir"),
)
DEFAULT_INTERVAL = 360
MAX_WATCHES_PER_USER = 30
#: Bir turda denetlenecek en çok sayfa; kalanlar sonraki tura kalır.
MAX_CHECKS_PER_RUN = 60
#: Bir turda tek kullanıcı için denetlenecek en çok sayfa: bir hesabın yavaş sayfaları diğerlerini
#: bekletmesin.
MAX_CHECKS_PER_USER_PER_RUN = 10
#: Bir turun toplam süresi (periyodik iş 10 dakikada bir çalışır); süre dolunca kalanlar sonraki tura kalır.
RUN_BUDGET_SECONDS = 8 * 60.0
#: Tek denetimde bundan (ve sayfadaki bağlantıların yarısından) fazla yeni bağlantı çıkarsa sayfa yeniden
#: düzenlenmiş ya da adresleri her açılışta değişiyor sayılır: bağlantılar bildirilmez, bilinen olarak
#: kaydedilir.
FLOOD_MIN_NEW = 20
#: Art arda bu kadar denetimde bağlantılar tümden değişirse sayfa "kararsız" sayılır; tek tek bildirim durur.
CHURN_LIMIT = 2
UNSTABLE_NOTICE = (
    "Bu sayfadaki bağlantı adresleri her denetimde değişiyor; yeni ilanlar tek tek ayırt edilemiyor. "
    "Bağlantılar sabitlenene kadar bu sayfa için bildirim gönderilmeyecek."
)
#: Bağlantısı olmayan sayfada "içerik değişti" bildirimi en çok bu sıklıkla gönderilir (saat/sayaç içeren
#: sayfalar her denetimde değişmiş görünür).
CHANGE_NOTIFY_HOURS = 24
#: Takip başına saklanan en çok bağlantı kaydı; aşılırsa sayfada artık görülmeyenler hemen silinir.
MAX_ROWS_PER_WATCH = 6000
#: Sayfada artık görülmeyen bağlantı bu kadar gün sonra unutulur (yeniden çıkarsa yeniden bildirilir).
FORGET_AFTER_DAYS = 60
#: Tek bildirimde ve e-postada listelenecek en çok ilan.
MAX_LISTED = 25
NOTIFY_AS = "jobs.page_watch"
UNREADABLE_MESSAGE = (
    "Sayfada okunabilir içerik bulunamadı. Sayfa ilanları tarayıcıda (JavaScript ile) "
    "yüklüyor olabilir; böyle sayfalar takip edilemez."
)
#: Pano önerisi notları bu sözle başlar; `PageWatch.notice` içindeki öneri bununla ayırt edilir.
BOARD_HINT_PREFIX = "Bu sayfa ilanlarını "
#: Şablonların pano sayfasına bağlantı eklemek için aradığı söz (öneri metinlerinde geçer).
BOARDS_PAGE_NAME = "Şirket panoları"
_HINT_SLUG_CHARS = 40

url_path = core_notify.site_path


@dataclass(slots=True)
class WatchInput:
    name: str
    url: str
    interval_minutes: int = DEFAULT_INTERVAL
    keywords: str = ""
    notify_email: bool = True


@dataclass(slots=True)
class CheckResult:
    watch_id: int
    ok: bool
    #: Bu denetimde bildirilen yeni ilanlar.
    new_items: list[PageWatchItem] = field(default_factory=list)
    baseline: bool = False
    changed: bool = False
    emailed: bool = False
    message: str = ""


# --- Kayıt işlemleri --------------------------------------------------------------------------------


def interval_label(minutes: int) -> str:
    return dict(INTERVALS).get(int(minutes), f"{minutes} dakikada bir")


def clean_keywords(value: str | None) -> str:
    """Virgül ya da satırla ayrılmış sözcükleri tek biçime getirir (`"siber, güvenlik"`)."""
    parts = [normalize_ws(part) for part in (value or "").replace("\n", ",").replace(";", ",").split(",")]
    unique = list(dict.fromkeys(part for part in parts if part))
    return ", ".join(unique)[:300]


def keyword_list(watch: PageWatch) -> list[str]:
    return [fold(part) for part in watch.keywords.split(",") if part.strip()]


def matches_keywords(title: str, keywords: list[str]) -> bool:
    if not keywords:
        return True
    folded = fold(title)
    return any(keyword in folded for keyword in keywords)


def watches_query(user_id: int) -> Any:
    return owned(PageWatch, user_id).order_by(PageWatch.name, PageWatch.id)


def get_watch(user_id: int, watch_id: int) -> PageWatch:
    return get_owned_or_404(PageWatch, watch_id, user_id)


def _values(data: WatchInput) -> dict[str, Any]:
    name = normalize_ws(data.name)[:120]
    if not name:
        raise DomainError("Takibe bir ad verin (örnek: İş Bankası kariyer).", code="watch_name")
    minutes = int(data.interval_minutes)
    if minutes not in dict(INTERVALS):
        raise DomainError("Geçerli bir denetim aralığı seçin.", code="watch_interval")
    return {
        "name": name,
        "url": page_watch.checked_url(data.url),
        "interval_minutes": minutes,
        "keywords": clean_keywords(data.keywords),
        "notify_email": bool(data.notify_email),
    }


def create_watch(user_id: int, data: WatchInput) -> PageWatch:
    values = _values(data)
    total = db.session.scalar(select(func.count()).select_from(owned(PageWatch, user_id).subquery())) or 0
    if total >= MAX_WATCHES_PER_USER:
        raise DomainError(
            f"En çok {MAX_WATCHES_PER_USER} sayfa takip edilebilir. Kullanmadığınız bir takibi kaldırın.",
            code="watch_limit",
        )
    watch = PageWatch(user_id=user_id, next_check_at=utcnow(), **values)
    db.session.add(watch)
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        raise DomainError("Bu sayfayı zaten takip ediyorsunuz.", code="watch_duplicate") from None
    return watch


def update_watch(user_id: int, watch_id: int, data: WatchInput) -> PageWatch:
    watch = get_watch(user_id, watch_id)
    values = _values(data)
    if values["url"] != watch.url:
        # Başka sayfa: eski bağlantılar karşılaştırmaya girmesin, ilk denetim yeniden temel alsın.
        db.session.execute(delete(PageWatchItem).where(PageWatchItem.watch_id == watch.id))
        watch.baseline_at = None
        watch.last_found_at = None
        watch.page_kind = None
        watch.last_unseen_at = None
        watch.churn_count = 0
        watch.notice = None
        watch.text_hash = None
        watch.item_count = 0
        watch.last_status = None
        watch.last_error = None
        watch.next_check_at = utcnow()
    if values["interval_minutes"] != watch.interval_minutes and watch.next_check_at is not None:
        # Kısaltılan aralık hemen geçerli olsun; eski aralığa göre kurulmuş denetim beklenmesin.
        rescheduled = (watch.last_checked_at or utcnow()) + timedelta(minutes=values["interval_minutes"])
        watch.next_check_at = min(watch.next_check_at, rescheduled)
    for key, value in values.items():
        setattr(watch, key, value)
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        raise DomainError("Bu sayfayı zaten takip ediyorsunuz.", code="watch_duplicate") from None
    return watch


def set_enabled(user_id: int, watch_id: int, enabled: bool) -> PageWatch:
    watch = get_watch(user_id, watch_id)
    watch.enabled = bool(enabled)
    if watch.enabled:
        watch.next_check_at = utcnow()
    db.session.commit()
    return watch


def delete_watch(user_id: int, watch_id: int) -> str:
    watch = get_watch(user_id, watch_id)
    name = watch.name
    db.session.execute(delete(PageWatchItem).where(PageWatchItem.watch_id == watch.id))
    db.session.delete(watch)
    db.session.commit()
    return name


def new_items_query(user_id: int, watch_id: int) -> Any:
    """Bildirilmiş yeni ilanlar, en yeni en üstte."""
    return (
        owned(PageWatchItem, user_id)
        .where(PageWatchItem.watch_id == watch_id, PageWatchItem.is_new.is_(True))
        .order_by(PageWatchItem.found_at.desc(), PageWatchItem.id.desc())
    )


def new_counts(user_id: int, watch_ids: list[int]) -> dict[int, int]:
    """Takip başına bildirilmiş yeni ilan sayısı (liste sayfası için tek sorgu)."""
    if not watch_ids:
        return {}
    rows = db.session.execute(
        select(PageWatchItem.watch_id, func.count())
        .where(
            PageWatchItem.user_id == user_id,
            PageWatchItem.watch_id.in_(watch_ids),
            PageWatchItem.is_new.is_(True),
        )
        .group_by(PageWatchItem.watch_id)
    ).all()
    return {int(watch_id): int(count) for watch_id, count in rows}


def board_hint_text(hint: tuple[str, str] | None) -> str:
    """Sayfanın kullandığı başvuru sistemi için kullanıcıya gösterilecek öneri; pano yoksa boş metin.

    Pano burada çekilmez ve eklenmez: yalnız ne yapılabileceği söylenir.
    """
    if not hint:
        return ""
    ats_type, slug = hint
    provider = job_sources.get(ats_type)
    label = normalize_ws(str(getattr(provider, "label", "") or "")) or ats_type.replace("_", " ").title()
    intro = f"{BOARD_HINT_PREFIX}{label} üzerinden yayımlıyor gibi görünüyor"
    if provider is None or not detect.AtsMatch(ats_type, slug).supported:
        return f"{intro}. Bu sistem henüz pano olarak eklenemiyor; burada yalnız sayfada görünenler izlenir."
    short = slug if len(slug) <= _HINT_SLUG_CHARS else slug[:_HINT_SLUG_CHARS] + "…"
    exists = db.session.scalar(
        select(AtsBoard.id).where(AtsBoard.ats_type == ats_type, func.lower(AtsBoard.slug) == slug.lower())
    )
    if exists is not None:
        return (
            f"{intro} (pano: {short}). Bu pano “{BOARDS_PAGE_NAME}” listesinde zaten var; ilanlarının "
            "tamamı oradan ilan kataloğuna geliyor."
        )
    return (
        f"{intro} (pano: {short}). İlanların tamamını ayrıntılarıyla almak için bu sayfanın adresini "
        f"“{BOARDS_PAGE_NAME}” sayfasına ekleyin."
    )


def email_account(user_id: int) -> MailAccount | None:
    """Bildirim e-postasının gönderileceği hesap: parolası kayıtlı ilk posta hesabı."""
    accounts = db.session.scalars(owned(MailAccount, user_id).order_by(MailAccount.id))
    return next((account for account in accounts if account.has_password), None)


# --- Denetim ----------------------------------------------------------------------------------------


def _log(log: LogFn | None, message: str, level: str = "info") -> None:
    if log is not None:
        log(message, level)


def _fail(watch: PageWatch, now: datetime, status: str, message: str) -> CheckResult:
    watch.last_checked_at = now
    watch.next_check_at = now + timedelta(minutes=watch.interval_minutes)
    watch.last_status = status
    watch.last_error = message[:300]
    db.session.commit()
    return CheckResult(watch_id=watch.id, ok=False, message=message)


def _set_board_hint(watch: PageWatch, hint: str) -> str | None:
    """Pano önerisini `notice` alanına işler; sayfanın kendi notu varsa ona dokunmaz ve onu döndürür."""
    page_notice = None if (watch.notice or "").startswith(BOARD_HINT_PREFIX) else watch.notice
    if page_notice is None:
        watch.notice = hint[:300] or None
    return page_notice


def check_watch(
    user_id: int, watch_id: int, *, log: LogFn | None = None, robots_cache: dict[str, Any] | None = None
) -> CheckResult:
    """Sayfayı bir kez denetler; yeni ilan varsa bildirir. Sonuç her durumda takip kaydına yazılır.

    Beklenmeyen bir hata da (sayfa içeriği saldırgan denetimindedir) takibe işlenir ve sıradaki denetim
    aralığa göre kurulur; yoksa bozuk sayfa her turda yeniden çekilirdi.
    """
    try:
        return _check(user_id, watch_id, log=log, robots_cache=robots_cache)
    except HTTPException:
        raise
    except IntegrityError:
        # Aynı takibin iki denetimi çakıştı (elle "Şimdi denetle" ile periyodik iş): diğeri bağlantıları
        # kaydedip bildirdi. Hata değildir; onun yazdığı sonuca dokunulmaz.
        db.session.rollback()
        message = "Bu sayfa az önce başka bir denetimde okundu."
        _log(log, message)
        return CheckResult(watch_id=watch_id, ok=True, message=message)
    except Exception:
        db.session.rollback()
        logger.exception("Sayfa takibi denetimi hata verdi (takip=%s)", watch_id)
        watch = get_watch(user_id, watch_id)
        message = "Sayfa işlenirken beklenmeyen bir hata oluştu."
        _log(log, message, "warn")
        return _fail(watch, utcnow(), "error", message)


def _check(
    user_id: int, watch_id: int, *, log: LogFn | None, robots_cache: dict[str, Any] | None
) -> CheckResult:
    watch = get_watch(user_id, watch_id)
    now = utcnow()
    _log(log, f"{watch.name}: sayfa okunuyor.")
    try:
        snapshot = page_watch.fetch_snapshot(watch.url, robots_cache=robots_cache)
    except DomainError as exc:
        _log(log, exc.message, "warn")
        return _fail(watch, now, "error", exc.message)
    hint = board_hint_text(snapshot.board_hint)
    if not snapshot.readable:
        # Öneri `notice` alanına yazılır (`last_error` 300 karakterdir, ikisi birlikte sığmaz); denetimin
        # sonucunda (ekleme ekranındaki ileti, iş günlüğü) ikisi birlikte söylenir.
        _set_board_hint(watch, hint)
        _log(log, f"{UNREADABLE_MESSAGE} {hint}".strip(), "warn")
        result = _fail(watch, now, "unreadable", UNREADABLE_MESSAGE)
        result.message = f"{UNREADABLE_MESSAGE} {hint}".strip()
        return result

    first = watch.baseline_at is None
    known = {
        item.key: item
        for item in db.session.scalars(select(PageWatchItem).where(PageWatchItem.watch_id == watch.id))
    }
    keywords = keyword_list(watch)
    unseen: list[page_watch.PageItem] = []
    taken: set[str] = set()
    for found in snapshot.items:
        item = known.get(found.key)
        if item is not None:
            item.last_seen_at = now
        elif found.key not in taken:
            taken.add(found.key)
            unseen.append(found)

    # Bir önceki "yeni bağlantı" kümesinin çoğu şimdi yoksa ve yerine yenileri gelmişse adresler her
    # açılışta değişiyordur (oturum belirteci, önbellek kırıcı). Art arda olursa tek tek bildirim durur;
    # yoksa her denetimde e-posta giderdi.
    previous = [item for item in known.values() if _same_moment(item.found_at, watch.last_unseen_at)]
    # Yalnız bulunduğu denetimden sonra bir daha hiç görülmeyen bağlantı "dönen adres"tir; günlerce
    # sayfada kalıp sonra kaldırılan ilan (yerine yenisi gelse de) olağan bir değişikliktir.
    gone = [item for item in previous if _same_moment(item.last_seen_at, item.found_at)]
    if unseen and not first:
        rotating = bool(previous) and len(gone) * 2 > len(previous)
        watch.churn_count = (watch.churn_count or 0) + 1 if rotating else 0
    if unseen or first:
        watch.last_unseen_at = now
    unstable = not first and bool(unseen) and (watch.churn_count or 0) >= CHURN_LIMIT
    # Bağlantısız (ya da boş) bir sayfadan sonra ilk kez bağlantı görülüyorsa menü bağlantıları da
    # "yeni" görünür; hepsi bilinen sayılır ve yalnız "sayfa değişti" denir.
    rebased = not first and not known and bool(snapshot.items)
    matching = [found for found in unseen if matches_keywords(found.title, keywords)]
    # Bağlantıların çoğu bir anda değiştiyse (yeniden düzenleme, uzun aradan sonraki ilk denetim) tek tek
    # listelemek anlamsızdır; süzgeç varsa ve az sayıda ilan uyuyorsa onlar yine listelenir.
    burst = not first and len(unseen) > max(FLOOD_MIN_NEW, len(snapshot.items) // 2)
    if rebased or (burst and keywords and len(matching) <= FLOOD_MIN_NEW):
        burst = False
    quiet_rebase = rebased
    listed = set() if first or unstable or quiet_rebase or burst else {found.key for found in matching}
    fresh: list[PageWatchItem] = []
    for found in unseen:
        item = PageWatchItem(
            user_id=watch.user_id,
            watch_id=watch.id,
            key=found.key,
            title=found.title,
            url=found.url,
            is_new=found.key in listed,
            found_at=now,
            last_seen_at=now,
        )
        db.session.add(item)
        if item.is_new:
            fresh.append(item)

    # Tek tek listelenmeyen değişiklik yine de sessiz geçmez: özet bildirimi gider.
    text_changed = (
        not first and not snapshot.items and bool(watch.text_hash) and watch.text_hash != snapshot.text_hash
    )
    summary: str | None = None
    if unstable:
        watch.notice = UNSTABLE_NOTICE
        if watch.churn_count == CHURN_LIMIT:
            summary = UNSTABLE_NOTICE
    elif unseen and burst:
        watch.notice = (
            f"Sayfadaki bağlantıların çoğu bir anda değişti ({len(unseen)} yeni bağlantı). Tek tek "
            "listelenmedi; sayfayı açıp bakın."
        )
        summary = watch.notice
    elif unseen and not first:
        watch.notice = None
    if summary is None and rebased:
        summary = (
            f"Sayfada ilk kez bağlantılar göründü ({len(snapshot.items)} bağlantı). Hangilerinin ilan olduğu "
            "ayırt edilemediği için listelenmedi; sayfayı açıp bakın. Bundan sonra çıkanlar tek tek "
            "bildirilecek."
        )
    elif summary is None and text_changed and watch.item_count:
        summary = "Sayfadaki bağlantıların tümü kalktı; sayfayı açıp bakın."
    elif summary is None and text_changed:
        summary = (
            "Sayfanın içeriği değişti. Sayfada ilan bağlantısı yok; neyin değiştiğini sayfayı açarak görün."
        )
    recently = bool(watch.last_found_at and now - watch.last_found_at < timedelta(hours=CHANGE_NOTIFY_HOURS))
    # Kararsızlık ve "ilk kez bağlantı" özetleri bir geçiş başına bir kez olur; sınırlanmaz.
    quiet = summary is not None and not fresh and recently and not unstable and not rebased
    if quiet:
        summary = None  # özet bildirimi günde en çok bir kez (içinde saat/sayaç olan sayfalar)

    db.session.flush()
    db.session.execute(
        delete(PageWatchItem).where(
            PageWatchItem.watch_id == watch.id,
            PageWatchItem.last_seen_at < now - timedelta(days=FORGET_AFTER_DAYS),
        )
    )
    rows = db.session.scalar(
        select(func.count()).select_from(PageWatchItem).where(PageWatchItem.watch_id == watch.id)
    )
    if (rows or 0) > MAX_ROWS_PER_WATCH:
        db.session.execute(
            delete(PageWatchItem).where(PageWatchItem.watch_id == watch.id, PageWatchItem.last_seen_at < now)
        )
    # Kullanıcıya gösterilen kalıcı not: sayfanın kendi notu (kararsız bağlantılar vb.) önceliklidir;
    # o yoksa pano önerisi yazılır, öneri geçersizleşince silinir.
    page_notice = _set_board_hint(watch, hint)
    watch.page_kind = snapshot.kind
    watch.item_count = len(snapshot.items)
    if not (quiet and text_changed):
        # Bildirilmeyen metin değişikliğinde eski özet kalır; süre dolunca fark yeniden görülüp bildirilir.
        watch.text_hash = snapshot.text_hash
    watch.last_checked_at = now
    watch.next_check_at = now + timedelta(minutes=watch.interval_minutes)
    watch.last_status = "ok"
    watch.last_error = None
    if first:
        watch.baseline_at = now
    changed = summary is not None and not fresh
    result = CheckResult(watch_id=watch.id, ok=True, new_items=fresh, baseline=first, changed=changed)
    if fresh or changed:
        watch.last_found_at = now
        _notify(watch, fresh, summary)
    db.session.commit()

    if first and snapshot.kind == "embedded":
        result.message = (
            f"Sayfa kaydedildi: ilanlar sayfaya gömülü veriden okundu ({snapshot.embedded_count} ilan, "
            f"toplam {len(snapshot.items)} öğe bilinen sayıldı). Bundan sonra çıkan yeni ilanlar "
            "bildirilecek."
        )
    elif first:
        result.message = (
            f"Sayfa kaydedildi: {len(snapshot.items)} bağlantı bilinen sayıldı. Bundan sonra çıkan yeni "
            "ilanlar bildirilecek."
            if snapshot.items
            else "Sayfa kaydedildi. Sayfada bağlantı yok; yalnız içerik değişince haber verilecek."
        )
    elif fresh:
        result.message = f"{len(fresh)} yeni ilan bulundu."
    elif changed:
        result.message = str(summary)
    elif unseen and page_notice:
        result.message = page_notice
    else:
        result.message = "Yeni ilan yok."
    if first and hint:
        # Ekleme sonucunda (ilk denetim) öneri hemen söylenir; sonraki denetimlerde takip sayfasında durur.
        result.message = f"{result.message} {hint}"
    _log(log, result.message)

    if (fresh or changed) and watch.notify_email:
        result.emailed = _send_email(watch, fresh, log, summary)
    return result


def _same_moment(left: datetime | None, right: datetime | None) -> bool:
    """İki değer aynı denetimin damgası mı? (Veritabanı gidiş dönüşündeki yuvarlama payıyla.)"""
    return left is not None and right is not None and abs((left - right).total_seconds()) < 0.001


def _notify(watch: PageWatch, fresh: list[PageWatchItem], summary: str | None = None) -> None:
    if fresh:
        title = f"“{watch.name}” sayfasında {len(fresh)} yeni ilan"
        body = "\n".join(item.title for item in fresh[:MAX_LISTED])
    else:
        title = f"“{watch.name}” sayfası değişti"
        body = summary or "Sayfanın içeriği değişti."
    core_notify.notify(
        watch.user_id, NOTIFY_AS, title, body=body, url=url_path("jobs.watch_detail", id=watch.id)
    )


def _header_text(value: str) -> str:
    """Konu satırı için: satır sonu ve denetim karakteri taşımayan tek satır."""
    return normalize_ws("".join(ch if ch.isprintable() else " " for ch in value))[:200]


def build_email(watch: PageWatch, fresh: list[PageWatchItem], summary: str | None = None) -> tuple[str, str]:
    """Bildirim e-postasının konusu ve düz metin gövdesi (sayfadan gelen metin HTML olarak basılmaz).

    `fresh` boşsa "sayfa değişti" iletisi üretilir.
    """
    if fresh:
        subject = f"{watch.name}: {len(fresh)} yeni ilan"
        lines = [f"“{watch.name}” sayfasında {len(fresh)} yeni ilan bulundu:", ""]
        for item in fresh[:MAX_LISTED]:
            lines.append(f"- {item.title}")
            if item.url:
                lines.append(f"  {item.url}")
        if len(fresh) > MAX_LISTED:
            lines.append(f"... ve {len(fresh) - MAX_LISTED} ilan daha.")
    else:
        subject = f"{watch.name}: sayfa değişti"
        lines = [f"“{watch.name}” sayfası değişti.", "", summary or "Sayfanın içeriği değişti."]
    lines += ["", f"Takip edilen sayfa: {watch.url}"]
    if watch.keywords:
        lines.append(f"Süzgeç: {watch.keywords}")
    lines += ["", "Bu ileti, sayfa takibi ayarınız gereği otomatik gönderildi."]
    return _header_text(subject), "\n".join(lines)


def _send_email(
    watch: PageWatch, fresh: list[PageWatchItem], log: LogFn | None, summary: str | None = None
) -> bool:
    """Bildirimi kullanıcının kendi posta hesabından yine o adrese gönderir; hata denetimi bozmaz."""
    account = email_account(watch.user_id)
    if account is None:
        _log(log, "E-posta gönderilmedi: parolası kayıtlı bir posta hesabınız yok.", "warn")
        return False
    subject, body = build_email(watch, fresh, summary)
    transport = None
    try:
        transport = mail.get_transport(account)
        transport.send(
            mail.OutboundMail(
                to_email=account.email,
                subject=subject,
                body_text=body,
                from_email=account.email,
                headers={"Auto-Submitted": "auto-generated"},
            )
        )
    except Exception as exc:
        logger.warning("Sayfa takibi e-postası gönderilemedi (%s, takip=%s)", type(exc).__name__, watch.id)
        watch.last_error = "Yeni ilan bulundu ama e-posta gönderilemedi; posta hesabınızı denetleyin."
        db.session.commit()
        _log(log, watch.last_error, "warn")
        return False
    finally:
        if transport is not None:
            try:
                transport.close()
            except Exception:
                logger.debug("Posta bağlantısı kapatılamadı.")
    _log(log, f"E-posta gönderildi: {account.email}")
    return True


def check_due(now: datetime | None = None) -> list[CheckResult]:
    """Zamanı gelen etkin takipleri denetler (periyodik iş). Bir sayfanın hatası diğerlerini durdurmaz."""
    moment = now or utcnow()
    rows = db.session.execute(
        select(PageWatch.id, PageWatch.user_id)
        .join(User, User.id == PageWatch.user_id)
        .where(
            PageWatch.enabled.is_(True),
            User.is_active.is_(True),
            (PageWatch.next_check_at.is_(None)) | (PageWatch.next_check_at <= moment),
        )
        .order_by(PageWatch.next_check_at, PageWatch.id)
        .limit(MAX_CHECKS_PER_RUN * 10)
    ).all()
    robots_cache: dict[str, Any] = {}
    results: list[CheckResult] = []
    per_user: dict[int, int] = {}
    started = time.monotonic()
    for watch_id, user_id in rows:
        if len(results) >= MAX_CHECKS_PER_RUN or time.monotonic() - started > RUN_BUDGET_SECONDS:
            break
        if per_user.get(int(user_id), 0) >= MAX_CHECKS_PER_USER_PER_RUN:
            continue
        per_user[int(user_id)] = per_user.get(int(user_id), 0) + 1
        try:
            results.append(check_watch(int(user_id), int(watch_id), robots_cache=robots_cache))
        except Exception:
            db.session.rollback()
            logger.exception("Sayfa takibi denetimi kaydedilemedi (takip=%s)", watch_id)
    return results

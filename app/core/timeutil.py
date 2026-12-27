"""Zaman yardımcıları. Uygulamada `datetime.now()` çağrılmaz; `utcnow()` kullanılır."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

DEFAULT_TIMEZONE = "Europe/Istanbul"

_frozen_now: datetime | None = None

_MONTHS_TR = (
    "Ocak", "Şubat", "Mart", "Nisan", "Mayıs", "Haziran",
    "Temmuz", "Ağustos", "Eylül", "Ekim", "Kasım", "Aralık",
)  # fmt: skip
_WEEKDAYS_TR = ("Pazartesi", "Salı", "Çarşamba", "Perşembe", "Cuma", "Cumartesi", "Pazar")


def utcnow() -> datetime:
    """Şimdiki an (UTC, timezone-aware). Testte `freeze()` ile dondurulabilir."""
    if _frozen_now is not None:
        return _frozen_now
    return datetime.now(UTC)


def ensure_utc(value: datetime) -> datetime:
    """Saat dilimli değeri UTC'ye çevirir; dilimsiz değeri UTC kabul eder."""
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def freeze(moment: datetime) -> None:
    """`utcnow()` çıktısını sabitler (yalnız testler için)."""
    global _frozen_now
    _frozen_now = ensure_utc(moment)


def unfreeze() -> None:
    global _frozen_now
    _frozen_now = None


@contextmanager
def frozen(moment: datetime) -> Iterator[datetime]:
    """Blok boyunca zamanı dondurur; çıkışta önceki durumu geri yükler."""
    global _frozen_now
    previous = _frozen_now
    freeze(moment)
    try:
        yield ensure_utc(moment)
    finally:
        _frozen_now = previous


def get_timezone(tz: str | tzinfo | None = None) -> tzinfo:
    """Ad ya da tzinfo'dan saat dilimi; geçersiz ad varsayılana (Europe/Istanbul) düşer."""
    if tz is None or tz == "":
        return ZoneInfo(DEFAULT_TIMEZONE)
    if isinstance(tz, tzinfo):
        return tz
    try:
        return ZoneInfo(str(tz))
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo(DEFAULT_TIMEZONE)


def is_valid_timezone(name: str) -> bool:
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        return False
    return True


#: Takvimin temsil edebildiği en erken / en geç an (UTC). Sınırdaki tarihler saat dilimi çevriminde
#: taşar (`OverflowError`); yardımcılar taşmak yerine bu değerlere kırpar.
MIN_MOMENT = datetime.min.replace(tzinfo=UTC)
MAX_MOMENT = datetime.max.replace(tzinfo=UTC)

#: Kullanıcının girebileceği makul tarih aralığı (formlar ve tarih süzgeçleri; bkz. `is_sane_day`).
SANE_MIN_DAY = date(1970, 1, 1)
SANE_MAX_DAY = date(2200, 12, 31)


def _to_utc_clamped(local: datetime) -> datetime:
    """Dilimli değeri UTC'ye çevirir; takvim sınırını aşan çevrim en yakın sınıra kırpılır."""
    try:
        return local.astimezone(UTC)
    except (OverflowError, ValueError):
        return MIN_MOMENT if local.year <= 1 else MAX_MOMENT


def is_sane_day(value: date | datetime | None) -> bool:
    """Tarih makul aralıkta mı (`SANE_MIN_DAY`..`SANE_MAX_DAY`)? Boş değer makul sayılmaz."""
    if value is None:
        return False
    day = value.date() if isinstance(value, datetime) else value
    return SANE_MIN_DAY <= day <= SANE_MAX_DAY


def parse_day(raw: str | None) -> date | None:
    """`2026-01-31` ya da `31.01.2026` biçimindeki günü okur; okunamayan ya da makul aralık dışı None.

    Sorgu dizesinden gelen tarih süzgeçleri (`?date_from=`) için: `0001-01-01` ya da `9999-12-31`
    gibi değerler süzgeç yokmuş gibi ele alınır.
    """
    text = str(raw or "").strip()
    for fmt in ("%Y-%m-%d", "%d.%m.%Y"):
        try:
            day = datetime.strptime(text, fmt).date()  # noqa: DTZ007 - yalnız takvim günü okunur
        except ValueError:
            continue
        return day if is_sane_day(day) else None
    return None


def to_user_tz(value: datetime, tz: str | tzinfo | None = None) -> datetime:
    """UTC değeri kullanıcının saat dilimine çevirir (takvim sınırında taşarsa değer UTC kalır)."""
    moment = ensure_utc(value)
    try:
        return moment.astimezone(get_timezone(tz))
    except (OverflowError, ValueError):
        return moment


def from_user_tz(value: datetime, tz: str | tzinfo | None = None) -> datetime:
    """Formdan gelen dilimsiz yerel zamanı kullanıcının diliminde yorumlayıp UTC'ye çevirir.

    Takvim sınırındaki değer (0001 ya da 9999 yılı) hata vermez, `MIN_MOMENT` / `MAX_MOMENT`'e kırpılır.
    """
    if value.tzinfo is None:
        value = value.replace(tzinfo=get_timezone(tz))
    return _to_utc_clamped(value)


def local_today(tz: str | tzinfo | None = None) -> date:
    """Kullanıcının saat dilimine göre bugünün tarihi."""
    return to_user_tz(utcnow(), tz).date()


def day_bounds(day: date | None = None, tz: str | tzinfo | None = None) -> tuple[datetime, datetime]:
    """Kullanıcının bir takvim gününün [başlangıç, bitiş) sınırları, UTC olarak.

    Günlük sayaçlar (gönderim limiti vb.) sunucu saatine değil kullanıcının gününe göre sıfırlanır.
    Takvim sınırındaki gün (`date.min`, `date.max`) hata vermez; sınır `MIN_MOMENT` / `MAX_MOMENT`'e kırpılır.
    """
    zone = get_timezone(tz)
    if day is None:
        day = local_today(zone)
    start = _to_utc_clamped(datetime.combine(day, time.min, tzinfo=zone))
    if day >= date.max:
        return start, MAX_MOMENT
    end = _to_utc_clamped(datetime.combine(day + timedelta(days=1), time.min, tzinfo=zone))
    return start, end


def month_bounds(
    moment: datetime | date | None = None, tz: str | tzinfo | None = None
) -> tuple[datetime, datetime]:
    """Takvim ayının [başlangıç, bitiş) sınırları, UTC olarak.

    `moment` bir an ise kullanıcının diliminde hangi aya düştüğüne bakılır; düz tarihse o tarihin ayı alınır.
    """
    zone = get_timezone(tz)
    local: datetime | date
    if isinstance(moment, date) and not isinstance(moment, datetime):
        local = moment
    else:
        local = to_user_tz(moment or utcnow(), zone)
    start = _to_utc_clamped(datetime(local.year, local.month, 1, tzinfo=zone))
    if local.month == 12:
        if local.year >= date.max.year:
            return start, MAX_MOMENT
        end_local = datetime(local.year + 1, 1, 1, tzinfo=zone)
    else:
        end_local = datetime(local.year, local.month + 1, 1, tzinfo=zone)
    return start, _to_utc_clamped(end_local)


def format_dt(value: datetime | date | None, tz: str | tzinfo | None = None, fmt: str = "datetime") -> str:
    """Türkçe biçim: `24.12.2026 14:30` (datetime), `24.12.2026` (date), `14:30` (time),
    `24 Aralık 2026` (long), `24 Aralık 2026 Perşembe` (full), ISO 8601 (iso)."""
    if value is None:
        return ""
    if isinstance(value, datetime):
        local = to_user_tz(value, tz)
    else:
        local = datetime.combine(value, time.min)
        if fmt == "datetime":
            fmt = "date"
    if fmt == "date":
        return local.strftime("%d.%m.%Y")
    if fmt == "time":
        return local.strftime("%H:%M")
    if fmt == "long":
        return f"{local.day} {_MONTHS_TR[local.month - 1]} {local.year}"
    if fmt == "full":
        return f"{local.day} {_MONTHS_TR[local.month - 1]} {local.year} {_WEEKDAYS_TR[local.weekday()]}"
    if fmt == "iso":
        return local.isoformat(timespec="seconds")
    return local.strftime("%d.%m.%Y %H:%M")


def _unit(amount: int, unit: str, future: bool) -> str:
    return f"{amount} {unit} sonra" if future else f"{amount} {unit} önce"


def reltime(value: datetime | None, now: datetime | None = None, tz: str | tzinfo | None = None) -> str:
    """Göreli zaman: `az önce`, `5 dakika önce`, `dün`, `3 gün sonra`, `2 ay önce`."""
    if value is None:
        return ""
    now = ensure_utc(now) if now is not None else utcnow()
    value = ensure_utc(value)
    delta = value - now
    future = delta.total_seconds() > 0
    seconds = int(abs(delta.total_seconds()))
    if seconds < 45:
        return "birazdan" if future else "az önce"
    if seconds < 3600:
        return _unit(max(1, round(seconds / 60)), "dakika", future)
    if seconds < 86400:
        hours = round(seconds / 3600)
        if hours < 24:
            return _unit(max(1, hours), "saat", future)
    zone = get_timezone(tz)
    day_diff = (to_user_tz(value, zone).date() - to_user_tz(now, zone).date()).days
    if day_diff == 0:
        return _unit(max(1, round(seconds / 3600)), "saat", future)
    if day_diff == 1:
        return "yarın"
    if day_diff == -1:
        return "dün"
    days = abs(day_diff)
    if days < 7:
        return _unit(days, "gün", future)
    if days < 30:
        return _unit(days // 7, "hafta", future)
    if days < 365:
        return _unit(max(1, days // 30), "ay", future)
    return _unit(days // 365, "yıl", future)


def parse_iso(value: str | None) -> datetime | None:
    """ISO 8601 metnini UTC datetime'a çevirir; çözülemezse None."""
    if not value:
        return None
    text = value.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        return ensure_utc(datetime.fromisoformat(text))
    except ValueError:
        return None

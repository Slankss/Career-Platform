"""Modüller arası olaylar (blinker). Abone hatası loglanır, yayan işlemi bozmaz."""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from blinker import NamedSignal, Namespace

logger = logging.getLogger(__name__)

_signals = Namespace()

outreach_message_sent: NamedSignal = _signals.signal("outreach_message_sent")
outreach_reply_received: NamedSignal = _signals.signal("outreach_reply_received")
application_created: NamedSignal = _signals.signal("application_created")
application_stage_changed: NamedSignal = _signals.signal("application_stage_changed")
job_saved: NamedSignal = _signals.signal("job_saved")
interview_scheduled: NamedSignal = _signals.signal("interview_scheduled")
resume_version_created: NamedSignal = _signals.signal("resume_version_created")

#: Sinyal adı -> zorunlu yük anahtarları (docs/ARCHITECTURE.md bölüm 7).
PAYLOADS: dict[str, tuple[str, ...]] = {
    "outreach_message_sent": ("user_id", "message_id", "company_id", "contact_id"),
    "outreach_reply_received": ("user_id", "message_id", "company_id", "reply_at", "from_email", "subject"),
    "application_created": ("user_id", "application_id"),
    "application_stage_changed": ("user_id", "application_id", "old", "new", "source"),
    "job_saved": ("user_id", "job_id"),
    "interview_scheduled": ("user_id", "interview_id", "application_id"),
    "resume_version_created": ("user_id", "resume_version_id"),
}

SIGNALS: dict[str, NamedSignal] = {name: _signals.signal(name) for name in PAYLOADS}

_SENDER = "app"


def subscribe(signal: NamedSignal, receiver: Callable[..., Any]) -> Callable[..., Any]:
    """Aboneyi bağlar. Modülün `init_app` işlevinde, modül düzeyi bir işlevle çağrılır:

    `subscribe(events.application_created, on_application_created)`
    Alıcı imzası: `def on_application_created(sender, **payload)`.
    Aynı işlev ikinci kez bağlanırsa tek abone olarak kalır.
    """
    signal.connect(receiver, weak=False)
    return receiver


def emit(signal: NamedSignal, **payload: Any) -> int:
    """Olayı yayar; her aboneyi ayrı çağırır ve hatasını yutar (loglar). Çağrılan abone sayısını döner.

    Yayan taraf kendi işlemini commit ettikten SONRA çağırmalıdır; aboneler kendi işlerini commit eder.
    """
    expected = PAYLOADS.get(signal.name or "", ())
    missing = [key for key in expected if key not in payload]
    if missing:
        logger.warning("Olay %s eksik alanlarla yayıldı: %s", signal.name, ", ".join(missing))
    called = 0
    for receiver in list(signal.receivers_for(_SENDER)):
        called += 1
        try:
            receiver(_SENDER, **payload)
        except Exception:
            logger.exception(
                "Olay abonesi hata verdi (sinyal=%s, abone=%s)",
                signal.name,
                getattr(receiver, "__qualname__", repr(receiver)),
            )
            _rollback_quietly()
    return called


def _rollback_quietly() -> None:
    """Hata veren abonenin yarım bıraktığı oturumu temizler ki sonraki abone ve yayan etkilenmesin."""
    try:
        from app.extensions import db

        db.session.rollback()
    except Exception:  # pragma: no cover - uygulama bağlamı yoksa yapılacak bir şey yok
        logger.debug("Olay sonrası rollback atlandı", exc_info=True)

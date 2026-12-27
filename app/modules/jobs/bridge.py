"""Başka modüllere açılan ince kapılar.

İlanlar modülü CV, şirket ve posta modüllerine yalnız buradan ulaşır; her işlev karşı modülün gerçek
servisini çağırır (başka modülün tablosuna doğrudan yazılmaz). Karşı modüller içe aktarma döngüsü
olmasın diye işlev içinde içe aktarılır.
"""

from __future__ import annotations

from typing import Any

from app.models import MailAccount


def _resume_data(user_id: int) -> dict[str, Any] | None:
    from app.modules.cv import service as cv_service

    resume = cv_service.default_resume(user_id)
    data = getattr(resume, "data", None)
    return dict(data) if isinstance(data, dict) else None


def default_resume_id(user_id: int) -> int | None:
    """Kullanıcının temel CV'sinin kimliği ("CV'yi bu ilana göre uyarla" bağlantısı için); CV yoksa None."""
    from app.modules.cv import service as cv_service

    resume = cv_service.default_resume(user_id)
    return resume.id if resume is not None else None


def resume_skills(user_id: int) -> list[str]:
    """Kullanıcının temel CV'sindeki kanonik beceriler; CV yoksa boş liste."""
    from app.modules.cv import service as cv_service

    data = _resume_data(user_id)
    if data is None:
        return []
    return [str(name) for name in cv_service.resume_skills(data) if name]


def resume_text(user_id: int) -> str:
    """Temel CV'nin düz metni (sözlük dışı mesleklerde anahtar sözcük karşılaştırması için)."""
    from app.modules.cv import service as cv_service

    data = _resume_data(user_id)
    if data is None:
        return ""
    return str(cv_service.resume_plain_text(data) or "")


def set_company_ats(user_id: int, company_id: int, ats_type: str | None, slug: str | None) -> bool:
    """Tarama sonucunu şirketler modülünün servisiyle şirket kaydına yazar (`companies.service.set_ats`).

    Bir pano bulunduysa True döner. Bulunamadıysa yalnız denetim zamanı yazılır (önceden bulunmuş pano
    bilgisi silinmez) ve False döner. Başkasının şirketi 404'tür.
    """
    from app.modules.companies import service as companies_service

    companies_service.set_ats(user_id, company_id, ats_type, slug)
    return bool(ats_type)


def open_mailbox(account: MailAccount) -> Any:
    """Hesabın posta kutusu okuyucusu (`MAIL_BACKEND=smtp` değilse sahte okuyucu)."""
    from app.integrations import mail

    return mail.get_mailbox(account)

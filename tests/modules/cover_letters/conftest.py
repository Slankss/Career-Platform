"""Ön yazı testlerinin ortak verisi: yazılım dışı bir meslekten örnek CV, ilan ve şirket.

Burada hiçbir kapı sahtesiyle değiştirilmez: örnek CV gerçek bir `Resume` satırıdır ve ön yazı testleri
CV, ilan ve başvuru modüllerinin gerçek servislerine karşı çalışır. Karşı modülde bir sözleşme adı
değişirse bu klasördeki testler kırılır.
"""

from __future__ import annotations

import copy
from typing import Any

import pytest

from app.extensions import db
from app.models.cv import Resume
from tests import factories

RESUME: dict[str, Any] = {
    "basics": {
        "name": "Zeynep Arslan",
        "label": "Muhasebe Uzmanı",
        "email": "zeynep.arslan@example.com",
        "phone": "+90 532 111 22 33",
        "location": {"address": "Çiçek Sokak No: 12", "postalCode": "34710", "city": "İstanbul"},
    },
    "work": [
        {
            "name": "Delta Lojistik",
            "position": "Muhasebe Uzmanı",
            "startDate": "2021-02",
            "highlights": [
                "Aylık bordro sürecini 240 çalışan için yürüttüm",
                "KDV beyannamelerini hazırladım",
            ],
        },
        {
            "name": "Bahar Tekstil",
            "position": "Muhasebe Asistanı",
            "startDate": "2018-06",
            "endDate": "2021-01",
            "highlights": ["Fatura kayıtlarını Logo üzerinde tuttum"],
        },
    ],
    "education": [{"institution": "Marmara Üniversitesi", "area": "İşletme", "studyType": "Lisans"}],
    "skills": [{"name": "Muhasebe", "keywords": ["Bordro", "KDV", "Logo"]}],
    "certificates": [{"name": "SMMM"}],
    "languages": [{"language": "İngilizce"}],
}


class ResumeStore:
    """Kullanıcının gerçek temel CV'si (`Resume` satırı); `set(user, data)` ile yazılır."""

    def _base(self, user: Any) -> Resume | None:
        return db.session.scalars(db.select(Resume).where(Resume.user_id == user.id, Resume.is_base)).first()

    def set(self, user: Any, data: dict[str, Any] | None = None) -> dict[str, Any]:
        payload = copy.deepcopy(RESUME if data is None else data)
        resume = self._base(user)
        if resume is None:
            factories.make_resume(user, name="Temel CV", is_base=True, data=payload)
        else:
            resume.data = payload
            db.session.commit()
        return copy.deepcopy(payload)

    def clear(self, user: Any) -> None:
        resume = self._base(user)
        if resume is not None:
            db.session.delete(resume)
            db.session.commit()


@pytest.fixture
def resumes() -> ResumeStore:
    return ResumeStore()


@pytest.fixture
def resume(user, resumes) -> dict[str, Any]:
    return resumes.set(user)


@pytest.fixture
def company(user):
    return factories.make_company(
        user,
        "Kuzey Gıda",
        description="Kuzey Gıda 1987'den beri 14 ilde toptan gıda dağıtımı yapıyor. İkinci cümle burada.",
    )


@pytest.fixture
def job(user):
    return factories.make_job(
        None,
        "Kıdemli Muhasebe Uzmanı",
        company_name="Kuzey Gıda",
        skills=["Bordro", "KDV", "SAP"],
        description_text="Bordro, KDV ve SAP deneyimi olan bir muhasebe uzmanı arıyoruz.",
    )

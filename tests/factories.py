"""Model üreticileri. Her işlev kaydı oluşturur, commit eder ve döner; alanlar `**fields` ile ezilir.

Örnekler bilerek farklı mesleklerden seçilmiştir (platform meslekten bağımsızdır).
"""

from __future__ import annotations

import copy
import itertools
from datetime import timedelta
from functools import lru_cache
from typing import Any

from werkzeug.security import generate_password_hash

from app.core import credentials
from app.core.enums import ApplicationStage, Visibility
from app.core.profile import CareerProfile, set_career_profile
from app.core.text import fold, normalize_company_name, normalize_email
from app.core.timeutil import utcnow
from app.extensions import db
from app.models import (
    Application,
    ApplicationEvent,
    ApplicationSnapshot,
    AtsBoard,
    AtsReport,
    Attachment,
    Campaign,
    Company,
    CompanyNote,
    Contact,
    CoverLetter,
    Interview,
    Invite,
    JobPosting,
    MailAccount,
    MailTemplate,
    Notification,
    OutreachMessage,
    Question,
    QuestionSet,
    Reminder,
    Resume,
    ResumeUpload,
    ResumeVersion,
    SavedJob,
    SavedSearch,
    SkillTrendSnapshot,
    StarStory,
    Suppression,
    Tag,
    TaskRun,
    User,
)

DEFAULT_PASSWORD = "dogru-at-pil-zimba-42"

_sequence = itertools.count(1)


def next_number() -> int:
    return next(_sequence)


@lru_cache(maxsize=1)
def _default_password_hash() -> str:
    # scrypt pahalıdır; varsayılan parolanın özeti oturumda bir kez hesaplanır.
    return generate_password_hash(DEFAULT_PASSWORD, method="scrypt")


def _save(obj: Any) -> Any:
    db.session.add(obj)
    db.session.commit()
    return obj


def _user_id(user: User | int) -> int:
    return user if isinstance(user, int) else user.id


# --- Kullanıcı ------------------------------------------------------------------------------------


def make_user(
    email: str | None = None,
    *,
    password: str | None = None,
    display_name: str = "",
    is_admin: bool = False,
    **fields: Any,
) -> User:
    """Kullanıcı. Parola verilmezse `DEFAULT_PASSWORD` kullanılır."""
    number = next_number()
    user = User(
        email=normalize_email(email or f"kullanici{number}@example.com"),
        display_name=display_name or f"Kullanıcı {number}",
        is_admin=is_admin,
        password_hash=_default_password_hash(),
        **fields,
    )
    if password is not None:
        user.set_password(password)
    return _save(user)


def make_invite(
    created_by: User | None = None, *, email: str | None = None, days: int = 7, **fields: Any
) -> Invite:
    fields.setdefault("expires_at", utcnow() + timedelta(days=days))
    return _save(Invite(created_by_id=created_by.id if created_by else None, email=email, **fields))


def enable_fake_llm(user: User | int, **settings: Any) -> None:
    """Kullanıcı için sahte LLM sağlayıcısını açar (`monthly_budget_usd=...` verilebilir)."""
    payload = {"provider": "fake", "api_key": "", "model_fast": "fake-fast", "model_smart": "fake-smart"}
    payload.update(settings)
    credentials.set_credential(_user_id(user), "llm", payload)


# --- Sistem ---------------------------------------------------------------------------------------


def make_career_profile(user: User | int, **fields: Any) -> CareerProfile:
    """Kullanıcıya kariyer profili yazar. Varsayılanlar bilerek yazılım dışı bir meslektendir."""
    fields.setdefault("domains", ["finance"])
    fields.setdefault("target_titles", ["Muhasebe uzmanı"])
    fields.setdefault("skills", ["Muhasebe"])
    profile = CareerProfile(**fields)
    set_career_profile(_user_id(user), profile)
    return profile


def make_task_run(user: User | int | None, **fields: Any) -> TaskRun:
    fields.setdefault("kind", "test.is")
    fields.setdefault("title", "Deneme işi")
    return _save(TaskRun(user_id=_user_id(user) if user is not None else None, **fields))


def make_notification(user: User | int, **fields: Any) -> Notification:
    fields.setdefault("kind", "info")
    fields.setdefault("title", "Bildirim")
    return _save(Notification(user_id=_user_id(user), **fields))


# --- Şirketler ------------------------------------------------------------------------------------


def make_company(user: User | int, name: str | None = None, **fields: Any) -> Company:
    number = next_number()
    name = name or f"Örnek Şirket {number}"
    fields.setdefault("name_norm", normalize_company_name(name))
    fields.setdefault("domain", f"sirket{number}.example.com")
    return _save(Company(user_id=_user_id(user), name=name, **fields))


def make_contact(company: Company, email: str | None = None, **fields: Any) -> Contact:
    email = email or f"ik{next_number()}@{company.domain or 'example.com'}"
    fields.setdefault("name", "İnsan Kaynakları")
    return _save(
        Contact(
            user_id=company.user_id,
            company_id=company.id,
            email=email,
            email_norm=normalize_email(email),
            **fields,
        )
    )


def make_tag(user: User | int, name: str | None = None, **fields: Any) -> Tag:
    return _save(Tag(user_id=_user_id(user), name=name or f"etiket-{next_number()}", **fields))


def make_company_note(company: Company, **fields: Any) -> CompanyNote:
    fields.setdefault("title", "Görüşme notu")
    fields.setdefault("body", "Ekip yapısı ve süreç hakkında notlar.")
    return _save(CompanyNote(user_id=company.user_id, company_id=company.id, **fields))


# --- Outreach -------------------------------------------------------------------------------------


def make_mail_account(
    user: User | int,
    *,
    password: str | None = "uygulama-parolasi",  # noqa: S107
    **fields: Any,
) -> MailAccount:
    number = next_number()
    fields.setdefault("label", "Kişisel")
    fields.setdefault("email", f"gonderen{number}@example.com")
    fields.setdefault("smtp_host", "smtp.example.com")
    account = MailAccount(user_id=_user_id(user), **fields)
    if password is not None:
        account.set_password(password)
    return _save(account)


def make_mail_template(user: User | int, **fields: Any) -> MailTemplate:
    fields.setdefault("name", f"Tanışma {next_number()}")
    fields.setdefault("subject", "{{ sirket }} ekibine başvuru")
    fields.setdefault("body", "Merhaba,\n\n{{ sirket }} bünyesindeki açık pozisyonlarla ilgileniyorum.")
    return _save(MailTemplate(user_id=_user_id(user), **fields))


def make_attachment(user: User | int, **fields: Any) -> Attachment:
    fields.setdefault("filename", "ozgecmis.pdf")
    fields.setdefault("stored_name", f"{next_number():032x}.pdf")
    fields.setdefault("size", 1024)
    fields.setdefault("mime", "application/pdf")
    return _save(Attachment(user_id=_user_id(user), **fields))


def make_campaign(user: User | int, **fields: Any) -> Campaign:
    fields.setdefault("name", f"Kampanya {next_number()}")
    return _save(Campaign(user_id=_user_id(user), **fields))


def make_outreach_message(user: User | int, to_email: str | None = None, **fields: Any) -> OutreachMessage:
    fields.setdefault("subject", "Başvuru")
    fields.setdefault("body", "Merhaba")
    return _save(
        OutreachMessage(
            user_id=_user_id(user), to_email=to_email or f"alici{next_number()}@example.com", **fields
        )
    )


def make_suppression(user: User | int, email: str | None = None, **fields: Any) -> Suppression:
    if email is None and "domain" not in fields:
        email = f"istemeyen{next_number()}@example.com"
    if email is not None:
        fields.setdefault("email_norm", normalize_email(email))
    return _save(Suppression(user_id=_user_id(user), **fields))


# --- İlanlar --------------------------------------------------------------------------------------

#: Varsayılan ilan tek bir mesleğe ya da sektöre bağlı değildir. Belirli bir meslek ya da beceri
#: gereken test `title=` / `description_text=` / `skills=` değerlerini kendisi verir.
DEFAULT_JOB_TITLE = "Operasyon Uzmanı"
DEFAULT_JOB_COMPANY = "Örnek İşletme A.Ş."
DEFAULT_JOB_DESCRIPTION = "Süreç takibi, raporlama ve ekip içi iletişim deneyimi aranıyor."


def make_job(owner: User | int | None = None, title: str | None = None, **fields: Any) -> JobPosting:
    """İlan. `owner` boşsa ortak katalog kaydı, doluysa kullanıcının özel ilanıdır."""
    number = next_number()
    title = title or DEFAULT_JOB_TITLE
    company_name = fields.pop("company_name", DEFAULT_JOB_COMPANY)
    fields.setdefault("source", "manual" if owner is not None else "test")
    fields.setdefault("source_job_id", f"ilan-{number}")
    fields.setdefault("url", f"https://ilan.example.com/{number}")
    fields.setdefault("title_norm", fold(title))
    fields.setdefault("company_name_norm", normalize_company_name(company_name))
    fields.setdefault("description_text", DEFAULT_JOB_DESCRIPTION)
    return _save(
        JobPosting(
            owner_user_id=_user_id(owner) if owner is not None else None,
            title=title,
            company_name=company_name,
            **fields,
        )
    )


def make_ats_board(**fields: Any) -> AtsBoard:
    number = next_number()
    fields.setdefault("ats_type", "greenhouse")
    fields.setdefault("slug", f"ornek-{number}")
    return _save(AtsBoard(**fields))


def make_saved_job(user: User | int, job: JobPosting | None = None, **fields: Any) -> SavedJob:
    job = job or make_job()
    return _save(SavedJob(user_id=_user_id(user), job_id=job.id, **fields))


def make_skill_trend_snapshot(user: User | int, **fields: Any) -> SkillTrendSnapshot:
    """Beceri trendi özeti; varsayılan: içinde bulunulan haftanın (Pazartesi) `week` satırı."""
    today = utcnow().date()
    fields.setdefault("period", "week")
    fields.setdefault("period_start", today - timedelta(days=today.weekday()))
    fields.setdefault("skill", f"Beceri {next_number()}")
    return _save(SkillTrendSnapshot(user_id=_user_id(user), **fields))


def make_saved_search(user: User | int, **fields: Any) -> SavedSearch:
    fields.setdefault("name", f"Arama {next_number()}")
    fields.setdefault("query", "muhasebe uzmanı")
    return _save(SavedSearch(user_id=_user_id(user), **fields))


# --- Başvurular -----------------------------------------------------------------------------------


def make_application(user: User | int, title: str | None = None, **fields: Any) -> Application:
    fields.setdefault("stage", ApplicationStage.SAVED)
    return _save(Application(user_id=_user_id(user), title=title or "Proje Yöneticisi", **fields))


def make_application_event(application: Application, kind: str = "note", **fields: Any) -> ApplicationEvent:
    return _save(
        ApplicationEvent(application_id=application.id, user_id=application.user_id, kind=kind, **fields)
    )


def make_application_snapshot(application: Application, **fields: Any) -> ApplicationSnapshot:
    fields.setdefault("job_title", application.title)
    return _save(ApplicationSnapshot(application_id=application.id, user_id=application.user_id, **fields))


def make_interview(application: Application, **fields: Any) -> Interview:
    fields.setdefault("scheduled_at", utcnow() + timedelta(days=3))
    return _save(Interview(application_id=application.id, user_id=application.user_id, **fields))


def make_reminder(user: User | int, **fields: Any) -> Reminder:
    fields.setdefault("title", "Başvuruyu takip et")
    fields.setdefault("due_at", utcnow() + timedelta(days=1))
    return _save(Reminder(user_id=_user_id(user), **fields))


# --- CV, ATS, ön yazı ------------------------------------------------------------------------------

SAMPLE_RESUME_DATA: dict[str, Any] = {
    "basics": {"name": "Ayşe Yılmaz", "label": "Siber Güvenlik Uzmanı", "email": "ayse@example.com"},
    "work": [
        {
            "name": "Örnek Bankası",
            "position": "SOC Analisti",
            "startDate": "2022-03",
            "highlights": ["SIEM alarmlarını inceledim", "Olay müdahale süreçlerini yürüttüm"],
        }
    ],
    "skills": [{"name": "Güvenlik", "keywords": ["SIEM", "Splunk", "ISO 27001"]}],
    "certificates": [{"name": "CompTIA Security+"}],
}


def make_resume(user: User | int, **fields: Any) -> Resume:
    fields.setdefault("name", f"CV {next_number()}")
    fields.setdefault("data", copy.deepcopy(SAMPLE_RESUME_DATA))
    return _save(Resume(user_id=_user_id(user), **fields))


def make_resume_version(resume: Resume, **fields: Any) -> ResumeVersion:
    fields.setdefault("label", "v1")
    fields.setdefault("data", copy.deepcopy(dict(resume.data or {})))
    return _save(ResumeVersion(user_id=resume.user_id, resume_id=resume.id, **fields))


def make_resume_upload(user: User | int, **fields: Any) -> ResumeUpload:
    fields.setdefault("filename", "ozgecmis.pdf")
    fields.setdefault("stored_name", f"{next_number():032x}.pdf")
    fields.setdefault("text", "Ayşe Yılmaz\nSiber Güvenlik Uzmanı")
    return _save(ResumeUpload(user_id=_user_id(user), **fields))


#: Şema 2 öncesinden kalma rapor sonucu; "eski biçim" yolunu sınamak için `result=` olarak verilir.
LEGACY_ATS_RESULT: dict[str, Any] = {"score": 72}

DEFAULT_ATS_JOB_TEXT = "Ekip Lideri\nAranan nitelikler:\n- Raporlama\n- Ekip yönetimi"


def ats_result(**overrides: Any) -> dict[str, Any]:
    """`ats.service.build_result` biçiminde (şema 2) rapor sonucu: bir karşılanan, bir eksik gereksinim.

    Biçim değişirse `tests/foundation/test_factories.py` bu örneği gerçek denetim çıktısıyla karşılaştırır.
    """
    items = [
        {
            "name": "Raporlama",
            "priority": "must",
            "status": "match",
            "source": "skill",
            "evidence": "Haftalık raporlama süreçlerini yürüttüm",
            "count": 1,
        },
        {
            "name": "Ekip yönetimi",
            "priority": "must",
            "status": "missing",
            "source": "skill",
            "evidence": "",
            "count": 1,
        },
    ]
    empty = {"total": 0, "match": 0, "partial": 0, "missing": 0}
    result: dict[str, Any] = {
        "schema": 2,
        "title": "Ekip Lideri",
        "company": "",
        "source": {"kind": "resume", "label": "CV"},
        "lint": [],
        "content": [],
        "coverage": {
            "items": items,
            "zones_detected": True,
            "used_keywords": False,
            "counts": {
                "must": {"total": 2, "match": 1, "partial": 0, "missing": 1},
                "nice": dict(empty),
                "other": dict(empty),
            },
            "statements": [
                {
                    "priority": "must",
                    "text": "2 zorunlu gereksinimin 1'i karşılanıyor.",
                    "total": 2,
                    "match": 1,
                    "partial": 0,
                    "missing": 1,
                }
            ],
        },
        "job_chars": len(DEFAULT_ATS_JOB_TEXT),
        "llm": None,
    }
    result.update(overrides)
    return result


def make_ats_report(user: User | int, **fields: Any) -> AtsReport:
    """ATS raporu; `result` varsayılanı gerçek (şema 2) biçimdedir. Eski biçim: `LEGACY_ATS_RESULT`."""
    fields.setdefault("job_text", DEFAULT_ATS_JOB_TEXT)
    fields.setdefault("result", ats_result())
    return _save(AtsReport(user_id=_user_id(user), **fields))


def make_cover_letter(user: User | int, **fields: Any) -> CoverLetter:
    fields.setdefault("title", f"Ön yazı {next_number()}")
    fields.setdefault("body", "Sayın yetkili,\n\nİlanınızdaki pozisyona başvurmak istiyorum.")
    return _save(CoverLetter(user_id=_user_id(user), **fields))


# --- Mülakat --------------------------------------------------------------------------------------


def make_question_set(user: User | int, **fields: Any) -> QuestionSet:
    fields.setdefault("title", f"Soru seti {next_number()}")
    return _save(QuestionSet(user_id=_user_id(user), **fields))


def make_question(question_set: QuestionSet, text: str | None = None, **fields: Any) -> Question:
    return _save(
        Question(
            set_id=question_set.id,
            user_id=question_set.user_id,
            text=text or "Zor bir paydaşla yaşadığınız bir durumu anlatır mısınız?",
            **fields,
        )
    )


def make_star_story(user: User | int, **fields: Any) -> StarStory:
    fields.setdefault("title", f"Hikâye {next_number()}")
    fields.setdefault("situation", "Kritik bir teslim tarihi yaklaşıyordu.")
    return _save(StarStory(user_id=_user_id(user), **fields))


# --- Yardımcılar ----------------------------------------------------------------------------------


def publish(obj: Any) -> Any:
    """Kaydı doğrudan yayınlanmış duruma getirir (servisi çağırmadan; görünürlük testleri için)."""
    obj.visibility = Visibility.PUBLISHED
    obj.published_at = utcnow()
    db.session.commit()
    return obj

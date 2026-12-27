"""Akış 9: huni analizi ve beceri boşluğu trendi, elle hesaplanmış küçük bir veri kümesinde doğru çıkar.

Başvurular gerçek servislerle (aşama değişimleri, outreach olayları) ve dondurulmuş saatle kurulur;
beklenen sayılar aşağıdaki tablolardan elle çıkarılmıştır.
"""

from __future__ import annotations

from datetime import date, timedelta

from app.core import events
from app.core.enums import ApplicationStage as S
from app.core.enums import MessageStatus
from app.extensions import db
from app.models.job import SkillTrendSnapshot
from app.modules.applications import analytics
from app.modules.applications import service as applications
from app.modules.cv import service as cv_service
from app.modules.dashboard import service as dashboard_service
from app.modules.jobs import trends
from tests import factories

TZ = "Europe/Istanbul"


def _build_funnel(user, other_user, clock) -> None:
    """Gün 0 = 2026-01-15 (dondurulmuş). Başvurular ve yolları:

    | Kayıt | Kanal        | Yol                                                              |
    |-------|--------------|------------------------------------------------------------------|
    | A1    | ilan         | kaydedildi (hiç başvurulmadı)                                    |
    | A2    | ilan         | G0 başvuruldu, haber yok                                         |
    | A3    | ilan         | G0 başvuruldu, G2 ön görüşme, G5 mülakat                         |
    | A4    | tavsiye      | G0 başvuruldu, G4 reddedildi                                     |
    | A5    | doğrudan     | G0 e-posta gönderildi (başvuruldu), G1 yanıt geldi (aşama aynı)  |
    | A6    | ilan         | G0 başvuruldu, G3 ön görüşme, G6 mülakat, G10 teklif, G12 kabul  |

    Beklenen: toplam 6; başvurulan 5; haber alınan 4 (A3: 2 g, A4: 4 g, A5: 1 g, A6: 3 g -> ortanca 2,5);
    mülakata kalan 2; teklif 1. Huni: 6 / 5 / 2 / 2 / 1 / 1.
    """
    day0 = clock.now
    applications.create_application(user.id, title="A1", channel="job_posting", stage=S.SAVED)
    applications.create_application(user.id, title="A2", channel="job_posting", stage=S.APPLIED)
    a3 = applications.create_application(user.id, title="A3", channel="job_posting", stage=S.APPLIED)
    a4 = applications.create_application(user.id, title="A4", channel="referral", stage=S.APPLIED)
    a6 = applications.create_application(user.id, title="A6", channel="job_posting", stage=S.APPLIED)
    company = factories.make_company(user, "Doğrudan Yazılan Şirket")
    message = factories.make_outreach_message(
        user, "ik@dogrudan.example", company_id=company.id, status=MessageStatus.SENT, sent_at=day0
    )
    events.emit(
        events.outreach_message_sent,
        user_id=user.id,
        message_id=message.id,
        company_id=company.id,
        contact_id=None,
    )
    # Başka kullanıcının başvuruları hiçbir sayıya girmez.
    applications.create_application(other_user.id, title="B1", channel="job_posting", stage=S.APPLIED)
    other = applications.create_application(other_user.id, title="B2", channel="job_posting", stage=S.APPLIED)
    applications.change_stage(other_user.id, other.id, S.SCREENING)

    steps = {
        1: [("reply", None)],
        2: [(a3.id, S.SCREENING)],
        3: [(a6.id, S.SCREENING)],
        4: [(a4.id, S.REJECTED)],
        5: [(a3.id, S.INTERVIEW)],
        6: [(a6.id, S.INTERVIEW)],
        10: [(a6.id, S.OFFER)],
        12: [(a6.id, S.ACCEPTED)],
    }
    for day in sorted(steps):
        clock.move_to(day0 + timedelta(days=day))
        for target, stage in steps[day]:
            if target == "reply":
                events.emit(
                    events.outreach_reply_received,
                    user_id=user.id,
                    message_id=message.id,
                    company_id=company.id,
                    reply_at=clock.now,
                    from_email="ik@dogrudan.example",
                    subject="Ynt",
                )
            else:
                applications.change_stage(user.id, target, stage)
    clock.move_to(day0 + timedelta(days=14))


def test_funnel_numbers_match_the_hand_computed_table(client, user, other_user, login, frozen_time):
    _build_funnel(user, other_user, frozen_time)
    report = analytics.build_report(user.id, date(2026, 1, 1), date(2026, 1, 31), tz=TZ)

    assert (report.total, report.applied, report.responded) == (6, 5, 4)
    assert (report.interviewed, report.offers) == (2, 1)
    assert report.median_response_days == 2.5
    assert [(row["label"], row["value"]) for row in report.funnel] == [
        ("Kaydedildi", 6),
        ("Başvuruldu", 5),
        ("Ön görüşme", 2),
        ("Mülakat", 2),
        ("Teklif", 1),
        ("Kabul", 1),
    ]
    by_channel = {row.label: (row.applied, row.responded, row.interviewed) for row in report.by_channel}
    assert sorted(by_channel.values(), reverse=True) == [(3, 2, 2), (1, 1, 0), (1, 1, 0)]
    assert sum(row.applied for row in report.by_channel) == report.applied
    # Hepsi aynı haftada (12-18 Ocak) başvuruldu.
    assert [(row["week"], row["applied"], row["responded"]) for row in report.by_week] == [
        (date(2026, 1, 12), 5, 4)
    ]
    # Şu an "Başvuruldu"da bekleyenler: A2 ve A5, ikisi de 14 gündür.
    assert report.waiting == 2
    assert {row["label"]: row["value"] for row in report.ageing} == {
        "0-7 gün": 0,
        "8-14 gün": 2,
        "15-21 gün": 0,
        "22-30 gün": 0,
        "30 günden uzun": 0,
    }
    stage_times = {row.stage: row for row in report.stage_times}
    # "Başvuruldu"da tamamlanan kalışlar: A3 2 g, A4 4 g, A6 3 g -> ortanca 3; bekleyen 2.
    assert (stage_times[S.APPLIED].samples, stage_times[S.APPLIED].median_days) == (3, 3.0)
    assert stage_times[S.APPLIED].waiting_now == 2
    # "Ön görüşme": A3 3 g, A6 3 g. "Mülakat": A6 4 g; A3 hâlâ bekliyor.
    assert (stage_times[S.SCREENING].samples, stage_times[S.SCREENING].median_days) == (2, 3.0)
    assert (stage_times[S.INTERVIEW].samples, stage_times[S.INTERVIEW].median_days) == (1, 4.0)
    assert stage_times[S.INTERVIEW].waiting_now == 1
    assert sum(day["count"] for day in report.heatmap) == 5

    # Kanal süzgeci: yalnız ilan başvuruları (A1, A2, A3, A6).
    posting = analytics.build_report(
        user.id, date(2026, 1, 1), date(2026, 1, 31), channel=applications.parse_channel("job_posting"), tz=TZ
    )
    assert (posting.total, posting.applied, posting.responded, posting.interviewed) == (4, 3, 2, 2)
    assert posting.median_response_days == 2.5
    # Aralık dışı: hiçbir şey.
    empty = analytics.build_report(user.id, date(2025, 11, 1), date(2025, 11, 30), tz=TZ)
    assert (empty.total, empty.is_empty) == (0, True)

    # Sayfa ve pano aynı sayıları gösterir.
    login(client, user)
    page = client.get("/applications/analytics?from=2026-01-01&to=2026-01-31")
    assert page.status_code == 200
    html = page.get_data(as_text=True)
    assert "2,5" in html
    assert client.get("/applications/analytics").status_code == 200
    counts = applications.stage_counts(user.id)
    assert {key: value for key, value in counts.items() if value} == {
        "saved": 1,
        "applied": 2,
        "interview": 1,
        "rejected": 1,
        "accepted": 1,
    }
    assert client.get("/").status_code == 200
    assert client.get("/widgets/pipeline").status_code == 200

    # Diğer kullanıcının raporu yalnız kendi iki başvurusudur.
    theirs = analytics.build_report(other_user.id, date(2026, 1, 1), date(2026, 1, 31), tz=TZ)
    assert (theirs.total, theirs.applied, theirs.responded, theirs.interviewed) == (2, 2, 1, 0)


def _trend_job(owner, title: str, skills: list[str], **fields):
    return factories.make_job(owner, title, skills=skills, description_text=", ".join(skills), **fields)


def test_skill_gap_trend_matches_the_hand_computed_table(client, user, other_user, login, frozen_time):
    """Profil: finans alanı, hedef unvan "Muhasebe Uzmanı", beceri Muhasebe. CV becerileri: Bordro, Excel.

    | İlan | Unvan                    | Beceriler                               | Kapsamda mı?              |
    |------|--------------------------|-----------------------------------------|---------------------------|
    | J1   | Muhasebe Uzmanı          | Muhasebe, Bordro, Logo Tiger, E-fatura  | evet (unvan)              |
    | J2   | Muhasebe Uzmanı          | Muhasebe, Logo Tiger, KDV               | evet (unvan)              |
    | J3   | Kıdemli Muhasebe Uzmanı  | Logo Tiger, SAP, Microsoft Excel        | evet (unvan)              |
    | J4   | SOC Analisti             | SIEM, Splunk                            | hayır                     |
    | J5   | Finans Analisti          | KDV, E-fatura                           | evet (alandan 2 beceri)   |
    | J6   | Muhasebe Uzmanı (Mehmet'in özel ilanı) | Gizli Beceri              | hayır (görünmez)          |
    | J7   | Depo Sorumlusu (kaydedilmiş) | Depo yönetimi                       | evet (kaydedilmiş)        |
    | J8   | Muhasebe Uzmanı, 20 hafta önce | Logo Tiger                        | hayır (pencere dışı)      |

    Kapsam 5 ilan. Sayılar: Logo Tiger 3, Muhasebe 2 (profilde), E-fatura 2, KDV 2, Bordro 1 (CV'de),
    Microsoft Excel 1 (CV'de), SAP 1, Depo yönetimi 1.
    Eksikler (sayıya, sonra ada göre): Logo Tiger 3, E-fatura 2, KDV 2, Depo yönetimi 1, SAP 1.
    """
    factories.make_career_profile(
        user, domains=["finance"], target_titles=["Muhasebe Uzmanı"], skills=["Muhasebe"]
    )
    factories.make_resume(
        user,
        is_base=True,
        data={
            "basics": {"name": "Ayşe Yılmaz"},
            "skills": [{"name": "Araçlar", "keywords": ["Bordro", "Excel"]}],
        },
    )
    assert set(cv_service.resume_skills(cv_service.default_resume(user.id).data)) == {
        "Bordro",
        "Microsoft Excel",
    }
    now = frozen_time.now
    _trend_job(None, "Muhasebe Uzmanı", ["Muhasebe", "Bordro", "Logo Tiger", "E-fatura"], company_name="A")
    _trend_job(None, "Muhasebe Uzmanı", ["Muhasebe", "Logo Tiger", "KDV"], company_name="B")
    _trend_job(
        None,
        "Kıdemli Muhasebe Uzmanı",
        ["Logo Tiger", "SAP", "Microsoft Excel"],
        company_name="C",
        first_seen_at=now - timedelta(days=14),
    )
    _trend_job(None, "SOC Analisti", ["SIEM", "Splunk"], company_name="D")
    _trend_job(None, "Finans Analisti", ["KDV", "E-fatura"], company_name="E")
    _trend_job(other_user, "Muhasebe Uzmanı", ["Gizli Beceri"], company_name="F")
    saved = _trend_job(None, "Depo Sorumlusu", ["Depo yönetimi"], company_name="G")
    factories.make_saved_job(user, saved)
    _trend_job(
        None, "Muhasebe Uzmanı", ["Logo Tiger"], company_name="H", first_seen_at=now - timedelta(weeks=20)
    )

    assert trends.compute(user.id) == 5
    view = trends.load(user.id)
    assert view.sample_total == 5
    counts = {row.skill: (row.count, row.in_cv) for row in view.skills}
    assert counts == {
        "Logo Tiger": (3, False),
        "Muhasebe": (2, True),
        "E-fatura": (2, False),
        "KDV": (2, False),
        "Bordro": (1, True),
        "Microsoft Excel": (1, True),
        "SAP": (1, False),
        "Depo yönetimi": (1, False),
    }
    assert [(row.skill, row.count) for row in view.missing] == [
        ("Logo Tiger", 3),
        ("E-fatura", 2),
        ("KDV", 2),
        ("Depo yönetimi", 1),
        ("SAP", 1),
    ]
    assert "Gizli Beceri" not in counts
    assert "SIEM" not in counts
    # Haftalık seri: J3 iki hafta önce (29 Aralık haftası), diğer dördü bu hafta (12 Ocak haftası).
    logo = next(row for row in view.skills if row.skill == "Logo Tiger")
    assert {week: count for week, count in logo.series.items() if count} == {
        date(2025, 12, 29): 1,
        date(2026, 1, 12): 2,
    }
    assert {week: total for week, total in view.samples.items() if total} == {
        date(2025, 12, 29): 1,
        date(2026, 1, 12): 4,
    }
    assert view.is_small is True
    assert {row.trend for row in view.skills} == {"unknown"}  # 20 ilandan az: yön söylenmez

    # Pano bileşeni aynı eksikleri, aynı sırayla gösterir.
    widget = dashboard_service.skill_gap_widget(user.id)
    assert (widget["available"], widget["empty"], widget["sample_total"]) == (True, False, 5)
    assert widget["rows"] == [
        {"skill": "Logo Tiger", "count": 3},
        {"skill": "E-fatura", "count": 2},
        {"skill": "KDV", "count": 2},
        {"skill": "Depo yönetimi", "count": 1},
        {"skill": "SAP", "count": 1},
    ]
    login(client, user)
    page = client.get("/jobs/trends")
    assert page.status_code == 200
    html = page.get_data(as_text=True)
    assert "Logo Tiger" in html
    assert "Gizli Beceri" not in html
    drill = client.get("/jobs/trends/skill?skill=Logo%20Tiger")
    assert drill.status_code == 200
    assert drill.get_data(as_text=True).count("Muhasebe Uzmanı") >= 3
    home = client.get("/").get_data(as_text=True)
    assert "Logo Tiger" in home or "Logo Tiger" in client.get("/widgets/skill_gap").get_data(as_text=True)

    # Eksik beceri CV'ye eklenince yeniden hesap "CV'de" der.
    resume = cv_service.default_resume(user.id)
    assert (
        client.post(
            f"/cv/{resume.id}/section/skills",
            data={"items-0-name": "Araçlar", "items-0-keywords": "Bordro, Excel, Logo Tiger"},
        ).status_code
        == 302
    )
    refreshed = client.post("/jobs/trends/refresh")
    assert refreshed.status_code == 302
    db.session.expire_all()
    view = trends.load(user.id)
    assert [(row.skill, row.count) for row in view.missing][:2] == [("E-fatura", 2), ("KDV", 2)]
    assert next(row for row in view.skills if row.skill == "Logo Tiger").in_cv is True

    # Mehmet'in özeti yok; Ayşe'ninki ona görünmez.
    assert db.session.query(SkillTrendSnapshot).filter_by(user_id=other_user.id).count() == 0
    assert dashboard_service.skill_gap_widget(other_user.id)["empty"] is True

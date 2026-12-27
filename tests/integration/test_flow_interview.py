"""Akış 4: mülakat planlanır -> hatırlatma + mülakat günü sayfası + soru seti + çalışma (pratik) ->
görüşme sonrası değerlendirme başvurunun zaman çizelgesine düşer.

Başvurular, hatırlatmalar ve mülakat modülleri birlikte çalışır; hiçbiri yamalanmaz.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from app.core.enums import ApplicationStage, ReminderKind
from app.extensions import db
from app.models import Application, ApplicationEvent, Interview, Question, QuestionSet, Reminder
from app.models.system import Notification
from app.modules.reminders import service as reminders_service
from tests import factories


def _kinds(application_id: int) -> list[str]:
    return [
        row.kind
        for row in db.session.query(ApplicationEvent)
        .filter_by(application_id=application_id)
        .order_by(ApplicationEvent.id)
    ]


def test_interview_reminder_day_page_set_practice_debrief(client, user, other_user, login, frozen_time):
    # Dondurulmuş an: 2026-01-15 09:00 UTC = 12:00 İstanbul.
    factories.make_career_profile(user, domains=["finance"], target_titles=["Muhasebe Uzmanı"])
    company = factories.make_company(user, "Çınar Holding")
    job = factories.make_job(None, "Muhasebe Uzmanı", company_name="Çınar Holding")
    login(client, user)
    created = client.post(
        "/applications/new",
        data={
            "title": "Muhasebe Uzmanı",
            "company_name": "Çınar Holding",
            "channel": "job_posting",
            "stage": "applied",
            "job_id": str(job.id),
        },
    )
    assert created.status_code == 302
    application = db.session.query(Application).one()
    assert application.company_id == company.id  # yazılan ad kullanıcının şirket kaydına bağlanır
    (follow_up,) = db.session.query(Reminder).filter_by(kind=ReminderKind.FOLLOW_UP)

    # --- Mülakat planla ------------------------------------------------------------------------------
    assert client.get(f"/applications/{application.id}/interviews/new").status_code == 200
    scheduled = client.post(
        f"/applications/{application.id}/interviews/new",
        data={
            "scheduled_at": "2026-01-20T14:00",
            "duration_minutes": "45",
            "kind": "video",
            "location": "https://meet.example.com/cinar-ik",
            "outcome": "pending",
            "notes": "İK ile ilk görüşme",
            "move_stage": "y",
        },
    )
    assert scheduled.status_code == 302, scheduled.get_data(as_text=True)[:800]
    interview = db.session.query(Interview).one()
    assert interview.scheduled_at == datetime(2026, 1, 20, 11, 0, tzinfo=UTC)  # 14:00 İstanbul
    db.session.expire_all()
    assert application.stage == ApplicationStage.INTERVIEW
    assert "interview_scheduled" in _kinds(application.id)

    # --- Hatırlatma ----------------------------------------------------------------------------------
    (reminder,) = db.session.query(Reminder).filter_by(kind=ReminderKind.INTERVIEW)
    assert (reminder.user_id, reminder.interview_id, reminder.application_id) == (
        user.id,
        interview.id,
        application.id,
    )
    assert reminder.auto is True
    assert reminder.due_at == datetime(2026, 1, 19, 11, 0, tzinfo=UTC)
    assert "Çınar Holding" in reminder.title
    # Mülakat aşamasına geçince "yanıt gelmedi, takip et" hatırlatması kalkar.
    assert db.session.get(Reminder, follow_up.id) is None or db.session.get(Reminder, follow_up.id).done_at
    reminders_page = client.get("/reminders/").get_data(as_text=True)
    assert "Çınar Holding" in reminders_page
    assert "Mülakat" in reminders_page
    token = user.ics_token or reminders_service.regenerate_token(user.id)
    feed = client.get(f"/reminders/feed/{token}.ics")
    assert feed.status_code == 200
    assert b"20260120T110000Z" in feed.data

    # --- Mülakat günü sayfası (henüz set yok) -----------------------------------------------------------
    detail = client.get(f"/applications/{application.id}").get_data(as_text=True)
    assert f"/interviews/day/{interview.id}" in detail
    day = client.get(f"/interviews/day/{interview.id}")
    assert day.status_code == 200
    day_html = day.get_data(as_text=True)
    assert "Çınar Holding" in day_html
    assert "https://meet.example.com/cinar-ik" in day_html
    assert f"/interviews/sets/new?application_id={application.id}" in day_html

    # --- Soru seti --------------------------------------------------------------------------------------
    form = client.get(f"/interviews/sets/new?application_id={application.id}")
    assert form.status_code == 200
    form_html = form.get_data(as_text=True)
    assert "Çınar Holding" in form_html
    made = client.post(
        "/interviews/sets/new",
        data={
            "title": "Çınar Holding – Muhasebe Uzmanı",
            "language": "tr",
            "application_id": str(application.id),
            "fill": "bank",
            "domains": ["finance"],
            "size": "short",
        },
    )
    assert made.status_code == 302, made.get_data(as_text=True)[:800]
    question_set = db.session.query(QuestionSet).one()
    assert (question_set.user_id, question_set.application_id) == (user.id, application.id)
    assert question_set.visibility == "private"
    questions = db.session.query(Question).filter_by(set_id=question_set.id).order_by(Question.position).all()
    assert len(questions) == 16
    assert {q.user_id for q in questions} == {user.id}
    assert {str(q.category) for q in questions} >= {"technical", "behavioral"}
    assert client.get(f"/interviews/sets/{question_set.id}").status_code == 200
    assert client.get(f"/interviews/sets/{question_set.id}/brief").status_code == 200
    # Mülakat günü sayfası artık seti gösterir.
    day_html = client.get(f"/interviews/day/{interview.id}").get_data(as_text=True)
    assert f"/interviews/sets/{question_set.id}" in day_html

    # --- Çalışma ----------------------------------------------------------------------------------------
    practice = client.get(f"/interviews/sets/{question_set.id}/practice?mode=all")
    assert practice.status_code == 200
    first, second = questions[0], questions[1]
    assert client.post(f"/interviews/questions/{first.id}/grade", data={"grade": "good"}).status_code == 302
    assert (
        client.post(f"/interviews/questions/{second.id}/grade", data={"grade": "unknown"}).status_code == 302
    )
    db.session.expire_all()
    assert (first.box, first.review_count, first.last_grade) == (2, 1, "good")
    assert (second.box, second.review_count, second.last_grade) == (1, 1, "unknown")
    assert first.next_review_at > second.next_review_at
    assert client.get("/interviews/review").status_code == 200
    assert client.get("/interviews/").status_code == 200

    # --- Hatırlatma zamanı gelir --------------------------------------------------------------------------
    frozen_time.move_to(datetime(2026, 1, 19, 11, 5, tzinfo=UTC))
    assert reminders_service.notify_due() == 1
    (note,) = db.session.query(Notification).filter_by(user_id=user.id, kind="reminders.due")
    assert "Çınar Holding" in note.title
    assert reminders_service.notify_due() == 0
    assert db.session.query(Notification).filter_by(user_id=other_user.id).count() == 0

    # --- Görüşme sonrası değerlendirme ----------------------------------------------------------------------
    frozen_time.move_to(datetime(2026, 1, 20, 12, 30, tzinfo=UTC))
    saved = client.post(
        f"/interviews/day/{interview.id}/debrief",
        data={
            "feeling": "good",
            "went_well": "Bordro sürecini örnekle anlattım.",
            "to_improve": "KDV iadesi sorusunda duraksadım.",
            "asked_questions": "KDV iadesi sürecini anlatır mısınız?\n"
            "Ay sonu kapanışında hangi kontrolleri yaparsınız?",
            "next_steps": "Bir hafta içinde dönüş yapacaklar.",
            "add_to_set": "y",
        },
    )
    assert saved.status_code == 302, saved.get_data(as_text=True)[:800]
    db.session.expire_all()
    (debrief,) = db.session.query(ApplicationEvent).filter_by(
        application_id=application.id, kind="interview_debrief"
    )
    assert debrief.user_id == user.id
    assert debrief.data["interview_id"] == interview.id
    assert debrief.data["feeling"] == "good"
    assert len(debrief.data["asked"]) == 2
    added = db.session.query(Question).filter_by(set_id=question_set.id, source="debrief").all()
    assert sorted(q.text for q in added) == [
        "Ay sonu kapanışında hangi kontrolleri yaparsınız?",
        "KDV iadesi sürecini anlatır mısınız?",
    ]
    assert all(q.estimated is False for q in added)
    timeline = client.get(f"/applications/{application.id}").get_data(as_text=True)
    assert "Mülakat değerlendirmesi" in timeline
    assert "Bordro sürecini örnekle anlattım." in timeline
    assert "KDV iadesi sürecini anlatır mısınız?" in timeline
    # Aynı değerlendirme yeniden gönderilirse sorular ikinci kez eklenmez.
    client.post(
        f"/interviews/day/{interview.id}/debrief",
        data={"asked_questions": "KDV iadesi sürecini anlatır mısınız?", "add_to_set": "y"},
    )
    assert db.session.query(Question).filter_by(set_id=question_set.id, source="debrief").count() == 2

    # Sonuç girilince bekleyen hatırlatma kalmaz.
    edited = client.post(
        f"/applications/interviews/{interview.id}/edit",
        data={
            "scheduled_at": "2026-01-20T14:00",
            "duration_minutes": "45",
            "kind": "video",
            "location": "https://meet.example.com/cinar-ik",
            "outcome": "passed",
        },
    )
    assert edited.status_code == 302, edited.get_data(as_text=True)[:800]
    assert db.session.query(Reminder).filter_by(kind=ReminderKind.INTERVIEW, done_at=None).count() == 0

    # --- Yalıtım --------------------------------------------------------------------------------------------
    login(client, other_user)
    assert client.get(f"/interviews/day/{interview.id}").status_code == 404
    assert client.get(f"/interviews/sets/{question_set.id}").status_code == 404
    assert client.get(f"/interviews/sets/{question_set.id}/practice").status_code == 404
    assert client.post(f"/interviews/questions/{first.id}/grade", data={"grade": "good"}).status_code == 404
    assert client.post(f"/interviews/day/{interview.id}/debrief", data={"went_well": "x"}).status_code == 404
    assert (
        client.post(
            "/interviews/sets/new",
            data={
                "title": "Sızma",
                "language": "tr",
                "application_id": str(application.id),
                "fill": "empty",
                "size": "short",
            },
        ).status_code
        == 404
    )
    assert db.session.query(QuestionSet).filter_by(user_id=other_user.id).count() == 0


def test_interview_moved_reschedules_the_single_reminder(client, user, login, frozen_time):
    application = factories.make_application(user, "Depo Sorumlusu", stage=ApplicationStage.SCREENING)
    login(client, user)
    values = {"duration_minutes": "30", "kind": "onsite", "outcome": "pending", "move_stage": "y"}
    client.post(
        f"/applications/{application.id}/interviews/new", data={**values, "scheduled_at": "2026-01-22T10:00"}
    )
    interview = db.session.query(Interview).one()
    client.post(
        f"/applications/interviews/{interview.id}/edit", data={**values, "scheduled_at": "2026-01-25T10:00"}
    )
    db.session.expire_all()
    (reminder,) = db.session.query(Reminder).filter_by(kind=ReminderKind.INTERVIEW)
    assert reminder.due_at == datetime(2026, 1, 24, 7, 0, tzinfo=UTC)
    assert reminder.due_at == interview.scheduled_at - timedelta(days=1)
    deleted = client.post(f"/applications/interviews/{interview.id}/delete")
    assert deleted.status_code == 302
    assert db.session.query(Reminder).filter_by(kind=ReminderKind.INTERVIEW).count() == 0
    assert client.get(f"/interviews/day/{interview.id}").status_code == 404
    assert client.get(f"/applications/{application.id}").status_code == 200

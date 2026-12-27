"""Görüşme günü, görüşme sonrası değerlendirme, yayınlama/kopyalama ve kabuk bütünleşmesi."""

from __future__ import annotations

from datetime import timedelta

import pytest
from werkzeug.exceptions import NotFound

from app.core import nav
from app.core.enums import Visibility
from app.core.errors import DomainError
from app.core.timeutil import utcnow
from app.extensions import db
from app.models.application import ApplicationEvent
from app.models.interview import Question, QuestionSet
from app.modules import interviews
from app.modules.applications import service as applications_service
from app.modules.interviews import checklist, day, service
from tests import factories


@pytest.fixture
def scheduled(user):
    company = factories.make_company(user, "Deniz Lojistik")
    application = factories.make_application(user, "Planlama uzmanı", company_id=company.id)
    interview = factories.make_interview(
        application,
        scheduled_at=utcnow() - timedelta(hours=3),
        duration_minutes=45,
        location="https://meet.example/abc-defg",
        notes="İK ve ekip lideri katılacak.",
    )
    question_set = factories.make_question_set(
        user, title="Planlama seti", application_id=application.id, checklist=checklist.defaults()
    )
    factories.make_question(question_set, "Stok düzeyini nasıl belirlersiniz?", position=1)
    return application, interview, question_set


class TestDayView:
    def test_meeting_url_only_for_plain_http_links(self):
        assert day.meeting_url(" https://meet.example/abc ") == "https://meet.example/abc"
        assert day.meeting_url("http://meet.example/abc") == "http://meet.example/abc"
        assert day.meeting_url("Levent ofisi, 4. kat") is None
        assert day.meeting_url("https://meet.example/abc parola 1234") is None
        assert day.meeting_url("javascript:alert(1)") is None
        assert day.meeting_url("ftp://dosya.example/x") is None
        assert day.meeting_url(None) is None

    def test_view_gathers_set_stories_and_times(self, user, other_user, scheduled):
        _application, interview, question_set = scheduled
        story = factories.make_star_story(user, title="Benim hikâyem")
        factories.make_star_story(other_user, title="Yabancı hikâye")
        view = day.view(user.id, interview.id)
        assert view.question_set.id == question_set.id
        assert [row.id for row in view.stories] == [story.id]
        assert view.meeting_url == "https://meet.example/abc-defg"
        assert view.is_past is True
        assert view.ends_at == interview.scheduled_at + timedelta(minutes=45)

    def test_other_users_interview_is_404(self, other_user, scheduled):
        _application, interview, _question_set = scheduled
        with pytest.raises(NotFound):
            day.view(other_user.id, interview.id)

    def test_page_shows_time_in_user_timezone(self, client, user, login, frozen_time):
        user.timezone = "Europe/Istanbul"
        db.session.commit()
        application = factories.make_application(user, "Planlama uzmanı")
        # 2026-01-20 22:30 UTC, İstanbul'da ertesi gün 01:30.
        interview = factories.make_interview(
            application,
            scheduled_at=utcnow().replace(day=20, hour=22, minute=30),
            location="Levent ofisi, 4. kat",
        )
        login(client, user)
        html = client.get(f"/interviews/day/{interview.id}").get_data(as_text=True)
        assert "21.01.2026 01:30" in html
        assert "20.01.2026 22:30" not in html
        assert "Europe/Istanbul" in html
        assert "Levent ofisi, 4. kat" in html
        assert "Görüşme bağlantısını aç" not in html
        assert "Bu başvuru için soru seti yok" in html
        assert f"application_id={application.id}" in html

    def test_page_links_meeting_set_and_checklist(self, client, user, login, scheduled):
        _application, interview, question_set = scheduled
        login(client, user)
        html = client.get(f"/interviews/day/{interview.id}").get_data(as_text=True)
        assert 'href="https://meet.example/abc-defg"' in html
        assert 'rel="noopener noreferrer"' in html
        assert "İK ve ekip lideri katılacak." in html
        assert "Planlama seti" in html
        assert f"/interviews/sets/{question_set.id}/practice" in html
        assert "Hazırlık listesi" in html
        assert "Görüşme sonrası değerlendirme" in html


class TestDebrief:
    def test_parse_asked(self):
        raw = "- Kendinizi tanıtır mısınız?\n\n• Neden   biz?\n* Neden biz?\n   \nMaaş beklentiniz?"
        assert day.parse_asked(raw) == ["Kendinizi tanıtır mısınız?", "Neden biz?", "Maaş beklentiniz?"]
        assert day.parse_asked(None) == []
        assert len(day.parse_asked("\n".join(f"Soru {n}?" for n in range(80)))) == day.MAX_ASKED

    def test_debrief_is_saved_as_application_event_and_questions_join_the_set(self, user, scheduled):
        application, interview, question_set = scheduled
        result = day.save_debrief(
            user.id,
            interview.id,
            feeling="good",
            went_well="Örneklerim somuttu.",
            to_improve="Rakamları hazır tutmalıyım.",
            asked_questions="Stok düzeyini nasıl belirlersiniz?\nBir tedarikçi gecikirse ne yaparsınız?",
            next_steps="Hafta içinde dönecekler.",
        )
        assert result == {"asked": 2, "added": 1}

        event = db.session.query(ApplicationEvent).filter_by(kind=day.DEBRIEF_EVENT).one()
        assert (event.user_id, event.application_id) == (user.id, application.id)
        assert event.data["interview_id"] == interview.id
        assert event.data["feeling"] == "good"
        assert event.data["title"] == "Mülakat değerlendirmesi"
        assert "Genel izlenim: İyi geçti" in event.data["text"]
        assert "- Bir tedarikçi gecikirse ne yaparsınız?" in event.data["text"]
        assert len(event.data["asked"]) == 2

        db.session.expire_all()
        added = db.session.get(QuestionSet, question_set.id).questions[-1]
        assert (added.text, added.source, added.estimated) == (
            "Bir tedarikçi gecikirse ne yaparsınız?",
            "debrief",
            False,
        )

    def test_add_to_set_can_be_declined(self, user, scheduled):
        _application, interview, question_set = scheduled
        result = day.save_debrief(user.id, interview.id, asked_questions="Yeni soru?", add_to_set=False)
        assert result == {"asked": 1, "added": 0}
        assert db.session.query(Question).filter_by(set_id=question_set.id).count() == 1

    def test_empty_debrief_is_rejected(self, user, scheduled):
        _application, interview, _question_set = scheduled
        with pytest.raises(DomainError) as error:
            day.save_debrief(user.id, interview.id, went_well="   ", feeling="uydurma")
        assert error.value.code == "debrief_empty"
        assert db.session.query(ApplicationEvent).filter_by(kind=day.DEBRIEF_EVENT).count() == 0

    def test_debrief_is_written_by_the_real_applications_service(self, user, scheduled):
        """Yama yok: olay `applications.service.add_event` ile yazılır ve sözlükteki türle eşleşir."""
        application, interview, question_set = scheduled
        day.save_debrief(user.id, interview.id, feeling="good", asked_questions="Yeni soru?")
        assert day.DEBRIEF_EVENT == applications_service.EventKind.INTERVIEW_DEBRIEF
        (event,) = [
            row
            for row in applications_service.timeline_events(user.id, application.id)
            if row.kind == applications_service.EventKind.INTERVIEW_DEBRIEF
        ]
        assert event.user_id == user.id
        assert event.data["interview_id"] == interview.id
        assert event.data["asked"] == ["Yeni soru?"]
        assert db.session.query(Question).filter_by(set_id=question_set.id).count() == 2

    def test_other_user_cannot_debrief(self, other_user, scheduled):
        _application, interview, _question_set = scheduled
        with pytest.raises(NotFound):
            day.save_debrief(other_user.id, interview.id, went_well="Her şey")
        assert db.session.query(ApplicationEvent).filter_by(kind=day.DEBRIEF_EVENT).count() == 0

    def test_debrief_form_post(self, client, user, login, scheduled):
        application, interview, _question_set = scheduled
        login(client, user)
        response = client.post(
            f"/interviews/day/{interview.id}/debrief",
            data={
                "feeling": "mixed",
                "went_well": "Sakin kaldım.",
                "asked_questions": "Neden biz?",
                "add_to_set": "y",
            },
        )
        assert response.status_code == 302
        event = db.session.query(ApplicationEvent).filter_by(kind=day.DEBRIEF_EVENT).one()
        assert event.application_id == application.id
        assert "Sakin kaldım." in event.data["text"]

    def test_empty_form_post_saves_nothing(self, client, user, login, scheduled):
        _application, interview, _question_set = scheduled
        login(client, user)
        response = client.post(f"/interviews/day/{interview.id}/debrief", data={}, follow_redirects=True)
        assert response.status_code in (200, 400)
        assert db.session.query(ApplicationEvent).filter_by(kind=day.DEBRIEF_EVENT).count() == 0


class TestPublishAndClone:
    @pytest.fixture
    def published(self, user):
        company = factories.make_company(user, "Deniz Lojistik")
        application = factories.make_application(user, "Planlama uzmanı", company_id=company.id)
        job = factories.make_job(None, "Planlama uzmanı")
        story = factories.make_star_story(user, title="Sahibinin hikâyesi")
        base = checklist.defaults()
        ticked = checklist.toggle(base, base[0]["id"])
        question_set = factories.make_question_set(
            user,
            title="Planlama görüşmesi soruları",
            description="Genel hazırlık",
            language="tr",
            application_id=application.id,
            job_id=job.id,
            company_id=company.id,
            checklist=[
                *ticked,
                {"id": "ozel", "group": "research", "text": "Sahibinin özel maddesi", "done": True},
            ],
            research={"source": {"url": "https://deniz.example/about", "text": "Sahibinin aldığı alıntı"}},
        )
        factories.make_question(
            question_set,
            "Stok düzeyini nasıl belirlersiniz?",
            position=1,
            hint="Talep, tedarik süresi, güvenlik stoğu.",
            topic="Stok yönetimi",
            source="bank",
            estimated=True,
            answer_notes="Sahibinin gizli yanıt notu",
            story_id=story.id,
            box=4,
            next_review_at=utcnow() + timedelta(days=3),
            review_count=6,
            last_grade="good",
            last_reviewed_at=utcnow(),
        )
        factories.make_question(question_set, "Neden bu alan?", category="company", position=2)
        return factories.publish(question_set)

    def test_clone_copies_questions_but_nothing_personal(self, user, other_user, published):
        copy = service.clone_set(published, other_user.id)
        db.session.commit()

        assert copy.id != published.id
        assert copy.user_id == other_user.id
        assert (copy.title, copy.description, copy.language) == (
            "Planlama görüşmesi soruları",
            "Genel hazırlık",
            "tr",
        )
        assert (copy.application_id, copy.job_id, copy.company_id) == (None, None, None)
        assert copy.visibility == Visibility.PRIVATE
        assert not copy.research
        assert [item["text"] for item in copy.checklist] == [item["text"] for item in checklist.defaults()]
        assert not any(item["done"] for item in copy.checklist)

        first, second = copy.questions
        assert (first.text, first.hint, first.topic, first.source, first.estimated, first.position) == (
            "Stok düzeyini nasıl belirlersiniz?",
            "Talep, tedarik süresi, güvenlik stoğu.",
            "Stok yönetimi",
            "bank",
            True,
            1,
        )
        assert first.user_id == other_user.id
        assert first.answer_notes in (None, "")
        assert first.story_id is None
        assert (first.box, first.next_review_at, first.last_grade, first.last_reviewed_at) == (
            1,
            None,
            None,
            None,
        )
        assert not first.review_count
        assert (second.text, second.category) == ("Neden bu alan?", "company")

        db.session.refresh(published)
        assert published.user_id == user.id
        assert len(published.questions) == 2
        assert published.questions[0].answer_notes == "Sahibinin gizli yanıt notu"

    def test_clone_through_community_endpoint(self, client, other_user, login, published):
        login(client, other_user)
        response = client.post(f"/community/question_set/{published.id}/clone")
        assert response.status_code in (200, 204, 302)
        copy = db.session.query(QuestionSet).filter_by(user_id=other_user.id).one()
        assert len(copy.questions) == 2
        assert all(q.answer_notes in (None, "") and q.story_id is None for q in copy.questions)

    def test_private_set_cannot_be_cloned_by_others(self, client, user, other_user, login):
        private = factories.make_question_set(user, title="Özel set")
        factories.make_question(private, "Soru")
        login(client, other_user)
        assert client.post(f"/community/question_set/{private.id}/clone").status_code == 404
        assert db.session.query(QuestionSet).filter_by(user_id=other_user.id).count() == 0

    def test_published_view_hides_owner_notes_and_owner_actions(self, client, other_user, login, published):
        login(client, other_user)
        response = client.get(f"/interviews/sets/{published.id}")
        assert response.status_code == 200
        html = response.get_data(as_text=True)
        assert "Stok düzeyini nasıl belirlersiniz?" in html
        assert "Talep, tedarik süresi, güvenlik stoğu." in html
        for secret in (
            "Sahibinin gizli yanıt notu",
            "Sahibinin hikâyesi",
            "Sahibinin özel maddesi",
            "Deniz Lojistik",
        ):
            assert secret not in html, secret
        assert f"/interviews/sets/{published.id}/edit" not in html
        assert f"/interviews/sets/{published.id}/delete" not in html
        assert "data-reorder-url" not in html

    def test_published_set_stays_read_only_for_others(self, client, other_user, login, published):
        login(client, other_user)
        question = published.questions[0]
        for url in (
            f"/interviews/sets/{published.id}/edit",
            f"/interviews/sets/{published.id}/brief",
            f"/interviews/sets/{published.id}/bank",
            f"/interviews/sets/{published.id}/practice",
            f"/interviews/questions/{question.id}/edit",
        ):
            assert client.get(url).status_code == 404, url
        for url in (
            f"/interviews/sets/{published.id}/delete",
            f"/interviews/questions/{question.id}/delete",
            f"/interviews/questions/{question.id}/grade",
        ):
            assert client.post(url, data={"grade": "good"}).status_code == 404, url
        db.session.expire_all()
        assert db.session.get(Question, question.id).box == 4

    def test_owner_can_publish_and_unpublish(self, client, user, other_user, login):
        question_set = factories.make_question_set(user, title="Paylaşılacak set")
        login(client, user)
        assert client.post(f"/community/question_set/{question_set.id}/publish").status_code in (
            200,
            204,
            302,
        )
        db.session.refresh(question_set)
        assert question_set.visibility == Visibility.PUBLISHED
        assert client.post(f"/community/question_set/{question_set.id}/unpublish").status_code in (
            200,
            204,
            302,
        )
        db.session.refresh(question_set)
        assert question_set.visibility == Visibility.PRIVATE
        login(client, other_user)
        assert client.get(f"/interviews/sets/{question_set.id}").status_code == 404

    def test_set_summary_has_no_personal_text(self, published):
        text = service.set_summary(published)
        assert "2 soru" in text
        assert "gizli" not in text
        assert "Deniz" not in text


class TestShellIntegration:
    def test_nav_and_commands_point_to_real_endpoints(self, app):
        endpoints = {rule.endpoint for rule in app.url_map.iter_rules()}
        assert interviews.NAV.endpoint in endpoints
        for link in interviews.NAV.links:
            assert link.endpoint in endpoints, link.endpoint
        ids = [command.id for command in interviews.COMMANDS]
        assert len(set(ids)) == len(ids)
        for command in interviews.COMMANDS:
            assert command.endpoint in endpoints, command.endpoint

    def test_palette_search_returns_own_sets_and_stories(self, app, user, other_user):
        own = factories.make_question_set(user, title="Hemşirelik görüşmesi")
        factories.make_star_story(user, title="Hemşirelikte zor bir gece")
        factories.make_question_set(other_user, title="Hemşirelik (başkası)")
        with app.test_request_context():
            results = interviews.search_provider(user.id, "hemsirelik", 10)
        assert {result.kind for result in results} == {"Soru seti", "STAR hikâyesi"}
        assert f"/interviews/sets/{own.id}" in [result.url for result in results]
        assert all("başkası" not in result.label for result in results)

    def test_status_item_only_when_something_is_due(self, app, user):
        question_set = factories.make_question_set(user)
        with app.test_request_context():
            assert interviews.status_item(user.id) is None
            factories.make_question(question_set, "Soru", next_review_at=utcnow() - timedelta(days=1))
            item = interviews.status_item(user.id)
        assert item is not None
        assert item.value == "1 soru"
        assert item.url.endswith("/interviews/review")

    def test_module_is_registered_with_the_shell(self, app):
        assert any(entry.key == "interviews" for entry in nav.nav_entries())

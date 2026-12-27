"""Mülakat sayfaları: duman testleri, giriş kapısı ve kiracı yalıtımı."""

from __future__ import annotations

from datetime import timedelta

import pytest

from app.core.timeutil import utcnow
from app.extensions import db
from app.models.interview import Question, QuestionSet, StarStory
from tests import factories


@pytest.fixture
def world(user):
    """Bir kullanıcının dolu çalışma alanı: şirket, başvuru, mülakat, set, sorular, hikâye."""
    company = factories.make_company(user, "Deniz Lojistik")
    application = factories.make_application(user, "Planlama uzmanı", company_id=company.id)
    interview = factories.make_interview(application, scheduled_at=utcnow() + timedelta(days=2))
    story = factories.make_star_story(user, title="Geciken sevkiyat", tags=["Problem çözme"])
    question_set = factories.make_question_set(
        user, title="Planlama görüşmesi", application_id=application.id, company_id=company.id
    )
    first = factories.make_question(question_set, "Stok düzeyini nasıl belirlersiniz?", position=1)
    second = factories.make_question(
        question_set,
        "Bir anlaşmazlığı nasıl çözdünüz?",
        category="behavioral",
        position=2,
        answer_notes="Kendi gizli notum",
        story_id=story.id,
    )
    return {
        "company": company,
        "application": application,
        "interview": interview,
        "story": story,
        "set": question_set,
        "first": first,
        "second": second,
    }


def _get_urls(world) -> list[str]:
    set_id, question_id = world["set"].id, world["first"].id
    return [
        "/interviews/",
        "/interviews/?q=planlama",
        "/interviews/sets/new",
        f"/interviews/sets/new?application_id={world['application'].id}",
        f"/interviews/sets/new?company_id={world['company'].id}",
        f"/interviews/sets/{set_id}",
        f"/interviews/sets/{set_id}?category=behavioral",
        f"/interviews/sets/{set_id}/edit",
        f"/interviews/sets/{set_id}/brief",
        f"/interviews/sets/{set_id}/bank",
        f"/interviews/sets/{set_id}/bank?domain=finance&q=mutabakat",
        f"/interviews/sets/{set_id}/questions/new",
        f"/interviews/questions/{question_id}/edit",
        f"/interviews/sets/{set_id}/practice",
        f"/interviews/sets/{set_id}/practice?mode=new",
        f"/interviews/sets/{set_id}/practice?mode=all&skip={question_id}",
        "/interviews/review",
        "/interviews/stories",
        "/interviews/stories?tag=Problem+çözme&q=sevkiyat",
        "/interviews/stories/new",
        f"/interviews/stories/{world['story'].id}/edit",
        f"/interviews/day/{world['interview'].id}",
    ]


class TestSmoke:
    def test_every_page_renders(self, client, user, login, world):
        login(client, user)
        for url in _get_urls(world):
            response = client.get(url)
            assert response.status_code == 200, url
            assert "<title>" in response.get_data(as_text=True), url

    def test_empty_account_pages_render(self, client, user, login):
        login(client, user)
        for url in ("/interviews/", "/interviews/review", "/interviews/stories", "/interviews/sets/new"):
            assert client.get(url).status_code == 200, url
        html = client.get("/interviews/").get_data(as_text=True)
        assert "Henüz soru setiniz yok" in html

    def test_pages_have_no_inline_script_or_handlers(self, client, user, login, world):
        login(client, user)
        for url in _get_urls(world):
            html = client.get(url).get_data(as_text=True)
            assert "<script>" not in html, url
            assert " onclick=" not in html, url
            assert " onsubmit=" not in html, url

    def test_requires_login(self, client, world):
        for url in _get_urls(world):
            response = client.get(url)
            assert response.status_code == 302, url
            assert "/auth/login" in response.headers["Location"], url

    def test_set_detail_shows_owner_notes_and_story(self, client, user, login, world):
        login(client, user)
        html = client.get(f"/interviews/sets/{world['set'].id}").get_data(as_text=True)
        assert "Kendi gizli notum" in html
        assert "Geciken sevkiyat" in html
        assert "Alan bilgisi" in html
        assert "Davranışsal" in html

    def test_index_lists_upcoming_interview(self, client, user, login, world):
        login(client, user)
        html = client.get("/interviews/").get_data(as_text=True)
        assert f"/interviews/day/{world['interview'].id}" in html
        assert "Planlama görüşmesi" in html


class TestTenantIsolation:
    """Başka kullanıcının kaydı 404 verir ve değişmez."""

    def test_get_pages_are_404_for_other_user(self, client, other_user, login, world):
        login(client, other_user)
        set_id = world["set"].id
        for url in (
            f"/interviews/sets/{set_id}",
            f"/interviews/sets/{set_id}/edit",
            f"/interviews/sets/{set_id}/brief",
            f"/interviews/sets/{set_id}/bank",
            f"/interviews/sets/{set_id}/questions/new",
            f"/interviews/sets/{set_id}/practice",
            f"/interviews/questions/{world['first'].id}/edit",
            f"/interviews/stories/{world['story'].id}/edit",
            f"/interviews/day/{world['interview'].id}",
            f"/interviews/sets/new?application_id={world['application'].id}",
            f"/interviews/sets/new?company_id={world['company'].id}",
        ):
            assert client.get(url).status_code == 404, url

    def test_post_routes_are_404_and_change_nothing(self, client, other_user, login, world):
        login(client, other_user)
        set_id, question_id, story_id = world["set"].id, world["first"].id, world["story"].id
        posts = [
            (f"/interviews/sets/{set_id}/edit", {"title": "Ele geçirildi", "language": "tr"}),
            (f"/interviews/sets/{set_id}/delete", {}),
            (f"/interviews/sets/{set_id}/generate", {"source": "bank"}),
            (f"/interviews/sets/{set_id}/generate", {"source": "llm"}),
            (f"/interviews/sets/{set_id}/bank", {"ids": ["finance.accounting.1"]}),
            (f"/interviews/sets/{set_id}/questions/new", {"text": "Yabancı soru", "category": "technical"}),
            (f"/interviews/sets/{set_id}/checklist", {"op": "reset"}),
            (f"/interviews/sets/{set_id}/fetch-about", {}),
            (f"/interviews/sets/{set_id}/summarize", {}),
            (f"/interviews/sets/{set_id}/research/clear", {"part": "source"}),
            (f"/interviews/questions/{question_id}/edit", {"text": "Değişti", "category": "technical"}),
            (f"/interviews/questions/{question_id}/delete", {}),
            (f"/interviews/questions/{question_id}/move", {"direction": "down"}),
            (f"/interviews/questions/{question_id}/grade", {"grade": "good"}),
            (f"/interviews/stories/{story_id}/edit", {"title": "Değişti"}),
            (f"/interviews/stories/{story_id}/delete", {}),
            (f"/interviews/day/{world['interview'].id}/debrief", {"went_well": "Her şey"}),
        ]
        before_checklist = list(world["set"].checklist)
        for url, data in posts:
            assert client.post(url, data=data).status_code == 404, url
        response = client.post(f"/interviews/sets/{set_id}/reorder", json={"ids": [world["second"].id]})
        assert response.status_code == 404

        db.session.expire_all()
        question_set = db.session.get(QuestionSet, set_id)
        assert question_set.title == "Planlama görüşmesi"
        assert list(question_set.checklist) == before_checklist
        assert [q.text for q in question_set.questions] == [
            "Stok düzeyini nasıl belirlersiniz?",
            "Bir anlaşmazlığı nasıl çözdünüz?",
        ]
        first = db.session.get(Question, question_id)
        assert first.box == 1
        assert first.next_review_at is None
        assert first.position == 1
        assert db.session.get(StarStory, story_id).title == "Geciken sevkiyat"

    def test_lists_and_queues_are_scoped(self, client, user, other_user, login, world):
        foreign = factories.make_question_set(other_user, title="Başkasının seti")
        factories.make_question(foreign, "Başkasının sorusu", next_review_at=utcnow() - timedelta(days=1))
        factories.make_star_story(other_user, title="Başkasının hikâyesi")
        login(client, user)
        assert "Başkasının seti" not in client.get("/interviews/").get_data(as_text=True)
        assert "Başkasının sorusu" not in client.get("/interviews/review").get_data(as_text=True)
        assert "Başkasının hikâyesi" not in client.get("/interviews/stories").get_data(as_text=True)

    def test_cannot_link_another_users_story_to_own_question(self, client, user, other_user, login, world):
        foreign_story = factories.make_star_story(other_user, title="Yabancı hikâye")
        login(client, user)
        response = client.post(
            f"/interviews/questions/{world['first'].id}/edit",
            data={"text": "Soru", "category": "behavioral", "story_id": str(foreign_story.id)},
        )
        assert response.status_code in (400, 404)
        db.session.refresh(world["first"])
        assert world["first"].story_id is None

    def test_new_set_post_with_foreign_ids_is_404(self, client, user, other_user, login):
        foreign_company = factories.make_company(other_user, "Yabancı şirket")
        login(client, user)
        response = client.post(
            "/interviews/sets/new",
            data={
                "title": "Set",
                "language": "tr",
                "fill": "empty",
                "size": "short",
                "company_id": foreign_company.id,
            },
        )
        assert response.status_code == 404
        assert db.session.query(QuestionSet).count() == 0


class TestSetFlows:
    def test_create_set_from_application_fills_from_bank(self, client, user, login, world):
        login(client, user)
        response = client.post(
            "/interviews/sets/new",
            data={
                "title": "Yeni hazırlık",
                "language": "tr",
                "fill": "bank",
                "size": "short",
                "domains": ["operations"],
                "application_id": world["application"].id,
            },
        )
        assert response.status_code == 302
        created = db.session.query(QuestionSet).filter_by(title="Yeni hazırlık").one()
        assert created.user_id == user.id
        assert created.application_id == world["application"].id
        assert created.company_id == world["company"].id
        assert len(created.questions) == 16
        assert response.headers["Location"].endswith(f"/interviews/sets/{created.id}")

    def test_reorder_and_move_routes(self, client, user, login, world):
        login(client, user)
        set_id = world["set"].id
        response = client.post(
            f"/interviews/sets/{set_id}/reorder", json={"ids": [world["second"].id, world["first"].id]}
        )
        assert response.status_code == 200
        assert response.get_json() == {"ok": True, "count": 2}
        db.session.expire_all()
        assert [q.id for q in db.session.get(QuestionSet, set_id).questions] == [
            world["second"].id,
            world["first"].id,
        ]
        assert (
            client.post(f"/interviews/questions/{world['second'].id}/move?direction=down").status_code == 302
        )
        db.session.expire_all()
        assert db.session.get(QuestionSet, set_id).questions[0].id == world["first"].id
        assert client.post(f"/interviews/sets/{set_id}/reorder", json={"ids": "x"}).status_code == 400

    def test_question_form_and_delete(self, client, user, login, world):
        login(client, user)
        set_id = world["set"].id
        response = client.post(
            f"/interviews/sets/{set_id}/questions/new",
            data={
                "text": "Ücret beklentiniz nedir?",
                "category": "company",
                "answer_notes": "Aralık vereceğim",
            },
        )
        assert response.status_code == 302
        added = db.session.query(Question).filter_by(text="Ücret beklentiniz nedir?").one()
        assert (added.set_id, added.user_id, added.position) == (set_id, user.id, 3)
        assert client.post(f"/interviews/questions/{added.id}/delete").status_code == 302
        assert db.session.get(Question, added.id) is None

    def test_delete_set_removes_questions(self, client, user, login, world):
        login(client, user)
        assert client.post(f"/interviews/sets/{world['set'].id}/delete").status_code == 302
        assert db.session.query(QuestionSet).count() == 0
        assert db.session.query(Question).count() == 0
        assert db.session.get(StarStory, world["story"].id) is not None

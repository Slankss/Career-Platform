"""STAR hikâyeleri: kayıt, etiketler, kapsama görünümü."""

from __future__ import annotations

import pytest
from werkzeug.exceptions import NotFound

from app.core.errors import DomainError
from app.core.text import fold
from app.extensions import db
from app.models.interview import Question, StarStory
from app.modules.interviews import bank, stories
from tests import factories


class TestTags:
    def test_clean_tags_from_text_and_list(self):
        assert stories.clean_tags(" Liderlik,  takım   çalışması ,, LİDERLİK ;Problem çözme") == [
            "Liderlik",
            "takım çalışması",
            "Problem çözme",
        ]
        assert stories.clean_tags(["A", " a ", None, "", "B"]) == ["A", "B"]
        assert stories.clean_tags(None) == []

    def test_tag_limits(self):
        many = ",".join(f"etiket {n}" for n in range(40))
        assert len(stories.clean_tags(many)) == stories.MAX_TAGS
        assert len(stories.clean_tags("x" * 200)[0]) == stories.MAX_TAG_LENGTH


class TestCrud:
    def test_create_update_delete(self, user):
        story = stories.create_story(
            user.id,
            title="  Geciken   sevkiyat ",
            tags="Problem çözme, Baskı altında çalışma",
            situation="Sevkiyat gecikti.",
            task="Müşteriyi bilgilendirmek.",
            action="",
            result=None,
        )
        assert story.title == "Geciken sevkiyat"
        assert story.tags == ["Problem çözme", "Baskı altında çalışma"]
        assert stories.filled_parts(story) == 2

        stories.update_story(
            user.id, story.id, title="Yeni başlık", tags=["Liderlik"], situation="", result="Bitti."
        )
        db.session.refresh(story)
        assert (story.title, story.tags, story.situation, story.result) == (
            "Yeni başlık",
            ["Liderlik"],
            "",
            "Bitti.",
        )

        assert stories.delete_story(user.id, story.id) == 0
        assert db.session.query(StarStory).count() == 0

    def test_title_required(self, user):
        with pytest.raises(DomainError):
            stories.create_story(user.id, title=" ")

    def test_delete_unlinks_questions_but_keeps_them(self, user):
        story = factories.make_star_story(user)
        question_set = factories.make_question_set(user)
        question = factories.make_question(question_set, "Soru", story_id=story.id)
        assert stories.linked_question_count(user.id, story.id) == 1
        assert stories.delete_story(user.id, story.id) == 1
        db.session.expire_all()
        assert db.session.get(Question, question.id).story_id is None

    def test_other_user_gets_404(self, user, other_user):
        story = factories.make_star_story(user, title="Benim")
        with pytest.raises(NotFound):
            stories.get_story(other_user.id, story.id)
        with pytest.raises(NotFound):
            stories.update_story(other_user.id, story.id, title="Ele geçirildi")
        with pytest.raises(NotFound):
            stories.delete_story(other_user.id, story.id)
        db.session.refresh(story)
        assert story.title == "Benim"


class TestListing:
    def test_query_filters_by_text_and_tag(self, user, other_user):
        factories.make_star_story(
            user, title="Çatışmayı çözmek", tags=["Çatışma yönetimi"], action="Dinledim"
        )
        factories.make_star_story(user, title="Bütçe kesintisi", tags=["Problem çözme"], result="Çözüldü")
        factories.make_star_story(other_user, title="Çatışma (başkası)", tags=["Çatışma yönetimi"])
        titles = lambda **kw: [s.title for s in db.session.scalars(stories.stories_query(user.id, **kw))]  # noqa: E731
        assert titles(q="catisma") == ["Çatışmayı çözmek"]
        assert titles(tag="problem çözme") == ["Bütçe kesintisi"]
        assert titles(q="dinledim") == ["Çatışmayı çözmek"]
        assert titles(q="yok böyle bir şey") == []
        assert len(titles()) == 2

    def test_tag_counts(self, user):
        factories.make_star_story(user, tags=["Liderlik", "Problem çözme"])
        factories.make_star_story(user, tags=["liderlik"])
        counts = {fold(label): count for label, count in stories.tag_counts(user.id)}
        assert counts == {fold("Liderlik"): 2, fold("Problem çözme"): 1}

    def test_coverage_lists_every_competency(self, user, other_user):
        competency = bank.competencies()[0]
        mine = factories.make_star_story(user, tags=[competency.upper()])
        factories.make_star_story(other_user, tags=[bank.competencies()[1]])
        rows = stories.coverage(user.id)
        assert [row.competency for row in rows] == bank.competencies()
        assert rows[0].covered
        assert rows[0].stories == (mine,)
        assert not any(row.covered for row in rows[1:])

    def test_story_choices_put_matching_topic_first(self, user):
        factories.make_star_story(user, title="Alfabetik ilk", tags=["Liderlik"])
        match = factories.make_star_story(user, title="Zor müşteri", tags=["Takım çalışması"])
        choices = stories.story_choices(user.id, "Takım çalışması")
        assert choices[0].id == match.id
        assert len(choices) == 2


class TestStoryPages:
    def test_create_from_form(self, client, user, login):
        login(client, user)
        response = client.post(
            "/interviews/stories/new",
            data={
                "title": "İlk hikâye",
                "tags": "Liderlik, Liderlik",
                "situation": "Durum",
                "result": "Sonuç",
            },
        )
        assert response.status_code == 302
        story = db.session.query(StarStory).one()
        assert (story.user_id, story.title, story.tags) == (user.id, "İlk hikâye", ["Liderlik"])

    def test_form_error_rerenders(self, client, user, login):
        login(client, user)
        response = client.post("/interviews/stories/new", data={"title": "", "situation": "Durum"})
        assert response.status_code in (200, 400, 422)
        assert db.session.query(StarStory).count() == 0

    def test_new_story_prefills_tag_from_coverage_link(self, client, user, login):
        login(client, user)
        competency = bank.competencies()[2]
        html = client.get("/interviews/stories/new", query_string={"tag": competency}).get_data(as_text=True)
        assert f'value="{competency}"' in html

    def test_coverage_view_marks_missing_competencies(self, client, user, login):
        covered = bank.competencies()[0]
        factories.make_star_story(user, title="Kapsanan", tags=[covered])
        login(client, user)
        html = client.get("/interviews/stories").get_data(as_text=True)
        total = len(bank.competencies())
        assert f"1 / {total} yetkinlik" in html
        assert html.count("is-missing") == total - 1

    def test_delete_from_page(self, client, user, login):
        story = factories.make_star_story(user)
        login(client, user)
        assert client.post(f"/interviews/stories/{story.id}/delete").status_code == 302
        assert db.session.query(StarStory).count() == 0

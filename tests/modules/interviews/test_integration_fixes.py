"""Bütünleştirme aşamasında bulunan hataların geri dönmemesi için testler (mülakat modülü)."""

from __future__ import annotations

import re

import pytest

from app.core.enums import Visibility
from app.extensions import db
from app.models.interview import QuestionSet
from app.modules.applications import service as applications_service
from app.modules.interviews import service
from tests import factories

SECRET = "SONRADAN-YAZILAN-OZEL-4K"


@pytest.fixture
def linked(user, other_user):
    """`user` ilanını yayınlar, `other_user` başvuru bağlar; ilan yayından kalkar ve metni değişir."""
    job = factories.publish(factories.make_job(user, "Depo Sorumlusu"))
    application = applications_service.create_application(
        other_user.id, title="Depo Sorumlusu", job_id=job.id
    )
    job.visibility = Visibility.PRIVATE
    job.published_at = None
    job.title = f"{SECRET} unvan"
    job.description_text = f"{SECRET} iç not"
    db.session.commit()
    return job, application


class TestContextOfApplicationWithHiddenJob:
    def test_resolve_context_does_not_return_the_hidden_job(self, other_user, linked):
        _job, application = linked
        context = service.resolve_context(other_user.id, application_id=application.id)
        assert context.application.id == application.id
        assert context.job is None

    def test_resolve_context_still_completes_a_visible_job(self, user):
        job = factories.make_job(None, "Ortak ilan")
        application = applications_service.create_application(user.id, title="Ortak ilan", job_id=job.id)
        context = service.resolve_context(user.id, application_id=application.id)
        assert context.job.id == job.id

    def test_new_set_page_and_created_set_do_not_carry_the_job(self, client, login, other_user, linked):
        job, application = linked
        login(client, other_user)
        page = client.get(f"/interviews/sets/new?application_id={application.id}")
        assert page.status_code == 200
        assert SECRET not in page.get_data(as_text=True)
        created = client.post(
            f"/interviews/sets/new?application_id={application.id}",
            data={
                "title": "Depo seti",
                "language": "tr",
                "application_id": str(application.id),
                "fill": "bank",
                "size": "short",
            },
        )
        assert created.status_code == 302
        question_set = db.session.query(QuestionSet).filter_by(user_id=other_user.id).one()
        assert question_set.application_id == application.id
        assert question_set.job_id is None
        assert job.id is not None
        for path in (f"/interviews/sets/{question_set.id}", f"/interviews/sets/{question_set.id}/brief"):
            follow = client.get(path)
            assert follow.status_code == 200, path
            assert SECRET not in follow.get_data(as_text=True), path


def _label_targets(html: str) -> tuple[set[str], set[str]]:
    return set(re.findall(r'<label[^>]*\sfor="([^"]+)"', html)), set(re.findall(r'\sid="([^"]+)"', html))


class TestStoryFormLabels:
    def test_every_label_points_at_an_existing_field(self, client, login, user):
        login(client, user)
        story = factories.make_star_story(user)
        for path in ("/interviews/stories/new", f"/interviews/stories/{story.id}/edit"):
            page = client.get(path)
            assert page.status_code == 200, path
            targets, ids = _label_targets(page.get_data(as_text=True))
            assert "tags" in targets
            assert targets <= ids, (path, targets - ids)

    def test_suggestion_buttons_target_the_tags_field(self, client, login, user):
        login(client, user)
        html = client.get("/interviews/stories/new").get_data(as_text=True)
        selectors = set(re.findall(r'data-tag-target="([^"]+)"', html))
        assert selectors == {"#tags"}
        assert re.search(r'<input[^>]*\sid="tags"[^>]*\sname="tags"', html)


class TestIndexHeading:
    def test_index_has_exactly_one_h1(self, client, login, user):
        login(client, user)
        html = client.get("/interviews/").get_data(as_text=True)
        assert len(re.findall(r"<h1[\s>]", html)) == 1

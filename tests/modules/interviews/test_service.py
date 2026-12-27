"""Soru seti servisi: oluşturma, bankadan doldurma, düzenleme, sıralama, özet, arama."""

from __future__ import annotations

from datetime import timedelta

import pytest
from werkzeug.exceptions import NotFound

from app.core.enums import QuestionCategory
from app.core.errors import DomainError
from app.core.timeutil import utcnow
from app.extensions import db
from app.models.interview import Question, QuestionSet
from app.modules.interviews import bank, checklist, service
from tests import factories


def _texts(question_set: QuestionSet) -> list[str]:
    db.session.expire_all()
    return [question.text for question in db.session.get(QuestionSet, question_set.id).questions]


class TestCreate:
    def test_empty_set_has_default_checklist_and_no_questions(self, user):
        question_set = service.create_set(user.id, title="  Genel hazırlık  ", fill=False)
        assert question_set.title == "Genel hazırlık"
        assert question_set.questions == []
        assert question_set.language == "tr"
        assert len(question_set.checklist) == len(checklist.defaults())
        assert all(item["done"] is False for item in question_set.checklist)

    def test_title_is_required(self, user):
        with pytest.raises(DomainError):
            service.create_set(user.id, title="   ", fill=False)

    def test_fill_without_domain_uses_general_questions_only(self, user):
        question_set = service.create_set(user.id, title="Genel", size="short")
        categories = [question.category for question in question_set.questions]
        assert categories.count(QuestionCategory.TECHNICAL) == 0
        assert categories.count(QuestionCategory.BEHAVIORAL) == service.SIZES["short"][1]
        assert categories.count(QuestionCategory.COMPANY) == service.SIZES["short"][2]

    def test_fill_marks_bank_questions_as_estimated(self, user):
        question_set = service.create_set(user.id, title="Finans", domains=["finance"], size="short")
        assert len(question_set.questions) == sum(service.SIZES["short"])
        assert all(q.source == "bank" and q.estimated for q in question_set.questions)
        assert [q.position for q in question_set.questions] == list(range(1, len(question_set.questions) + 1))
        assert all(q.box == 1 and q.next_review_at is None for q in question_set.questions)

    def test_job_skills_drive_selection(self, user):
        job = factories.make_job(None, "SOC analisti", skills=["SIEM", "Splunk"], description_text="SIEM")
        question_set = service.create_set(
            user.id, title="SOC", job_id=job.id, domains=["cybersecurity"], size="short"
        )
        assert question_set.job_id == job.id
        assert question_set.questions[0].topic == "SIEM ve tespit mühendisliği"

    def test_profile_domain_is_suggested(self, user):
        factories.make_career_profile(user, domains=["healthcare"], skills=["Hasta bakımı"])
        context = service.resolve_context(user.id, None, None, None)
        assert service.suggest_domains(user.id, context) == ["healthcare"]

    def test_job_domain_is_suggested_before_profile(self, user):
        factories.make_career_profile(user, domains=["software"], skills=["Python"])
        job = factories.make_job(None, "Muhasebe uzmanı", skills=["Muhasebe", "Finansal raporlama"])
        context = service.resolve_context(user.id, None, job.id, None)
        suggested = service.suggest_domains(user.id, context)
        assert suggested[0] == "finance"
        assert "software" in suggested

    def test_english_set_uses_english_variants(self, user):
        question_set = service.create_set(
            user.id, title="EN", language="en", domains=["software"], size="short"
        )
        english = {q.text_en for s in bank.load() for q in s.questions if q.text_en}
        assert sum(1 for q in question_set.questions if q.text in english) >= len(question_set.questions) // 2

    def test_application_context_brings_job_and_company(self, user):
        company = factories.make_company(user, "Deniz Lojistik")
        job = factories.make_job(None, "Planlama uzmanı")
        application = factories.make_application(
            user, "Planlama uzmanı", company_id=company.id, job_id=job.id
        )
        question_set = service.create_set(user.id, title="Plan", application_id=application.id, fill=False)
        assert (question_set.application_id, question_set.job_id, question_set.company_id) == (
            application.id,
            job.id,
            company.id,
        )
        assert service.suggest_title(service.context_of(user.id, question_set))

    def test_foreign_context_is_404(self, user, other_user):
        application = factories.make_application(other_user, "Yabancı başvuru")
        company = factories.make_company(other_user, "Yabancı")
        private_job = factories.make_job(other_user, "Özel ilan")
        for kwargs in (
            {"application_id": application.id},
            {"company_id": company.id},
            {"job_id": private_job.id},
        ):
            with pytest.raises(NotFound):
                service.create_set(user.id, title="X", fill=False, **kwargs)
        assert db.session.query(QuestionSet).count() == 0


class TestQuestions:
    def test_add_update_delete(self, user):
        question_set = factories.make_question_set(user)
        story = factories.make_star_story(user)
        question = service.add_question(
            user.id,
            question_set.id,
            text="  Neden   bu alan? ",
            category="company",
            answer_notes="Notum",
            story_id=story.id,
        )
        assert (question.text, question.category, question.position) == ("Neden bu alan?", "company", 1)
        assert question.source == "manual"
        assert question.estimated is False
        second = service.add_question(user.id, question_set.id, text="İkinci soru")
        assert second.position == 2

        service.update_question(
            user.id,
            question.id,
            text="Neden biz?",
            category="behavioral",
            hint="İskelet",
            answer_notes="",
            story_id=None,
        )
        db.session.refresh(question)
        assert (question.text, question.category, question.hint, question.story_id) == (
            "Neden biz?",
            "behavioral",
            "İskelet",
            None,
        )
        assert service.delete_question(user.id, question.id) == question_set.id
        assert _texts(question_set) == ["İkinci soru"]

    def test_validation(self, user, other_user):
        question_set = factories.make_question_set(user)
        with pytest.raises(DomainError):
            service.add_question(user.id, question_set.id, text="  ")
        with pytest.raises(DomainError):
            service.add_question(user.id, question_set.id, text="Soru", category="uydurma")
        foreign_story = factories.make_star_story(other_user)
        with pytest.raises(NotFound):
            service.add_question(user.id, question_set.id, text="Soru", story_id=foreign_story.id)
        with pytest.raises(NotFound):
            service.add_question(other_user.id, question_set.id, text="Soru")
        assert _texts(question_set) == []

    def test_question_limit(self, user, monkeypatch):
        monkeypatch.setattr(service, "MAX_QUESTIONS", 2)
        question_set = factories.make_question_set(user)
        service.add_question(user.id, question_set.id, text="Bir")
        service.add_question(user.id, question_set.id, text="İki")
        with pytest.raises(DomainError):
            service.add_question(user.id, question_set.id, text="Üç")

    def test_move_up_and_down(self, user):
        question_set = factories.make_question_set(user)
        a, b, c = (factories.make_question(question_set, t, position=i) for i, t in enumerate("ABC", start=1))
        service.move_question(user.id, c.id, "up")
        assert _texts(question_set) == ["A", "C", "B"]
        service.move_question(user.id, a.id, "down")
        assert _texts(question_set) == ["C", "A", "B"]
        service.move_question(user.id, c.id, "up")
        assert _texts(question_set) == ["C", "A", "B"]
        with pytest.raises(DomainError):
            service.move_question(user.id, b.id, "sideways")

    def test_reorder(self, user):
        question_set = factories.make_question_set(user)
        a, _b, c = (
            factories.make_question(question_set, t, position=i) for i, t in enumerate("ABC", start=1)
        )
        assert service.reorder(user.id, question_set.id, [c.id, str(a.id)]) == 2
        # Kısmi liste yalnız kendi sıralarını yeniden dağıtır: B yerinde kalır.
        assert _texts(question_set) == ["C", "B", "A"]
        positions = [q.position for q in db.session.get(QuestionSet, question_set.id).questions]
        assert positions == [1, 2, 3]

    def test_reorder_rejects_foreign_question(self, user, other_user):
        question_set = factories.make_question_set(user)
        own = factories.make_question(question_set, "A", position=1)
        other_set = factories.make_question_set(other_user)
        foreign = factories.make_question(other_set, "Yabancı", position=1)
        with pytest.raises(DomainError):
            service.reorder(user.id, question_set.id, [foreign.id, own.id])
        with pytest.raises(DomainError):
            service.reorder(user.id, question_set.id, ["abc"])
        assert _texts(question_set) == ["A"]

    def test_category_counts_and_query(self, user):
        question_set = factories.make_question_set(user)
        factories.make_question(question_set, "T", category="technical", position=1)
        factories.make_question(question_set, "B", category="behavioral", position=2)
        factories.make_question(question_set, "B2", category="behavioral", position=3)
        assert service.category_counts(question_set) == {"technical": 1, "behavioral": 2}
        rows = db.session.scalars(service.questions_query(question_set, "behavioral")).all()
        assert [row.text for row in rows] == ["B", "B2"]
        assert len(db.session.scalars(service.questions_query(question_set, "uydurma")).all()) == 3


class TestBankFill:
    def test_add_from_bank_skips_duplicates_and_unknown(self, user):
        question_set = factories.make_question_set(user)
        uids = [q.uid for q in bank.sections("finance")[0].questions[:3]]
        assert service.add_from_bank(user.id, question_set.id, [*uids, "yok.yok.9"]) == 3
        assert service.add_from_bank(user.id, question_set.id, uids) == 0
        assert len(_texts(question_set)) == 3

    def test_add_from_bank_with_empty_selection_adds_nothing(self, user):
        question_set = factories.make_question_set(user)
        assert service.add_from_bank(user.id, question_set.id, []) == 0

    def test_fill_adds_a_new_round_without_repeats(self, user):
        question_set = service.create_set(user.id, title="Satış", domains=["sales"], size="short")
        before = _texts(question_set)
        added = service.fill_from_bank(user.id, question_set.id, ["sales"], "short")
        after = _texts(question_set)
        assert added > 0
        assert len(after) == len(before) + added
        assert len(set(after)) == len(after)
        assert after[: len(before)] == before

    def test_fill_uses_set_context_when_no_domain_given(self, user):
        factories.make_career_profile(user, domains=["education"], skills=["Sınıf yönetimi"])
        question_set = service.create_set(user.id, title="Öğretmenlik", fill=False)
        service.fill_from_bank(user.id, question_set.id)
        topics = {q.category for q in db.session.get(QuestionSet, question_set.id).questions}
        assert QuestionCategory.TECHNICAL in topics


class TestSetLifecycle:
    def test_update_and_delete(self, user):
        question_set = service.create_set(user.id, title="Eski", domains=["hr"], size="short")
        count = len(question_set.questions)
        service.update_set(user.id, question_set.id, title="Yeni", description="Açıklama", language="en")
        db.session.refresh(question_set)
        assert (question_set.title, question_set.description, question_set.language) == (
            "Yeni",
            "Açıklama",
            "en",
        )
        assert service.delete_set(user.id, question_set.id) == count
        assert db.session.query(QuestionSet).count() == 0
        assert db.session.query(Question).count() == 0

    def test_sets_query_is_scoped_and_turkish_aware(self, user, other_user):
        factories.make_question_set(user, title="İş güvenliği görüşmesi")
        factories.make_question_set(user, title="Satış")
        factories.make_question_set(other_user, title="İş güvenliği (başkası)")
        found = db.session.scalars(service.sets_query(user.id, "is guvenligi")).all()
        assert [row.title for row in found] == ["İş güvenliği görüşmesi"]
        assert len(db.session.scalars(service.sets_query(user.id)).all()) == 2

    def test_set_stats(self, user, frozen_time):
        question_set = factories.make_question_set(user)
        factories.make_question(question_set, "Yeni", position=1)
        factories.make_question(
            question_set, "Vadesi gelmiş", box=2, next_review_at=utcnow() - timedelta(hours=1)
        )
        factories.make_question(question_set, "İleride", box=4, next_review_at=utcnow() + timedelta(days=5))
        stats = service.set_stats(user.id, [question_set.id], "UTC")[question_set.id]
        assert (stats.total, stats.due, stats.new, stats.mastered) == (3, 1, 1, 1)
        assert service.set_stats(user.id, [], "UTC") == {}


class TestSummaryAndSearch:
    def test_summary_shape(self, user, other_user, frozen_time):
        question_set = factories.make_question_set(user)
        factories.make_question(question_set, "Yeni")
        factories.make_question(question_set, "Vadesi gelmiş", next_review_at=utcnow() - timedelta(days=1))
        application = factories.make_application(user, "Planlama uzmanı")
        later = factories.make_interview(application, scheduled_at=utcnow() + timedelta(days=5))
        sooner = factories.make_interview(application, scheduled_at=utcnow() + timedelta(days=1))
        factories.make_interview(application, scheduled_at=utcnow() - timedelta(days=3))
        foreign = factories.make_application(other_user, "Yabancı")
        factories.make_interview(foreign, scheduled_at=utcnow() + timedelta(hours=1))

        result = service.summary(user.id)
        assert result["due_reviews"] == 1
        assert result["new_questions"] == 1
        assert result["sets"] == 1
        assert result["streak"] == 0
        assert result["next_interview"]["id"] == sooner.id != later.id
        assert result["next_interview"]["title"] == "Planlama uzmanı"

    def test_summary_for_empty_account(self, user):
        assert service.summary(user.id) == {
            "due_reviews": 0,
            "new_questions": 0,
            "sets": 0,
            "streak": 0,
            "next_interview": None,
        }

    def test_search_is_scoped(self, user, other_user):
        own_set = factories.make_question_set(user, title="Çağrı merkezi görüşmesi")
        own_story = factories.make_star_story(user, title="Çağrı yoğunluğunu yönetmek")
        factories.make_question_set(other_user, title="Çağrı merkezi (başkası)")
        found = service.search(user.id, "cagri", 10)
        assert sorted(found) == [("set", own_set.id, own_set.title), ("story", own_story.id, own_story.title)]
        assert service.search(user.id, "  ", 10) == []
        assert len(service.search(user.id, "cagri", 1)) == 1

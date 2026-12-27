"""Çalışma kipi: Leitner kutuları, kuyruk, seri ve ısı haritası."""

from __future__ import annotations

from datetime import date, timedelta

import pytest
from werkzeug.exceptions import NotFound

from app.core import prefs
from app.core.errors import DomainError
from app.core.timeutil import utcnow
from app.extensions import db
from app.modules.interviews import practice
from app.modules.interviews.practice import Grade
from tests import factories


class TestLeitner:
    def test_next_box(self):
        assert practice.next_box(1, Grade.GOOD) == 2
        assert practice.next_box(4, Grade.GOOD) == 5
        assert practice.next_box(5, Grade.GOOD) == 5
        assert practice.next_box(3, Grade.HARD) == 3
        assert practice.next_box(5, Grade.UNKNOWN) == 1
        assert practice.next_box(9, Grade.HARD) == 5
        assert practice.next_box(0, Grade.HARD) == 1

    def test_intervals_double(self):
        assert practice.INTERVAL_DAYS == {1: 1, 2: 2, 3: 4, 4: 8, 5: 16}

    def test_grading_moves_boxes_and_schedules_review(self, user, frozen_time):
        question_set = factories.make_question_set(user)
        question = factories.make_question(question_set, "Soru")

        practice.grade_question(user.id, question.id, "good", "UTC")
        assert question.box == 2
        assert question.next_review_at == utcnow() + timedelta(days=2)
        assert (question.last_grade, question.review_count, question.last_reviewed_at) == (
            "good",
            1,
            utcnow(),
        )

        practice.grade_question(user.id, question.id, "hard", "UTC")
        assert question.box == 2
        assert question.next_review_at == utcnow() + timedelta(days=2)

        practice.grade_question(user.id, question.id, "good", "UTC")
        practice.grade_question(user.id, question.id, "good", "UTC")
        assert question.box == 4
        assert question.next_review_at == utcnow() + timedelta(days=8)

        practice.grade_question(user.id, question.id, "unknown", "UTC")
        assert question.box == 1
        assert question.next_review_at == utcnow() + timedelta(days=1)
        assert question.review_count == 5

    def test_invalid_grade_changes_nothing(self, user):
        question = factories.make_question(factories.make_question_set(user), "Soru")
        with pytest.raises(DomainError):
            practice.grade_question(user.id, question.id, "mükemmel")
        db.session.refresh(question)
        assert question.box == 1
        assert question.next_review_at is None
        assert not question.review_count

    def test_other_users_question_is_404(self, user, other_user):
        question = factories.make_question(factories.make_question_set(user), "Soru")
        with pytest.raises(NotFound):
            practice.grade_question(other_user.id, question.id, "good")
        assert practice.stats(other_user.id).today_done == 0


class TestQueue:
    def test_due_queue_spans_sets_and_orders_by_due_time(self, user, other_user, frozen_time):
        first_set = factories.make_question_set(user)
        second_set = factories.make_question_set(user)
        factories.make_question(first_set, "Yeni")
        late = factories.make_question(first_set, "Dün", next_review_at=utcnow() - timedelta(days=1))
        older = factories.make_question(
            second_set, "Geçen hafta", next_review_at=utcnow() - timedelta(days=7)
        )
        today = factories.make_question(second_set, "Bu akşam", next_review_at=utcnow() + timedelta(hours=6))
        factories.make_question(second_set, "Yarın", next_review_at=utcnow() + timedelta(days=1, hours=1))
        foreign_set = factories.make_question_set(other_user)
        factories.make_question(foreign_set, "Yabancı", next_review_at=utcnow() - timedelta(days=1))

        rows = db.session.scalars(practice.queue_query(user.id, "UTC")).all()
        assert [row.id for row in rows] == [older.id, late.id, today.id]
        question, remaining = practice.next_question(user.id, "UTC")
        assert (question.id, remaining) == (older.id, 3)
        assert practice.due_count(user.id, "UTC") == 3

    def test_day_boundary_follows_user_timezone(self, user, frozen_time):
        # 2026-01-15 09:00 UTC. İstanbul'da gün 21:00 UTC'de biter; UTC'de 24:00'te.
        question_set = factories.make_question_set(user)
        factories.make_question(question_set, "Gece", next_review_at=utcnow() + timedelta(hours=13))
        assert practice.due_count(user.id, "UTC") == 1
        assert practice.due_count(user.id, "Europe/Istanbul") == 0

    def test_new_and_all_modes(self, user, frozen_time):
        question_set = factories.make_question_set(user)
        new = factories.make_question(question_set, "Yeni", position=2)
        future = factories.make_question(
            question_set, "İleride", position=1, next_review_at=utcnow() + timedelta(days=9)
        )
        ids = lambda mode: [  # noqa: E731
            q.id
            for q in db.session.scalars(
                practice.queue_query(user.id, "UTC", set_id=question_set.id, mode=mode)
            )
        ]
        assert ids("new") == [new.id]
        assert ids("all") == [future.id, new.id]
        assert ids("due") == []

        practice.grade_question(user.id, future.id, "good", "UTC")
        assert ids("all") == [new.id]
        frozen_time.tick(timedelta(days=1))
        assert ids("all") == [future.id, new.id]

    def test_skip_and_scope(self, user, frozen_time):
        first_set = factories.make_question_set(user)
        other_set = factories.make_question_set(user)
        a = factories.make_question(first_set, "A", position=1)
        b = factories.make_question(first_set, "B", position=2)
        factories.make_question(other_set, "C", position=1)
        question, remaining = practice.next_question(
            user.id, "UTC", set_id=first_set.id, mode="all", skip=[a.id]
        )
        assert (question.id, remaining) == (b.id, 1)
        question, remaining = practice.next_question(
            user.id, "UTC", set_id=first_set.id, mode="all", skip=[a.id, b.id]
        )
        assert (question, remaining) == (None, 0)

    def test_mode_and_skip_parsing(self):
        assert practice.clean_mode("all", scoped=True) == "all"
        assert practice.clean_mode("all", scoped=False) == "due"
        assert practice.clean_mode("uydurma", scoped=True) == "due"
        assert practice.clean_mode(None, scoped=True) == "due"
        assert practice.parse_skip("3,x,7,,-1,9") == [3, 7, 9]
        assert practice.parse_skip(None) == []
        assert len(practice.parse_skip(",".join(str(n) for n in range(500)))) == 200


class TestProgress:
    def test_streak_counts_consecutive_days(self):
        today = date(2026, 1, 15)
        days = {"2026-01-15": 2, "2026-01-14": 1, "2026-01-13": 4, "2026-01-11": 9}
        assert practice._streak(days, today) == 3
        assert practice._streak({"2026-01-14": 1, "2026-01-13": 1}, today) == 2
        assert practice._streak({"2026-01-13": 1}, today) == 0
        assert practice._streak({}, today) == 0

    def test_grading_builds_streak_heatmap_and_stats(self, user, frozen_time):
        question_set = factories.make_question_set(user)
        questions = [factories.make_question(question_set, f"Soru {n}", position=n) for n in range(1, 4)]
        practice.grade_question(user.id, questions[0].id, "good", "UTC")
        practice.grade_question(user.id, questions[1].id, "unknown", "UTC")
        frozen_time.tick(timedelta(days=1))
        practice.grade_question(user.id, questions[0].id, "good", "UTC")

        stats = practice.stats(user.id, "UTC")
        assert (stats.today_done, stats.streak, stats.total, stats.new) == (1, 2, 3, 1)
        assert stats.boxes == {1: 2, 2: 0, 3: 1, 4: 0, 5: 0}
        assert stats.due == 1

        cells = practice.activity(user.id, "UTC")
        assert len(cells) == 12 * 7
        assert cells[-1] == {"date": date(2026, 1, 16), "count": 1}
        assert cells[-2] == {"date": date(2026, 1, 15), "count": 2}
        assert sum(cell["count"] for cell in cells) == 3

        frozen_time.tick(timedelta(days=2))
        assert practice.streak(user.id, "UTC") == 0

    def test_old_days_are_pruned(self, user, frozen_time):
        prefs.set_pref(user.id, practice.DAYS_PREF, {"2020-01-01": 5, "2026-01-14": 1})
        question = factories.make_question(factories.make_question_set(user), "Soru")
        practice.grade_question(user.id, question.id, "good", "UTC")
        assert prefs.get_pref(user.id, practice.DAYS_PREF, {}) == {"2026-01-14": 1, "2026-01-15": 1}

    def test_progress_is_per_user(self, user, other_user, frozen_time):
        question = factories.make_question(factories.make_question_set(user), "Soru")
        practice.grade_question(user.id, question.id, "good", "UTC")
        assert practice.streak(other_user.id, "UTC") == 0
        assert sum(cell["count"] for cell in practice.activity(other_user.id, "UTC")) == 0


class TestPracticePages:
    def test_grade_post_advances_queue(self, client, user, login, frozen_time):
        question_set = factories.make_question_set(user)
        first = factories.make_question(question_set, "Birinci soru", position=1)
        factories.make_question(question_set, "İkinci soru", position=2)
        login(client, user)
        url = f"/interviews/sets/{question_set.id}/practice?mode=all"
        assert "Birinci soru" in client.get(url).get_data(as_text=True)

        response = client.post(f"/interviews/questions/{first.id}/grade", data={"grade": "good", "next": url})
        assert response.status_code == 302
        assert response.headers["Location"].endswith(url)
        html = client.get(url).get_data(as_text=True)
        assert "İkinci soru" in html
        assert "Birinci soru" not in html
        db.session.refresh(first)
        assert first.box == 2

    def test_invalid_grade_is_rejected(self, client, user, login):
        question = factories.make_question(factories.make_question_set(user), "Soru")
        login(client, user)
        # Düz form gönderimi: çıplak hata sayfası yerine bildirimle tekrar kuyruğuna dönülür.
        response = client.post(f"/interviews/questions/{question.id}/grade", data={"grade": "x"})
        assert response.status_code == 303
        assert response.headers["Location"].endswith("/interviews/review")
        api = client.post(f"/interviews/questions/{question.id}/grade", json={"grade": "x"})
        assert api.status_code == 400
        db.session.refresh(question)
        assert question.next_review_at is None

    def test_grade_redirect_ignores_external_next(self, client, user, login):
        question = factories.make_question(factories.make_question_set(user), "Soru")
        login(client, user)
        response = client.post(
            f"/interviews/questions/{question.id}/grade",
            data={"grade": "good", "next": "https://kotu.example/x"},
        )
        assert response.status_code == 302
        assert "kotu.example" not in response.headers["Location"]

    def test_review_page_shows_due_question_with_keyboard_hooks(self, client, user, login, frozen_time):
        question_set = factories.make_question_set(user, title="Karma set")
        factories.make_question(
            question_set,
            "Vadesi gelen soru",
            answer_notes="Gizli not",
            next_review_at=utcnow() - timedelta(days=1),
        )
        login(client, user)
        html = client.get("/interviews/review").get_data(as_text=True)
        assert "Vadesi gelen soru" in html
        assert "Karma set" in html
        for hook in (
            "data-practice",
            "data-practice-reveal",
            'data-practice-grade="1"',
            "data-practice-skip",
        ):
            assert hook in html
        assert 'id="practice-answer" hidden' in html
        assert "js/modules/interviews.js" in html

    def test_skip_link_moves_to_next_and_end_state_offers_restart(self, client, user, login):
        question_set = factories.make_question_set(user)
        first = factories.make_question(question_set, "Birinci soru", position=1)
        second = factories.make_question(question_set, "İkinci soru", position=2)
        login(client, user)
        base = f"/interviews/sets/{question_set.id}/practice?mode=all"
        html = client.get(f"{base}&skip={first.id}").get_data(as_text=True)
        assert "İkinci soru" in html
        assert "1 atlandı" in html
        html = client.get(f"{base}&skip={first.id},{second.id}").get_data(as_text=True)
        assert "Kuyruğun sonuna geldiniz" in html
        assert "Atlananlara dön" in html

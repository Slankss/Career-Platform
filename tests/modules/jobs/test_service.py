"""İlanlar servisi: kaydetme, özel ilanlar, kayıtlı aramalar, yayınlama/kopyalama, özet ve palet."""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import func, select
from werkzeug.exceptions import NotFound

from app.core import events
from app.core.enums import JobStatus, SavedJobState
from app.core.errors import DomainError
from app.core.timeutil import utcnow
from app.extensions import db
from app.models import Notification
from app.models.job import JobPosting, SavedJob, SavedSearch
from app.modules.community import service as community
from app.modules.jobs import service
from tests import factories


def _count(model) -> int:
    return db.session.scalar(select(func.count()).select_from(model))


class TestRequirements:
    def test_returns_stored_skills_and_text(self, app):
        job = factories.make_job(title="Hemşire", skills=["Hasta bakımı"], description_text="Gece vardiyası.")
        result = service.job_requirements(job)
        assert result["skills"] == ["Hasta bakımı"]
        assert "Hemşire" in result["text"]
        assert "Gece vardiyası." in result["text"]

    def test_falls_back_to_dictionary_scan(self, app):
        job = factories.make_job(skills=[], description_text="SIEM ve ISO 27001 deneyimi aranıyor.")
        assert "SIEM" in service.job_requirements(job)["skills"]


class TestSavedState:
    def test_save_stores_match_and_emits_event(self, user, resume):
        factories.make_career_profile(user, skills=["Muhasebe"])
        job = factories.make_job(skills=["Muhasebe", "Bordro", "Excel"])
        seen: list[dict] = []
        handler = lambda _sender, **payload: seen.append(payload)  # noqa: E731
        events.subscribe(events.job_saved, handler)
        try:
            saved = service.save_job(user.id, job.id)
            service.save_job(user.id, job.id)
        finally:
            events.job_saved.disconnect(handler)
        assert saved.state == SavedJobState.SAVED
        assert saved.match["matched"] == ["Muhasebe"]
        assert saved.match["summary"] == "3 becerinin 1'i eşleşiyor"
        assert len(seen) == 1
        assert seen[0]["user_id"] == user.id
        assert seen[0]["job_id"] == job.id
        assert _count(SavedJob) == 1

    def test_foreign_private_job_cannot_be_saved(self, user, other_user):
        job = factories.make_job(other_user)
        with pytest.raises(NotFound):
            service.save_job(user.id, job.id)
        with pytest.raises(NotFound):
            service.hide_job(user.id, job.id)

    def test_hide_keeps_note_and_clear_removes_row(self, user):
        job = factories.make_job()
        service.save_job(user.id, job.id)
        service.set_note(user.id, job.id, "  Salı günü ara  ")
        hidden = service.hide_job(user.id, job.id)
        assert (hidden.state, hidden.note) == (SavedJobState.HIDDEN, "Salı günü ara")
        assert service.clear_state(user.id, job.id) is True
        assert service.clear_state(user.id, job.id) is False

    def test_note_on_unsaved_job_saves_it(self, user):
        job = factories.make_job()
        saved = service.set_note(user.id, job.id, "İlk izlenim iyi")
        assert (saved.state, saved.note) == (SavedJobState.SAVED, "İlk izlenim iyi")

    def test_note_length_is_limited(self, user):
        job = factories.make_job()
        saved = service.set_note(user.id, job.id, "x" * (service.MAX_NOTE_CHARS + 50))
        assert len(saved.note) == service.MAX_NOTE_CHARS

    def test_counts_and_states_are_per_user(self, user, other_user):
        first, second = factories.make_job(), factories.make_job()
        service.save_job(user.id, first.id)
        service.hide_job(user.id, second.id)
        service.save_job(other_user.id, second.id)
        assert service.saved_counts(user.id) == {"saved": 1, "hidden": 1, "applied": 0}
        states = service.saved_states(user.id, [first.id, second.id])
        assert {job_id: row.state.value for job_id, row in states.items()} == {
            first.id: "saved",
            second.id: "hidden",
        }

    def test_application_created_marks_job_applied(self, user, other_user):
        job = factories.make_job()
        service.save_job(other_user.id, job.id)
        application = factories.make_application(user, job_id=job.id)
        service.on_application_created(None, user_id=user.id, application_id=application.id)
        mine = db.session.scalar(select(SavedJob).where(SavedJob.user_id == user.id))
        theirs = db.session.scalar(select(SavedJob).where(SavedJob.user_id == other_user.id))
        assert mine.state == SavedJobState.APPLIED
        assert theirs.state == SavedJobState.SAVED

    def test_application_without_job_is_ignored(self, user):
        application = factories.make_application(user)
        service.on_application_created(None, user_id=user.id, application_id=application.id)
        assert _count(SavedJob) == 0


class TestRelated:
    def test_duplicates_and_similar_respect_visibility(self, user, other_user):
        job = factories.make_job(
            title="Muhasebe Uzmanı", company_name="Örnek Mali", dedupe_hash="h1", skills=["Bordro"]
        )
        twin = factories.make_job(
            title="Muhasebe Uzmanı",
            company_name="Örnek Mali",
            dedupe_hash="h1",
            source="diger",
            skills=["Bordro"],
        )
        factories.make_job(other_user, title="Muhasebe Uzmanı", dedupe_hash="h1")
        alike = factories.make_job(title="Bordro Uzmanı", company_name="Örnek Mali")
        factories.make_job(other_user, title="Gizli Depo Sorumlusu", company_name="Örnek Mali")
        factories.make_job(title="Kapanan İlan", company_name="Örnek Mali", status=JobStatus.CLOSED)
        duplicates = service.duplicates_of(user.id, job)
        assert [item.id for item in duplicates] == [twin.id]
        similar = service.similar_jobs(user.id, job, [twin.id])
        assert [item.id for item in similar] == [alike.id]

    def test_company_link_uses_own_company_only(self, user, other_user):
        factories.make_company(other_user, "Örnek Mali Müşavirlik")
        job = factories.make_job(company_name="Örnek Mali Müşavirlik")
        assert service.company_for(user.id, job) is None
        own = factories.make_company(user, "Örnek Mali Müşavirlik")
        assert service.company_for(user.id, job).id == own.id


class TestPrivateJobs:
    def test_create_from_text_is_private_and_extracts_skills(self, user):
        job = service.create_from_text(
            user.id,
            "Bilgi Güvenliği Uzmanı\nSIEM ve ISO 27001 deneyimi olan çalışma arkadaşı arıyoruz.",
            company="Örnek Banka",
            url="https://kariyer.example.org/ilan/1?utm_source=x",
        )
        assert (job.owner_user_id, job.is_published) == (user.id, False)
        assert job.title == "Bilgi Güvenliği Uzmanı"
        assert "SIEM" in job.skills
        assert "utm_source" not in (job.url or "")

    def test_same_text_twice_does_not_duplicate(self, user):
        text = "Depo Sorumlusu\nSevkiyat ve stok takibi deneyimi aranıyor."
        first = service.create_from_text(user.id, text)
        second = service.create_from_text(user.id, text)
        assert first.id == second.id
        assert _count(JobPosting) == 1

    def test_empty_text_is_refused(self, user):
        with pytest.raises(DomainError):
            service.create_from_text(user.id, "   ")

    def test_update_changes_fields_and_reextracts_skills(self, user):
        job = factories.make_job(user, title="Uzman", skills=[], description_text="Eski metin")
        updated = service.update_private_job(
            user.id,
            job.id,
            service.JobInput(
                title="Bilgi Güvenliği Uzmanı",
                company_name="Yeni Kurum",
                workplace_type="remote",
                seniority="senior",
                description="SIEM deneyimi aranıyor.",
            ),
        )
        assert updated.title_norm == "bilgi guvenligi uzmani"
        assert updated.workplace_type.value == "remote"
        assert updated.seniority.value == "senior"
        assert "SIEM" in updated.skills
        assert "SIEM deneyimi" in updated.description_text

    def test_update_and_delete_reject_shared_and_foreign(self, user, other_user):
        shared, foreign = factories.make_job(), factories.make_job(other_user)
        for job in (shared, foreign):
            with pytest.raises(NotFound):
                service.update_private_job(user.id, job.id, service.JobInput(title="X"))
            with pytest.raises(NotFound):
                service.delete_private_job(user.id, job.id)
        assert _count(JobPosting) == 2

    def test_delete_removes_saved_rows_and_counts_other_savers(self, user, other_user):
        job = factories.publish(factories.make_job(user))
        service.save_job(other_user.id, job.id)
        assert service.delete_counts(user.id, job.id) == {"other_savers": 1}
        service.delete_private_job(user.id, job.id)
        assert _count(JobPosting) == 0
        assert _count(SavedJob) == 0


class TestPublishAndClone:
    def test_shared_catalogue_job_cannot_be_published(self, user):
        job = factories.make_job()
        with pytest.raises(NotFound):
            community.publish(user.id, "job", job.id)

    def test_published_job_is_visible_and_clone_is_private_copy(self, user, other_user):
        job = factories.make_job(user, title="Diyetisyen", skills=["Beslenme"], attribution="Örnek Kaynak")
        service.save_job(user.id, job.id)
        service.set_note(user.id, job.id, "Özel notum")
        with pytest.raises(NotFound):
            service.get_job(other_user.id, job.id)
        community.publish(user.id, "job", job.id)
        assert service.get_job(other_user.id, job.id).id == job.id
        copy = community.clone(other_user.id, "job", job.id)
        db.session.commit()
        assert (copy.owner_user_id, copy.title, copy.skills) == (other_user.id, "Diyetisyen", ["Beslenme"])
        assert (copy.is_published, copy.origin_id, copy.origin_user_id) == (False, job.id, user.id)
        assert copy.attribution == "Örnek Kaynak"
        assert service.saved_states(other_user.id, [copy.id]) == {}

    def test_second_clone_returns_the_existing_copy(self, user, other_user):
        """Çift tıklama ya da yineleme kopya yığını üretmez; hata da vermez: var olan kopya döner."""
        job = factories.make_job(user, title="Diyetisyen")
        community.publish(user.id, "job", job.id)
        copy = community.clone(other_user.id, "job", job.id)
        again = community.clone(other_user.id, "job", job.id)
        assert again.id == copy.id
        assert self._copies(other_user.id, job.id) == [copy.id]

    def test_forced_clone_makes_a_second_private_copy(self, user, other_user):
        """`force=True` bilerek ikinci kopya açar; ilan kimliği çakışması hata üretmez."""
        job = factories.make_job(user, title="Diyetisyen")
        community.publish(user.id, "job", job.id)
        first = community.clone(other_user.id, "job", job.id)
        second = community.clone(other_user.id, "job", job.id, force=True)
        assert second.id != first.id
        assert (second.owner_user_id, second.is_published, second.origin_id) == (other_user.id, False, job.id)
        assert second.source_job_id != first.source_job_id
        assert self._copies(other_user.id, job.id) == [first.id, second.id]

    def test_clone_after_the_copy_was_deleted_works_again(self, user, other_user):
        job = factories.make_job(user, title="Diyetisyen")
        community.publish(user.id, "job", job.id)
        first = community.clone(other_user.id, "job", job.id)
        service.delete_private_job(other_user.id, first.id)
        again = community.clone(other_user.id, "job", job.id)
        assert again.owner_user_id == other_user.id
        assert self._copies(other_user.id, job.id) == [again.id]

    @staticmethod
    def _copies(user_id, origin_id):
        stmt = select(JobPosting.id).where(
            JobPosting.owner_user_id == user_id, JobPosting.origin_id == origin_id
        )
        return sorted(db.session.scalars(stmt))

    def test_unpublished_job_cannot_be_cloned(self, user, other_user):
        job = factories.make_job(user)
        with pytest.raises(NotFound):
            community.clone(other_user.id, "job", job.id)

    def test_saved_search_clone_copies_query_and_filters_only(self, user, other_user):
        row = service.create_search(
            user.id, "Uzaktan bordro", {"q": "bordro", "workplace": "remote"}, notify=True
        )
        community.publish(user.id, "saved_search", row.id)
        copy = community.clone(other_user.id, "saved_search", row.id)
        db.session.commit()
        assert (copy.user_id, copy.name, copy.query) == (other_user.id, "Uzaktan bordro", "bordro")
        assert copy.filters == {"workplace": "remote"}
        assert copy.notify is False
        assert copy.is_published is False


class TestSavedSearches:
    def test_create_keeps_only_understood_filters(self, user):
        row = service.create_search(
            user.id,
            "  İzmir   uzaktan ",
            {"q": "muhasebe", "workplace": "remote", "seniority": "yok", "sort": "match"},
        )
        assert row.name == "İzmir uzaktan"
        assert row.filters == {"workplace": "remote", "sort": "match"}
        assert service.search_args(row) == {"workplace": "remote", "sort": "match", "q": "muhasebe"}

    def test_empty_search_and_missing_name_are_refused(self, user):
        with pytest.raises(DomainError):
            service.create_search(user.id, "Boş", {})
        with pytest.raises(DomainError):
            service.create_search(user.id, " ", {"q": "x"})

    def test_limit_per_user(self, user, monkeypatch):
        monkeypatch.setattr(service, "MAX_SAVED_SEARCHES", 1)
        service.create_search(user.id, "Bir", {"q": "a"})
        with pytest.raises(DomainError):
            service.create_search(user.id, "İki", {"q": "b"})

    def test_foreign_search_cannot_be_changed(self, user, other_user):
        row = factories.make_saved_search(other_user)
        with pytest.raises(NotFound):
            service.update_search(user.id, row.id, name="X", query="y", notify=True)
        with pytest.raises(NotFound):
            service.set_search_notify(user.id, row.id, True)
        with pytest.raises(NotFound):
            service.delete_search(user.id, row.id)

    def test_notify_reports_only_new_matches_once(self, user, other_user, frozen_time):
        row = service.create_search(user.id, "Muhasebe", {"q": "muhasebe"}, notify=True)
        service.create_search(other_user.id, "Sessiz", {"q": "muhasebe"}, notify=False)
        factories.make_job(title="Eski Muhasebe Uzmanı", first_seen_at=utcnow() - timedelta(days=2))
        assert service.notify_saved_searches() == 0
        frozen_time.tick(timedelta(hours=1))
        factories.make_job(title="Muhasebe Uzmanı", first_seen_at=utcnow())
        factories.make_job(title="Aşçı", first_seen_at=utcnow())
        factories.make_job(other_user, title="Gizli Muhasebe Uzmanı", first_seen_at=utcnow())
        frozen_time.tick(timedelta(minutes=5))
        assert service.new_match_count(row) == 1
        assert service.notify_saved_searches() == 1
        note = db.session.scalar(select(Notification).where(Notification.user_id == user.id))
        assert "1 yeni ilan" in note.title
        assert note.url == f"/jobs/searches/{row.id}"
        assert _count(Notification) == 1
        frozen_time.tick(timedelta(hours=1))
        assert service.notify_saved_searches() == 0

    def test_turning_notify_on_does_not_report_old_jobs(self, user, frozen_time):
        row = service.create_search(user.id, "Muhasebe", {"q": "muhasebe"})
        frozen_time.tick(timedelta(hours=2))
        factories.make_job(title="Muhasebe Uzmanı", first_seen_at=utcnow())
        frozen_time.tick(timedelta(hours=2))
        service.set_search_notify(user.id, row.id, True)
        assert service.notify_saved_searches() == 0


class TestSummaryAndPalette:
    def test_summary_shape_and_counts(self, user, other_user, resume):
        factories.make_career_profile(user, skills=["Bordro"], target_titles=["Muhasebe uzmanı"])
        fresh = factories.make_job(title="Muhasebe Uzmanı")
        factories.make_job(title="Aşçı", skills=["Mutfak"])
        factories.make_job(title="Eski Muhasebe Uzmanı", first_seen_at=utcnow() - timedelta(days=3))
        factories.make_job(other_user, title="Muhasebe Uzmanı")
        service.save_job(user.id, fresh.id)
        factories.make_saved_search(user)
        assert service.summary(user.id) == {
            "saved": 1,
            "applied": 0,
            "hidden": 0,
            "new_total": 2,
            "new_for_you": 1,
            "saved_searches": 1,
            "profile_ready": True,
        }

    def test_summary_for_empty_profile(self, user, resume):
        result = service.summary(user.id)
        assert (result["new_for_you"], result["profile_ready"]) == (0, False)

    def test_palette_search_scope(self, user, other_user):
        shown = factories.make_job(title="Çağrı Merkezi Uzmanı")
        factories.make_job(title="Çağrı Merkezi Yöneticisi", status=JobStatus.CLOSED)
        factories.make_job(other_user, title="Çağrı Merkezi Sorumlusu")
        hidden = factories.make_job(title="Çağrı Merkezi Temsilcisi")
        service.hide_job(user.id, hidden.id)
        assert [job.id for job in service.search_jobs(user.id, "CAGRI merkezi", 10)] == [shown.id]
        assert service.search_jobs(user.id, "ç", 10) == []

    def test_source_label_and_attribution(self, sources):
        sources(
            "fake_feed",
            label="Örnek Akış",
            attribution="Örnek Akış A.Ş.",
            attribution_url="https://ornek.example.org",
        )
        job = factories.make_job(source="fake_feed")
        assert service.source_label("fake_feed") == "Örnek Akış"
        assert service.source_label("manual") == "Elle eklenen"
        assert service.source_label("linkedin_alert") == "E-posta uyarısı"
        assert service.attribution_for(job) == ("Örnek Akış A.Ş.", "https://ornek.example.org")
        assert service.attribution_for(factories.make_job(source="manual")) is None
        assert _count(SavedSearch) == 0

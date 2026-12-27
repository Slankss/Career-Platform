"""`jobs.ingest`: ekleme/güncelleme anahtarı, sahiplik sınırı, temizlik, kopya gruplama ve kapatma."""

from __future__ import annotations

from datetime import timedelta

from sqlalchemy import select

from app.core.enums import JobStatus, WorkplaceType
from app.core.timeutil import utcnow
from app.extensions import db
from app.models.job import JobPosting
from app.modules.jobs import ingest, service
from tests import factories
from tests.modules.jobs.conftest import make_normalized


def _all() -> list[JobPosting]:
    return list(db.session.scalars(select(JobPosting).order_by(JobPosting.id)))


class TestUpsert:
    def test_creates_shared_posting_with_derived_columns(self, app):
        stats = ingest.upsert_jobs([make_normalized(location_raw="İstanbul, Türkiye", city="İstanbul")])
        (job,) = _all()
        assert (stats.created, stats.total) == (1, 1)
        assert job.owner_user_id is None
        assert job.status == JobStatus.OPEN
        assert job.title_norm == "muhasebe uzmani"
        assert job.company_name_norm == "ornek mali musavirlik"
        assert "istanbul" in job.location_norm
        assert job.dedupe_hash
        assert job.first_seen_at == job.last_seen_at
        assert stats.job_ids == [job.id]

    def test_same_key_updates_instead_of_duplicating(self, app, frozen_time):
        ingest.upsert_jobs([make_normalized()])
        first_seen = _all()[0].first_seen_at
        frozen_time.tick(timedelta(hours=3))
        stats = ingest.upsert_jobs([make_normalized(title="Kıdemli Muhasebe Uzmanı")])
        (job,) = _all()
        assert (stats.created, stats.updated) == (0, 1)
        assert job.title == "Kıdemli Muhasebe Uzmanı"
        assert job.first_seen_at == first_seen
        assert job.last_seen_at > first_seen

    def test_identical_posting_is_unchanged_but_seen(self, app, frozen_time):
        ingest.upsert_jobs([make_normalized()])
        frozen_time.tick(60)
        stats = ingest.upsert_jobs([make_normalized()])
        assert (stats.unchanged, stats.updated) == (1, 0)
        assert _all()[0].last_seen_at == frozen_time.now

    def test_html_is_sanitised_again(self, app):
        dirty = '<p onclick="x()">Görev</p><script>alert(1)</script><img src=x onerror=y>'
        ingest.upsert_jobs([make_normalized(description_html=dirty, description_text="")])
        job = _all()[0]
        assert "<script" not in job.description_html
        assert "onclick" not in job.description_html
        assert "<img" not in job.description_html
        assert "Görev" in job.description_text

    def test_invalid_rows_and_batch_duplicates_are_skipped(self, app):
        stats = ingest.upsert_jobs(
            [make_normalized(title="  "), make_normalized(number=2), make_normalized(number=2), "bozuk"]
        )
        assert (stats.created, stats.skipped) == (1, 3)

    def test_unknown_enum_values_fall_back(self, app):
        ingest.upsert_jobs([make_normalized(workplace_type="uzay", seniority="???", salary_min="çok")])
        job = _all()[0]
        assert job.workplace_type == WorkplaceType.UNKNOWN
        assert job.seniority is None
        assert job.salary_min is None
        assert job.salary_currency is None

    def test_skills_are_extracted_from_text(self, app):
        text = "SIEM ve ISO 27001 deneyimi aranıyor."
        ingest.upsert_jobs([make_normalized(title="Güvenlik Analisti", description_text=text)])
        assert "SIEM" in _all()[0].skills

    def test_future_posted_date_is_clamped(self, app, frozen_time):
        ingest.upsert_jobs([make_normalized(posted_at=frozen_time.now + timedelta(days=4))])
        assert _all()[0].posted_at == frozen_time.now


class TestOwnership:
    def test_private_and_shared_keys_are_separate(self, user, other_user):
        ingest.upsert_jobs([make_normalized()])
        ingest.upsert_jobs([make_normalized()], owner_user_id=user.id)
        ingest.upsert_jobs([make_normalized()], owner_user_id=other_user.id)
        assert sorted(str(job.owner_user_id) for job in _all()) == sorted(
            ["None", str(user.id), str(other_user.id)]
        )

    def test_shared_upsert_never_touches_private_job(self, user):
        ingest.upsert_jobs([make_normalized(title="Benim başlığım")], owner_user_id=user.id)
        ingest.upsert_jobs([make_normalized(title="Kaynağın başlığı")])
        private = db.session.scalars(select(JobPosting).where(JobPosting.owner_user_id == user.id)).one()
        assert private.title == "Benim başlığım"

    def test_existing_private_job_content_is_not_overwritten(self, user):
        ingest.upsert_jobs([make_normalized(title="İlk")], owner_user_id=user.id)
        stats = ingest.upsert_jobs([make_normalized(title="İkinci")], owner_user_id=user.id)
        assert (stats.unchanged, stats.updated) == (1, 0)
        assert _all()[0].title == "İlk"

    def test_private_job_links_to_own_company_only(self, user, other_user):
        factories.make_company(other_user, "Örnek Mali Müşavirlik")
        mine = factories.make_company(user, "Örnek Mali Müşavirlik")
        ingest.upsert_jobs([make_normalized()], owner_user_id=user.id)
        ingest.upsert_jobs([make_normalized(number=2)])
        private, shared = _all()
        assert private.company_id == mine.id
        assert shared.company_id is None


class TestDuplicatesAndClosing:
    def test_cross_source_twin_is_stored_and_counted(self, app):
        ingest.upsert_jobs([make_normalized("kaynak_a")])
        stats = ingest.upsert_jobs([make_normalized("kaynak_b")])
        assert (stats.created, stats.duplicates) == (0, 1)
        first, second = _all()
        assert first.dedupe_hash == second.dedupe_hash
        assert service.duplicates_of(1, first) == [second]

    def test_board_closes_postings_it_no_longer_lists(self, app):
        board = factories.make_ats_board()
        ingest.upsert_jobs(
            [make_normalized("greenhouse", 1), make_normalized("greenhouse", 2)], board_id=board.id
        )
        closed = ingest.close_missing_from_board(board.id, ["n-1"])
        kept, gone = _all()
        assert closed == 1
        assert (kept.status, gone.status) == (JobStatus.OPEN, JobStatus.CLOSED)

    def test_closed_posting_reopens_when_seen_again(self, app):
        ingest.upsert_jobs([make_normalized()])
        _all()[0].status = JobStatus.CLOSED
        db.session.commit()
        stats = ingest.upsert_jobs([make_normalized()])
        assert stats.updated == 1
        assert _all()[0].status == JobStatus.OPEN

    def test_stale_and_expired_close_only_shared_jobs(self, user, frozen_time):
        ingest.upsert_jobs([make_normalized(number=1), make_normalized(number=2, expires_at=utcnow())])
        ingest.upsert_jobs([make_normalized(number=3)], owner_user_id=user.id)
        frozen_time.tick(timedelta(days=5))
        ingest.upsert_jobs([make_normalized(number=4)])
        assert ingest.close_expired() == 1
        assert ingest.close_stale("fake_feed", utcnow() - timedelta(days=3)) == 1
        by_id = {job.source_job_id: (job.owner_user_id, job.status) for job in _all()}
        assert by_id["n-3"] == (user.id, JobStatus.OPEN)
        assert by_id["n-4"][1] == JobStatus.OPEN
        assert by_id["n-1"][1] == by_id["n-2"][1] == JobStatus.CLOSED


class TestRequirements:
    def test_returns_skills_and_text(self, app):
        job = factories.make_job(skills=["SIEM"], description_text="SIEM ve ISO 27001 deneyimi aranıyor.")
        result = service.job_requirements(job)
        assert result["skills"] == ["SIEM"]
        assert job.title in result["text"]
        assert "ISO 27001" in result["text"]

    def test_extracts_skills_when_none_are_stored(self, app):
        job = factories.make_job(skills=[], description_text="SIEM deneyimi aranıyor.")
        assert "SIEM" in service.job_requirements(job)["skills"]

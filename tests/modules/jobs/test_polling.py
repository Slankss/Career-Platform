"""Kaynak çekimi: çekim aralığı, pano başına çekim, hata yalıtımı, açma/kapama ve pano yönetimi."""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import func, select

from app.core import credentials
from app.core.enums import JobStatus
from app.core.errors import DomainError, NotFoundError
from app.extensions import db
from app.integrations.job_sources._common import KeyRequired, SourceError, SourceNotFound
from app.models import Company
from app.models.job import AtsBoard, JobPosting, JobSourceState
from app.modules.jobs import polling
from tests import factories
from tests.modules.jobs.conftest import make_normalized


def _count(model) -> int:
    return db.session.scalar(select(func.count()).select_from(model))


def _state(name: str) -> JobSourceState:
    return db.session.scalar(select(JobSourceState).where(JobSourceState.source == name))


def _views() -> dict[str, polling.SourceView]:
    return {view.name: view for view in polling.source_views()}


class TestFeeds:
    def test_poll_stores_jobs_and_records_state(self, app, sources, frozen_time):
        sources(
            "fake_feed", [make_normalized("fake_feed", 1), make_normalized("fake_feed", 2, title="Avukat")]
        )
        results = polling.poll_sources()
        assert [(r.source, r.status, r.fetched, r.created) for r in results] == [("fake_feed", "ok", 2, 2)]
        assert _count(JobPosting) == 2
        state = _state("fake_feed")
        assert (state.last_status, state.fetched_count, state.last_error) == ("ok", 2, None)
        assert state.last_run_at == frozen_time.now

    def test_min_interval_is_respected(self, app, sources, frozen_time):
        source = sources("fake_feed", [make_normalized("fake_feed", 1)], min_interval_minutes=120)
        polling.poll_sources()
        frozen_time.tick(timedelta(minutes=119))
        assert polling.poll_sources()[0].skipped == "wait"
        assert len(source.calls) == 1
        frozen_time.tick(timedelta(minutes=1))
        assert polling.poll_sources()[0].skipped is None
        assert len(source.calls) == 2

    def test_one_failing_source_does_not_stop_the_others(self, app, sources):
        broken = sources("a_broken")
        broken.error = SourceError("Kaynak yanıt vermedi.")
        crashing = sources("b_crashing")
        crashing.error = RuntimeError("gizli-ayrıntı https://api.example.com/?key=abc")
        sources("c_healthy", [make_normalized("c_healthy", 1)])
        results = {result.source: result for result in polling.poll_sources()}
        assert results["a_broken"].status == "error"
        assert results["a_broken"].error == "Kaynak yanıt vermedi."
        assert results["b_crashing"].error == "Beklenmeyen hata: RuntimeError"
        assert results["c_healthy"].created == 1
        assert _state("b_crashing").last_error == "Beklenmeyen hata: RuntimeError"
        assert _count(JobPosting) == 1

    def test_failed_source_waits_for_its_interval_too(self, app, sources, frozen_time):
        source = sources("fake_feed")
        source.error = SourceError("Geçici hata.")
        polling.poll_sources()
        polling.poll_sources()
        assert len(source.calls) == 1

    def test_disabled_source_is_skipped(self, app, sources):
        source = sources("fake_feed", [make_normalized("fake_feed", 1)])
        polling.set_source_enabled("fake_feed", False)
        assert polling.poll_sources()[0].skipped == "disabled"
        assert source.calls == []
        polling.set_source_enabled("fake_feed", True)
        assert polling.poll_sources()[0].created == 1

    def test_source_disabled_by_default_stays_off_until_enabled(self, app, sources):
        source = sources("fake_feed", [make_normalized("fake_feed", 1)], enabled_by_default=False)
        assert polling.poll_sources()[0].skipped == "disabled"
        assert source.calls == []
        assert _views()["fake_feed"].condition == "disabled"

    def test_unknown_source_cannot_be_toggled(self, app, sources):
        with pytest.raises(NotFoundError):
            polling.set_source_enabled("yok", False)

    def test_tech_only_source_waits_for_a_tech_profile(self, user, sources):
        source = sources("tech_feed", [make_normalized("tech_feed", 1)], audience="tech")
        general = sources("general_feed", [make_normalized("general_feed", 1, title="Aşçı")])
        factories.make_career_profile(user, domains=["finance"])
        results = {result.source: result for result in polling.poll_sources()}
        assert results["tech_feed"].skipped == "tech_idle"
        assert source.calls == []
        assert len(general.calls) == 1
        assert _views()["tech_feed"].condition == "tech_idle"
        factories.make_career_profile(user, domains=["cybersecurity"])
        assert polling.tech_audience_exists() is True
        assert polling.poll_sources(only="tech_feed")[0].created == 1

    def test_inactive_users_do_not_count_as_tech_audience(self, user, sources):
        factories.make_career_profile(user, domains=["software"])
        user.is_active = False
        db.session.commit()
        assert polling.tech_audience_exists() is False

    def test_source_that_needs_a_key_is_skipped_until_key_exists(self, app, sources):
        source = sources("keyed_feed", [make_normalized("keyed_feed", 1)], needs_key=True)
        assert polling.poll_sources()[0].skipped == "needs_key"
        assert source.calls == []
        assert _views()["keyed_feed"].condition == "needs_key"
        credentials.set_system_setting("jobs.keyed_feed", {"api_key": "deneme"})
        assert polling.poll_sources()[0].created == 1
        assert source.calls[0]["credentials"] == {"api_key": "deneme"}

    def test_key_error_from_source_is_recorded(self, app, sources):
        source = sources("fake_feed")
        source.error = KeyRequired("Anahtar reddedildi.")
        assert polling.poll_sources()[0].status == "needs_key"
        assert _state("fake_feed").last_status == "needs_key"

    def test_live_search_sources_are_never_polled(self, app, sources):
        source = sources("fake_live", [make_normalized("fake_live", 1)], mode="live_search")
        assert polling.poll_sources() == []
        assert source.calls == []
        assert _views()["fake_live"].condition == "live"

    def test_only_limits_the_run_and_logs(self, app, sources):
        first = sources("first_feed", [make_normalized("first_feed", 1)])
        second = sources("second_feed", [make_normalized("second_feed", 1, title="Avukat")])
        lines: list[tuple[str, str]] = []
        polling.poll_sources(
            only="second_feed", log=lambda message, level="info": lines.append((message, level))
        )
        assert first.calls == []
        assert len(second.calls) == 1
        assert lines == [("Second Feed: 1 ilan okundu, 1 yeni, 0 güncellendi, 0 kapandı.", "info")]

    def test_cancelled_run_stops(self, app, sources):
        source = sources("fake_feed", [make_normalized("fake_feed", 1)])
        assert polling.poll_sources(is_cancelled=lambda: True) == []
        assert source.calls == []

    def test_stale_jobs_close_after_grace_period(self, app, sources, frozen_time):
        source = sources(
            "fake_feed", [make_normalized("fake_feed", 1), make_normalized("fake_feed", 2, title="Avukat")]
        )
        polling.poll_sources()
        source.jobs = [make_normalized("fake_feed", 1)]
        frozen_time.tick(timedelta(days=30))
        polling.poll_sources()
        statuses = dict(db.session.execute(select(JobPosting.source_job_id, JobPosting.status)).all())
        assert statuses == {"n-1": JobStatus.OPEN, "n-2": JobStatus.CLOSED}

    def test_expired_jobs_are_closed(self, app, sources, frozen_time):
        job = factories.make_job(expires_at=frozen_time.now - timedelta(days=1))
        polling.poll_sources()
        assert db.session.get(JobPosting, job.id).status == JobStatus.CLOSED


class TestBoards:
    @pytest.fixture
    def ats(self, sources):
        return sources("fake_ats", kind="ats", requires_target=True, label="Sahte ATS")

    def test_each_board_is_fetched_with_its_own_target(self, user, ats, frozen_time):
        first, _ = polling.add_board(user.id, "fake_ats", "birinci", "Birinci Kurum")
        second, _ = polling.add_board(user.id, "fake_ats", "ikinci")
        seen: list[str] = []

        def fetch(*, query=None, credentials=None, target=None):
            seen.append(target["slug"])
            return [make_normalized("fake_ats", len(seen), company_name="Bulunan Kurum")]

        ats.fetch = fetch
        results = polling.poll_sources()
        assert [result.source for result in results] == ["fake_ats/birinci", "fake_ats/ikinci"]
        assert seen == ["birinci", "ikinci"]
        db.session.refresh(first)
        db.session.refresh(second)
        assert (first.last_status, first.job_count, first.last_polled_at) == ("ok", 1, frozen_time.now)
        assert second.company_name == "Bulunan Kurum"
        boards = dict(db.session.execute(select(JobPosting.source_job_id, JobPosting.board_id)).all())
        assert boards == {"birinci:n-1": first.id, "ikinci:n-2": second.id}

    def test_board_interval_and_disabled_board(self, user, ats, frozen_time):
        board, _ = polling.add_board(user.id, "fake_ats", "birinci")
        paused, _ = polling.add_board(user.id, "fake_ats", "duran")
        polling.set_board_enabled(user.id, paused.id, False)
        polling.poll_sources()
        polling.poll_sources()
        assert [call["target"]["slug"] for call in ats.calls] == ["birinci"]
        assert polling.fetch_board(board.id).skipped == "wait"
        assert polling.fetch_board(board.id, force=True).skipped is None
        frozen_time.tick(timedelta(minutes=ats.min_interval_minutes))
        polling.poll_sources()
        assert len(ats.calls) == 3

    def test_missing_board_is_recorded_and_others_continue(self, user, ats):
        broken, _ = polling.add_board(user.id, "fake_ats", "silinmis")
        polling.add_board(user.id, "fake_ats", "saglam")

        def fetch(*, query=None, credentials=None, target=None):
            if target["slug"] == "silinmis":
                raise SourceNotFound("Pano bulunamadı.")
            return [make_normalized("fake_ats", 1)]

        ats.fetch = fetch
        results = {result.source: result for result in polling.poll_sources()}
        assert results["fake_ats/silinmis"].status == "not_found"
        assert results["fake_ats/saglam"].created == 1
        db.session.refresh(broken)
        assert (broken.last_status, broken.last_error) == ("not_found", "Pano bulunamadı.")

    def test_jobs_gone_from_board_are_closed(self, user, ats, frozen_time):
        board, _ = polling.add_board(user.id, "fake_ats", "birinci")
        ats.jobs = [make_normalized("fake_ats", 1), make_normalized("fake_ats", 2, title="Avukat")]
        polling.fetch_board(board.id)
        ats.jobs = [make_normalized("fake_ats", 2, title="Avukat")]
        result = polling.fetch_board(board.id, force=True)
        assert result.closed == 1
        statuses = dict(db.session.execute(select(JobPosting.source_job_id, JobPosting.status)).all())
        assert statuses == {"birinci:n-1": JobStatus.CLOSED, "birinci:n-2": JobStatus.OPEN}

    def test_board_limit_per_run(self, user, ats):
        for number in range(3):
            polling.add_board(user.id, "fake_ats", f"pano-{number}")
        assert len(polling.poll_sources(max_boards=2)) == 2
        assert len(polling.poll_sources(max_boards=2)) == 1

    def test_source_without_boards_reports_no_boards(self, app, ats):
        assert polling.poll_sources() == []
        assert _views()["fake_ats"].condition == "no_boards"

    def test_add_board_validates_and_deduplicates(self, user, other_user, ats, sources):
        sources("fake_feed")
        board, created = polling.add_board(user.id, "Fake_ATS", " Ornek-Kurum ", "  Örnek   Kurum ")
        assert (created, board.slug, board.company_name, board.added_by_user_id) == (
            True,
            "Ornek-Kurum",
            "Örnek Kurum",
            user.id,
        )
        again, created_again = polling.add_board(other_user.id, "fake_ats", "ornek-kurum")
        assert (again.id, created_again) == (board.id, False)
        for kind, slug in (("fake_feed", "x"), ("yok", "x"), ("fake_ats", "../etc"), ("fake_ats", "a b")):
            with pytest.raises(DomainError):
                polling.add_board(user.id, kind, slug)
        assert _count(AtsBoard) == 1

    def test_only_adder_or_admin_manages_a_board(self, user, other_user, ats):
        board, _ = polling.add_board(user.id, "fake_ats", "ornek")
        with pytest.raises(NotFoundError):
            polling.set_board_enabled(other_user.id, board.id, False)
        with pytest.raises(NotFoundError):
            polling.delete_board(other_user.id, board.id)
        assert polling.manageable_ids(other_user.id, [board]) == set()
        assert polling.manageable_ids(other_user.id, [board], is_admin=True) == {board.id}
        assert polling.set_board_enabled(other_user.id, board.id, False, is_admin=True).enabled is False

    def test_delete_board_closes_its_open_jobs_only(self, user, ats):
        board, _ = polling.add_board(user.id, "fake_ats", "ornek")
        mine = factories.make_job(source="fake_ats", board_id=board.id)
        other = factories.make_job(source="fake_ats")
        assert polling.board_open_jobs(board.id) == 1
        assert polling.delete_board(user.id, board.id) == 1
        assert db.session.get(JobPosting, mine.id).status == JobStatus.CLOSED
        assert db.session.get(JobPosting, other.id).status == JobStatus.OPEN
        assert db.session.get(JobPosting, mine.id).board_id is None

    def test_boards_query_filters(self, user, ats):
        polling.add_board(user.id, "fake_ats", "ornek-hastane", "Örnek Hastanesi")
        polling.add_board(user.id, "fake_ats", "baska", "Başka Kurum")
        found = db.session.scalars(polling.boards_query("hastane")).all()
        assert [board.slug for board in found] == ["ornek-hastane"]
        assert db.session.scalars(polling.boards_query(None, "yok")).all() == []
        assert polling.board_types() == [("fake_ats", "Sahte ATS")]


class TestDetection:
    def test_parse_board_input(self, app):
        match = polling.parse_board_input("https://boards.greenhouse.io/ornekkurum/jobs/1")
        assert (match.ats_type, match.slug) == ("greenhouse", "ornekkurum")
        typed = polling.parse_board_input("ornekkurum", "lever")
        assert (typed.ats_type, typed.slug) == ("lever", "ornekkurum")
        assert polling.parse_board_input("ornekkurum") is None
        assert polling.parse_board_input("bir şey", "lever") is None
        assert polling.parse_board_input("") is None
        assert polling.looks_like_url("https://kurum.example.com/kariyer") is True
        assert polling.looks_like_url("kurum.example.com/kariyer") is True
        assert polling.looks_like_url("bir şey") is False

    def test_quick_match_reads_stored_urls_without_network(self, user):
        company = factories.make_company(user, "Örnek", careers_url="https://jobs.lever.co/ornek")
        match = polling.quick_company_match(company)
        assert (match.ats_type, match.slug) == ("lever", "ornek")
        assert polling.quick_company_match(factories.make_company(user, "Adressiz")) is None

    def test_apply_match_adds_board_and_records_it_on_the_company(self, user, other_user, frozen_time):
        """Şirketler modülünün gerçek `set_ats` servisine karşı çalışır (sahteleme yok)."""
        company = factories.make_company(user, "Örnek Kurum")
        untouched = factories.make_company(other_user, "Örnek Kurum")
        assert (company.ats_type, company.ats_slug, company.ats_checked_at) == (None, None, None)
        match = polling.parse_board_input("https://jobs.lever.co/ornek")
        outcome = polling.apply_company_match(user.id, company.id, match)
        # Şirketin adı kullanıcının özel kaydıdır; ortak pano satırına yazılmaz.
        assert (outcome.board.slug, outcome.board.company_name, outcome.board_created) == (
            "ornek",
            "",
            True,
        )
        assert outcome.stored_on_company is True
        db.session.expire_all()
        stored = db.session.get(Company, company.id)
        assert (stored.ats_type, stored.ats_slug) == ("lever", "ornek")
        assert stored.ats_checked_at is not None
        first_check = stored.ats_checked_at
        # Bulunamayan tarama: önceki pano bilgisi silinmez, yalnız denetim zamanı ilerler.
        frozen_time.tick(timedelta(hours=1))
        nothing = polling.apply_company_match(user.id, company.id, None)
        assert (nothing.match, nothing.board, nothing.stored_on_company) == (None, None, False)
        db.session.expire_all()
        stored = db.session.get(Company, company.id)
        assert (stored.ats_type, stored.ats_slug) == ("lever", "ornek")
        assert stored.ats_checked_at > first_check
        other = db.session.get(Company, untouched.id)
        assert (other.ats_type, other.ats_checked_at) == (None, None)

    def test_private_company_name_never_reaches_the_shared_board_or_its_jobs(
        self, client, user, other_user, login, sources, monkeypatch
    ):
        """Yayınlanmamış şirketin adı ne ortak pano listesine ne de panodan çekilen ortak ilanlara geçer."""
        from app.integrations.job_sources import detect

        private_name = "GIZLI_AD (eski işyerim, hedef 1)"
        ats = sources("fake_ats", kind="ats", requires_target=True, label="Sahte ATS")
        monkeypatch.setattr(detect, "SUPPORTED_ATS", frozenset({"fake_ats"}))
        seen: list[dict] = []

        def fetch(*, query=None, credentials=None, target=None):
            seen.append(dict(target))
            # Gerçek sağlayıcılar gibi: kaynak ad vermiyorsa hedefteki adı, o da yoksa pano adını kullanır.
            return [make_normalized("fake_ats", 1, company_name=target.get("company_name") or target["slug"])]

        ats.fetch = fetch
        company = factories.make_company(user, private_name)
        outcome = polling.apply_company_match(user.id, company.id, detect.AtsMatch("fake_ats", "acme"))
        assert outcome.board_created is True
        result = polling.fetch_board(outcome.board.id, force=True)
        assert (result.status, result.fetched) == ("ok", 1)
        assert seen == [{"slug": "acme", "company_name": "", "known_ids": []}]
        db.session.expire_all()
        assert db.session.scalar(select(AtsBoard.company_name)) == "acme"
        assert db.session.scalars(select(JobPosting.company_name)).all() == ["acme"]
        login(client, other_user)
        for path in ("/jobs/boards", "/jobs/"):
            html = client.get(path).get_data(as_text=True)
            assert "acme" in html, path
            assert "GIZLI_AD" not in html, path

    def test_apply_match_rejects_foreign_company(self, user, other_user):
        from werkzeug.exceptions import NotFound

        company = factories.make_company(other_user, "Başka Kurum")
        with pytest.raises(NotFound):
            polling.apply_company_match(user.id, company.id, None)

    def test_detect_board_url_refuses_private_addresses(self, app):
        with pytest.raises(DomainError):
            polling.detect_board_url("http://127.0.0.1/kariyer")

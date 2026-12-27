"""Kiracı yalıtımı yardımcıları (`core.tenancy`)."""

from __future__ import annotations

import pytest
from werkzeug.exceptions import NotFound

from app.core import tenancy
from app.extensions import db
from app.models import Company, JobPosting, TaskRun
from tests import factories


def _names(stmt):
    return sorted(row.name for row in db.session.scalars(stmt))


class TestOwned:
    def test_owned_returns_only_own_rows(self, user, other_user):
        factories.make_company(user, "Benim A")
        factories.make_company(user, "Benim B")
        factories.make_company(other_user, "Onun")
        assert _names(tenancy.owned(Company, user.id)) == ["Benim A", "Benim B"]
        assert _names(tenancy.owned(Company, other_user.id)) == ["Onun"]

    def test_owned_excludes_published_rows_of_others(self, user, other_user):
        factories.publish(factories.make_company(other_user, "Yayında"))
        assert _names(tenancy.owned(Company, user.id)) == []

    def test_owned_is_a_composable_select(self, user):
        factories.make_company(user, "Alfa")
        factories.make_company(user, "Beta")
        stmt = tenancy.owned(Company, user.id).where(Company.name == "Beta")
        assert _names(stmt) == ["Beta"]

    def test_get_owned_or_404(self, user, other_user):
        mine = factories.make_company(user)
        theirs = factories.publish(factories.make_company(other_user))
        assert tenancy.get_owned_or_404(Company, mine.id, user.id) is mine
        # Yayınlanmış olsa bile başkasının kaydı "sahipli" erişimde 404'tür.
        with pytest.raises(NotFound):
            tenancy.get_owned_or_404(Company, theirs.id, user.id)
        with pytest.raises(NotFound):
            tenancy.get_owned_or_404(Company, 999_999, user.id)


class TestVisible:
    def test_visible_includes_own_and_published(self, user, other_user):
        factories.make_company(user, "Benim")
        factories.make_company(other_user, "Özel")
        factories.publish(factories.make_company(other_user, "Yayında"))
        assert _names(tenancy.visible(Company, user.id)) == ["Benim", "Yayında"]

    def test_get_visible_or_404(self, user, other_user):
        private = factories.make_company(other_user)
        published = factories.publish(factories.make_company(other_user))
        assert tenancy.get_visible_or_404(Company, published.id, user.id) is published
        with pytest.raises(NotFound):
            tenancy.get_visible_or_404(Company, private.id, user.id)

    def test_unpublishing_hides_the_row_again(self, user, other_user):
        company = factories.publish(factories.make_company(other_user))
        company.visibility = "private"
        db.session.commit()
        with pytest.raises(NotFound):
            tenancy.get_visible_or_404(Company, company.id, user.id)


class TestSharedCatalogue:
    """`JobPosting.owner_user_id` boşsa kayıt ortak katalogdadır."""

    def test_catalogue_jobs_are_visible_to_everyone_but_owned_by_nobody(self, user, other_user):
        shared = factories.make_job(None, "Ortak ilan")
        mine = factories.make_job(user, "Özel ilanım")
        theirs = factories.make_job(other_user, "Onun özel ilanı")

        visible_ids = set(
            db.session.scalars(tenancy.visible(JobPosting, user.id).with_only_columns(JobPosting.id))
        )
        assert visible_ids == {shared.id, mine.id}
        owned_ids = set(
            db.session.scalars(tenancy.owned(JobPosting, user.id).with_only_columns(JobPosting.id))
        )
        assert owned_ids == {mine.id}
        with pytest.raises(NotFound):
            tenancy.get_owned_or_404(JobPosting, shared.id, user.id)
        with pytest.raises(NotFound):
            tenancy.get_visible_or_404(JobPosting, theirs.id, user.id)
        assert not tenancy.is_owner(shared, user.id)


class TestHelpers:
    def test_is_owner(self, user, other_user):
        company = factories.make_company(user)
        assert tenancy.is_owner(company, user.id)
        assert not tenancy.is_owner(company, other_user.id)

    def test_owned_ids_filters_foreign_ids(self, user, other_user):
        mine = [factories.make_company(user).id for _ in range(3)]
        theirs = factories.make_company(other_user).id
        assert sorted(tenancy.owned_ids(Company, [*mine, theirs, 424242], user.id)) == sorted(mine)
        assert tenancy.owned_ids(Company, [], user.id) == []

    def test_explicit_user_id_is_required_outside_requests(self, app):
        with pytest.raises(RuntimeError):
            tenancy.current_user_id()
        with pytest.raises(RuntimeError):
            db.session.scalars(tenancy.owned(Company)).all()

    def test_current_user_is_used_inside_requests(self, app, client, user, other_user, login):
        factories.make_company(user, "Benim")
        factories.make_company(other_user, "Onun")

        @app.get("/_probe/companies")
        def _companies():
            return ",".join(_names(tenancy.owned(Company)))

        login(client, user)
        assert client.get("/_probe/companies").get_data(as_text=True) == "Benim"

    def test_model_without_owner_column_is_rejected(self, app):
        from app.models import AtsBoard

        with pytest.raises(TypeError):
            tenancy.owned(AtsBoard, 1)

    def test_task_runs_are_scoped_by_user(self, user, other_user):
        run = factories.make_task_run(other_user)
        with pytest.raises(NotFound):
            tenancy.get_owned_or_404(TaskRun, run.id, user.id)


HUGE = 10**30
OUT_OF_RANGE = [0, -1, 2**63, HUGE, str(HUGE), "²", "١٢", "1.5", "abc", "", None, True, 1.0]


class TestIdBounds:
    """64 bite sığmayan ya da sayı olmayan kimlik sürücü hatası (500) değil, 404 / boş sonuçtur."""

    @pytest.mark.parametrize("bad", OUT_OF_RANGE)
    def test_get_owned_or_404_rejects_out_of_range_ids(self, user, bad):
        factories.make_company(user)
        with pytest.raises(NotFound):
            tenancy.get_owned_or_404(Company, bad, user.id)

    @pytest.mark.parametrize("bad", OUT_OF_RANGE)
    def test_get_visible_or_404_rejects_out_of_range_ids(self, user, other_user, bad):
        factories.publish(factories.make_company(other_user))
        with pytest.raises(NotFound):
            tenancy.get_visible_or_404(Company, bad, user.id)
        with pytest.raises(NotFound):
            tenancy.get_visible_or_404(JobPosting, bad, user.id)

    def test_largest_valid_id_is_looked_up_normally(self, user):
        with pytest.raises(NotFound):
            tenancy.get_owned_or_404(Company, tenancy.MAX_ID, user.id)

    def test_owned_ids_drops_out_of_range_and_non_numeric_values(self, user, other_user):
        mine = factories.make_company(user).id
        theirs = factories.make_company(other_user).id
        assert tenancy.owned_ids(Company, [mine, theirs, *OUT_OF_RANGE], user.id) == [mine]
        assert tenancy.owned_ids(Company, [str(mine), f" {mine} "], user.id) == [mine]
        assert tenancy.owned_ids(Company, OUT_OF_RANGE, user.id) == []

    def test_to_id_and_to_ids(self):
        assert tenancy.to_id("42") == 42
        assert tenancy.to_id(" 7 ") == 7
        assert tenancy.to_id(tenancy.MAX_ID) == tenancy.MAX_ID
        assert tenancy.to_id(str(tenancy.MAX_ID + 1)) is None
        assert all(tenancy.to_id(bad) is None for bad in OUT_OF_RANGE)
        assert tenancy.to_ids(["3", 1, "3", "x", HUGE, 2]) == [3, 1, 2]
        assert tenancy.to_ids(None) == []

    def test_huge_path_id_is_404_on_any_int_route(self, app, client, user, login):
        """`<int:id>` dönüştürücüsü sınırlıdır: `tenancy` kullanmayan uç da 500 vermez."""

        @app.get("/_probe/raw/<int:id>")
        def _raw(id: int):
            return str(db.session.get(Company, id) is not None)

        login(client, user)
        assert client.get("/_probe/raw/1").status_code == 200
        assert client.get(f"/_probe/raw/{tenancy.MAX_ID}").status_code == 200
        assert client.get(f"/_probe/raw/{tenancy.MAX_ID + 1}").status_code == 404
        assert client.get(f"/_probe/raw/{HUGE}").status_code == 404

    def test_huge_id_on_real_routes_is_404(self, client, user, login):
        login(client, user)
        assert client.get(f"/system/tasks/{HUGE}").status_code == 404
        assert client.post(f"/community/company/{HUGE}/clone").status_code == 404

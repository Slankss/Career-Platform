"""Topluluk: gezinme, arama, sıralama, önizleme, kopyalama (yineleme önleme), yayınladıklarım, kaçış."""

from __future__ import annotations

import pytest
from sqlalchemy import func, select

from app.core.errors import DomainError
from app.extensions import db
from app.models import Company
from app.modules.community import registry, service
from tests import factories


def clone_company(source: Company, user_id: int) -> Company:
    copy = Company(user_id=user_id, name=source.name, name_norm=source.name_norm, city=source.city)
    db.session.add(copy)
    db.session.flush()
    return copy


@pytest.fixture
def kind(app):
    return registry.register_publishable(
        kind="company",
        model=Company,
        label="Şirket",
        label_plural="Şirketler",
        icon="building-2",
        title_attr="name",
        summary_fn=lambda company: company.city or "",
        detail_endpoint="companies.detail",
        clone_fn=clone_company,
    )


def published(user, name: str, **fields) -> Company:
    return factories.publish(factories.make_company(user, name, **fields))


def company_count(user_id: int) -> int:
    return db.session.scalar(select(func.count()).select_from(Company).where(Company.user_id == user_id))


class TestService:
    def test_clone_is_idempotent(self, kind, user, other_user):
        source = published(user, "Kaynak A.Ş.")
        first = service.clone(other_user.id, "company", source.id)
        second = service.clone(other_user.id, "company", source.id)
        assert second.id == first.id
        assert company_count(other_user.id) == 1

    def test_force_makes_a_second_copy(self, kind, user, other_user):
        source = published(user, "Kaynak A.Ş.")
        first = service.clone(other_user.id, "company", source.id)
        second = service.clone(other_user.id, "company", source.id, force=True)
        assert second.id != first.id
        assert company_count(other_user.id) == 2

    def test_cards_carry_publisher_name_copies_and_own_state(self, kind, user, other_user, admin_user):
        source = published(user, "Kaynak A.Ş.", city="Ankara")
        mine = published(other_user, "Benim yayınım")
        service.clone(other_user.id, "company", source.id)
        service.clone(admin_user.id, "company", source.id)

        rows = list(db.session.scalars(service.browse_query(kind, sort=service.SORT_COPIED)))
        cards = {card.id: card for card in service.build_cards(kind, rows, other_user.id)}

        assert rows[0].id == source.id
        card = cards[source.id]
        assert card.title == "Kaynak A.Ş."
        assert card.summary == "Ankara"
        assert card.publisher == user.display_name
        assert user.email not in card.publisher
        assert card.copies == 2
        assert not card.is_own
        assert card.my_copy_id is not None
        assert cards[mine.id].is_own
        assert cards[mine.id].copies == 0

    def test_browse_excludes_private_and_copies(self, kind, user, other_user):
        source = published(user, "Açık kayıt")
        factories.make_company(user, "Özel kayıt")
        service.clone(other_user.id, "company", source.id)
        names = [row.name for row in db.session.scalars(service.browse_query(kind))]
        assert names == ["Açık kayıt"]

    def test_search_and_owner_filter(self, kind, user, other_user):
        published(user, "Deniz Lojistik")
        published(other_user, "Kuzey Sağlık")
        found = [row.name for row in db.session.scalars(service.browse_query(kind, query="deniz"))]
        assert found == ["Deniz Lojistik"]
        own = [row.name for row in db.session.scalars(service.browse_query(kind, owner_id=other_user.id))]
        assert own == ["Kuzey Sağlık"]

    def test_get_card_hides_private_records(self, kind, user, other_user):
        private = factories.make_company(user, "Özel")
        with pytest.raises(DomainError) as info:
            service.get_card(other_user.id, "company", private.id)
        assert info.value.status_code == 404

    def test_clean_helpers(self):
        assert service.clean_sort("copied") == service.SORT_COPIED
        assert service.clean_sort("; drop table") == service.SORT_NEWEST
        assert service.clean_query("  a   b  ") == "a b"
        assert len(service.clean_query("x" * 500)) <= 100

    def test_palette_search(self, app, kind, user, other_user):
        published(user, "Deniz Lojistik")
        factories.make_company(user, "Deniz Özel")
        with app.test_request_context():
            assert service.search_published(other_user.id, "de", 5) == []
            results = service.search_published(other_user.id, "deniz", 5)
        assert [result.label for result in results] == ["Deniz Lojistik"]


class TestPages:
    def test_index_lists_published_with_tabs(self, kind, client, user, other_user, login):
        published(user, "Kaynak A.Ş.", city="Ankara")
        factories.make_company(user, "Görünmemeli Ltd.")
        login(client, other_user)
        html = client.get("/community/").get_data(as_text=True)
        assert "Şirketler" in html
        assert "Kaynak A.Ş." in html
        assert user.display_name in html
        assert user.email not in html
        assert "Görünmemeli Ltd." not in html
        # Kaydın kendi sayfasındaki `ui.publish_button` düğmesiyle aynı etiket.
        assert "Kendi alanıma kopyala" in html
        assert "Çalışma alanıma kopyala" not in html

    def test_index_empty_state(self, kind, client, user, login):
        login(client, user)
        response = client.get("/community/")
        assert response.status_code == 200
        assert "yayınlanmış kayıt" in response.get_data(as_text=True)

    def test_search_sort_and_unknown_kind(self, kind, client, user, other_user, login):
        published(user, "Deniz Lojistik")
        published(user, "Kuzey Sağlık")
        login(client, other_user)
        html = client.get("/community/?kind=company&q=kuzey&sort=copied").get_data(as_text=True)
        assert "Kuzey Sağlık" in html
        assert "Deniz Lojistik" not in html
        assert client.get("/community/?kind=yok&sort=zzz").status_code == 200

    def test_titles_are_escaped(self, kind, client, user, other_user, login):
        published(user, "<script>alert(1)</script>", city="<img src=x onerror=alert(2)>")
        login(client, other_user)
        html = client.get("/community/").get_data(as_text=True)
        assert "<script>alert(1)</script>" not in html
        assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html
        assert "<img src=x" not in html

    def test_preview_published_only(self, kind, client, user, other_user, login):
        source = published(user, "Kaynak A.Ş.", city="Ankara", notes="Sahibinin özel notu")
        private = factories.make_company(user, "Özel")
        login(client, other_user)
        response = client.get(f"/community/company/{source.id}")
        html = response.get_data(as_text=True)
        assert response.status_code == 200
        assert "Kaynak A.Ş." in html
        assert "Sahibinin özel notu" not in html
        assert client.get(f"/community/company/{private.id}").status_code == 404
        assert client.get("/community/yok/1").status_code == 404

    def test_clone_twice_keeps_single_copy_and_shows_state(self, kind, client, user, other_user, login):
        source = published(user, "Kaynak A.Ş.")
        login(client, other_user)
        assert client.post(f"/community/company/{source.id}/clone").status_code == 302
        assert client.post(f"/community/company/{source.id}/clone").status_code == 302
        assert company_count(other_user.id) == 1
        html = client.get("/community/").get_data(as_text=True)
        assert "Kopyalandı" in html
        assert client.post(f"/community/company/{source.id}/clone", data={"force": "1"}).status_code == 302
        assert company_count(other_user.id) == 2

    def test_clone_of_private_record_is_404(self, kind, client, user, other_user, login):
        private = factories.make_company(user, "Özel")
        login(client, other_user)
        assert client.post(f"/community/company/{private.id}/clone").status_code == 404
        assert company_count(other_user.id) == 0

    def test_mine_lists_own_published_and_unpublishes(self, kind, client, user, other_user, login):
        own = published(user, "Benim yayınım")
        published(other_user, "Başkasının yayını")
        login(client, user)
        html = client.get("/community/mine").get_data(as_text=True)
        assert "Benim yayınım" in html
        assert "Başkasının yayını" not in html
        assert "Yayından kaldır" in html
        client.post(f"/community/company/{own.id}/unpublish")
        db.session.refresh(own)
        assert not own.is_published
        assert "Benim yayınım" not in client.get("/community/mine").get_data(as_text=True)

    def test_pages_require_login(self, kind, client):
        for path in ("/community/", "/community/mine", "/community/company/1"):
            assert client.get(path).status_code in (302, 401)

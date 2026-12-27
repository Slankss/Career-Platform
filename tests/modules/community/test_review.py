"""Topluluk: gözden geçirmede bulunan açıkların testleri (yanlış "kopyalandı" durumu, önizleme alanları,
özel alanların sızmaması, CSRF, yabancı kayıtta yayın uçları)."""

from __future__ import annotations

import pytest

from app.core.enums import Visibility
from app.extensions import db
from app.models import Company
from app.modules.community import registry, service
from tests import factories

SECRET_NOTE = "Maaş pazarlığı notum: 90 bin altına inme"


def clone_company(source: Company, user_id: int) -> Company:
    copy = Company(user_id=user_id, name=source.name, name_norm=source.name_norm, city=source.city)
    db.session.add(copy)
    db.session.flush()
    return copy


def company_preview(company: Company) -> list[tuple[str, str]]:
    return [("Şehir", company.city or ""), ("Tanıtım", company.description or ""), ("Boş alan", "")]


def register(**overrides):
    options = {
        "kind": "company",
        "model": Company,
        "label": "Şirket",
        "label_plural": "Şirketler",
        "icon": "building-2",
        "title_attr": "name",
        "summary_fn": lambda company: company.city or "",
        "detail_endpoint": "companies.detail",
        "clone_fn": clone_company,
    }
    options.update(overrides)
    return registry.register_publishable(**options)


@pytest.fixture
def kind(app):
    return register(preview_fn=company_preview)


def published(user, name: str, **fields) -> Company:
    return factories.publish(factories.make_company(user, name, **fields))


class TestCopiedState:
    def test_copy_of_another_source_with_the_same_id_is_not_mine(self, kind, user, other_user, admin_user):
        """Kaynak silinip kimliği yeniden kullanılırsa eski kopya yeni kayda "kopyalandı" dedirtmemeli."""
        source = published(user, "Yeni kaynak")
        # Aynı kimliği taşıyan, ama başka birinin (silinmiş) kaydından alınmış eski kopya.
        factories.make_company(other_user, "Eski kopya", origin_id=source.id, origin_user_id=admin_user.id)
        card = service.build_cards(kind, [source], other_user.id)[0]
        assert card.my_copy_id is None
        assert card.copies == 0

    def test_real_copy_is_recognised(self, kind, user, other_user):
        source = published(user, "Kaynak")
        copy = service.clone(other_user.id, "company", source.id)
        card = service.get_card(other_user.id, "company", source.id)
        assert card.my_copy_id == copy.id
        assert card.copies == 1


class TestPreviewFields:
    def test_registry_keeps_preview_fn_optional(self, app):
        entry = register()
        assert entry.preview_fn is None
        assert entry.preview_of(factories.make_company(factories.make_user())) == []

    def test_preview_page_shows_safe_fields_escaped(self, kind, client, user, other_user, login):
        source = published(
            user,
            "Kaynak A.Ş.",
            city="İzmir",
            description="<img src=x onerror=alert(1)> tanıtım",
            notes=SECRET_NOTE,
        )
        login(client, other_user)
        html = client.get(f"/community/company/{source.id}").get_data(as_text=True)
        assert "İzmir" in html
        assert "&lt;img src=x onerror=alert(1)&gt; tanıtım" in html
        assert "<img src=x" not in html
        assert "Boş alan" not in html
        assert SECRET_NOTE not in html

    def test_broken_preview_fn_does_not_break_the_page(self, app, client, user, other_user, login):
        def broken(_company: Company) -> list[tuple[str, str]]:
            raise RuntimeError("bozuk")

        register(preview_fn=broken)
        source = published(user, "Kaynak A.Ş.", city="İzmir")
        login(client, other_user)
        response = client.get(f"/community/company/{source.id}")
        assert response.status_code == 200
        assert "Kaynak A.Ş." in response.get_data(as_text=True)

    def test_long_values_are_cut(self, kind, user, other_user):
        source = published(user, "Kaynak", description="a" * 5000)
        card = service.get_card(other_user.id, "company", source.id)
        value = dict(card.preview)["Tanıtım"]
        assert len(value) <= service.PREVIEW_VALUE_LENGTH


class TestPrivateDataStaysPrivate:
    def test_listing_and_search_never_show_private_fields(self, kind, client, user, other_user, login):
        published(user, "Kaynak A.Ş.", city="İzmir", notes=SECRET_NOTE)
        login(client, other_user)
        for path in (
            "/community/",
            "/community/?kind=company&q=Kaynak",
            "/community/?kind=company&sort=copied",
        ):
            assert SECRET_NOTE not in client.get(path).get_data(as_text=True)

    def test_clone_does_not_carry_notes(self, kind, client, user, other_user, login):
        source = published(user, "Kaynak A.Ş.", notes=SECRET_NOTE)
        login(client, other_user)
        assert client.post(f"/community/company/{source.id}/clone").status_code == 302
        copy = db.session.scalars(db.select(Company).where(Company.user_id == other_user.id)).one()
        assert not copy.notes
        assert copy.visibility == Visibility.PRIVATE
        assert (copy.origin_id, copy.origin_user_id) == (source.id, user.id)

    def test_private_record_is_invisible_everywhere(self, kind, client, user, other_user, login):
        private = factories.make_company(user, "Gizli Holding", notes=SECRET_NOTE)
        login(client, other_user)
        assert client.get(f"/community/company/{private.id}").status_code == 404
        assert client.post(f"/community/company/{private.id}/clone").status_code == 404
        assert client.post(f"/community/company/{private.id}/clone", data={"force": "1"}).status_code == 404
        assert "Gizli Holding" not in client.get("/community/?kind=company").get_data(as_text=True)
        assert service.search_published(other_user.id, "Gizli Holding", 10) == []
        assert db.session.scalar(db.select(db.func.count()).select_from(Company)) == 1

    def test_foreign_record_cannot_be_published_or_unpublished(self, kind, client, user, other_user, login):
        private = factories.make_company(user, "Gizli Holding")
        shared = published(user, "Açık A.Ş.")
        login(client, other_user)
        assert client.post(f"/community/company/{private.id}/publish").status_code == 404
        assert client.post(f"/community/company/{shared.id}/unpublish").status_code == 404
        db.session.refresh(private)
        db.session.refresh(shared)
        assert private.visibility == Visibility.PRIVATE
        assert shared.visibility == Visibility.PUBLISHED

    def test_mine_lists_only_own_publications(self, kind, client, user, other_user, login):
        published(user, "Benim yayınım")
        published(other_user, "Başkasının yayını")
        login(client, user)
        html = client.get("/community/mine?kind=company").get_data(as_text=True)
        assert "Benim yayınım" in html
        assert "Başkasının yayını" not in html


class TestCsrf:
    @pytest.mark.parametrize("action", ["publish", "unpublish", "clone"])
    def test_post_without_token_is_rejected(self, app_factory, login, action):
        app = app_factory(WTF_CSRF_ENABLED=True)
        register()
        owner = factories.make_user()
        record = factories.make_company(owner, "Kaynak")
        client = login(app.test_client(), owner)
        assert client.post(f"/community/company/{record.id}/{action}").status_code == 400
        db.session.refresh(record)
        assert record.visibility == Visibility.PRIVATE


class TestTitleSearch:
    """Liste araması çekirdek arama yardımcısını kullanır: Türkçe duyarlı, `%` ve `_` düz karakterdir."""

    def _names(self, kind, query: str) -> list[str]:
        return sorted(row.name for row in db.session.scalars(service.browse_query(kind, query)))

    def test_turkish_letters_match_in_any_case(self, kind, user):
        published(user, "IŞIK Holding")
        published(user, "Işıl Tekstil")
        published(user, "Deniz Lojistik")
        assert self._names(kind, "ışık") == ["IŞIK Holding"]
        assert self._names(kind, "IŞI") == ["IŞIK Holding", "Işıl Tekstil"]
        assert self._names(kind, "DENİZ") == ["Deniz Lojistik"]

    def test_wildcards_are_literal(self, kind, user):
        published(user, "%100 Doğal Gıda")
        published(user, "Deniz Lojistik")
        published(user, "Alt_Çizgi Yazılım")
        assert self._names(kind, "%") == ["%100 Doğal Gıda"]
        assert self._names(kind, "_") == ["Alt_Çizgi Yazılım"]
        assert self._names(kind, "D%z") == []

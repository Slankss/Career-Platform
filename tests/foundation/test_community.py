"""Yayınla / yayından kaldır / kopyala: kayıt üzerinden, gerçek bir modelle (Company)."""

from __future__ import annotations

import pytest
from sqlalchemy import func, select
from werkzeug.exceptions import NotFound

from app.core.enums import Visibility
from app.core.errors import DomainError
from app.extensions import db
from app.models import AuditLog, Company, Contact, Resume
from app.modules.community import registry, service
from tests import factories


def clone_company(source: Company, user_id: int) -> Company:
    """Örnek kopyalama işlevi: sahibinin notlarını taşımaz, kişi adreslerini taşır."""
    copy = Company(
        user_id=user_id, name=source.name, name_norm=source.name_norm, domain=source.domain, city=source.city
    )
    db.session.add(copy)
    db.session.flush()
    for contact in db.session.scalars(select(Contact).where(Contact.company_id == source.id)):
        db.session.add(
            Contact(
                user_id=user_id,
                company_id=copy.id,
                name=contact.name,
                email=contact.email,
                email_norm=contact.email_norm,
            )
        )
    return copy


@pytest.fixture
def company_kind(app):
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


class TestRegistry:
    def test_register_and_lookup(self, company_kind):
        assert registry.get_kind("company") is company_kind
        assert registry.get_kind("yok") is None
        assert "company" in [entry.kind for entry in registry.kinds()]
        company = Company(id=7, name="Acme", city="İzmir")
        assert company_kind.title_of(company) == "Acme"
        assert company_kind.summary_of(company) == "İzmir"
        assert registry.kind_of(company) is company_kind

    def test_non_publishable_model_is_rejected(self, app):
        with pytest.raises(TypeError):
            registry.register_publishable(kind="resume", model=Resume, label="CV")

    def test_unknown_title_attribute_is_rejected(self, app):
        with pytest.raises(ValueError):
            registry.register_publishable(kind="company", model=Company, label="Şirket", title_attr="baslik")

    def test_registry_is_reset_between_apps(self, app, app_factory):
        # Modüller kendi türlerini create_app içinde kaydeder; testin eklediği tür sonraki uygulamaya sızmaz.
        registry.register_publishable(kind="gecici", model=Company, label="Geçici")
        assert registry.get_kind("gecici") is not None
        app_factory()
        assert registry.get_kind("gecici") is None


class TestService:
    def test_publish_sets_fields(self, company_kind, user, frozen_time):
        company = factories.make_company(user)
        published = service.publish(user.id, "company", company.id)
        assert published.visibility == Visibility.PUBLISHED
        assert published.published_at == frozen_time.now
        assert published.is_published
        assert (
            db.session.scalar(select(AuditLog.action).where(AuditLog.target_id == company.id))
            == "community.publish"
        )

    def test_publish_is_idempotent(self, company_kind, user, frozen_time):
        company = factories.make_company(user)
        first = service.publish(user.id, "company", company.id).published_at
        frozen_time.tick(60)
        assert service.publish(user.id, "company", company.id).published_at == first

    def test_only_owner_can_publish_or_unpublish(self, company_kind, user, other_user):
        company = factories.make_company(user)
        with pytest.raises(NotFound):
            service.publish(other_user.id, "company", company.id)
        service.publish(user.id, "company", company.id)
        with pytest.raises(NotFound):
            service.unpublish(other_user.id, "company", company.id)
        db.session.refresh(company)
        assert company.visibility == Visibility.PUBLISHED

    def test_unpublish_clears_fields(self, company_kind, user):
        company = factories.make_company(user)
        service.publish(user.id, "company", company.id)
        result = service.unpublish(user.id, "company", company.id)
        assert result.visibility == Visibility.PRIVATE
        assert result.published_at is None

    def test_clone_copies_into_own_space(self, company_kind, user, other_user):
        source = factories.make_company(user, "Kaynak A.Ş.", city="Ankara", notes="Sahibinin özel notu")
        factories.make_contact(source, "ik@kaynak.example.com")
        service.publish(user.id, "company", source.id)

        copy = service.clone(other_user.id, "company", source.id)

        assert copy.id != source.id
        assert copy.user_id == other_user.id
        assert copy.name == "Kaynak A.Ş."
        assert copy.visibility == Visibility.PRIVATE
        assert copy.published_at is None
        assert copy.origin_id == source.id
        assert copy.origin_user_id == user.id
        assert not copy.notes
        emails = db.session.scalars(select(Contact.email).where(Contact.company_id == copy.id)).all()
        assert emails == ["ik@kaynak.example.com"]
        # Kaynak değişmedi.
        db.session.refresh(source)
        assert source.user_id == user.id
        assert source.visibility == Visibility.PUBLISHED

    def test_second_clone_returns_the_existing_copy(self, company_kind, user, other_user):
        """Çift tıklama kopya yığını üretmez; bilerek ikinci kopya yalnız `force=True` ile açılır."""
        source = factories.publish(factories.make_company(user, "Kaynak A.Ş."))
        first = service.clone(other_user.id, "company", source.id)
        again = service.clone(other_user.id, "company", source.id)
        assert again.id == first.id
        assert db.session.scalar(select(func.count()).select_from(Company)) == 2
        forced = service.clone(other_user.id, "company", source.id, force=True)
        assert forced.id != first.id
        assert (forced.user_id, forced.origin_id) == (other_user.id, source.id)
        assert db.session.scalar(select(func.count()).select_from(Company)) == 3

    def test_clone_requires_published_source(self, company_kind, user, other_user):
        source = factories.make_company(user)
        with pytest.raises(NotFound):
            service.clone(other_user.id, "company", source.id)
        assert db.session.scalar(select(func.count()).select_from(Company)) == 1

    def test_cannot_clone_own_record(self, company_kind, user):
        source = factories.make_company(user)
        service.publish(user.id, "company", source.id)
        with pytest.raises(DomainError) as info:
            service.clone(user.id, "company", source.id)
        assert info.value.code == "clone_own"

    def test_clone_survives_unpublish_of_source(self, company_kind, user, other_user):
        source = factories.make_company(user)
        service.publish(user.id, "company", source.id)
        copy = service.clone(other_user.id, "company", source.id)
        service.unpublish(user.id, "company", source.id)
        assert db.session.get(Company, copy.id) is not None

    def test_kind_without_clone_fn(self, app, user, other_user):
        registry.register_publishable(kind="company", model=Company, label="Şirket")
        source = factories.publish(factories.make_company(user))
        with pytest.raises(DomainError) as info:
            service.clone(other_user.id, "company", source.id)
        assert info.value.code == "clone_unsupported"

    def test_unknown_kind(self, app, user):
        with pytest.raises(DomainError) as info:
            service.publish(user.id, "resume", 1)
        assert info.value.status_code == 404

    def test_published_counts(self, company_kind, user, other_user):
        factories.make_company(user)
        factories.publish(factories.make_company(user))
        factories.publish(factories.make_company(other_user))
        assert service.published_counts()["company"] == 2


class TestRoutes:
    def test_publish_and_unpublish(self, company_kind, client, user, login):
        company = factories.make_company(user)
        login(client, user)
        response = client.post(f"/community/company/{company.id}/publish")
        assert response.status_code == 302
        db.session.refresh(company)
        assert company.is_published
        client.post(f"/community/company/{company.id}/unpublish")
        db.session.refresh(company)
        assert not company.is_published

    def test_get_is_not_allowed(self, company_kind, client, user, login):
        company = factories.make_company(user)
        login(client, user)
        for action in ("publish", "unpublish", "clone"):
            assert client.get(f"/community/company/{company.id}/{action}").status_code == 405
        db.session.refresh(company)
        assert not company.is_published

    def test_other_user_gets_404(self, company_kind, client, user, other_user, login):
        company = factories.make_company(user)
        login(client, other_user)
        assert client.post(f"/community/company/{company.id}/publish").status_code == 404
        assert client.post(f"/community/company/{company.id}/unpublish").status_code == 404
        assert client.post(f"/community/company/{company.id}/clone").status_code == 404
        db.session.refresh(company)
        assert not company.is_published

    def test_logged_out_is_redirected(self, company_kind, client, user):
        company = factories.make_company(user)
        assert client.post(f"/community/company/{company.id}/publish").status_code == 302
        db.session.refresh(company)
        assert not company.is_published

    def test_unknown_kind_is_404(self, client, user, login):
        login(client, user)
        assert client.post("/community/resume/1/publish").status_code == 404

    def test_clone_route(self, company_kind, client, user, other_user, login):
        source = factories.publish(factories.make_company(user, "Kaynak"))
        login(client, other_user)
        response = client.post(
            f"/community/company/{source.id}/clone", headers={"Accept": "application/json"}
        )
        payload = response.get_json()
        assert response.status_code == 200
        assert payload["ok"] is True
        copy = db.session.get(Company, payload["id"])
        assert copy.user_id == other_user.id
        assert copy.origin_id == source.id

    def test_htmx_publish_returns_button_fragment(self, company_kind, client, user, login):
        company = factories.make_company(user)
        login(client, user)
        response = client.post(f"/community/company/{company.id}/publish", headers={"HX-Request": "true"})
        html = response.get_data(as_text=True)
        assert response.status_code == 200
        assert "<html" not in html
        assert "Yayından kaldır" in html
        assert f"/community/company/{company.id}/unpublish" in html

    def test_next_must_be_local(self, company_kind, client, user, login):
        company = factories.make_company(user)
        login(client, user)
        response = client.post(
            f"/community/company/{company.id}/publish", data={"next": "https://evil.example/"}
        )
        # Dış adres reddedilir; kaydın kendi sayfasına (companies.detail) dönülür.
        assert response.headers["Location"] == f"/companies/{company.id}"
        response = client.post(f"/community/company/{company.id}/unpublish", data={"next": "/companies/"})
        assert response.headers["Location"] == "/companies/"

    def test_publish_button_macro(self, company_kind, app, client, user, other_user, login):
        from flask import render_template_string

        mine = factories.make_company(user)
        published = factories.publish(factories.make_company(other_user))
        private = factories.make_company(other_user)

        @app.get("/_probe/button/<int:company_id>")
        def _button(company_id: int):
            company = db.session.get(Company, company_id)
            return render_template_string(
                '{% import "components/ui.html" as ui %}{{ ui.publish_button("company", company) }}',
                company=company,
            )

        login(client, user)
        assert "Yayınla" in client.get(f"/_probe/button/{mine.id}").get_data(as_text=True)
        other_html = client.get(f"/_probe/button/{published.id}").get_data(as_text=True)
        assert "Kendi alanıma kopyala" in other_html
        assert "Yayından kaldır" not in other_html
        hidden_html = client.get(f"/_probe/button/{private.id}").get_data(as_text=True)
        assert "<form" not in hidden_html

    def test_browse_page_lists_kinds(self, company_kind, client, user, login):
        factories.publish(factories.make_company(user))
        login(client, user)
        html = client.get("/community/").get_data(as_text=True)
        assert "Şirketler" in html
        assert "yayınlanmış kayıt" in html

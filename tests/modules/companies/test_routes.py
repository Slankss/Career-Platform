"""Şirketler uçları: duman testleri, kiracı yalıtımı, toplu işlemler, içe/dışa aktarma ve doğrulama akışı."""

from __future__ import annotations

import io

import pytest
from openpyxl import Workbook, load_workbook
from sqlalchemy import func, select

from app.core import files
from app.core.enums import TaskStatus, VerifyStatus
from app.extensions import db
from app.models import Company, CompanyNote, Contact, Tag, TaskRun
from app.modules.companies import importer, service, verification
from tests import factories


def _count(model) -> int:
    return db.session.scalar(select(func.count()).select_from(model))


def _xlsx(rows: list[list[str]]) -> io.BytesIO:
    workbook = Workbook()
    for row in rows:
        workbook.active.append(row)
    buffer = io.BytesIO()
    workbook.save(buffer)
    buffer.seek(0)
    return buffer


@pytest.fixture
def world(user, other_user):
    """Kullanıcının dolu bir şirketi ve başka kullanıcının özel kayıtları."""
    tag = factories.make_tag(user, "kamu", color="syn-blue")
    company = factories.make_company(
        user,
        "Örnek Belediye Hastanesi",
        domain="ornekhastane.gov.tr",
        website="https://ornekhastane.gov.tr",
        city="İzmir",
        tech_stack=["Hasta kayıt sistemi", "ISO 27001"],
        notes="Yalnız bana ait not",
        priority=3,
    )
    company.tags.append(tag)
    contact = factories.make_contact(company, "ik@ornekhastane.gov.tr", role="İnsan kaynakları")
    note = factories.make_company_note(
        company, title="Görüşme süreci", source_url="https://ornek.example.org/a"
    )
    factories.make_outreach_message(
        user, contact.email, company_id=company.id, contact_id=contact.id, last_error="Sunucu reddetti"
    )
    factories.make_application(user, "Hasta kabul sorumlusu", company_id=company.id)
    factories.make_job(
        None, "Hemşire", company_name="Örnek Belediye Hastanesi", company_name_norm=company.name_norm
    )
    db.session.commit()

    foreign = factories.make_company(other_user, "Yabancı Kurum", domain="yabanci-kurum.com", notes="Gizli")
    foreign_contact = factories.make_contact(foreign, "ik@yabanci-kurum.com")
    foreign_note = factories.make_company_note(foreign, title="Yabancı not")
    foreign_tag = factories.make_tag(other_user, "yabancı-etiket")
    return {
        "company": company,
        "contact": contact,
        "note": note,
        "tag": tag,
        "foreign": foreign,
        "foreign_contact": foreign_contact,
        "foreign_note": foreign_note,
        "foreign_tag": foreign_tag,
    }


class TestSmoke:
    def test_every_page_renders(self, client, user, login, world):
        login(client, user)
        company, contact, note, tag = world["company"], world["contact"], world["note"], world["tag"]
        duplicate = factories.make_company(user, "Örnek Belediye Hastanesi", domain=None)
        pages = [
            "/companies/",
            "/companies/?q=etiket:kamu+şehir:izmir+yanıt:yok+-holding&sort=contacts&dir=desc",
            "/companies/?q=öncelik:abc",
            f"/companies/?tag={tag.id}&city=İzmir&enabled=aktif&priority=2&contacts=var&verify=unknown&replied=yok",
            "/companies/?q=hiçbir-şeyle-eşleşmez",
            "/companies/new",
            "/companies/new?name=Yeni+Kurum",
            f"/companies/{company.id}",
            f"/companies/{company.id}?tab=contacts",
            f"/companies/{company.id}?tab=outreach",
            f"/companies/{company.id}?tab=applications",
            f"/companies/{company.id}?tab=notes",
            f"/companies/{company.id}?tab=bilinmeyen",
            f"/companies/{duplicate.id}?tab=contacts",
            f"/companies/{company.id}/edit",
            "/companies/contacts",
            "/companies/contacts?q=ornekhastane&verify=unknown&enabled=1",
            "/companies/contacts?q=yok-böyle-bir-adres",
            f"/companies/contacts/{contact.id}/edit",
            f"/companies/notes/{note.id}",
            f"/companies/notes/{note.id}/edit",
            "/companies/tags",
            f"/companies/tags/{tag.id}/edit",
            "/companies/prefixes",
            "/companies/import",
            "/companies/verify",
            "/companies/duplicates",
            "/companies/merge",
            f"/companies/merge?ids={company.id},{duplicate.id}",
            "/companies/address-preview?website=ornekkurum.com.tr&prefixes=ik&prefixes=info",
            "/companies/address-preview?website=gmail.com&prefixes=ik",
            "/companies/address-preview",
        ]
        for url in pages:
            response = client.get(url)
            assert response.status_code == 200, url
        html = client.get(f"/companies/{company.id}").get_data(as_text=True)
        assert "Araçlar ve teknolojiler" in html
        assert "Yalnız bana ait not" in html

    def test_empty_states(self, client, user, login):
        login(client, user)
        assert "Henüz şirket eklemediniz" in client.get("/companies/").get_data(as_text=True)
        assert "Henüz kayıtlı adres yok" in client.get("/companies/contacts").get_data(as_text=True)
        assert "Henüz etiket yok" in client.get("/companies/tags").get_data(as_text=True)
        assert "Yinelenen kayıt bulunamadı" in client.get("/companies/duplicates").get_data(as_text=True)
        assert "Denetlenecek adres yok" in client.get("/companies/verify").get_data(as_text=True)

    def test_pages_need_login(self, client, world):
        for url in (
            "/companies/",
            "/companies/contacts",
            "/companies/export",
            f"/companies/{world['company'].id}",
        ):
            assert client.get(url).status_code == 302, url
        assert (
            client.post(
                "/companies/bulk", data={"ids": [world["company"].id], "action": "delete"}
            ).status_code
            == 302
        )
        assert _count(Company) == 2

    def test_list_is_scoped_paginated_and_filtered(self, client, user, login, world):
        login(client, user)
        for index in range(30):
            factories.make_company(user, f"Sıra Kurumu {index:02d}")
        html = client.get("/companies/").get_data(as_text=True)
        assert "Yabancı Kurum" not in html
        assert "Sıra Kurumu 00" in html
        assert "Sıra Kurumu 29" not in html
        assert "Sıra Kurumu 29" in client.get("/companies/?page=2").get_data(as_text=True)
        filtered = client.get("/companies/?q=şehir:izmir").get_data(as_text=True)
        assert "Örnek Belediye Hastanesi" in filtered
        assert "Sıra Kurumu" not in filtered
        assert "etiket:banka" in html  # sözdizimi ipucu görünür

    def test_invalid_filter_is_reported(self, client, user, login, world):
        login(client, user)
        html = client.get("/companies/?q=öncelik:abc").get_data(as_text=True)
        assert "Geçersiz süzgeç" in html


class TestCompanyCrud:
    def test_create_with_generated_addresses(self, client, user, login):
        login(client, user)
        response = client.post(
            "/companies/new",
            data={
                "name": "Örnek Lojistik",
                "website": "orneklojistik.com.tr",
                "priority": "2",
                "is_enabled": "y",
                "prefixes": ["ik", "info", "tanımsız"],
            },
        )
        assert response.status_code == 302
        company = db.session.scalars(select(Company)).one()
        assert (company.domain, company.priority) == ("orneklojistik.com.tr", 2)
        emails = sorted(c.email for c in company.contacts)
        assert emails == ["ik@orneklojistik.com.tr", "info@orneklojistik.com.tr"]
        assert {c.source for c in company.contacts} == {"generated"}

    def test_create_refuses_free_mail_generation(self, client, user, login):
        login(client, user)
        response = client.post(
            "/companies/new",
            data={"name": "Serbest danışman", "website": "gmail.com", "priority": "0", "prefixes": ["info"]},
        )
        assert response.status_code == 400
        assert "genel bir e-posta sağlayıcısı" in response.get_data(as_text=True)
        assert _count(Company) == 0

    def test_create_duplicate_shows_error(self, client, user, login, world):
        login(client, user)
        response = client.post(
            "/companies/new", data={"name": "Başka ad", "website": "ornekhastane.gov.tr", "priority": "0"}
        )
        assert response.status_code == 400
        assert "zaten kayıtlı" in response.get_data(as_text=True)

    def test_edit_updates_fields_and_tags(self, client, user, login, world):
        login(client, user)
        company = world["company"]
        other_tag = factories.make_tag(user, "öncelikli")
        data = {
            "name": "Örnek Belediye Hastanesi",
            "website": "https://ornekhastane.gov.tr",
            "city": "Manisa",
            "tech_stack": "Hasta kayıt sistemi, Vardiya planı",
            "priority": "5",
            "tag_ids": [other_tag.id, world["foreign_tag"].id],
        }
        # Başkasının etiketi geçerli bir seçenek değildir: form reddedilir, hiçbir şey değişmez.
        assert client.post(f"/companies/{company.id}/edit", data=data).status_code == 400
        db.session.refresh(company)
        assert company.city == "İzmir"
        response = client.post(f"/companies/{company.id}/edit", data={**data, "tag_ids": [other_tag.id]})
        assert response.status_code == 302
        db.session.refresh(company)
        assert (company.city, company.priority, company.is_enabled) == ("Manisa", 5, False)
        assert company.tech_stack == ["Hasta kayıt sistemi", "Vardiya planı"]
        assert [tag.name for tag in company.tags] == ["öncelikli"]

    def test_toggle_and_delete(self, client, user, login, world):
        login(client, user)
        company = world["company"]
        client.post(f"/companies/{company.id}/toggle")
        db.session.refresh(company)
        assert company.is_enabled is False
        assert list(db.session.scalars(service.sendable_contacts(user.id))) == []
        assert client.get(f"/companies/{company.id}/delete").status_code == 405
        client.post(f"/companies/{company.id}/delete")
        assert db.session.get(Company, company.id) is None
        assert _count(Company) == 1


class TestBulk:
    def test_actions(self, client, user, login, world):
        login(client, user)
        company, tag = world["company"], world["tag"]
        second = factories.make_company(user, "İkinci Kurum")
        ids = [company.id, second.id, world["foreign"].id]

        client.post("/companies/bulk", data={"ids": ids, "action": "priority", "priority": "4"})
        client.post("/companies/bulk", data={"ids": ids, "action": "disable"})
        client.post("/companies/bulk", data={"ids": ids, "action": "tag_add", "tag_id": tag.id})
        client.post("/companies/bulk", data={"ids": ids, "action": "publish"})
        for record in (company, second, world["foreign"]):
            db.session.refresh(record)
        assert (second.priority, second.is_enabled, second.is_published) == (4, False, True)
        assert [t.name for t in second.tags] == ["kamu"]
        foreign = world["foreign"]
        assert (foreign.priority, foreign.is_enabled, foreign.is_published, foreign.tags) == (
            0,
            True,
            False,
            [],
        )

        client.post("/companies/bulk", data={"ids": ids, "action": "tag_remove", "tag_id": tag.id})
        client.post("/companies/bulk", data={"ids": ids, "action": "unpublish"})
        client.post("/companies/bulk", data={"ids": ids, "action": "enable"})
        db.session.refresh(second)
        assert (second.tags, second.is_published, second.is_enabled) == ([], False, True)

        client.post("/companies/bulk", data={"ids": ids, "action": "delete"})
        assert [c.name for c in db.session.scalars(select(Company))] == ["Yabancı Kurum"]

    def test_foreign_tag_is_404_and_changes_nothing(self, client, user, login, world):
        login(client, user)
        response = client.post(
            "/companies/bulk",
            data={"ids": [world["company"].id], "action": "tag_add", "tag_id": world["foreign_tag"].id},
        )
        assert response.status_code == 404
        assert [t.name for t in world["company"].tags] == ["kamu"]

    def test_nothing_selected_and_unknown_action(self, client, user, login, world):
        login(client, user)
        response = client.post("/companies/bulk", data={"action": "delete"}, follow_redirects=True)
        assert "Önce en az bir şirket seçin." in response.get_data(as_text=True)
        response = client.post(
            "/companies/bulk", data={"ids": [world["company"].id], "action": "yok"}, follow_redirects=True
        )
        assert "Bilinmeyen işlem." in response.get_data(as_text=True)
        assert _count(Company) == 2

    def test_merge_and_outreach_redirect(self, client, user, login, world):
        login(client, user)
        company = world["company"]
        response = client.post("/companies/bulk", data={"ids": [company.id], "action": "merge"})
        assert response.headers["Location"].endswith(f"/companies/merge?ids={company.id}")
        response = client.post("/companies/bulk", data={"ids": [company.id], "action": "outreach"})
        assert response.status_code == 302
        location = response.headers["Location"]
        assert f"company_ids={company.id}" in location or location.endswith("/companies/")

    def test_verify_without_key_asks_for_it(self, client, user, login, world):
        login(client, user)
        response = client.post("/companies/bulk", data={"ids": [world["company"].id], "action": "verify"})
        assert response.headers["Location"].endswith("/companies/verify")
        assert _count(TaskRun) == 0

    def test_next_must_be_local(self, client, user, login, world):
        login(client, user)
        response = client.post(
            "/companies/bulk",
            data={"ids": [world["company"].id], "action": "enable", "next": "https://kotu.example/"},
        )
        assert response.headers["Location"] == "/companies/"


class TestContactsAndNotes:
    def test_contact_lifecycle(self, client, user, login, world):
        login(client, user)
        company = world["company"]
        client.post(
            f"/companies/{company.id}/contacts", data={"email": "Kariyer@OrnekHastane.gov.tr", "role": "İK"}
        )
        added = db.session.scalars(
            select(Contact).where(Contact.email_norm == "kariyer@ornekhastane.gov.tr")
        ).one()
        assert (added.company_id, added.source, added.role) == (company.id, "manual", "İK")

        response = client.post(
            f"/companies/{company.id}/contacts",
            data={"email": "kariyer@ornekhastane.gov.tr"},
            follow_redirects=True,
        )
        assert "Bu adres zaten kayıtlı" in response.get_data(as_text=True)
        response = client.post(
            f"/companies/{company.id}/contacts", data={"email": "bozuk"}, follow_redirects=True
        )
        assert _count(Contact) == 3

        client.post(
            f"/companies/contacts/{added.id}/edit",
            data={"email": "kariyer@ornekhastane.gov.tr", "name": "Deniz Kaya"},
        )
        db.session.refresh(added)
        assert (added.name, added.is_enabled) == ("Deniz Kaya", False)
        client.post(f"/companies/contacts/{added.id}/toggle")
        db.session.refresh(added)
        assert added.is_enabled is True
        client.post(f"/companies/contacts/{added.id}/delete")
        assert db.session.get(Contact, added.id) is None

    def test_generate_for_existing_company(self, client, user, login, world):
        login(client, user)
        company = world["company"]
        client.post(
            f"/companies/{company.id}/contacts/generate", data={"prefixes": ["ik", "kariyer", "tanımsız"]}
        )
        emails = sorted(
            c.email for c in db.session.scalars(select(Contact).where(Contact.company_id == company.id))
        )
        assert emails == ["ik@ornekhastane.gov.tr", "kariyer@ornekhastane.gov.tr"]

    def test_contacts_bulk(self, client, user, login, world):
        login(client, user)
        contact, foreign = world["contact"], world["foreign_contact"]
        ids = [contact.id, foreign.id]
        client.post("/companies/contacts/bulk", data={"ids": ids, "action": "disable"})
        db.session.refresh(contact)
        db.session.refresh(foreign)
        assert (contact.is_enabled, foreign.is_enabled) == (False, True)
        client.post("/companies/contacts/bulk", data={"ids": ids, "action": "delete"})
        assert [c.email for c in db.session.scalars(select(Contact))] == ["ik@yabanci-kurum.com"]

    def test_note_lifecycle(self, client, user, login, world):
        login(client, user)
        company = world["company"]
        client.post(
            f"/companies/{company.id}/notes",
            data={"title": "Çalışma düzeni", "body": "Vardiyalı.", "source_url": "ornek.example.org/haber"},
        )
        note = db.session.scalars(select(CompanyNote).where(CompanyNote.title == "Çalışma düzeni")).one()
        assert note.source_url == "https://ornek.example.org/haber"
        client.post(f"/companies/notes/{note.id}/edit", data={"title": "Çalışma düzeni (güncel)", "body": ""})
        db.session.refresh(note)
        assert (note.title, note.source_url) == ("Çalışma düzeni (güncel)", None)
        response = client.post(f"/companies/{company.id}/notes", data={"title": ""}, follow_redirects=True)
        assert "Bu alan zorunludur." in response.get_data(as_text=True)
        client.post(f"/companies/notes/{note.id}/delete")
        assert db.session.get(CompanyNote, note.id) is None

    def test_tags_and_prefixes(self, client, user, other_user, login, world):
        login(client, user)
        template = factories.make_mail_template(user, name="Kamu kurumları")
        foreign_template = factories.make_mail_template(other_user, name="Yabancı şablon")
        client.post(
            "/companies/tags", data={"name": "özel sektör", "color": "syn-green", "template_id": template.id}
        )
        tag = db.session.scalars(select(Tag).where(Tag.name == "özel sektör")).one()
        assert (tag.color, tag.template_id) == ("syn-green", template.id)
        assert "Yabancı şablon" not in client.get("/companies/tags").get_data(as_text=True)
        response = client.post(
            f"/companies/tags/{tag.id}/edit",
            data={"name": "özel sektör", "color": "syn-green", "template_id": foreign_template.id},
        )
        assert response.status_code == 400
        assert client.post("/companies/tags", data={"name": "KAMU", "color": "syn-red"}).status_code == 400
        client.post(
            f"/companies/tags/{tag.id}/edit", data={"name": "özel", "color": "syn-red", "template_id": ""}
        )
        db.session.refresh(tag)
        assert (tag.name, tag.color, tag.template_id) == ("özel", "syn-red", None)
        client.post(f"/companies/tags/{tag.id}/delete")
        assert db.session.get(Tag, tag.id) is None

        client.post("/companies/prefixes", data={"prefixes": "ik\nbasvuru\n"})
        assert service.get_prefixes(user.id) == ["ik", "basvuru"]
        assert service.get_prefixes(other_user.id) == list(service.DEFAULT_PREFIXES)
        assert client.post("/companies/prefixes", data={"prefixes": "geçersiz önek"}).status_code == 400


class TestTenantIsolation:
    GET_URLS = (
        "/companies/{company}",
        "/companies/{company}?tab=contacts",
        "/companies/{company}/edit",
        "/companies/contacts/{contact}/edit",
        "/companies/notes/{note}",
        "/companies/notes/{note}/edit",
        "/companies/tags/{tag}/edit",
    )
    POST_URLS = (
        ("/companies/{company}/edit", {"name": "Ele geçirildi", "priority": "5"}),
        ("/companies/{company}/delete", {}),
        ("/companies/{company}/toggle", {}),
        ("/companies/{company}/contacts", {"email": "sizan@ornek-kurum.com"}),
        ("/companies/{company}/contacts/generate", {"prefixes": ["ik"]}),
        ("/companies/{company}/notes", {"title": "Sızan not"}),
        ("/companies/contacts/{contact}/edit", {"email": "degisti@ornek-kurum.com"}),
        ("/companies/contacts/{contact}/delete", {}),
        ("/companies/contacts/{contact}/toggle", {}),
        ("/companies/notes/{note}/edit", {"title": "Değişti"}),
        ("/companies/notes/{note}/delete", {}),
        ("/companies/tags/{tag}/edit", {"name": "değişti", "color": "syn-red"}),
        ("/companies/tags/{tag}/delete", {}),
    )

    def _ids(self, world) -> dict[str, int]:
        return {
            "company": world["foreign"].id,
            "contact": world["foreign_contact"].id,
            "note": world["foreign_note"].id,
            "tag": world["foreign_tag"].id,
        }

    def _snapshot(self, world) -> tuple:
        db.session.expire_all()
        company = db.session.get(Company, world["foreign"].id)
        contact = db.session.get(Contact, world["foreign_contact"].id)
        note = db.session.get(CompanyNote, world["foreign_note"].id)
        tag = db.session.get(Tag, world["foreign_tag"].id)
        return (
            (company.name, company.priority, company.is_enabled, company.notes),
            (contact.email, contact.is_enabled),
            note.title,
            (tag.name, tag.color),
            _count(Company),
            _count(Contact),
            _count(CompanyNote),
            _count(Tag),
        )

    def test_other_users_records_are_404(self, client, user, login, world):
        login(client, user)
        ids = self._ids(world)
        for pattern in self.GET_URLS:
            assert client.get(pattern.format(**ids)).status_code == 404, pattern

    def test_other_users_records_cannot_be_changed(self, client, user, login, world):
        login(client, user)
        ids = self._ids(world)
        before = self._snapshot(world)
        for pattern, data in self.POST_URLS:
            assert client.post(pattern.format(**ids), data=data).status_code == 404, pattern
        assert self._snapshot(world) == before

    def test_bulk_and_merge_ignore_foreign_ids(self, client, user, login, world):
        login(client, user)
        before = self._snapshot(world)
        foreign, mine = world["foreign"], world["company"]
        for action in ("delete", "disable", "publish", "priority", "verify", "merge", "outreach"):
            client.post("/companies/bulk", data={"ids": [foreign.id], "action": action, "priority": "5"})
        for action in ("delete", "disable", "verify"):
            client.post(
                "/companies/contacts/bulk", data={"ids": [world["foreign_contact"].id], "action": action}
            )
        response = client.post(
            "/companies/merge", data={"target_id": foreign.id, "ids": [mine.id, foreign.id]}
        )
        assert response.status_code == 404
        client.post("/companies/merge", data={"target_id": mine.id, "ids": [mine.id, foreign.id]})
        html = client.get(f"/companies/merge?ids={mine.id},{foreign.id}").get_data(as_text=True)
        assert "Yabancı Kurum" not in html
        assert self._snapshot(world) == before
        assert db.session.get(Company, mine.id) is not None

    def test_lists_exports_and_search_hide_foreign_rows(self, client, user, login, world):
        login(client, user)
        for url in ("/companies/", "/companies/contacts", "/companies/tags", "/companies/duplicates"):
            html = client.get(url).get_data(as_text=True)
            for secret in ("yabanci-kurum.com", "Yabancı Kurum", "yabancı-etiket"):
                assert secret not in html, (url, secret)
        text = client.get("/companies/export").get_data().decode("utf-8-sig")
        assert "ornekhastane.gov.tr" in text
        assert "yabanci-kurum.com" not in text
        from app.modules.companies import search_entities

        with client.application.test_request_context():
            labels = [result.label for result in search_entities(user.id, "kurum", 10)]
        assert labels == []
        assert service.company_brief(user.id, world["company"].id)["notes"] == ["Görüşme süreci"]

    def test_import_file_of_another_user_is_404(self, client, user, other_user, login):
        stored = files.save_bytes(
            other_user.id, "imports", b"Ad;E-posta\nKurum;ik@kurum-ornek.com\n", "liste.csv"
        )
        login(client, user)
        assert client.get(f"/companies/import/{stored.stored_name}").status_code == 404
        assert client.post(f"/companies/import/{stored.stored_name}/start").status_code == 404
        assert client.post(f"/companies/import/{stored.stored_name}/cancel").status_code == 404
        assert client.get("/companies/import/..%2F..%2Fapp.db").status_code == 404
        assert files.exists(other_user.id, "imports", stored.stored_name)
        assert _count(Company) == 0


class TestPublishAndClone:
    def test_published_company_shows_only_public_fields(self, client, user, other_user, login, world):
        company, note = world["company"], world["note"]
        hidden = factories.make_contact(company, "kapali@ornekhastane.gov.tr", is_enabled=False)
        invalid = factories.make_contact(
            company, "olmayan@ornekhastane.gov.tr", verify_status=VerifyStatus.INVALID
        )
        login(client, user)
        assert client.post(f"/community/company/{company.id}/publish").status_code == 302
        login(client, other_user)
        html = client.get(f"/companies/{company.id}").get_data(as_text=True)
        assert "Örnek Belediye Hastanesi" in html
        assert "ik@ornekhastane.gov.tr" in html
        assert "Araçlar ve teknolojiler" in html
        for secret in (
            "Yalnız bana ait not",
            "kamu",
            "Görüşme süreci",
            hidden.email,
            invalid.email,
            "Sunucu reddetti",
        ):
            assert secret not in html, secret
        assert (
            client.get(f"/companies/{company.id}?tab=outreach")
            .get_data(as_text=True)
            .count("Gönderim geçmişi")
            == 0
        )
        assert client.get(f"/companies/{company.id}/edit").status_code == 404
        assert client.get(f"/companies/notes/{note.id}").status_code == 404

    def test_clone_copies_company_and_addresses_only(self, client, user, other_user, login, world):
        company = world["company"]
        factories.make_contact(company, "kapali@ornekhastane.gov.tr", is_enabled=False)
        factories.publish(company)
        login(client, other_user)
        assert client.post(f"/community/company/{company.id}/clone").status_code == 302
        copy = db.session.scalars(
            select(Company).where(Company.user_id == other_user.id, Company.origin_id == company.id)
        ).one()
        assert (copy.name, copy.domain, copy.city) == (company.name, company.domain, company.city)
        assert copy.tech_stack == company.tech_stack
        assert (copy.notes, copy.priority, copy.tags, copy.note_items) == ("", 0, [], [])
        assert copy.is_published is False
        assert [(c.email, c.source, c.verify_status) for c in copy.contacts] == [
            ("ik@ornekhastane.gov.tr", "clone", VerifyStatus.UNKNOWN)
        ]
        assert service.company_counts(other_user.id, copy).messages == 0
        assert service.has_replied(other_user.id, copy.id) is False

    def test_clone_skips_addresses_the_user_already_has(self, user, other_user, world):
        company = world["company"]
        factories.make_contact(world["foreign"], "ik@ornekhastane.gov.tr")
        copy = service.clone_company(company, other_user.id)
        db.session.commit()
        assert copy.contacts == []

    def test_published_note_and_its_clone(self, client, user, other_user, login, world):
        note = world["note"]
        login(client, user)
        client.post(f"/community/company_note/{note.id}/publish")
        login(client, other_user)
        html = client.get(f"/companies/notes/{note.id}").get_data(as_text=True)
        assert "Görüşme süreci" in html
        assert "Yalnız bana ait not" not in html
        assert client.get(f"/companies/notes/{note.id}/edit").status_code == 404
        assert client.post(f"/companies/notes/{note.id}/delete").status_code == 404
        # Şirketin kendisi yayınlanmadı: not üzerinden şirket sayfasına ulaşılamaz.
        assert client.get(f"/companies/{world['company'].id}").status_code == 404

        client.post(f"/community/company_note/{note.id}/clone")
        copy = db.session.scalars(select(CompanyNote).where(CompanyNote.origin_id == note.id)).one()
        assert (copy.user_id, copy.title, copy.source_url) == (other_user.id, note.title, note.source_url)
        target = db.session.get(Company, copy.company_id)
        assert (target.user_id, target.name, target.domain) == (
            other_user.id,
            "Örnek Belediye Hastanesi",
            "ornekhastane.gov.tr",
        )
        assert target.contacts == []

        client.post(f"/community/company_note/{note.id}/clone")
        assert _count(Company) == 3  # ikinci kopya aynı şirkete bağlanır


class TestImportExportFlow:
    ROWS = (
        ["Kurum", "E-posta", "Şehir"],
        ["Örnek Eczane", "bilgi@ornekeczane.com.tr", "Bursa"],
        ["Örnek Belediye Hastanesi", "ik@ornekhastane.gov.tr, kariyer@ornekhastane.gov.tr", ""],
        ["", "bozuk-adres", ""],
    )

    def _upload(self, client) -> str:
        response = client.post(
            "/companies/import",
            data={"file": (_xlsx([list(row) for row in self.ROWS]), "liste.xlsx")},
            content_type="multipart/form-data",
        )
        assert response.status_code == 302
        return response.headers["Location"].rsplit("/", 1)[-1]

    def test_upload_preview_start(self, client, user, login, world):
        login(client, user)
        token = self._upload(client)
        html = client.get(f"/companies/import/{token}").get_data(as_text=True)
        for text in (
            "Henüz hiçbir şey kaydedilmedi",
            "Örnek Eczane",
            "zaten kayıtlı",
            "geçersiz",
            "yeni şirket",
        ):
            assert text in html, text
        assert _count(Company) == 2

        response = client.post(f"/companies/import/{token}/start", data={"header": "1"})
        assert response.status_code == 302
        run = db.session.scalars(select(TaskRun)).one()
        assert (run.status, run.kind, run.user_id) == (TaskStatus.DONE, "companies.import", user.id)
        assert run.result["companies_created"] == 1
        assert run.result["contacts_added"] == 2
        assert client.get(response.headers["Location"]).status_code == 200
        assert not files.exists(user.id, "imports", token)
        eczane = service.find_company(user.id, "Örnek Eczane")
        assert (eczane.city, eczane.domain) == ("Bursa", "ornekeczane.com.tr")
        assert world["company"].notes == "Yalnız bana ait not"

    def test_reimport_has_nothing_to_do(self, client, user, login, world):
        login(client, user)
        client.post(f"/companies/import/{self._upload(client)}/start", data={"header": "1"})
        token = self._upload(client)
        assert "eklenecek yeni şirket ya da adres yok" in client.get(f"/companies/import/{token}").get_data(
            as_text=True
        )
        response = client.post(f"/companies/import/{token}/start", data={"header": "1"})
        assert response.headers["Location"].endswith(f"/companies/import/{token}")
        assert _count(TaskRun) == 1
        assert (_count(Company), _count(Contact)) == (3, 4)

    def test_mapping_can_be_changed_and_cancelled(self, client, user, login):
        login(client, user)
        token = self._upload(client)
        html = client.get(f"/companies/import/{token}?header=1&col_name=&col_email=&col_city=2").get_data(
            as_text=True
        )
        assert "Önizleme hazırlanamadı" in html
        client.post(f"/companies/import/{token}/cancel")
        assert not files.exists(user.id, "imports", token)
        assert client.get(f"/companies/import/{token}").status_code == 404

    def test_bad_uploads(self, client, user, login):
        login(client, user)
        for payload, name in ((b"MZ\x90\x00", "liste.exe"), (b"bozuk", "liste.xlsx"), (b"", "liste.csv")):
            response = client.post(
                "/companies/import",
                data={"file": (io.BytesIO(payload), name)},
                content_type="multipart/form-data",
            )
            assert response.status_code == 400, name
        assert client.post("/companies/import", data={}).status_code == 400
        assert list(files.user_dir(user.id, "imports", create=True).iterdir()) == []

    def test_inflating_workbook_is_refused_and_not_kept(self, client, user, login, monkeypatch):
        monkeypatch.setattr(importer, "MAX_XLSX_UNPACKED_BYTES", 1_000_000, raising=False)
        login(client, user)
        response = client.post(
            "/companies/import",
            data={"file": (_xlsx([["A" * 1000] * 20 for _ in range(200)]), "liste.xlsx")},
            content_type="multipart/form-data",
        )
        assert response.status_code == 400
        assert "açıldığında çok büyük" in response.get_data(as_text=True)
        assert list(files.user_dir(user.id, "imports", create=True).iterdir()) == []

    def test_export_formats_respect_filters(self, client, user, login, world):
        login(client, user)
        factories.make_company(user, "Başka Şehir Kurumu", city="Ankara")
        response = client.get("/companies/export?format=csv&q=şehir:izmir")
        assert response.mimetype == "text/csv"
        assert "attachment" in response.headers["Content-Disposition"]
        text = response.get_data().decode("utf-8-sig")
        assert "Örnek Belediye Hastanesi" in text
        assert "Başka Şehir Kurumu" not in text
        response = client.get("/companies/export?format=xlsx")
        sheet = load_workbook(io.BytesIO(response.get_data())).active
        names = {row[0] for row in sheet.iter_rows(min_row=2, values_only=True)}
        assert names == {"Örnek Belediye Hastanesi", "Başka Şehir Kurumu"}


class TestVerifyFlow:
    @pytest.fixture
    def fake_zeruh(self, monkeypatch):
        calls: list[str] = []

        def fake(api_key: str, email: str, **_: object):
            calls.append(email)
            status = VerifyStatus.INVALID if email.startswith("olmayan") else VerifyStatus.VALID
            return verification.zeruh.VerifyResult(email=email, status=status)

        monkeypatch.setattr(verification.zeruh, "verify_email", fake)
        monkeypatch.setattr(verification, "pause", lambda _seconds: None)
        return calls

    def test_key_start_and_delete_invalid(self, client, user, other_user, login, world, fake_zeruh):
        login(client, user)
        bad = factories.make_contact(world["company"], "olmayan@ornekhastane.gov.tr")
        foreign_bad = factories.make_contact(
            world["foreign"], "olmayan@yabanci-kurum.com", verify_status=VerifyStatus.INVALID
        )

        response = client.post("/companies/verify/start")
        assert response.headers["Location"].endswith("/companies/verify")
        assert fake_zeruh == []

        response = client.post("/companies/verify/key", data={"api_key": "kısa"}, follow_redirects=True)
        assert not verification.has_api_key(user.id)
        client.post("/companies/verify/key", data={"api_key": "deneme-anahtari-123"})
        assert verification.has_api_key(user.id)
        assert not verification.has_api_key(other_user.id)
        html = client.get("/companies/verify").get_data(as_text=True)
        assert "deneme-anahtari-123" not in html
        assert "2 adres doğrulama servisine" in html

        response = client.post("/companies/verify/start")
        run = db.session.scalars(select(TaskRun)).one()
        assert (run.status, run.kind) == (TaskStatus.DONE, "companies.verify")
        assert sorted(fake_zeruh) == ["ik@ornekhastane.gov.tr", "olmayan@ornekhastane.gov.tr"]
        assert client.get(response.headers["Location"]).status_code == 200
        db.session.refresh(bad)
        assert bad.verify_status == VerifyStatus.INVALID

        response = client.post("/companies/verify/start", follow_redirects=True)
        assert "Denetlenecek adres yok." in response.get_data(as_text=True)
        assert "1 geçersiz adres kalıcı olarak silinecek" in client.get("/companies/verify").get_data(
            as_text=True
        )
        client.post("/companies/verify/delete-invalid")
        assert db.session.get(Contact, bad.id) is None
        assert db.session.get(Contact, foreign_bad.id) is not None

        client.post("/companies/verify/key", data={"action": "delete"})
        assert not verification.has_api_key(user.id)

    def test_bulk_verify_is_limited_to_selection(self, client, user, login, world, fake_zeruh):
        login(client, user)
        verification.set_api_key(user.id, "deneme-anahtari-123")
        other = factories.make_company(user, "Diğer Kurum")
        factories.make_contact(other, "ik@diger-kurum.com")
        client.post(
            "/companies/bulk", data={"ids": [world["company"].id, world["foreign"].id], "action": "verify"}
        )
        assert fake_zeruh == ["ik@ornekhastane.gov.tr"]
        client.post(
            "/companies/contacts/bulk", data={"ids": [world["foreign_contact"].id], "action": "verify"}
        )
        assert fake_zeruh == ["ik@ornekhastane.gov.tr"]

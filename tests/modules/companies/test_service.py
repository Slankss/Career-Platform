"""Şirketler servis katmanı: kimlik, kişi, etiket, not ve özet kuralları."""

from __future__ import annotations

import pytest
from sqlalchemy import func, select

from app.core import prefs
from app.core.enums import VerifyStatus
from app.core.errors import DomainError
from app.extensions import db
from app.models import Company, CompanyNote, Contact, OutreachMessage, Tag
from app.modules.companies import service
from app.modules.companies.service import CompanyInput
from tests import factories


def _count(model) -> int:
    return db.session.scalar(select(func.count()).select_from(model))


class TestIdentity:
    def test_domain_is_reduced_to_registrable_part(self):
        assert service.clean_domain("https://kariyer.ornekbanka.com.tr/ilanlar") == "ornekbanka.com.tr"
        assert service.clean_domain("ik@ornekbanka.com.tr") == "ornekbanka.com.tr"
        assert service.clean_domain("") is None

    def test_shared_hosting_keeps_the_subdomain(self):
        assert service.clean_domain("https://dernek.github.io") == "dernek.github.io"

    def test_free_mail_domain_is_not_a_company_identity(self):
        assert service.company_domain("ayse@gmail.com") is None
        assert service.company_domain("ik@ornekhastane.com") == "ornekhastane.com"

    def test_find_or_create_matches_by_domain_before_name(self, user):
        first = service.find_or_create_company(user.id, "Örnek Hastanesi A.Ş.", website="ornekhastane.com")
        again = service.find_or_create_company(user.id, "Başka yazım", domain="www.ornekhastane.com")
        assert again.id == first.id
        assert again.name == "Örnek Hastanesi A.Ş."
        assert first.website == "https://ornekhastane.com"

    def test_find_or_create_matches_by_normalized_name(self, user):
        first = service.find_or_create_company(user.id, "Örnek Lojistik A.Ş.")
        again = service.find_or_create_company(user.id, "ÖRNEK LOJİSTİK")
        assert again.id == first.id
        assert _count(Company) == 1

    def test_same_name_with_different_domains_are_different_companies(self, user):
        first = service.find_or_create_company(user.id, "Atlas", domain="atlas-insaat.com")
        second = service.find_or_create_company(user.id, "Atlas", domain="atlas-egitim.org")
        assert first.id != second.id

    def test_name_match_fills_missing_domain(self, user):
        first = service.find_or_create_company(user.id, "Örnek Sigorta")
        again = service.find_or_create_company(user.id, "Örnek Sigorta", domain="orneksigorta.com.tr")
        assert again.id == first.id
        assert again.domain == "orneksigorta.com.tr"

    def test_existing_values_are_not_overwritten(self, user):
        first = service.find_or_create_company(
            user.id, "Örnek Okul", website="https://ornekokul.k12.tr/hakkinda"
        )
        service.find_or_create_company(user.id, "Örnek Okul", website="https://baska.example.org")
        assert first.website == "https://ornekokul.k12.tr/hakkinda"

    def test_name_is_derived_from_domain(self, user):
        company = service.find_or_create_company(user.id, "", domain="yildiz-tekstil.com.tr")
        assert company.name == "Yıldız Tekstil" or company.name == "Yildiz Tekstil"
        assert company.name_norm

    def test_unnamed_companies_are_never_merged_into_one_bucket(self, user):
        """Eski BUG-20: adı olmayan kayıtlar tek bir şirkette toplanıyordu."""
        first = service.find_or_create_company(user.id, None, domain="birinci-kurum.com")
        second = service.find_or_create_company(user.id, None, domain="ikinci-kurum.com")
        assert first.id != second.id
        with pytest.raises(DomainError):
            service.find_or_create_company(user.id, "", domain=None)

    def test_identity_is_scoped_to_the_user(self, user, other_user):
        mine = service.find_or_create_company(user.id, "Ortak Ad", domain="ortak.example.org")
        theirs = service.find_or_create_company(other_user.id, "Ortak Ad", domain="ortak.example.org")
        assert mine.id != theirs.id
        assert theirs.user_id == other_user.id


class TestCreateAndUpdate:
    def test_create_normalizes_fields(self, user):
        tag = factories.make_tag(user, "kamu")
        result = service.create_company(
            user.id,
            CompanyInput(
                name="  Örnek   Belediyesi ",
                website="ornekbelediye.bel.tr",
                city=" İzmir ",
                tech_stack=["SAP", "sap", "Excel"],
                priority=9,
                tag_ids=[tag.id, 99999],
            ),
        )
        company = result.company
        assert company.name == "Örnek Belediyesi"
        assert company.website == "https://ornekbelediye.bel.tr"
        assert company.domain == "ornekbelediye.bel.tr"
        assert company.city == "İzmir"
        assert company.tech_stack == ["SAP", "Excel"]
        assert company.priority == service.MAX_PRIORITY
        assert [t.name for t in company.tags] == ["kamu"]

    def test_create_requires_name_or_website(self, user):
        with pytest.raises(DomainError) as error:
            service.create_company(user.id, CompanyInput())
        assert error.value.code == "company_name_empty"

    def test_create_rejects_duplicate(self, user):
        service.create_company(user.id, CompanyInput(name="Örnek Vakfı", website="ornekvakif.org"))
        with pytest.raises(DomainError) as error:
            service.create_company(user.id, CompanyInput(name="Farklı ad", website="www.ornekvakif.org"))
        assert error.value.code == "company_duplicate"
        assert _count(Company) == 1

    def test_create_rejects_non_http_website(self, user):
        with pytest.raises(DomainError) as error:
            service.create_company(user.id, CompanyInput(name="Kötü", website="javascript:alert(1)"))
        assert error.value.code == "url_invalid"

    def test_create_generates_addresses_from_prefixes(self, user):
        result = service.create_company(
            user.id, CompanyInput(name="Örnek Klinik", website="ornekklinik.com"), ["ik", "info"]
        )
        assert result.added == ["ik@ornekklinik.com", "info@ornekklinik.com"]
        contacts = db.session.scalars(select(Contact).order_by(Contact.email_norm)).all()
        assert [c.source for c in contacts] == ["generated", "generated"]
        assert all(c.company_id == result.company.id for c in contacts)

    def test_generated_addresses_skip_existing_ones(self, user):
        other = factories.make_company(user, "Eski kayıt", domain="eski.example.org")
        factories.make_contact(other, "ik@yenikurum.com")
        result = service.create_company(
            user.id, CompanyInput(name="Yeni Kurum", website="yenikurum.com"), ["ik", "kariyer"]
        )
        assert result.added == ["kariyer@yenikurum.com"]
        assert result.skipped == ["ik@yenikurum.com"]

    def test_free_mail_domain_refuses_generation_and_creates_nothing(self, user):
        with pytest.raises(DomainError) as error:
            service.create_company(
                user.id, CompanyInput(name="Serbest çalışan", website="gmail.com"), ["info"]
            )
        assert error.value.code == "domain_free_mail"
        db.session.rollback()
        assert _count(Company) == 0
        assert _count(Contact) == 0

    def test_update_keeps_identity_rules(self, user):
        first = factories.make_company(user, "Birinci", domain="birinci-kurum.com")
        second = factories.make_company(user, "İkinci", domain="ikinci-kurum.com")
        with pytest.raises(DomainError):
            service.update_company(
                user.id, second.id, CompanyInput(name="İkinci", website="birinci-kurum.com")
            )
        db.session.rollback()
        updated = service.update_company(
            user.id, first.id, CompanyInput(name="Birinci Holding", city="Bursa")
        )
        assert updated.name == "Birinci Holding"
        assert updated.domain is None
        assert updated.city == "Bursa"

    def test_bulk_helpers_ignore_foreign_ids(self, user, other_user):
        mine = factories.make_company(user)
        theirs = factories.make_company(other_user)
        assert service.set_companies_priority(user.id, [mine.id, theirs.id], 4) == 1
        assert service.set_companies_enabled(user.id, [mine.id, theirs.id], False) == 1
        db.session.refresh(theirs)
        assert theirs.priority == 0
        assert theirs.is_enabled is True
        assert service.delete_companies(user.id, [mine.id, theirs.id]) == 1
        assert db.session.get(Company, theirs.id) is not None

    def test_delete_removes_contacts_and_notes_but_keeps_history(self, user):
        company = factories.make_company(user)
        contact = factories.make_contact(company)
        factories.make_company_note(company)
        message = factories.make_outreach_message(
            user, contact.email, company_id=company.id, contact_id=contact.id
        )
        service.delete_companies(user.id, [company.id])
        assert _count(Contact) == 0
        assert _count(CompanyNote) == 0
        kept = db.session.get(OutreachMessage, message.id)
        assert kept is not None
        assert kept.company_id is None


class TestContacts:
    def test_disabled_company_excludes_all_contacts_including_later_ones(self, user):
        company = factories.make_company(user)
        factories.make_contact(company, "ik@a.example.org")
        service.set_companies_enabled(user.id, [company.id], False)
        service.add_contact(user.id, company.id, "sonradan@a.example.org")
        assert db.session.scalars(service.sendable_contacts(user.id)).all() == []
        service.set_companies_enabled(user.id, [company.id], True)
        assert len(db.session.scalars(service.sendable_contacts(user.id)).all()) == 2

    def test_sendable_skips_disabled_and_invalid_addresses(self, user):
        company = factories.make_company(user)
        good = factories.make_contact(company, "iyi@a.example.org")
        factories.make_contact(company, "kapali@a.example.org", is_enabled=False)
        factories.make_contact(company, "gecersiz@a.example.org", verify_status=VerifyStatus.INVALID)
        factories.make_contact(company, "riskli@a.example.org", verify_status=VerifyStatus.RISKY)
        emails = [c.email for c in db.session.scalars(service.sendable_contacts(user.id, [company.id]))]
        assert emails == [good.email, "riskli@a.example.org"]

    def test_add_contact_validates_and_rejects_duplicates(self, user):
        company = factories.make_company(user)
        other = factories.make_company(user)
        service.add_contact(user.id, company.id, " IK@Ornek.example.org ", name="  Deniz   Kaya ")
        contact = db.session.scalars(select(Contact)).one()
        assert contact.email == "IK@Ornek.example.org"
        assert contact.email_norm == "ik@ornek.example.org"
        assert contact.name == "Deniz Kaya"
        with pytest.raises(DomainError) as invalid:
            service.add_contact(user.id, company.id, "adres-degil")
        assert invalid.value.code == "email_invalid"
        with pytest.raises(DomainError) as duplicate:
            service.add_contact(user.id, other.id, "ik@ornek.example.org")
        assert duplicate.value.code == "contact_duplicate"

    def test_same_address_is_allowed_for_another_user(self, user, other_user):
        factories.make_contact(factories.make_company(user), "ik@ortak.example.org")
        theirs = factories.make_company(other_user)
        assert service.add_contact(other_user.id, theirs.id, "ik@ortak.example.org").user_id == other_user.id

    def test_changing_address_resets_verification(self, user, frozen_time):
        contact = factories.make_contact(
            factories.make_company(user),
            "eski@a.example.org",
            verify_status=VerifyStatus.VALID,
            verify_checked_at=frozen_time.now,
        )
        service.update_contact(user.id, contact.id, email="eski@a.example.org", role="İşe alım")
        assert contact.verify_status is VerifyStatus.VALID
        service.update_contact(user.id, contact.id, email="yeni@a.example.org")
        assert contact.verify_status is VerifyStatus.UNKNOWN
        assert contact.verify_checked_at is None

    def test_delete_invalid_only_touches_invalid_addresses_of_the_user(self, user, other_user):
        company = factories.make_company(user)
        factories.make_contact(company, verify_status=VerifyStatus.INVALID)
        factories.make_contact(company, verify_status=VerifyStatus.RISKY)
        factories.make_contact(company)
        factories.make_contact(factories.make_company(other_user), verify_status=VerifyStatus.INVALID)
        assert service.invalid_contact_count(user.id) == 1
        assert service.delete_invalid_contacts(user.id) == 1
        assert _count(Contact) == 3
        assert service.verify_counts(user.id) == {"unknown": 1, "valid": 0, "risky": 1, "invalid": 0}

    def test_generate_for_existing_company(self, user):
        company = factories.make_company(user, "Örnek Otel", domain="ornekotel.com")
        factories.make_contact(company, "info@ornekotel.com")
        preview = service.address_preview(user.id, company)
        assert ("info", "info@ornekotel.com", True) in preview
        assert ("ik", "ik@ornekotel.com", False) in preview
        result = service.add_generated_contacts(user.id, company.id, ["info", "ik"])
        assert result.added == ["ik@ornekotel.com"]
        assert result.skipped == ["info@ornekotel.com"]
        with pytest.raises(DomainError):
            service.add_generated_contacts(user.id, company.id, [])

    def test_generate_needs_a_domain(self, user):
        company = factories.make_company(user, "Alan adı yok", domain=None)
        assert service.address_preview(user.id, company) == []
        with pytest.raises(DomainError) as error:
            service.add_generated_contacts(user.id, company.id, ["info"])
        assert error.value.code == "domain_missing"


class TestPrefixes:
    def test_defaults_until_saved(self, user):
        assert service.get_prefixes(user.id) == ["info", "ik", "kariyer", "hr"]

    def test_saved_per_user(self, user, other_user):
        assert service.set_prefixes(user.id, [" IK@ ", "basvuru", "ik"]) == ["ik", "basvuru"]
        assert service.get_prefixes(user.id) == ["ik", "basvuru"]
        assert service.get_prefixes(other_user.id) == list(service.DEFAULT_PREFIXES)

    def test_empty_list_is_respected(self, user):
        service.set_prefixes(user.id, [])
        assert service.get_prefixes(user.id) == []

    @pytest.mark.parametrize("bad", ["ik kariyer", "a@b", "ünvan", "-tire", "x" * 50])
    def test_invalid_prefix_is_rejected(self, user, bad):
        with pytest.raises(DomainError) as error:
            service.set_prefixes(user.id, [bad])
        assert error.value.code == "prefix_invalid"

    def test_too_many_prefixes(self, user):
        with pytest.raises(DomainError) as error:
            service.set_prefixes(user.id, [f"p{i}" for i in range(service.MAX_PREFIXES + 1)])
        assert error.value.code == "prefix_too_many"

    def test_corrupt_preference_falls_back_safely(self, user):
        prefs.set_pref(user.id, service.PREFIX_PREF_KEY, ["ik", 5, "a b", None])
        assert service.get_prefixes(user.id) == ["ik"]

    def test_preview_for_new_company_form(self, user):
        factories.make_contact(factories.make_company(user), "ik@yenikurum.org")
        rows = service.preview_new_addresses(
            user.id, "https://www.yenikurum.org/hakkimizda", ["ik", "info", "yok"]
        )
        assert rows == [
            {"address": "ik@yenikurum.org", "taken": True},
            {"address": "info@yenikurum.org", "taken": False},
        ]
        assert service.preview_new_addresses(user.id, "", ["ik"]) == []
        with pytest.raises(DomainError):
            service.preview_new_addresses(user.id, "hotmail.com", ["ik"])


class TestTags:
    def test_crud_and_validation(self, user):
        template = factories.make_mail_template(user)
        tag = service.create_tag(user.id, "  Sağlık  kurumları ", "syn-green", template.id)
        assert tag.name == "Sağlık kurumları"
        assert tag.tone == "green"
        with pytest.raises(DomainError) as duplicate:
            service.create_tag(user.id, "SAĞLIK KURUMLARI")
        assert duplicate.value.code == "tag_duplicate"
        with pytest.raises(DomainError) as colour:
            service.create_tag(user.id, "Başka", "#ff0000")
        assert colour.value.code == "tag_color_invalid"
        service.update_tag(user.id, tag.id, "Sağlık", "syn-blue", None)
        assert (tag.name, tag.color, tag.template_id) == ("Sağlık", "syn-blue", None)
        service.delete_tag(user.id, tag.id)
        assert _count(Tag) == 0

    def test_template_must_belong_to_the_user(self, user, other_user):
        foreign = factories.make_mail_template(other_user)
        with pytest.raises(DomainError) as error:
            service.create_tag(user.id, "Etiket", "syn-gray", foreign.id)
        assert error.value.code == "tag_template_missing"

    def test_bulk_tagging_and_counts(self, user, other_user):
        tag = factories.make_tag(user, "öncelikli")
        first, second = factories.make_company(user), factories.make_company(user)
        foreign = factories.make_company(other_user)
        assert service.add_tag_to_companies(user.id, [first.id, second.id, foreign.id], tag.id) == 2
        assert service.add_tag_to_companies(user.id, [first.id], tag.id) == 0
        assert service.tags_with_counts(user.id) == [(tag, 2)]
        assert service.remove_tag_from_companies(user.id, [first.id], tag.id) == 1
        assert foreign.tags == []

    def test_deleting_a_tag_keeps_companies(self, user):
        tag = factories.make_tag(user)
        company = factories.make_company(user)
        service.add_tag_to_companies(user.id, [company.id], tag.id)
        service.delete_tag(user.id, tag.id)
        db.session.refresh(company)
        assert company.tags == []

    def test_tag_decides_the_mail_template(self, user):
        template = factories.make_mail_template(user)
        plain = factories.make_tag(user, "a-şablonsuz")
        linked = factories.make_tag(user, "b-şablonlu", template_id=template.id)
        company = factories.make_company(user)
        assert service.template_id_for_company(user.id, company.id) is None
        service.add_tag_to_companies(user.id, [company.id], plain.id)
        service.add_tag_to_companies(user.id, [company.id], linked.id)
        assert service.template_id_for_company(user.id, company.id) == template.id


class TestNotesAndBrief:
    def test_note_crud(self, user):
        company = factories.make_company(user)
        note = service.create_note(
            user.id, company.id, " Mülakat  süreci ", "İki aşama.", "ornek.example.org/haber"
        )
        assert note.title == "Mülakat süreci"
        assert note.source_url == "https://ornek.example.org/haber"
        service.update_note(user.id, note.id, "Yeni başlık", "", None)
        assert (note.title, note.body, note.source_url) == ("Yeni başlık", "", None)
        assert service.delete_note(user.id, note.id) == company.id
        assert _count(CompanyNote) == 0

    def test_note_validation(self, user):
        company = factories.make_company(user)
        with pytest.raises(DomainError):
            service.create_note(user.id, company.id, "   ")
        with pytest.raises(DomainError):
            service.create_note(user.id, company.id, "Başlık", "", "javascript:alert(1)")

    def test_company_brief_for_other_modules(self, user):
        company = factories.make_company(
            user,
            "Örnek Enerji",
            domain="ornekenerji.com",
            website="https://ornekenerji.com",
            city="Ankara",
            description="Elektrik dağıtımı.",
            tech_stack=["SCADA", "SAP"],
            notes="özel not",
        )
        factories.make_company_note(company, title="Vardiya düzeni")
        brief = service.company_brief(user.id, company.id)
        assert brief == {
            "name": "Örnek Enerji",
            "domain": "ornekenerji.com",
            "website": "https://ornekenerji.com",
            "city": "Ankara",
            "description": "Elektrik dağıtımı.",
            "tech_stack": ["SCADA", "SAP"],
            "notes": ["Vardiya düzeni"],
        }

    def test_row_info_and_counts(self, user, frozen_time):
        company = factories.make_company(user, "Örnek Yayınevi")
        quiet = factories.make_company(user)
        contact = factories.make_contact(company)
        factories.make_contact(company, verify_status=VerifyStatus.INVALID)
        factories.make_outreach_message(user, contact.email, company_id=company.id, sent_at=frozen_time.now)
        factories.make_outreach_message(
            user, contact.email, company_id=company.id, sent_at=frozen_time.now, replied_at=frozen_time.now
        )
        factories.make_application(user, company_id=company.id)
        factories.make_job(None, company_name="Örnek Yayınevi A.Ş.")
        info = service.row_info(user.id, [company.id, quiet.id])
        assert info[company.id] == service.RowInfo(contacts=2, invalid=1, sent=2, replied=True)
        assert info[quiet.id] == service.RowInfo()
        counts = service.company_counts(user.id, company)
        assert (counts.contacts, counts.messages, counts.replies, counts.applications, counts.jobs) == (
            2,
            2,
            1,
            1,
            1,
        )
        assert service.has_replied(user.id, company.id) is True
        assert [job.title for job in service.open_jobs_for(user.id, company)] == [factories.DEFAULT_JOB_TITLE]

    def test_search_is_scoped(self, user, other_user):
        mine = factories.make_company(user, "Örnek Şeker Fabrikası", domain="orneksekerfabrikasi.com")
        factories.make_company(other_user, "Örnek Şeker Dağıtım")
        factories.make_contact(mine, "satinalma@orneksekerfabrikasi.com")
        assert [c.id for c in service.search_companies(user.id, "ŞEKER", 10)] == [mine.id]
        assert [c.email for c in service.search_contacts(user.id, "satinalma", 10)] == [
            "satinalma@orneksekerfabrikasi.com"
        ]
        assert service.search_contacts(other_user.id, "satinalma", 10) == []

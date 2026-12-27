"""Yinelenen şirketleri bulma ve birleştirme."""

from __future__ import annotations

import pytest
from sqlalchemy import func, select
from werkzeug.exceptions import NotFound

from app.core.errors import DomainError
from app.extensions import db
from app.models import Application, Company, CompanyNote, Contact, JobPosting, OutreachMessage, Reminder
from app.modules.companies import merge, service
from tests import factories


def _count(model) -> int:
    return db.session.scalar(select(func.count()).select_from(model))


class TestDuplicateGroups:
    def test_groups_by_domain_then_by_name(self, user, other_user):
        a = factories.make_company(user, "Örnek Sigorta", domain="orneksigorta.com.tr")
        b = factories.make_company(user, "Örnek Sigorta A.Ş.", domain="orneksigorta.com.tr")
        c = factories.make_company(user, "Atlas", domain="atlas-insaat.com")
        d = factories.make_company(user, "ATLAS", domain="atlas-egitim.org")
        factories.make_company(user, "Tek Kurum", domain="tek-kurum.com")
        factories.make_company(other_user, "Atlas", domain="atlas-insaat.com")

        groups = merge.duplicate_groups(user.id)
        assert [(g.reason, g.key, g.ids) for g in groups] == [
            ("domain", "orneksigorta.com.tr", [a.id, b.id]),
            ("name", c.name_norm, [c.id, d.id]),
        ]
        assert merge.duplicate_count(user.id) == 2
        assert merge.duplicate_groups(other_user.id) == []

    def test_name_group_already_covered_by_domain_is_not_repeated(self, user):
        factories.make_company(user, "Örnek Okul", domain="ornekokul.k12.tr")
        factories.make_company(user, "Örnek Okul", domain="ornekokul.k12.tr")
        assert [g.reason for g in merge.duplicate_groups(user.id)] == ["domain"]

    def test_companies_without_name_or_domain_are_never_grouped(self, user):
        # Eski BUG-20: adı olmayan kayıtlar tek kovada toplanıyordu.
        factories.make_company(user, "ayse@gmail.com", name_norm="", domain=None)
        factories.make_company(user, "mehmet@gmail.com", name_norm="", domain=None)
        assert merge.duplicate_groups(user.id) == []


class TestMerge:
    @pytest.fixture
    def pair(self, user):
        tag_a, tag_b = factories.make_tag(user, "finans"), factories.make_tag(user, "öncelikli")
        target = factories.make_company(
            user, "Örnek Banka", domain="ornekbanka.com.tr", city="İstanbul", notes="Hedef notu", priority=1
        )
        target.tags.append(tag_a)
        source = factories.make_company(
            user,
            "Örnek Banka A.Ş.",
            domain=None,
            city="Ankara",
            website="https://ornekbanka.com.tr",
            careers_url="https://ornekbanka.com.tr/kariyer",
            tech_stack=["Bordro sistemi"],
            notes="Kaynak notu",
            priority=4,
        )
        source.tags.extend([tag_a, tag_b])
        db.session.commit()
        return target, source

    def test_everything_moves_to_the_target(self, user, pair):
        target, source = pair
        kept = factories.make_contact(target, "ik@ornekbanka.com.tr")
        moved = factories.make_contact(source, "kariyer@ornekbanka.com.tr")
        note = factories.make_company_note(source, title="Kaynak araştırması")
        message = factories.make_outreach_message(
            user, moved.email, company_id=source.id, contact_id=moved.id
        )
        application = factories.make_application(user, "Şube müdür yardımcısı", company_id=source.id)
        reminder = factories.make_reminder(user, company_id=source.id)
        job = factories.make_job(None, "Gişe yetkilisi", company_id=source.id)
        source_id = source.id

        result = merge.merge_companies(user.id, target.id, [target.id, source_id])

        assert (result.merged, result.contacts_moved) == (1, 1)
        assert db.session.get(Company, source_id) is None
        target = db.session.get(Company, target.id)
        assert sorted(c.email for c in target.contacts) == [kept.email, moved.email]
        assert db.session.get(CompanyNote, note.id).company_id == target.id
        assert db.session.get(OutreachMessage, message.id).company_id == target.id
        assert db.session.get(OutreachMessage, message.id).contact_id == moved.id
        assert db.session.get(Application, application.id).company_id == target.id
        assert db.session.get(Reminder, reminder.id).company_id == target.id
        assert db.session.get(JobPosting, job.id).company_id == target.id

    def test_target_values_win_and_blanks_are_filled(self, user, pair):
        target, source = pair
        merge.merge_companies(user.id, target.id, [source.id])
        target = db.session.get(Company, target.id)
        assert (target.name, target.domain, target.city) == ("Örnek Banka", "ornekbanka.com.tr", "İstanbul")
        assert target.website == "https://ornekbanka.com.tr"
        assert target.careers_url == "https://ornekbanka.com.tr/kariyer"
        assert target.tech_stack == ["Bordro sistemi"]
        assert target.notes == "Hedef notu\n\nKaynak notu"
        assert target.priority == 4
        assert sorted(tag.name for tag in target.tags) == ["finans", "öncelikli"]
        assert service.find_company(user.id, "Örnek Banka A.Ş.").id == target.id

    def test_needs_at_least_two_companies(self, user, pair):
        target, _ = pair
        with pytest.raises(DomainError) as error:
            merge.merge_companies(user.id, target.id, [target.id])
        assert error.value.code == "merge_too_few"
        assert _count(Company) == 2

    def test_too_many_at_once(self, user, pair, monkeypatch):
        target, source = pair
        monkeypatch.setattr(merge, "MAX_MERGE", 1)
        with pytest.raises(DomainError) as error:
            merge.merge_companies(user.id, target.id, [source.id])
        assert error.value.code == "merge_too_many"

    def test_foreign_companies_are_never_touched(self, user, other_user, pair):
        target, source = pair
        foreign = factories.make_company(other_user, "Örnek Banka", domain="ornekbanka.com.tr")
        foreign_contact = factories.make_contact(foreign, "ik@ornekbanka.com.tr")

        with pytest.raises(NotFound):
            merge.merge_companies(user.id, foreign.id, [source.id])
        with pytest.raises(DomainError):
            merge.merge_companies(user.id, target.id, [foreign.id])
        merge.merge_companies(user.id, target.id, [source.id, foreign.id])

        assert db.session.get(Company, foreign.id) is not None
        assert db.session.get(Contact, foreign_contact.id).company_id == foreign.id
        assert merge.merge_candidates(user.id, [target.id, foreign.id]) == [
            db.session.get(Company, target.id)
        ]
        assert _count(Company) == 2

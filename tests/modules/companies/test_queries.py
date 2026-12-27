"""Şirket listesi: süzgeç sözdizimi, görsel süzgeçler ve sıralama."""

from __future__ import annotations

import pytest

from app.core.enums import VerifyStatus
from app.extensions import db
from app.modules.companies import queries, service
from app.modules.companies.queries import Condition
from tests import factories


def names(user, **args) -> list[str]:
    params = queries.parse_params(args)
    return [company.name for company in db.session.scalars(queries.list_query(user.id, params))]


@pytest.fixture
def directory(user, other_user, frozen_time):
    """Dört şirketlik küçük bir dizin + başka kullanıcının bir kaydı."""
    bank = factories.make_company(
        user, "Akdeniz Bankası", domain="akdenizbank.com.tr", city="İstanbul", priority=4
    )
    clinic = factories.make_company(user, "Çınar Kliniği", domain="cinarklinik.com", city="İzmir", priority=1)
    school = factories.make_company(
        user, "Işık Koleji", domain=None, city=None, is_enabled=False, ats_type="greenhouse"
    )
    port = factories.make_company(user, "Şahin Liman İşletmesi", domain="sahinliman.com", city="istanbul")
    factories.make_company(other_user, "Akdeniz Bankası", domain="akdenizbank.com.tr", city="İstanbul")

    finance = factories.make_tag(user, "banka")
    health = factories.make_tag(user, "sağlık")
    service.add_tag_to_companies(user.id, [bank.id], finance.id)
    service.add_tag_to_companies(user.id, [clinic.id], health.id)

    teller = factories.make_contact(bank, "ik@akdenizbank.com.tr", verify_status=VerifyStatus.VALID)
    factories.make_contact(clinic, "bilgi@cinarklinik.com", verify_status=VerifyStatus.INVALID)
    factories.make_outreach_message(
        user, teller.email, company_id=bank.id, sent_at=frozen_time.now, replied_at=frozen_time.now
    )
    return {"bank": bank, "clinic": clinic, "school": school, "port": port, "finance": finance}


class TestParser:
    def test_tokens_become_conditions(self):
        conditions, invalid = queries.parse_query('etiket:banka şehir:"yeni şehir" yanıt:var -holding liman')
        assert conditions == [
            Condition("tag", "banka"),
            Condition("city", "yeni şehir"),
            Condition("replied", "var"),
            Condition("text", "holding", negate=True),
            Condition("text", "liman"),
        ]
        assert invalid == []

    def test_keys_are_case_and_accent_insensitive(self):
        conditions, _ = queries.parse_query("ŞEHİR:izmir Oncelik:>=3 KİŞİ:yok dogrulama:geçersiz")
        assert [c.key for c in conditions] == ["city", "priority", "contacts", "verify"]

    def test_invalid_values_are_reported_not_applied(self):
        conditions, invalid = queries.parse_query("yanıt:belki öncelik:çok durum:aktif")
        assert conditions == [Condition("enabled", "aktif")]
        assert invalid == ["yanıt:belki", "öncelik:çok"]

    def test_unknown_key_is_plain_text(self):
        conditions, invalid = queries.parse_query("https://ornek.example.org")
        assert conditions == [Condition("text", "https://ornek.example.org")]
        assert invalid == []

    def test_token_round_trips_to_chip_text(self):
        assert Condition("city", "yeni şehir").token == 'şehir:"yeni şehir"'
        assert Condition("text", "holding", negate=True).token == "-holding"

    def test_empty_and_noise(self):
        assert queries.parse_query(None) == ([], [])
        assert queries.parse_query("  -  ") == ([], [])

    def test_params_defaults_and_bad_sort(self):
        params = queries.parse_params({"sort": "drop table", "dir": "sideways", "tag": "abc"})
        assert (params.sort, params.direction, params.conditions) == ("name", "asc", [])
        assert not params.is_filtered

    def test_next_direction_toggles_current_column(self):
        params = queries.parse_params({"sort": "priority"})
        assert params.direction == "desc"
        assert queries.next_direction(params, "priority") == "asc"
        assert queries.next_direction(params, "name") == "asc"


class TestFilters:
    def test_unfiltered_list_is_scoped_and_sorted_by_name(self, user, directory):
        assert names(user) == ["Akdeniz Bankası", "Çınar Kliniği", "Işık Koleji", "Şahin Liman İşletmesi"]

    def test_text_matches_name_domain_and_address(self, user, directory):
        assert names(user, q="ÇINAR") == ["Çınar Kliniği"]
        assert names(user, q="sahinliman") == ["Şahin Liman İşletmesi"]
        assert names(user, q="bilgi@cinar") == ["Çınar Kliniği"]

    def test_negated_text_keeps_rows_without_domain(self, user, directory):
        assert names(user, q="-akdeniz") == ["Çınar Kliniği", "Işık Koleji", "Şahin Liman İşletmesi"]

    def test_tag_by_name_and_by_select(self, user, directory):
        assert names(user, q="etiket:BANKA") == ["Akdeniz Bankası"]
        assert names(user, q="etiket:banka,sağlık") == ["Akdeniz Bankası", "Çınar Kliniği"]
        assert names(user, q="etiket:sag") == ["Çınar Kliniği"]
        assert names(user, q="etiket:yok-böyle-etiket") == []
        assert names(user, tag=str(directory["finance"].id)) == ["Akdeniz Bankası"]
        assert names(user, q="-etiket:banka") == ["Çınar Kliniği", "Işık Koleji", "Şahin Liman İşletmesi"]

    def test_city_is_matched_with_turkish_folding(self, user, directory):
        assert names(user, q="şehir:ISTANBUL") == ["Akdeniz Bankası", "Şahin Liman İşletmesi"]
        assert names(user, city="İzmir") == ["Çınar Kliniği"]
        assert names(user, q="-şehir:istanbul") == ["Çınar Kliniği", "Işık Koleji"]

    def test_enabled_priority_and_ats(self, user, directory):
        assert names(user, q="durum:pasif") == ["Işık Koleji"]
        assert names(user, enabled="aktif") == ["Akdeniz Bankası", "Çınar Kliniği", "Şahin Liman İşletmesi"]
        assert names(user, q="öncelik:>=1") == ["Akdeniz Bankası", "Çınar Kliniği"]
        assert names(user, q="öncelik:1") == ["Çınar Kliniği"]
        assert names(user, priority="2") == ["Akdeniz Bankası"]
        assert names(user, q="ats:greenhouse") == ["Işık Koleji"]
        assert names(user, q="ats:var") == ["Işık Koleji"]
        assert len(names(user, q="ats:yok")) == 3
        assert len(names(user, q="-ats:greenhouse")) == 3

    def test_contacts_verify_and_replied(self, user, directory):
        assert names(user, q="kişi:yok") == ["Işık Koleji", "Şahin Liman İşletmesi"]
        assert names(user, contacts="var") == ["Akdeniz Bankası", "Çınar Kliniği"]
        assert names(user, q="doğrulama:geçersiz") == ["Çınar Kliniği"]
        assert names(user, verify="valid") == ["Akdeniz Bankası"]
        assert names(user, q="yanıt:var") == ["Akdeniz Bankası"]
        assert len(names(user, replied="yok")) == 3

    def test_conditions_combine_with_and(self, user, directory):
        assert names(user, q="şehir:istanbul kişi:var") == ["Akdeniz Bankası"]
        assert names(user, q="şehir:istanbul", contacts="yok") == ["Şahin Liman İşletmesi"]

    def test_sorting(self, user, directory):
        assert names(user, sort="priority")[:2] == ["Akdeniz Bankası", "Çınar Kliniği"]
        assert names(user, sort="name", dir="desc")[0] == "Şahin Liman İşletmesi"
        assert names(user, sort="contacts")[:2] == ["Akdeniz Bankası", "Çınar Kliniği"]
        assert names(user, sort="contacts", dir="asc")[:2] == ["Işık Koleji", "Şahin Liman İşletmesi"]

    def test_other_users_tag_id_matches_nothing_of_theirs(self, user, other_user, directory):
        foreign_tag = factories.make_tag(other_user, "banka")
        foreign = db.session.scalars(queries.list_query(other_user.id, queries.parse_params({}))).one()
        service.add_tag_to_companies(other_user.id, [foreign.id], foreign_tag.id)
        assert names(user, tag=str(foreign_tag.id)) == []

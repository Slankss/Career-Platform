"""Başvuru listesi: süzgeç sözdizimi, sorgu, pano sütunları, CSV ve kayıtlı süzgeçler."""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from app.core.enums import ApplicationChannel, ApplicationStage
from app.core.errors import DomainError
from app.core.timeutil import utcnow
from app.extensions import db
from app.modules.applications import listing, service
from app.modules.applications.listing import Filters, parse_filters
from tests import factories

S = ApplicationStage
C = ApplicationChannel


def titles(user_id: int, filters: Filters, tz: str | None = None) -> list[str]:
    return [a.title for a in db.session.scalars(listing.list_query(user_id, filters, tz))]


class TestParseFilters:
    def test_empty(self):
        filters = parse_filters(None)
        assert filters == Filters()
        assert not filters.is_active

    def test_full_syntax(self):
        filters = parse_filters(
            'aşama:mülakat,teklif kanal:ilan şirket:"Kuzey Sigorta" sonra:2026-01-01 önce:31.03.2026 '
            "arşiv:hepsi adım:var -staj Uzman İSTANBUL"
        )
        assert filters.stages == (S.INTERVIEW, S.OFFER)
        assert filters.channels == (C.JOB_POSTING,)
        assert filters.companies == ("kuzey sigorta",)
        assert (filters.date_from, filters.date_to) == (date(2026, 1, 1), date(2026, 3, 31))
        assert (filters.archived, filters.next_action) == ("all", "yes")
        assert filters.exclude == ("staj",)
        assert filters.terms == ("uzman", "istanbul")
        assert filters.problems == ()
        assert filters.is_active

    @pytest.mark.parametrize(
        ("query", "stage"),
        [
            ("asama:mulakat", S.INTERVIEW),
            ("AŞAMA:Yanıt-yok", S.NO_RESPONSE),
            ("durum:no_response", S.NO_RESPONSE),
            ("stage:interview", S.INTERVIEW),
            ("aşama:ön", S.SCREENING),
            ("aşama:red", S.REJECTED),
        ],
    )
    def test_stage_spellings(self, query, stage):
        assert parse_filters(query).stages == (stage,)

    def test_ambiguous_or_unknown_values_are_reported(self):
        # "k" hem "Kaydedildi" hem "Kabul" ile başlar: tahmin edilmez.
        filters = parse_filters("aşama:k kanal:faks sonra:dün arşiv:belki adım:olabilir şirket:")
        assert filters.stages == ()
        assert set(filters.problems) == {
            "aşama:k",
            "kanal:faks",
            "sonra:dün",
            "arşiv:belki",
            "adım:olabilir",
            "şirket:",
        }
        assert not filters.is_active

    def test_unknown_key_is_a_plain_word(self):
        filters = parse_filters("maaş:yüksek saat:9")
        assert filters.terms == ("maas:yuksek", "saat:9")
        assert filters.problems == ()

    def test_unbalanced_quote_does_not_fail(self):
        # Kapanmamış tırnak hata vermez; sözcükler düz arama terimi olur, boş anahtar bildirilir.
        filters = parse_filters('şirket:"kuzey uzman')
        assert filters.terms == ("kuzey", "uzman")
        assert filters.problems == ("şirket:",)
        assert parse_filters("İK'yı ara").terms == ("ik", "yi", "ara")

    def test_form_parameters_are_merged(self):
        filters = parse_filters(
            "uzman",
            {
                "stage": "applied",
                "channel": "referral",
                "company_id": "7",
                "date_from": "2026-02-01",
                "archived": "only",
                "next_action": "no",
                "sort": "title",
            },
        )
        assert filters.terms == ("uzman",)
        assert filters.stages == (S.APPLIED,)
        assert filters.channels == (C.REFERRAL,)
        assert filters.company_id == 7
        assert filters.date_from == date(2026, 2, 1)
        assert (filters.archived, filters.next_action, filters.sort) == ("only", "no", "title")

    def test_company_form_parameter_matches_like_the_syntax(self):
        filters = parse_filters('şirket:"Kuzey Sigorta"', {"company": " Şehir HASTANESİ "})
        assert filters.companies == ("kuzey sigorta", "sehir hastanesi")
        assert filters.is_active
        assert "company" in listing.FILTER_PARAMS
        assert listing.clean_filter_query("company=Kuzey&x=1") == "company=Kuzey"

    def test_bad_form_parameters_fall_back(self):
        filters = parse_filters(None, {"company_id": "1 OR 1=1", "sort": "drop", "stage": "x"})
        assert filters.company_id is None
        assert filters.sort == "recent"
        assert filters.problems == ("stage:x",)


class TestListQuery:
    @pytest.fixture
    def data(self, user, other_user, frozen_time):
        company = factories.make_company(user, "Kuzey Sigorta")
        now = frozen_time.now
        rows = {
            "hasar": factories.make_application(
                user,
                "Hasar uzmanı",
                company_id=company.id,
                stage=S.APPLIED,
                channel=C.JOB_POSTING,
                applied_at=now - timedelta(days=10),
                stage_changed_at=now - timedelta(days=10),
            ),
            "staj": factories.make_application(
                user,
                "Staj programı",
                company_name="Çınar Koleji",
                stage=S.SAVED,
                stage_changed_at=now - timedelta(days=3),
                next_action="Belgeleri hazırla",
                next_action_at=now + timedelta(days=1),
            ),
            "isg": factories.make_application(
                user,
                "İş güvenliği uzmanı",
                company_name="Işık Yapı",
                stage=S.INTERVIEW,
                channel=C.REFERRAL,
                applied_at=now - timedelta(days=40),
                stage_changed_at=now - timedelta(days=1),
            ),
            "eski": factories.make_application(
                user,
                "Arşivlenmiş uzman",
                stage=S.REJECTED,
                archived_at=now,
                stage_changed_at=now - timedelta(days=60),
            ),
        }
        factories.make_application(other_user, "Yabancı uzman", company_name="Kuzey Sigorta", stage=S.APPLIED)
        return rows

    def test_default_hides_archived_and_foreign(self, user, data):
        assert titles(user.id, Filters()) == ["İş güvenliği uzmanı", "Staj programı", "Hasar uzmanı"]

    def test_terms_match_title_or_company_turkish_insensitive(self, user, data):
        assert titles(user.id, parse_filters("UZMANI")) == ["İş güvenliği uzmanı", "Hasar uzmanı"]
        assert titles(user.id, parse_filters("isik")) == ["İş güvenliği uzmanı"]
        assert titles(user.id, parse_filters("KUZEY")) == ["Hasar uzmanı"]
        assert titles(user.id, parse_filters("uzmanı -hasar")) == ["İş güvenliği uzmanı"]
        assert titles(user.id, parse_filters("100%")) == []

    def test_company_stage_channel(self, user, data):
        assert titles(user.id, parse_filters("şirket:çınar")) == ["Staj programı"]
        assert titles(user.id, parse_filters("şirket:sigorta")) == ["Hasar uzmanı"]
        assert titles(user.id, parse_filters("aşama:başvuruldu,mülakat")) == [
            "İş güvenliği uzmanı",
            "Hasar uzmanı",
        ]
        assert titles(user.id, parse_filters("kanal:tavsiye")) == ["İş güvenliği uzmanı"]
        company_id = data["hasar"].company_id
        assert titles(user.id, parse_filters(None, {"company_id": str(company_id)})) == ["Hasar uzmanı"]

    def test_archived_modes(self, user, data):
        assert titles(user.id, parse_filters("arşiv:evet")) == ["Arşivlenmiş uzman"]
        assert len(titles(user.id, parse_filters("arşiv:hepsi"))) == 4

    def test_next_action(self, user, data):
        assert titles(user.id, parse_filters("adım:var")) == ["Staj programı"]
        assert titles(user.id, parse_filters("adım:yok")) == ["İş güvenliği uzmanı", "Hasar uzmanı"]

    def test_date_range_uses_applied_date_then_created_date(self, user, data, frozen_time):
        today = frozen_time.now.date()
        since = (today - timedelta(days=15)).isoformat()
        # "Staj programı" için başvuru tarihi yok: kayıt tarihi (bugün) aralıktadır.
        assert titles(user.id, parse_filters(f"sonra:{since}")) == ["Staj programı", "Hasar uzmanı"]
        until = (today - timedelta(days=30)).isoformat()
        assert titles(user.id, parse_filters(f"önce:{until}")) == ["İş güvenliği uzmanı"]
        exact = (today - timedelta(days=10)).isoformat()
        assert titles(user.id, parse_filters(f"sonra:{exact} önce:{exact}"), "Europe/Istanbul") == [
            "Hasar uzmanı"
        ]

    def test_sorting(self, user, data):
        assert titles(user.id, parse_filters(None, {"sort": "oldest"}))[0] == "Hasar uzmanı"
        assert titles(user.id, parse_filters(None, {"sort": "title"})) == [
            "Hasar uzmanı",
            "İş güvenliği uzmanı",
            "Staj programı",
        ]
        assert titles(user.id, parse_filters(None, {"sort": "applied"}))[:2] == [
            "Hasar uzmanı",
            "İş güvenliği uzmanı",
        ]
        assert titles(user.id, parse_filters(None, {"sort": "action"}))[0] == "Staj programı"


class TestBoard:
    def test_columns_cover_every_stage_with_totals(self, user, other_user):
        factories.make_application(user, "A", stage=S.APPLIED)
        factories.make_application(user, "B", stage=S.APPLIED)
        factories.make_application(user, "C", stage=S.REJECTED)
        factories.make_application(user, "Arşiv", stage=S.APPLIED, archived_at=utcnow())
        factories.make_application(other_user, "Yabancı", stage=S.APPLIED)
        columns = listing.board(user.id, Filters())
        assert [column.stage for column in columns] == list(listing.BOARD_STAGES)
        assert len(columns) == len(S)
        by_stage = {column.stage: column for column in columns}
        assert by_stage[S.APPLIED].total == 2
        assert {a.title for a in by_stage[S.APPLIED].applications} == {"A", "B"}
        assert by_stage[S.REJECTED].total == 1
        assert by_stage[S.SAVED].total == 0
        assert by_stage[S.APPLIED].label == "Başvuruldu"

    def test_archived_filter_never_brings_archived_cards_to_the_board(self, user):
        factories.make_application(user, "Arşiv", stage=S.APPLIED, archived_at=utcnow())
        columns = listing.board(user.id, parse_filters("arşiv:hepsi"))
        assert sum(column.total for column in columns) == 0

    def test_column_limit_and_recent_first(self, user, frozen_time):
        for number in range(5):
            factories.make_application(
                user,
                f"Kart {number}",
                stage=S.SAVED,
                stage_changed_at=frozen_time.now - timedelta(hours=number),
            )
        column = listing.board(user.id, Filters(), limit=3)[0]
        assert [a.title for a in column.applications] == ["Kart 0", "Kart 1", "Kart 2"]
        assert (column.total, column.hidden_count) == (5, 2)

    def test_board_respects_search(self, user):
        factories.make_application(user, "Diyetisyen", stage=S.SAVED)
        factories.make_application(user, "Eczacı", stage=S.SAVED)
        column = listing.board(user.id, parse_filters("eczacı"))[0]
        assert [a.title for a in column.applications] == ["Eczacı"]


class TestCsv:
    def test_rows_and_header(self, user, frozen_time):
        service.create_application(
            user.id,
            title="Mali müşavir",
            company_name="Defne Danışmanlık",
            stage="applied",
            channel="referral",
            salary_note="Net 70.000",
            referrer="Ali Bey",
            source_url="https://ilan.example/9",
            notes="İki satır\nnot",
        )
        text = listing.export_csv(user.id, Filters(), "Europe/Istanbul").decode("utf-8-sig")
        lines = text.split("\r\n")
        assert lines[0] == ";".join(listing.CSV_HEADERS)
        assert "Mali müşavir;Defne Danışmanlık;Başvuruldu;Tavsiye;15.01.2026;" in text
        assert '"İki satır\nnot"' in text
        assert text.endswith("Hayır\r\n")

    @pytest.mark.parametrize("payload", ["=1+1", "+90 555", "-5", "@komut", "\tsekme"])
    def test_formula_cells_are_neutralised(self, user, payload):
        factories.make_application(user, payload)
        text = listing.export_csv(user.id, Filters()).decode("utf-8-sig")
        assert f"'{payload}" in text

    def test_empty_export_has_only_header(self, user):
        text = listing.export_csv(user.id, Filters()).decode("utf-8-sig")
        assert text.strip().split("\r\n") == [";".join(listing.CSV_HEADERS)]


class TestSavedFilters:
    def test_clean_query_keeps_known_parameters_only(self):
        assert (
            listing.clean_filter_query("?q=uzman&stage=applied&page=4&x=1&channel=")
            == "q=uzman&stage=applied"
        )
        assert listing.clean_filter_query(None) == ""

    def test_save_replace_and_delete(self, user):
        listing.save_filter(user.id, "Bekleyenler", "stage=applied")
        listing.save_filter(user.id, "Tavsiyeler", "channel=referral")
        listing.save_filter(user.id, "BEKLEYENLER", "stage=applied&sort=oldest")
        assert listing.saved_filters(user.id) == [
            {"name": "Tavsiyeler", "query": "channel=referral"},
            {"name": "BEKLEYENLER", "query": "stage=applied&sort=oldest"},
        ]
        listing.delete_filter(user.id, 0)
        assert [item["name"] for item in listing.saved_filters(user.id)] == ["BEKLEYENLER"]
        with pytest.raises(DomainError) as error:
            listing.delete_filter(user.id, 5)
        assert error.value.status_code == 404

    def test_validation_and_limit(self, user):
        with pytest.raises(DomainError):
            listing.save_filter(user.id, "  ", "stage=applied")
        with pytest.raises(DomainError):
            listing.save_filter(user.id, "Boş", "page=2")
        for number in range(listing.SAVED_FILTERS_MAX):
            listing.save_filter(user.id, f"Süzgeç {number}", "stage=applied")
        with pytest.raises(DomainError) as error:
            listing.save_filter(user.id, "Fazla", "stage=applied")
        assert error.value.code == "filter_limit"

    def test_corrupt_preference_is_ignored(self, user):
        from app.core import prefs

        prefs.set_pref(
            user.id, listing.SAVED_FILTERS_KEY, [{"name": "Eksik"}, "bozuk", {"name": "Tam", "query": "q=a"}]
        )
        assert listing.saved_filters(user.id) == [{"name": "Tam", "query": "q=a"}]
        prefs.set_pref(user.id, listing.SAVED_FILTERS_KEY, "bozuk")
        assert listing.saved_filters(user.id) == []

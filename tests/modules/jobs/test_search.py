"""`jobs.search`: süzgeç sözdizimi, SQL süzgeçleri, görünürlük, kopya gizleme ve açıklama dizini."""

from __future__ import annotations

from datetime import timedelta

import pytest

from app.core.enums import JobStatus, SavedJobState, Seniority, TrEligible, WorkplaceType
from app.core.timeutil import utcnow
from app.extensions import db
from app.modules.jobs import search
from tests import factories


def _titles(user, query: str = "", **args) -> list[str]:
    params = search.parse_params({"q": query, **args})
    stmt = search.newest_first(search.browse_query(user.id, params))
    return [job.title for job in db.session.scalars(stmt)]


class TestParse:
    def test_tokens_become_conditions(self):
        conditions, invalid = search.parse_query(
            'konum:istanbul uzaktan:evet beceri:siem -stajyer "iç denetim"'
        )
        assert invalid == []
        assert [(c.key, c.value, c.negate) for c in conditions] == [
            ("location", "istanbul", False),
            ("remote", "evet", False),
            ("skill", "siem", False),
            ("text", "stajyer", True),
            ("text", "iç denetim", False),
        ]

    def test_turkish_and_english_words_map_to_enums(self):
        conditions, _ = search.parse_query("kıdem:kıdemli çalışma:hibrit tür:staj seviye:senior")
        assert [c.value for c in conditions] == ["senior", "hybrid", "internship", "senior"]

    def test_invalid_values_are_reported_not_applied(self):
        conditions, invalid = search.parse_query("kıdem:uzaylı son:abc tr:belki")
        assert conditions == []
        assert invalid == ["kıdem:uzaylı", "son:abc", "tr:belki"]

    def test_unknown_key_is_plain_text(self):
        conditions, _ = search.parse_query("https://ornek.com/ilan")
        assert [(c.key, c.value) for c in conditions] == [("text", "https://ornek.com/ilan")]

    def test_dropdown_values_join_the_same_conditions(self):
        params = search.parse_params(
            {"q": "uzman", "workplace": "remote", "tr": "1", "days": "7", "sort": "x"}
        )
        assert {(c.key, c.value) for c in params.conditions} == {
            ("text", "uzman"),
            ("workplace", "remote"),
            ("tr", "evet"),
            ("days", "7"),
        }
        assert params.sort == "date"
        assert params.args() == {"q": "uzman", "workplace": "remote", "tr": "1", "days": "7"}

    def test_condition_token_round_trips(self):
        conditions, _ = search.parse_query('-şirket:"örnek banka"')
        assert conditions[0].token == '-şirket:"örnek banka"'

    @pytest.mark.parametrize(
        ("term", "expected"),
        [("güvenliği", '"guvenligi"*'), ("iç denetim", '"ic denetim"'), ("a", None), ('")(*', None)],
    )
    def test_fts_expression_is_quoted(self, term, expected):
        assert search.fts_expression(term) == expected


class TestBrowse:
    def test_shows_shared_own_and_published_only(self, user, other_user):
        factories.make_job(title="Ortak ilan")
        factories.make_job(user, "Benim ilanım")
        factories.make_job(other_user, "Başkasının özel ilanı")
        factories.publish(factories.make_job(other_user, "Başkasının yayınladığı"))
        assert sorted(_titles(user)) == ["Başkasının yayınladığı", "Benim ilanım", "Ortak ilan"]

    def test_hidden_and_closed_are_left_out(self, user, other_user):
        hidden = factories.make_job(title="Gizlenen")
        factories.make_saved_job(user, hidden, state=SavedJobState.HIDDEN)
        factories.make_job(title="Kapanan", status=JobStatus.CLOSED)
        factories.make_job(title="Açık")
        assert _titles(user) == ["Açık"]
        assert sorted(_titles(other_user)) == ["Açık", "Gizlenen"]
        assert sorted(_titles(user, "durum:hepsi")) == ["Açık", "Kapanan"]

    def test_duplicate_group_shows_first_posting(self, user):
        factories.make_job(title="Asıl", dedupe_hash="h1")
        factories.make_job(title="Kopya", dedupe_hash="h1", source="diger")
        factories.make_job(user, "Özel kopya", dedupe_hash="h1")
        assert sorted(_titles(user)) == ["Asıl", "Özel kopya"]

    def test_text_search_is_turkish_insensitive(self, user):
        factories.make_job(title="İç Denetim Uzmanı", company_name="Işık Holding")
        factories.make_job(title="Hemşire")
        assert _titles(user, "ic denetim") == ["İç Denetim Uzmanı"]
        assert _titles(user, "ISIK") == ["İç Denetim Uzmanı"]
        assert _titles(user, "-denetim") == ["Hemşire"]

    def test_description_search_uses_folded_index(self, user):
        factories.make_job(title="Uzman", description_text="Şişli ofisinde ışık ölçümü ve güvenliği.")
        factories.make_job(title="Diğer", description_text="Depo yönetimi.")
        assert search.fts_ready() is True
        assert _titles(user, "isik") == ["Uzman"]
        assert _titles(user, "güvenli") == ["Uzman"]
        assert _titles(user, '"depo yonetimi"') == ["Diğer"]

    def test_index_follows_later_inserts_updates_and_deletes(self, user):
        assert _titles(user, "bordro") == []
        job = factories.make_job(title="Yeni", description_text="Bordro hazırlama.")
        assert _titles(user, "bordro") == ["Yeni"]
        job.description_text = "Stok sayımı."
        db.session.commit()
        assert _titles(user, "bordro") == []
        assert _titles(user, "stok") == ["Yeni"]
        db.session.delete(job)
        db.session.commit()
        assert _titles(user, "stok") == []

    def test_description_search_falls_back_to_like(self, user, app):
        factories.make_job(title="Uzman", description_text="Bordro hazırlama.")
        app.extensions["jobs_fts"] = {"ready": False}
        assert _titles(user, "bordro") == ["Uzman"]

    def test_field_filters(self, user):
        factories.make_job(
            title="Uzaktan Analist",
            location_raw="İstanbul, Türkiye",
            city="İstanbul",
            country="TR",
            workplace_type=WorkplaceType.REMOTE,
            tr_eligible=TrEligible.YES,
            seniority=Seniority.SENIOR,
            salary_min=90000,
            skills=["SIEM", "Splunk"],
            source="kaynak_a",
        )
        factories.make_job(title="Ofis Uzmanı", location_raw="Ankara", city="Ankara", country="TR", skills=[])
        assert _titles(user, "konum:istanbul") == ["Uzaktan Analist"]
        assert _titles(user, "konum:ISTANBUL uzaktan:evet tr:evet") == ["Uzaktan Analist"]
        assert _titles(user, "uzaktan:hayır") == ["Ofis Uzmanı"]
        assert _titles(user, "kıdem:kıdemli maaş:var") == ["Uzaktan Analist"]
        assert _titles(user, "beceri:siem") == ["Uzaktan Analist"]
        assert _titles(user, "-beceri:siem") == ["Ofis Uzmanı"]
        assert _titles(user, "kaynak:kaynak_a") == ["Uzaktan Analist"]
        assert _titles(user, "ülke:tr unvan:ofis") == ["Ofis Uzmanı"]
        assert _titles(user, "", workplace="remote", salary="1") == ["Uzaktan Analist"]

    def test_unknown_skill_searches_the_text(self, user):
        factories.make_job(title="Usta", description_text="Kaynakçılık belgesi ve argon kaynağı deneyimi.")
        assert _titles(user, "beceri:argon") == ["Usta"]

    def test_posted_within_days(self, user):
        factories.make_job(title="Yeni", posted_at=utcnow() - timedelta(days=1))
        factories.make_job(title="Eski", posted_at=utcnow() - timedelta(days=40))
        assert _titles(user, "son:7") == ["Yeni"]
        assert _titles(user) == ["Yeni", "Eski"]

    def test_wildcards_in_user_text_are_literal(self, user):
        factories.make_job(title="Uzman")
        assert _titles(user, "unvan:%") == []
        assert _titles(user, "şirket:_") == []

    def test_company_filter_matches_name_and_own_link(self, user, other_user):
        company = factories.make_company(user, factories.DEFAULT_JOB_COMPANY)
        factories.make_job(title="Aynı adlı ortak ilan")
        factories.make_job(title="Başka kurum", company_name="Diğer Ltd.")
        stmt = search.browse_query(user.id, search.ListParams(), company=company)
        assert [job.title for job in db.session.scalars(stmt)] == ["Aynı adlı ortak ilan"]


class TestSavedAndMine:
    def test_saved_query_is_scoped_to_user(self, user, other_user):
        mine = factories.make_job(title="Kaydettiğim", status=JobStatus.CLOSED)
        factories.make_saved_job(user, mine)
        factories.make_saved_job(other_user, factories.make_job(title="Onun kaydı"))
        hidden = factories.make_job(title="Gizlediğim")
        factories.make_saved_job(user, hidden, state=SavedJobState.HIDDEN)
        params = search.ListParams()
        assert [j.title for j in db.session.scalars(search.saved_query(user.id, params))] == ["Kaydettiğim"]
        hidden_stmt = search.saved_query(user.id, params, SavedJobState.HIDDEN)
        assert [j.title for j in db.session.scalars(hidden_stmt)] == ["Gizlediğim"]

    def test_saved_query_drops_job_that_is_no_longer_visible(self, user, other_user):
        job = factories.publish(factories.make_job(other_user, "Yayınlanmıştı"))
        factories.make_saved_job(user, job)
        job.visibility = "private"
        db.session.commit()
        assert list(db.session.scalars(search.saved_query(user.id, search.ListParams()))) == []

    def test_mine_query_lists_only_own_private_jobs(self, user, other_user):
        factories.make_job(user, "Benim")
        factories.make_job(other_user, "Onun")
        factories.make_job(title="Ortak")
        assert [j.title for j in db.session.scalars(search.mine_query(user.id, search.ListParams()))] == [
            "Benim"
        ]

"""İlan eşleşmesi: açıklanabilir özet, ölçütler, anahtar sözcük yedeği ve sıralama."""

from __future__ import annotations

import pytest

from app.core.enums import Seniority, TrEligible, WorkplaceType
from app.modules.jobs import matching
from tests import factories


@pytest.mark.parametrize(
    ("number", "expected"),
    [
        (1, "1'i"),
        (2, "2'si"),
        (3, "3'ü"),
        (6, "6'sı"),
        (8, "8'i"),
        (9, "9'u"),
        (10, "10'u"),
        (12, "12'si"),
        (20, "20'si"),
        (40, "40'ı"),
        (100, "100'ü"),
    ],
)
def test_number_suffix_follows_turkish_vowel_harmony(number, expected):
    assert f"{number}{matching.number_suffix(number)}" == expected


class TestSummary:
    def test_counts_are_stated_without_a_percentage(self):
        result = matching.MatchResult(
            matched=[f"b{i}" for i in range(8)], missing=[f"e{i}" for i in range(4)], basis="skills"
        )
        assert result.summary == "12 becerinin 8'i eşleşiyor"
        assert "%" not in result.summary

    def test_edge_wordings(self):
        assert matching.MatchResult().summary == "İlanda karşılaştırılacak beceri bulunamadı"
        assert (
            matching.MatchResult(missing=["a", "b"], basis="skills").summary
            == "2 becerinin hiçbiri eşleşmiyor"
        )
        assert (
            matching.MatchResult(matched=["a", "b"], basis="skills").summary == "2 becerinin tümü eşleşiyor"
        )
        assert (
            "anahtar sözcüğün" in matching.MatchResult(matched=["a"], missing=["b"], basis="keywords").summary
        )


class TestMatchJob:
    def test_skills_come_from_profile_and_resume(self, user, resume):
        factories.make_career_profile(user, skills=["Muhasebe"], target_titles=["Muhasebe uzmanı"])
        resume["skills"] = ["Bordro"]
        job = factories.make_job(title="Muhasebe Uzmanı", skills=["Muhasebe", "Bordro", "E-fatura", "Excel"])
        result = matching.match_job(job, matching.build_context(user.id))
        assert result.basis == "skills"
        assert result.matched == ["Muhasebe", "Bordro"]
        assert result.missing == ["E-fatura", "Excel"]
        assert result.summary == "4 becerinin 2'si eşleşiyor"

    def test_diff_items_list_fits_then_skills(self, user, resume):
        factories.make_career_profile(user, skills=["Muhasebe"], target_titles=["Muhasebe uzmanı"])
        job = factories.make_job(title="Muhasebe Uzmanı", skills=["Muhasebe", "Bordro", "Excel"])
        items = matching.match_job(job, matching.build_context(user.id)).diff_items()
        assert items[0] == {
            "kind": "match",
            "text": "Unvan",
            "detail": "Hedef unvanlarınızdan biriyle örtüşüyor",
        }
        assert {"kind": "match", "text": "Muhasebe"} in items
        assert {"kind": "missing", "text": "Bordro"} in items

    def test_keyword_fallback_for_job_without_dictionary_skills(self, user, resume):
        factories.make_career_profile(user, skills=[], target_titles=["Peyzaj mimarı"])
        resume["text"] = "Sulama sistemleri ve bitkilendirme projeleri yürüttüm."
        job = factories.make_job(
            title="Peyzaj Mimarı",
            skills=[],
            description_text="Bitkilendirme, sulama sistemleri ve şantiye takibi deneyimi aranıyor.",
        )
        result = matching.match_job(job, matching.build_context(user.id))
        assert result.basis == "keywords"
        assert result.total > 0
        assert result.matched
        assert result.missing

    COOK_TEXT = (
        "Aşçı arıyoruz. Sıcak mutfak deneyimi olan, menü planlama, ekip içi iletişim ve vardiyalı "
        "çalışma düzenine uyum sağlayabilecek bir çalışma arkadaşı. Hijyen kurallarına hakimiyet "
        "tercih sebebi."
    )

    def test_few_dictionary_skills_are_extended_with_posting_words(self, user, resume):
        """Sözlük 1-2 beceri bulduysa liste sözcüklerle genişler; bu "beceri bulunamadı" demek değildir."""
        factories.make_career_profile(user, skills=["Hasta bakımı"], target_titles=["Hemşire"])
        resume["text"] = "Hastane mutfak biriminde diyet planlama."
        job = factories.make_job(
            title="Aşçı", skills=["Aşçılık", "Vardiyalı çalışma"], description_text=self.COOK_TEXT
        )
        result = matching.match_job(job, matching.build_context(user.id))
        assert result.basis == "mixed"
        assert result.missing[:2] == ["Aşçılık", "Vardiyalı çalışma"]
        assert result.keywords
        assert set(result.keywords) <= set(result.matched + result.missing)
        assert not {"Aşçılık", "Vardiyalı çalışma"} & set(result.keywords)
        # Listelenen becerinin parçası olan sözcük ikinci kez "eksik" diye sayılmaz.
        assert "vardiyalı" not in result.keywords
        assert "çalışma" not in result.keywords
        assert "mutfak" in result.matched
        assert result.missing_skills == ["Aşçılık", "Vardiyalı çalışma"]
        assert "beceri ve anahtar sözcüğün" in result.summary
        items = {item["text"]: item for item in result.diff_items()}
        assert "detail" not in items["Aşçılık"]
        assert all(items[word]["detail"] == "İlanda geçen sözcük" for word in result.keywords)

    def test_keyword_that_repeats_a_listed_skill_is_dropped(self, user, resume):
        factories.make_career_profile(user, skills=[], target_titles=["Aşçı"])
        job = factories.make_job(
            title="Vardiyalı çalışma",
            skills=["Vardiyalı çalışma"],
            description_text="Vardiyalı çalışma. Vardiyalı çalışma düzeni. Mutfak, mutfak.",
        )
        keywords = matching._job_keywords(job, ["Vardiyalı çalışma"], matching.TEXT_SCAN_CHARS)
        assert "mutfak" in keywords
        assert not [word for word in keywords if "vardiyalı" in word or "çalışma" in word]

    def test_nothing_to_compare(self, user, resume):
        job = factories.make_job(title="Uzman", skills=[], description_text="")
        result = matching.match_job(job, matching.build_context(user.id))
        assert (result.basis, result.total) in {("none", 0), ("keywords", result.total)}
        assert result.fits == []

    def test_title_seniority_location_and_workplace_fits(self, user, resume):
        factories.make_career_profile(
            user,
            target_titles=["Proje yöneticisi"],
            seniority="senior",
            locations=["İzmir"],
            countries=["TR"],
            workplace_types=["hybrid"],
        )
        job = factories.make_job(
            title="Proje Koordinatörü",
            seniority=Seniority.MID,
            location_raw="Izmir, Türkiye",
            city="İzmir",
            country="TR",
            workplace_type=WorkplaceType.ONSITE,
        )
        fits = {fit.key: fit for fit in matching.match_job(job, matching.build_context(user.id)).fits}
        assert fits["title"].state == "partial"
        assert fits["seniority"].state == "partial"
        assert fits["location"].state == "match"
        assert fits["workplace"].state == "missing"

    def test_remote_job_closed_to_turkey_is_flagged(self, user, resume):
        factories.make_career_profile(user, countries=["TR"])
        job = factories.make_job(workplace_type=WorkplaceType.REMOTE, tr_eligible=TrEligible.NO)
        fits = {fit.key: fit for fit in matching.match_job(job, matching.build_context(user.id)).fits}
        assert fits["location"].state == "missing"
        assert "Türkiye" in fits["location"].detail

    def test_excluded_keyword_is_reported(self, user, resume):
        factories.make_career_profile(user, exclude_keywords=["Stajyer"])
        job = factories.make_job(title="Stajyer Avukat")
        result = matching.match_job(job, matching.build_context(user.id))
        assert result.excluded == ["stajyer"]
        assert any("Hariç tuttuğunuz" in item["text"] for item in result.diff_items())


class TestRanking:
    def test_better_match_ranks_first_and_excluded_can_be_dropped(self, user, resume):
        factories.make_career_profile(
            user,
            skills=["Muhasebe", "Bordro"],
            target_titles=["Muhasebe uzmanı"],
            exclude_keywords=["stajyer"],
        )
        weak = factories.make_job(title="Satış Danışmanı", skills=["Satış", "CRM", "Excel"])
        strong = factories.make_job(title="Muhasebe Uzmanı", skills=["Muhasebe", "Bordro", "Excel"])
        excluded = factories.make_job(title="Stajyer Muhasebe Uzmanı", skills=["Muhasebe", "Bordro", "Excel"])
        ctx = matching.build_context(user.id)
        ranked = matching.rank_jobs([weak, strong, excluded], ctx)
        assert ranked[0][0].id == strong.id
        assert ranked[-1][0].id in {weak.id, excluded.id}
        kept = [job.id for job, _ in matching.rank_jobs([weak, strong, excluded], ctx, drop_excluded=True)]
        assert kept == [strong.id, weak.id]

    def test_target_condition_selects_by_title_or_skill(self, user, resume):
        from app.extensions import db
        from app.modules.jobs import search

        factories.make_career_profile(user, skills=["Bordro"], target_titles=["Muhasebe uzmanı"])
        by_title = factories.make_job(title="Kıdemli Muhasebe Uzmanı", skills=[])
        by_skill = factories.make_job(title="İK Uzmanı", skills=["Bordro"])
        factories.make_job(title="Aşçı", skills=["Mutfak"])
        ctx = matching.build_context(user.id)
        stmt = search.browse_query(user.id, search.ListParams()).where(matching.target_condition(ctx))
        assert {job.id for job in db.session.scalars(stmt)} == {by_title.id, by_skill.id}

    def test_empty_profile_has_no_target(self, user, resume):
        ctx = matching.build_context(user.id)
        assert ctx.has_targets is False
        assert matching.target_condition(ctx) is None

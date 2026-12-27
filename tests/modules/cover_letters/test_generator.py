"""LLM'siz taslak üretici, CV olguları ve iddia denetimi."""

from __future__ import annotations

import pytest

from app.core.enums import Language
from app.core.profile import get_career_profile
from app.modules.cover_letters import claims, generator
from app.modules.cover_letters.facts import build_facts, facts_block, facts_from
from app.modules.cover_letters.generator import DraftContext, Length, Tone
from tests import factories

NURSE = {
    "basics": {"name": "Elif Kaya", "label": "Yoğun Bakım Hemşiresi"},
    "work": [
        {
            "name": "Şehir Hastanesi",
            "position": "Yoğun Bakım Hemşiresi",
            "highlights": ["12 yataklı yoğun bakım ünitesinde hasta takibi yaptım"],
        }
    ],
    "skills": [{"name": "Hasta bakımı", "keywords": ["Triyaj", "İlk yardım"]}],
    "certificates": [{"name": "Temel Yaşam Desteği"}],
}


def context(user, **overrides) -> DraftContext:
    values = {
        "facts": build_facts(user.id),
        "job_title": "Kıdemli Muhasebe Uzmanı",
        "company_name": "Kuzey Gıda",
        "requirements": ("Bordro", "KDV", "SAP"),
        "company_brief": "Kuzey Gıda 14 ilde toptan gıda dağıtımı yapıyor.",
    }
    values.update(overrides)
    return DraftContext(**values)


class TestFacts:
    def test_facts_come_from_resume(self, user, resume):
        facts = build_facts(user.id)
        assert facts.name == "Zeynep Arslan"
        assert [work.employer for work in facts.work] == ["Delta Lojistik", "Bahar Tekstil"]
        assert facts.certificates == ("SMMM",)
        assert facts.has_skill("bordro")
        assert not facts.has_skill("SAP")
        assert not facts.is_empty

    def test_without_resume_profile_is_used(self, user):
        factories.make_career_profile(user, skills=["Muhasebe"], target_titles=["Muhasebe uzmanı"])
        facts = build_facts(user.id)
        assert not facts.has_resume
        assert facts.has_skill("Muhasebe")
        assert not facts.is_empty

    def test_empty_user(self, user):
        assert build_facts(user.id).is_empty

    def test_evidence_block_has_no_contact_details(self, user, resume):
        block = facts_block(build_facts(user.id))
        assert "Delta Lojistik" in block
        assert "SMMM" in block
        assert "example.com" not in block
        assert "532" not in block
        assert "Çiçek Sokak" not in block

    def test_malformed_resume_does_not_crash(self, user):
        data = {"basics": "bozuk", "work": [None, "x", {"name": 5}], "skills": "yok"}
        facts = facts_from(data, get_career_profile(user.id), user.id)
        assert facts.name == ""


class TestDraft:
    def test_turkish_formal_draft_structure(self, user, resume):
        text = generator.build_draft(context(user), Language.TR, Tone.FORMAL, Length.MEDIUM)
        paragraphs = text.split("\n\n")
        assert paragraphs[0] == "Sayın Yetkili,"
        assert "Kuzey Gıda" in paragraphs[1]
        assert "Kıdemli Muhasebe Uzmanı" in paragraphs[1]
        assert "Bordro ve KDV" in text
        assert "SAP" not in text
        assert "Delta Lojistik" in text
        assert "Bahar Tekstil" in text
        assert "14 ilde toptan gıda" in text
        assert text.endswith("Saygılarımla,\nZeynep Arslan")

    def test_english_draft(self, user, resume):
        text = generator.build_draft(context(user), Language.EN, Tone.CONFIDENT, Length.MEDIUM)
        assert text.startswith("Dear Hiring Manager,")
        assert "Delta Lojistik" in text
        assert "Sayın" not in text

    @pytest.mark.parametrize("tone", list(Tone))
    @pytest.mark.parametrize("language", [Language.TR, Language.EN])
    def test_every_tone_and_language_is_free_of_unsupported_claims(self, user, resume, tone, language):
        ctx = context(user)
        text = generator.build_draft(ctx, language, tone, Length.LONG)
        found = claims.find_unsupported_claims(
            text, ctx.facts, (ctx.company_name, ctx.job_title, ctx.company_brief), user.id
        )
        assert found == []

    def test_tones_differ(self, user, resume):
        ctx = context(user)
        texts = {generator.build_draft(ctx, Language.TR, tone, Length.MEDIUM) for tone in Tone}
        assert len(texts) == len(Tone)

    def test_length_controls_evidence(self, user, resume):
        ctx = context(user)
        short = generator.build_draft(ctx, Language.TR, Tone.FORMAL, Length.SHORT)
        long = generator.build_draft(ctx, Language.TR, Tone.FORMAL, Length.LONG)
        assert len(short.split()) < len(long.split())
        assert "Bahar Tekstil" not in short

    def test_other_profession(self, user, resumes):
        resumes.set(user, NURSE)
        ctx = context(
            user,
            job_title="Hemşire",
            company_name="Ege Kliniği",
            requirements=("Triyaj", "Diyaliz"),
            company_brief="",
        )
        text = generator.build_draft(ctx, Language.TR, Tone.FRIENDLY, Length.MEDIUM)
        assert "Triyaj" in text
        assert "Diyaliz" not in text
        assert "Şehir Hastanesi" in text
        assert "yazılım" not in text.lower()

    def test_without_job_or_company(self, user, resume):
        ctx = context(user, job_title="", company_name="", requirements=(), company_brief="")
        text = generator.build_draft(ctx, Language.TR, Tone.FORMAL, Length.MEDIUM)
        assert "Delta Lojistik" in text
        assert "  " not in text
        assert "{{" not in text

    def test_without_any_facts_gives_skeleton(self, user):
        text = generator.build_draft(context(user), Language.TR, Tone.FORMAL, Length.MEDIUM)
        assert text.startswith("Sayın Yetkili,")
        assert "[" in text

    def test_parsers_fall_back_to_defaults(self):
        assert generator.parse_tone("yok") == Tone.FORMAL
        assert generator.parse_length(None) == Length.MEDIUM
        assert generator.parse_language("de") == Language.TR
        assert generator.parse_language("en") == Language.EN


class TestClaims:
    @pytest.fixture
    def facts(self, user, resume):
        return build_facts(user.id)

    def kinds(self, text, facts, user, context=()):
        return {
            (claim.kind, claim.text)
            for claim in claims.find_unsupported_claims(text, facts, context, user.id)
        }

    def test_supported_text_is_clean(self, facts, user):
        text = (
            "Delta Lojistik'te Muhasebe Uzmanı olarak görev yaptım. 240 çalışanın bordrosunu yürüttüm. "
            "2021 yılından beri KDV beyannameleri hazırlıyorum ve SMMM belgem var."
        )
        assert self.kinds(text, facts, user) == set()

    def test_invented_employer_title_certificate_and_numbers(self, facts, user):
        text = (
            "Acme Holding bünyesinde Finans Direktörü olarak çalıştım ve 2015 yılında CPA aldım. "
            "Bordro süreçlerinde %40 tasarruf sağladım."
        )
        found = self.kinds(text, facts, user)
        assert ("name", "Acme Holding") in found
        assert ("title", "Finans Direktörü") in found
        assert ("certificate", "CPA") in found
        assert ("year", "2015") in found
        assert ("number", "40") in found

    def test_invented_skill(self, facts, user):
        found = self.kinds("SAP ve Bordro konularında deneyimliyim.", facts, user)
        assert ("skill", "SAP") in found
        assert all(text != "Bordro" for _kind, text in found)

    def test_context_is_not_a_claim(self, facts, user):
        text = "Kuzey Gıda bünyesindeki Kıdemli Muhasebe Uzmanı pozisyonuna başvuruyorum."
        assert self.kinds(text, facts, user, ("Kuzey Gıda", "Kıdemli Muhasebe Uzmanı")) == set()
        assert ("name", "Kuzey Gıda") in self.kinds(text, facts, user)

    def test_english_title_pattern(self, facts, user):
        found = self.kinds("I worked as a Chief Financial Officer for years.", facts, user)
        assert any(kind == "title" for kind, _text in found)

    def test_claims_are_unique_and_serialisable(self, facts, user):
        found = claims.find_unsupported_claims("CPA aldım. CPA belgem var. 2015, 2015.", facts, (), user.id)
        assert len(found) == len({(claim.kind, claim.text) for claim in found})
        assert found[0].to_dict().keys() == {"kind", "text"}
        assert found[0].label

    def test_empty_text(self, facts, user):
        assert claims.find_unsupported_claims("", facts, (), user.id) == []

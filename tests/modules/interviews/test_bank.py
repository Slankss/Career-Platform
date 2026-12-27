"""Soru bankası: veri dosyaları, ayrıştırma ve seçim."""

from __future__ import annotations

import pytest

from app.core import skills
from app.core.enums import QuestionCategory
from app.core.text import fold
from app.modules.interviews import bank
from app.modules.interviews.bank import BankFormatError, Criteria


class TestData:
    def test_every_profession_domain_has_a_pool(self):
        pools = set(bank.pool_domains())
        assert "general" not in pools
        for domain in ("software", "cybersecurity", "finance", "healthcare", "education", "sales", "legal"):
            assert domain in pools, domain
        assert pools <= set(skills.DOMAINS)

    def test_bank_is_large_and_ids_are_unique(self):
        questions = [question for section in bank.load() for question in section.questions]
        assert len(questions) >= 400
        assert len({question.uid for question in questions}) == len(questions)
        assert len({section.uid for section in bank.load()}) == len(bank.load())

    def test_section_skills_are_canonical_dictionary_names(self):
        for section in bank.load():
            for name in section.skills:
                assert skills.canonical(name) == name, f"{section.uid}: {name}"

    def test_general_sections_cover_behavioral_and_company(self):
        general = bank.sections(bank.GENERAL)
        categories = {section.category for section in general}
        assert categories == {QuestionCategory.BEHAVIORAL, QuestionCategory.COMPANY}
        assert len(bank.competencies()) >= 10

    def test_english_variant_falls_back_to_turkish(self):
        with_en = next(q for s in bank.load() for q in s.questions if q.text_en)
        without_en = next(q for s in bank.load() for q in s.questions if not q.text_en)
        assert with_en.text("en") == with_en.text_en
        assert with_en.text("tr") == with_en.text_tr
        assert without_en.text("en") == without_en.text_tr

    def test_lookup_and_search(self):
        first = bank.load()[0].questions[0]
        assert bank.question_by_uid(first.uid) is first
        assert bank.question_by_uid("yok.yok.1") is None
        found = bank.search(domain="cybersecurity", q="fidye")
        assert found
        assert all(item.domain == "cybersecurity" for item in found)
        assert bank.search(q="bu ifade hiçbir soruda geçmez zzz") == []
        behavioral = bank.search(category="behavioral")
        assert behavioral
        assert all(item.category == QuestionCategory.BEHAVIORAL for item in behavioral)


class TestParsing:
    def _write(self, tmp_path, monkeypatch, body: str):
        (tmp_path / "finance.txt").write_text(body, encoding="utf-8")
        monkeypatch.setattr(bank, "BANK_DIR", tmp_path)
        bank.load.cache_clear()
        bank._index.cache_clear()

    @pytest.fixture(autouse=True)
    def _restore_cache(self):
        yield
        bank.load.cache_clear()
        bank._index.cache_clear()

    def test_parses_sections_levels_and_variants(self, tmp_path, monkeypatch):
        self._write(
            tmp_path,
            monkeypatch,
            "# açıklama satırı\n"
            "@ temel | Temel konular | technical | Python\n"
            "[j] Kolay soru? || Easy question? || ipucu\n"
            "[ms] Zor soru?\n"
            "Düzeysiz soru? || || yalnız ipucu\n",
        )
        (section,) = bank.load()
        assert (section.uid, section.label, section.skills) == ("finance.temel", "Temel konular", ("Python",))
        easy, hard, plain = section.questions
        assert (easy.text_tr, easy.text_en, easy.hint, easy.levels) == (
            "Kolay soru?",
            "Easy question?",
            "ipucu",
            frozenset("j"),
        )
        assert hard.levels == frozenset("ms")
        assert plain.text_en == ""
        assert plain.hint == "yalnız ipucu"
        assert plain.levels == bank.LEVELS

    def test_question_before_header_is_an_error(self, tmp_path, monkeypatch):
        self._write(tmp_path, monkeypatch, "Başlıksız soru?\n")
        with pytest.raises(BankFormatError):
            bank.load()

    def test_unknown_category_is_an_error(self, tmp_path, monkeypatch):
        self._write(tmp_path, monkeypatch, "@ a | A | bilinmeyen |\nSoru?\n")
        with pytest.raises(BankFormatError):
            bank.load()


class TestSelection:
    def test_counts_per_category(self):
        picked = bank.select(Criteria(domains=("finance",), technical=8, behavioral=4, company=3))
        by_category = [item.category for item in picked]
        assert by_category.count(QuestionCategory.TECHNICAL) == 8
        assert by_category.count(QuestionCategory.BEHAVIORAL) == 4
        assert by_category.count(QuestionCategory.COMPANY) == 3
        assert all(i.domain == "finance" for i in picked if i.category == QuestionCategory.TECHNICAL)
        assert len({item.uid for item in picked}) == len(picked)

    def test_no_domain_means_no_technical_questions(self):
        picked = bank.select(Criteria(domains=()))
        assert picked
        assert all(item.category != QuestionCategory.TECHNICAL for item in picked)

    def test_job_skills_rank_matching_sections_first(self):
        criteria = Criteria(domains=("cybersecurity",), job_skills=("SIEM", "Splunk"))
        ranked = bank.ranked_sections(criteria)
        assert "SIEM" in ranked[0].skills
        first = bank.select(criteria)[0]
        assert first.section == ranked[0].key

    def test_job_skills_outweigh_profile_skills(self):
        siem = Criteria(
            domains=("cybersecurity",), job_skills=("SIEM",), profile_skills=("Penetration testing",)
        )
        assert "SIEM" in bank.ranked_sections(siem)[0].skills

    def test_seniority_filters_levels(self):
        junior = bank.select(Criteria(domains=("cybersecurity",), seniority="junior", technical=60))
        senior = bank.select(Criteria(domains=("cybersecurity",), seniority="lead", technical=60))
        assert all("j" in item.levels for item in junior)
        assert all("s" in item.levels for item in senior)
        assert {item.uid for item in junior} != {item.uid for item in senior}

    def test_level_of(self):
        assert bank.level_of("intern") == "j"
        assert bank.level_of("mid") == "m"
        assert bank.level_of("executive") == "s"
        assert bank.level_of(None) == "m"
        assert bank.level_of("bilinmeyen") == "m"

    def test_exclude_skips_existing_questions(self):
        first = bank.select(Criteria(domains=("sales",), technical=5, behavioral=2, company=2))
        second = bank.select(
            Criteria(
                domains=("sales",),
                technical=5,
                behavioral=2,
                company=2,
                exclude=frozenset(fold(item.text_tr) for item in first),
            )
        )
        assert second
        assert not {item.uid for item in first} & {item.uid for item in second}

    def test_selection_is_deterministic(self):
        criteria = Criteria(domains=("design", "marketing"), job_skills=("Figma",))
        assert [i.uid for i in bank.select(criteria)] == [i.uid for i in bank.select(criteria)]

    def test_multiple_domains_are_mixed(self):
        picked = bank.select(Criteria(domains=("hr", "legal"), technical=10))
        domains = {item.domain for item in picked if item.category == QuestionCategory.TECHNICAL}
        assert domains == {"hr", "legal"}

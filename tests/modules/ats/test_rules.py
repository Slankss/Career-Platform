"""ATS kuralları: her kural kendi kimliğiyle, hem tetiklendiği hem geçtiği durumda sınanır."""

from __future__ import annotations

from typing import Any

import pytest

from app.modules.ats import rules
from app.modules.cv import schema

GOOD_TEXT = (
    "Zeynep Kaya\nMuhasebe Uzmanı\nzeynep@example.com | +90 555 111 22 33\n\n"
    "ÖZET\nOn yıllık deneyimli muhasebe uzmanı; aylık kapanış ve raporlama süreçlerini yönetir.\n\n"
    "DENEYİM\nMuhasebe Uzmanı — Örnek Lojistik A.Ş.\nMart 2021 – Halen\n"
    "• Aylık kapanış süresini 8 günden 5 güne indirdim\n• 12 kişilik ekibin bordro sürecini yürüttüm\n\n"
    "EĞİTİM\nDokuz Eylül Üniversitesi, İşletme\nEylül 2013 – Haziran 2017\n"
) + "Bordro, finansal raporlama, bütçe planlama ve vergi beyannamesi hazırlama alanlarında çalıştım. " * 12

GOOD_DATA: dict[str, Any] = {
    "basics": {
        "name": "Zeynep Kaya",
        "email": "zeynep@example.com",
        "phone": "+90 555 111 22 33",
        "summary": "On yıllık deneyimli muhasebe uzmanı.",
    },
    "work": [
        {
            "position": "Muhasebe Uzmanı",
            "name": "Örnek Lojistik",
            "startDate": "2021-03",
            "highlights": [
                "Kapanış süresini 8 günden 5 güne indirdim",
                "12 kişilik ekibin bordrosunu yürüttüm",
            ],
        },
        {
            "position": "Muhasebe Elemanı",
            "name": "Deneme Ticaret",
            "startDate": "2017-07",
            "endDate": "2021-02",
            "highlights": ["Aylık 300 faturayı işledim"],
        },
    ],
    "education": [{"institution": "Dokuz Eylül Üniversitesi", "area": "İşletme"}],
}


def subject(
    text: str = GOOD_TEXT, data: dict[str, Any] | None = None, *, is_file: bool = True, **kwargs: Any
):
    facts = kwargs.pop("facts", {"type": "pdf", "size": 120_000, "pages": 1, "columns": 1})
    return rules.Subject(
        text=text,
        model=schema.load(GOOD_DATA if data is None else data),
        is_file=is_file,
        facts=facts,
        found_sections=kwargs.pop("found_sections", ["summary", "work", "education"]),
        **kwargs,
    )


def by_ref(findings: list[rules.Finding]) -> dict[str, rules.Finding]:
    return {finding.ref: finding for finding in findings}


def facts(**overrides: Any) -> dict[str, Any]:
    return {"type": "pdf", "size": 120_000, "pages": 1, "columns": 1, **overrides}


class TestParseability:
    def test_clean_file_passes_every_rule_with_stable_ids(self):
        findings = rules.lint_parseability(subject())
        assert [f.ref for f in sorted(findings, key=lambda f: f.ref)] == [
            f"ATS-{n:03d}" for n in range(1, 13)
        ]
        assert {f.level for f in findings} == {rules.LEVEL_OK}

    def test_ats_001_no_text_stops_other_rules(self):
        findings = rules.lint_parseability(subject(text="  \n", facts=facts(columns=2, tables=3)))
        assert [f.ref for f in findings] == ["ATS-001"]
        assert findings[0].level == rules.LEVEL_ERROR
        assert "Taranmış" in findings[0].detail
        assert rules.lint_content(subject(text="")) == []

    def test_ats_001_mentions_password_protection(self):
        finding = rules.rule_text(subject(text="", facts=facts(encrypted=True)))
        assert "parola" in finding.detail

    def test_ats_002_columns(self):
        finding = rules.rule_columns(subject(facts=facts(columns=2)))
        assert (finding.ref, finding.level) == ("ATS-002", rules.LEVEL_WARN)
        assert "2 sütunlu" in finding.message
        assert rules.rule_columns(subject(facts=facts(columns=1))) is None

    def test_ats_003_tables(self):
        finding = rules.rule_tables(subject(facts=facts(tables=2)))
        assert (finding.ref, finding.message) == ("ATS-003", "Dosyada 2 tablo var")
        assert rules.rule_tables(subject()) is None

    def test_ats_004_header_footer(self):
        finding = rules.rule_header_footer(subject(facts=facts(header_footer_text=["Sayfa 1 / 2"])))
        assert (finding.ref, finding.level) == ("ATS-004", rules.LEVEL_WARN)
        assert "Sayfa 1 / 2" in finding.detail
        contact = rules.rule_header_footer(
            subject(facts=facts(header_footer_text=["zeynep@example.com"], contact_in_header_footer=True))
        )
        assert contact.level == rules.LEVEL_ERROR
        assert rules.rule_header_footer(subject()) is None

    def test_ats_005_images(self):
        finding = rules.rule_images(subject(facts=facts(images=4)))
        assert (finding.ref, finding.level) == ("ATS-005", rules.LEVEL_WARN)
        assert rules.rule_images(subject()) is None

    def test_ats_006_contact(self):
        data = {"basics": {"name": "Zeynep Kaya"}}
        finding = rules.rule_contact(
            subject(text="Zeynep Kaya\nMuhasebe Uzmanı\n" + "metin " * 40, data=data)
        )
        assert (finding.ref, finding.level) == ("ATS-006", rules.LEVEL_ERROR)
        assert "e-posta" in finding.message
        assert "telefon" in finding.message
        assert finding.section == "basics"
        only_phone = rules.rule_contact(
            subject(text="Zeynep Kaya zeynep@example.com " + "metin " * 40, data=data)
        )
        assert only_phone.level == rules.LEVEL_WARN
        assert rules.rule_contact(subject()) is None

    def test_ats_006_reads_contact_from_file_text(self):
        # Dosyanın yapısal verisi boş olsa da metinde e-posta ve telefon varsa eksik sayılmaz.
        assert rules.rule_contact(subject(data={})) is None

    def test_ats_007_headings(self):
        missing = rules.rule_headings(
            subject(data={}, found_sections=["summary"], unknown_headings=["YOLCULUĞUM"])
        )
        assert (missing.ref, missing.level) == ("ATS-007", rules.LEVEL_WARN)
        assert "Deneyim" in missing.message
        assert "YOLCULUĞUM" in missing.detail
        unusual = rules.rule_headings(subject(unknown_headings=["YOLCULUĞUM"]))
        assert unusual.level == rules.LEVEL_INFO
        assert rules.rule_headings(subject()) is None

    def test_ats_007_custom_sections_of_builder_cv_are_info(self):
        data = {**GOOD_DATA, "custom": [{"id": "x1", "title": "Hobiler", "items": [{"title": "Satranç"}]}]}
        finding = rules.rule_headings(subject(data=data, is_file=False))
        assert finding.level == rules.LEVEL_INFO
        assert "Hobiler" in finding.detail

    def test_ats_008_date_formats(self):
        mixed = GOOD_TEXT + "\nMuhasebe Elemanı\n07/2017 - 02/2021\n"
        finding = rules.rule_date_formats(subject(text=mixed))
        assert (finding.ref, finding.level) == ("ATS-008", rules.LEVEL_WARN)
        assert "ay adıyla" in finding.detail
        assert "sayıyla" in finding.detail
        assert rules.rule_date_formats(subject()) is None
        # Düzenleyicideki CV'de tarihleri şablon yazar; kural uygulanmaz.
        assert rules.rule_date_formats(subject(text=mixed, is_file=False)) is None

    def test_ats_009_length(self):
        pages = rules.rule_length(subject(facts=facts(pages=4)))
        assert (pages.ref, pages.message) == ("ATS-009", "CV 4 sayfa")
        long = rules.rule_length(subject(text="sözcük " * 1300))
        assert "uzun" in long.message
        short = rules.rule_length(subject(text="sözcük " * 60))
        assert "kısa" in short.message
        assert short.section == "work"
        assert rules.rule_length(subject()) is None

    def test_ats_010_file_size_and_type(self):
        big = rules.rule_file(subject(facts=facts(size=3 * 1024 * 1024)))
        assert (big.ref, big.level) == ("ATS-010", rules.LEVEL_WARN)
        assert "3.0 MB" in big.message
        txt = rules.rule_file(subject(facts=facts(type="txt")))
        assert txt.level == rules.LEVEL_INFO
        assert rules.rule_file(subject()) is None
        assert rules.rule_file(subject(is_file=False, facts=facts(size=9 * 1024 * 1024))) is None

    def test_ats_011_special_characters(self):
        garbled = rules.rule_characters(subject(text=GOOD_TEXT + " (cid:12) \ufffd"))
        assert (garbled.ref, garbled.level) == ("ATS-011", rules.LEVEL_ERROR)
        icons = rules.rule_characters(subject(text=GOOD_TEXT + " \uf095 555"))
        assert icons.level == rules.LEVEL_WARN
        ligature = rules.rule_characters(subject(text=GOOD_TEXT + " ﬁnans"))
        assert ligature.level == rules.LEVEL_INFO
        assert rules.rule_characters(subject()) is None

    def test_ats_012_text_boxes(self):
        finding = rules.rule_text_boxes(subject(facts=facts(text_boxes=1)))
        assert (finding.ref, finding.level) == ("ATS-012", rules.LEVEL_WARN)
        assert rules.rule_text_boxes(subject()) is None

    def test_builder_cv_skips_file_layout_rules(self):
        # Düzeni şablon ürettiği için sütun/tablo/görsel bilgisi olsa bile dosya kuralları uygulanmaz.
        risky = facts(columns=3, tables=2, images=5, text_boxes=1, header_footer_text=["x"])
        found = by_ref(rules.lint_parseability(subject(is_file=False, facts=risky)))
        for ref in ("ATS-002", "ATS-003", "ATS-004", "ATS-005", "ATS-010", "ATS-012"):
            assert found[ref].level == rules.LEVEL_OK

    def test_problems_sort_before_passed_checks(self):
        findings = rules.lint_parseability(
            subject(facts=facts(tables=1, header_footer_text=["a@b.co"], contact_in_header_footer=True))
        )
        levels = [finding.level for finding in findings]
        assert levels[:2] == [rules.LEVEL_ERROR, rules.LEVEL_WARN]
        assert set(levels[2:]) == {rules.LEVEL_OK}
        assert rules.issue_count(findings) == {"error": 1, "warn": 1, "info": 0, "ok": 10}


class TestContent:
    def test_good_resume_passes(self):
        findings = rules.lint_content(subject())
        assert [f.ref for f in sorted(findings, key=lambda f: f.ref)] == [
            f"ATS-{n:03d}" for n in range(20, 27)
        ]
        assert {f.level for f in findings} == {rules.LEVEL_OK}

    def test_ats_020_summary(self):
        data = {**GOOD_DATA, "basics": {"name": "Zeynep Kaya"}}
        finding = rules.rule_summary(subject(data=data, found_sections=["work"]))
        assert (finding.ref, finding.section) == ("ATS-020", "summary")
        assert rules.rule_summary(subject(data=data, found_sections=["summary"])) is None

    def test_ats_021_bullets_without_numbers(self):
        data = {
            "work": [
                {
                    "position": "Uzman",
                    "highlights": ["Raporları hazırladım", "Ekibi yönettim", "3 proje bitirdim"],
                }
            ]
        }
        finding = rules.rule_numbers(subject(data=data))
        assert (finding.ref, finding.level) == ("ATS-021", rules.LEVEL_INFO)
        assert finding.message == "3 maddenin 2 tanesinde sayı yok"
        assert rules.rule_numbers(subject()) is None

    def test_ats_022_long_bullets(self):
        data = {"work": [{"position": "Uzman", "highlights": ["çok uzun madde " * 20, "Kısa madde 5"]}]}
        finding = rules.rule_long_bullets(subject(data=data))
        assert (finding.ref, finding.message) == ("ATS-022", "1 madde çok uzun")
        assert rules.rule_long_bullets(subject()) is None

    def test_ats_023_gaps(self):
        data = {
            "work": [
                {"position": "Uzman", "name": "B", "startDate": "2021-03", "highlights": ["5"]},
                {
                    "position": "Eleman",
                    "name": "A",
                    "startDate": "2017-07",
                    "endDate": "2019-12",
                    "highlights": ["5"],
                },
            ]
        }
        finding = rules.rule_gaps(subject(data=data))
        assert (finding.ref, finding.level) == ("ATS-023", rules.LEVEL_INFO)
        assert "15 ay" in finding.detail
        assert rules.rule_gaps(subject()) is None

    def test_ats_023_overlapping_jobs_are_not_gaps(self):
        data = {
            "work": [
                {"position": "A", "startDate": "2015-01", "endDate": "2022-01"},
                {"position": "B", "startDate": "2016-01", "endDate": "2016-06"},
                {"position": "C", "startDate": "2018-01", "endDate": "2018-06"},
            ]
        }
        assert rules.rule_gaps(subject(data=data)) is None

    def test_ats_024_unexplained_acronyms(self):
        text = (
            GOOD_TEXT + "\nTKY ve ZBD süreçlerinde görev aldım.\nToplam Verimli Bakım (TVB) eğitimi verdim.\n"
        )
        finding = rules.rule_acronyms(subject(text=text))
        assert (finding.ref, finding.level) == ("ATS-024", rules.LEVEL_INFO)
        assert "TKY" in finding.detail
        assert "ZBD" in finding.detail
        assert "TVB" not in finding.detail
        assert rules.rule_acronyms(subject()) is None

    def test_ats_025_entries_without_description(self):
        data = {"work": [{"position": "Uzman", "name": "Örnek A.Ş.", "startDate": "2020-01"}]}
        finding = rules.rule_empty_entries(subject(data=data))
        assert (finding.ref, finding.level) == ("ATS-025", rules.LEVEL_WARN)
        assert "Uzman · Örnek A.Ş." in finding.detail
        assert rules.rule_empty_entries(subject()) is None

    def test_ats_026_order(self):
        data = {"work": list(reversed(GOOD_DATA["work"]))}
        finding = rules.rule_order(subject(data=data))
        assert (finding.ref, finding.section) == ("ATS-026", "work")
        assert rules.rule_order(subject()) is None

    @pytest.mark.parametrize("ref", [ref for ref, _label, _rule in rules.PARSE_RULES + rules.CONTENT_RULES])
    def test_every_rule_reports_its_own_id(self, ref):
        rule = {r: fn for r, _label, fn in rules.PARSE_RULES + rules.CONTENT_RULES}[ref]
        broken = subject(
            text="Kısa metin TKY ZBD yaptım.\n01/2020 - 02/2021\nMart 2021 – Halen\n(cid:3)" + " sözcük" * 30,
            data={
                "work": [
                    {"position": "A", "startDate": "2015-01", "endDate": "2016-01"},
                    {"position": "B", "startDate": "2019-01", "highlights": ["x " * 150, "y", "z"]},
                ]
            },
            facts=facts(
                columns=2, tables=1, images=1, text_boxes=1, size=4_000_000, header_footer_text=["x"]
            ),
            found_sections=[],
            unknown_headings=["YOLCULUĞUM"],
        )
        if ref == "ATS-001":
            broken = subject(text="")
        finding = rule(broken)
        assert finding is not None, ref
        assert finding.ref == ref
        assert finding.level in (rules.LEVEL_ERROR, rules.LEVEL_WARN, rules.LEVEL_INFO)
        assert finding.message
        assert finding.detail

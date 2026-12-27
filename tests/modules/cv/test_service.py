"""CV servisleri: sözleşme işlevleri, şema, belge kurulumu, tarih ve metin ayrıştırma, fark, doluluk."""

from __future__ import annotations

import copy

import pytest

from app.core import events
from app.core.errors import DomainError
from app.extensions import db
from app.models.cv import Resume, ResumeVersion
from app.modules.cv import completeness, dates, diffing, document, parser, pdf, schema, sections, service
from tests import factories

FULL_DATA = {
    "basics": {
        "name": "Ayşe Yılmaz",
        "label": "Hemşire",
        "email": "ayse@example.com",
        "phone": "+90 555 000 00 00",
        "url": "https://ayse.example.com",
        "summary": "Yoğun bakımda sekiz yıl çalıştım.",
        "location": {"city": "İzmir", "countryCode": "TR"},
        "profiles": [{"network": "LinkedIn", "url": "https://linkedin.com/in/ayse"}],
    },
    "work": [
        {
            "name": "Örnek Hastanesi",
            "position": "Sorumlu Hemşire",
            "startDate": "2019-04",
            "highlights": ["12 kişilik ekibin vardiya planını yaptım", "İlaç hatalarını %30 azalttım"],
        }
    ],
    "education": [
        {"institution": "Ege Üniversitesi", "area": "Hemşirelik", "studyType": "Lisans", "endDate": "2015"}
    ],
    "skills": [{"name": "Klinik", "keywords": ["Yoğun bakım", "Triyaj"]}],
    "certificates": [{"name": "İleri Yaşam Desteği", "issuer": "Örnek Derneği", "date": "2022-05"}],
    "languages": [{"language": "İngilizce", "fluency": "B2"}],
    "custom": [{"id": "uye1", "title": "Üyelikler", "items": [{"title": "Türk Hemşireler Derneği"}]}],
}


class TestContract:
    def test_resume_plain_text_covers_all_visible_sections(self):
        text = service.resume_plain_text(FULL_DATA)
        visible = ["Ayşe Yılmaz", "Sorumlu Hemşire", "Ege Üniversitesi", "Triyaj", "İleri Yaşam Desteği"]
        visible += ["İngilizce", "Türk Hemşireler Derneği", "Deneyim", "Eğitim"]
        for expected in visible:
            assert expected in text
        assert service.resume_plain_text({}) == ""
        assert service.resume_plain_text({"basics": "bozuk", "work": 5}) == ""

    def test_resume_plain_text_omits_hidden_sections(self):
        data = {**FULL_DATA, "meta": {"hidden": ["certificates"]}}
        assert "İleri Yaşam Desteği" not in service.resume_plain_text(data)

    def test_resume_skills_are_canonical_and_unique(self):
        data = {"skills": [{"name": "Araçlar", "keywords": ["excel", "Microsoft Excel", "Özel Yazılım X"]}]}
        names = service.resume_skills(data)
        assert names.count("Microsoft Excel") == 1
        assert "Özel Yazılım X" in names
        assert "SIEM" in service.resume_skills(factories.SAMPLE_RESUME_DATA)

    def test_create_version_snapshots_and_emits(self, user):
        resume = factories.make_resume(user)
        received = []
        handler = lambda sender, **kw: received.append(kw)  # noqa: E731
        events.resume_version_created.connect(handler)
        try:
            first = service.create_version(user.id, resume.id)
            second = service.create_version(user.id, resume.id, label="  Mart   başvuruları ")
        finally:
            events.resume_version_created.disconnect(handler)
        assert (first.label, second.label) == ("v1", "Mart başvuruları")
        assert received == [
            {"user_id": user.id, "resume_version_id": first.id},
            {"user_id": user.id, "resume_version_id": second.id},
        ]
        data = dict(resume.data)
        data["basics"] = {**data["basics"], "name": "Değişti"}
        resume.data = data
        db.session.commit()
        db.session.refresh(first)
        assert first.data["basics"]["name"] == "Ayşe Yılmaz"

    def test_create_version_of_other_users_resume_is_404(self, user, other_user):
        resume = factories.make_resume(other_user)
        with pytest.raises(Exception) as caught:
            service.create_version(user.id, resume.id)
        assert getattr(caught.value, "code", None) == 404
        assert db.session.scalars(db.select(ResumeVersion)).first() is None

    def test_default_resume_prefers_base_then_latest(self, user, other_user):
        assert service.default_resume(user.id) is None
        factories.make_resume(other_user, is_base=True)
        first = factories.make_resume(user, name="İlk")
        assert service.default_resume(user.id).id == first.id
        base = factories.make_resume(user, name="Temel", is_base=True)
        factories.make_resume(user, name="Sonraki")
        assert service.default_resume(user.id).id == base.id


class TestSchema:
    def test_load_is_lenient_and_dump_is_stable(self):
        model = schema.load({"basics": {"name": "A" * 500, "email": 5}, "work": "bozuk", "bilinmeyen": 1})
        assert model.work == []
        dumped = schema.dump(schema.load(FULL_DATA))
        assert schema.dump(schema.load(dumped)) == dumped

    def test_strict_load_reports_turkish_message(self):
        with pytest.raises(DomainError) as caught:
            schema.load({"work": [{"startDate": "2022-13"}]}, strict=True)
        assert "YYYY" in caught.value.message

    def test_repair_truncates_long_text_and_drops_bad_dates(self):
        model, problem = schema.repair(
            {
                "basics": {"name": "A" * 5000},
                "work": [{"position": "Uzman", "startDate": "2022-0", "endDate": "2023-05"}],
            }
        )
        assert problem
        assert 0 < len(model.basics.name) < 5000
        assert (model.work[0].position, model.work[0].startDate, model.work[0].endDate) == (
            "Uzman",
            "",
            "2023-05",
        )

    def test_control_characters_are_removed(self):
        model = schema.load({"basics": {"name": "Ay\x00şe\x1b Yılmaz\u2028"}})
        assert model.basics.name == "Ayşe Yılmaz"

    def test_entry_limits(self):
        model, problem = schema.repair(
            {"work": [{"position": f"İş {n}"} for n in range(schema.MAX_ENTRIES + 20)]}
        )
        assert len(model.work) <= schema.MAX_ENTRIES
        assert problem


class TestDocument:
    def test_language_changes_headings_and_dates(self):
        tr = pdf.document_for({**FULL_DATA, "meta": {"language": "tr"}})
        en = pdf.document_for({**FULL_DATA, "meta": {"language": "en"}})
        assert [s.title for s in tr.sections][:2] == ["Özet", "Deneyim"]
        assert [s.title for s in en.sections][:2] == ["Summary", "Experience"]
        assert "Nis 2019 – Devam ediyor" in document.plain_text(tr)
        assert "Apr 2019 – Present" in document.plain_text(en)

    def test_section_order_and_hidden_are_per_resume(self):
        data = {**FULL_DATA, "meta": {"sectionOrder": ["skills", "work"], "hidden": ["education"]}}
        keys = [section.key for section in pdf.document_for(data).sections]
        assert keys[:2] == ["skills", "work"]
        assert "education" not in keys
        assert "education" in [s.key for s in pdf.document_for(data, include_hidden=True).sections]
        assert "custom:uye1" in keys

    def test_template_default_order(self):
        expert = [s.key for s in pdf.document_for({**FULL_DATA, "meta": {"template": "expert"}}).sections]
        classic = [s.key for s in pdf.document_for({**FULL_DATA, "meta": {"template": "classic"}}).sections]
        assert expert.index("certificates") < expert.index("work")
        assert classic.index("work") < classic.index("certificates")

    def test_unsafe_links_are_dropped(self):
        assert document.safe_url("javascript:alert(1)") == ""
        assert document.safe_url("data:text/html,x") == ""
        assert document.safe_url("https://ornek.example") == "https://ornek.example"
        assert document.safe_url("mailto:a@example.com") == "mailto:a@example.com"
        data = {"basics": {"name": "A", "url": "javascript:alert(1)"}}
        assert all("javascript" not in (c.url or "") for c in pdf.document_for(data).contacts)

    def test_safe_lists_fall_back_to_defaults(self):
        assert pdf.template_for("../../etc/passwd").key == pdf.DEFAULT_TEMPLATE
        assert pdf.accent_for("#ff0000; }") == pdf.accent_for(pdf.DEFAULT_ACCENT)
        assert pdf.font_for("Comic Sans").key == pdf.DEFAULT_FONT
        assert len(pdf.TEMPLATES) >= 4

    def test_format_dates(self):
        assert sections.format_date("2022-03", "tr") == "Mar 2022"
        assert sections.format_date("2022", "en") == "2022"
        assert sections.format_date("", "tr") == ""


class TestDates:
    @pytest.mark.parametrize(
        ("line", "start", "end", "ongoing"),
        [
            ("Mart 2021 – Halen", "2021-03", "", True),
            ("Ocak 2019 - Aralık 2020", "2019-01", "2020-12", False),
            ("03/2019 - 06/2021", "2019-03", "2021-06", False),
            ("2019-2021", "2019", "2021", False),
            ("2013 - 2017", "2013", "2017", False),
            ("Jan 2020 – Present", "2020-01", "", True),
            ("September 2018 to June 2019", "2018-09", "2019-06", False),
            ("15.03.2019 - 01.02.2021", "2019-03", "2021-02", False),
        ],
    )
    def test_find_range(self, line, start, end, ongoing):
        found = dates.find_range(line)
        assert found is not None, line
        assert (found.start, found.end, found.ongoing) == (start, end, ongoing)

    def test_non_dates_are_ignored(self):
        assert dates.find_range("Ekibi yönettim") is None
        assert dates.find_range("ISO 27001 belgesi") is None

    def test_range_styles_and_months(self):
        styles = dates.range_styles("Mart 2021 – Halen\n03/2019 - 06/2021\n2013 - 2017\nmetin")
        assert dict(styles) == {dates.STYLE_MONTH_NAME: 1, dates.STYLE_NUMERIC: 1, dates.STYLE_YEAR: 1}
        assert dates.months_between("2019-12", "2021-03") == 15
        assert dates.months_between("2019", "2021-03") is None


RESUME_TEXT = """Zeynep Kaya
Muhasebe Uzmanı
zeynep.kaya@example.com | +90 555 111 22 33 | İzmir
linkedin.com/in/zeynepkaya

ÖZET
On yıllık deneyimli muhasebe uzmanı. Aylık kapanış ve raporlama süreçlerini yönetir.

DENEYİM
Muhasebe Uzmanı — Örnek Lojistik A.Ş.
Mart 2021 – Halen
• Aylık kapanış süresini 8 günden 5 güne indirdim
• 12 kişilik ekibin bordro sürecini yürüttüm

Muhasebe Elemanı
Deneme Ticaret Ltd. Şti.
Ocak 2017 - Şubat 2021
- Aylık 300 faturayı işledim

EĞİTİM
Dokuz Eylül Üniversitesi, İşletme (Lisans)
2013 - 2017

BECERİLER
Araçlar: Logo Tiger, SAP, Excel
Bordro, Finansal raporlama

SERTİFİKALAR
SMMM Ruhsatı, TÜRMOB, 2019

DİLLER
İngilizce (B2), Almanca (A2)

HOBİLER
Satranç
"""


class TestParser:
    def test_turkish_resume(self):
        result = parser.parse_resume_text(RESUME_TEXT)
        data = result.data
        assert result.language == "tr"
        basics = data["basics"]
        assert (basics["name"], basics["label"]) == ("Zeynep Kaya", "Muhasebe Uzmanı")
        assert basics["email"] == "zeynep.kaya@example.com"
        assert basics["phone"].replace(" ", "") == "+905551112233"
        assert basics["profiles"][0]["url"].endswith("linkedin.com/in/zeynepkaya")
        assert basics["summary"].startswith("On yıllık deneyimli")

        first, second = data["work"]
        assert (first["position"], first["name"]) == ("Muhasebe Uzmanı", "Örnek Lojistik A.Ş.")
        assert (first["startDate"], first["endDate"]) == ("2021-03", "")
        assert first["highlights"] == [
            "Aylık kapanış süresini 8 günden 5 güne indirdim",
            "12 kişilik ekibin bordro sürecini yürüttüm",
        ]
        assert (second["position"], second["name"]) == ("Muhasebe Elemanı", "Deneme Ticaret Ltd. Şti.")
        assert (second["startDate"], second["endDate"]) == ("2017-01", "2021-02")
        assert second["highlights"] == ["Aylık 300 faturayı işledim"]

        education = data["education"][0]
        assert education["institution"] == "Dokuz Eylül Üniversitesi"
        assert education["area"] == "İşletme"
        assert (education["startDate"], education["endDate"]) == ("2013", "2017")

        keywords = [keyword for group in data["skills"] for keyword in group["keywords"]]
        assert {"Logo Tiger", "SAP", "Excel", "Bordro", "Finansal raporlama"} <= set(keywords)
        assert data["certificates"][0]["name"].startswith("SMMM Ruhsatı")
        assert [item["language"] for item in data["languages"]] == ["İngilizce", "Almanca"]
        assert data["custom"][0]["title"].lower().startswith("hobi")
        assert {"summary", "work", "education", "skills"} <= set(result.found_sections)
        # Ayrıştırılan veri şemaya uyar.
        schema.load(data, strict=True)

    def test_english_resume(self):
        text = (
            "John Smith\nWarehouse Supervisor\njohn@example.com\n\nSUMMARY\nTen years in logistics "
            "operations and team leadership across two distribution centres.\n\nEXPERIENCE\n"
            "Warehouse Supervisor at Example Logistics\nJan 2020 – Present\n• Led a team of 14\n\n"
            "EDUCATION\nState University, Business\n2010 - 2014\n"
        )
        result = parser.parse_resume_text(text)
        assert result.language == "en"
        work = result.data["work"][0]
        assert (work["position"], work["name"], work["startDate"]) == (
            "Warehouse Supervisor",
            "Example Logistics",
            "2020-01",
        )

    def test_too_short_text_warns(self):
        result = parser.parse_resume_text("kısa")
        assert any(w["level"] == "error" for w in result.warnings)

    def test_text_without_headings_warns_but_keeps_contact(self):
        text = "Ali Veli\nali@example.com\n" + "Çeşitli işlerde çalıştım ve pek çok görev üstlendim. " * 4
        result = parser.parse_resume_text(text)
        assert result.data["basics"]["email"] == "ali@example.com"
        assert result.warnings

    def test_heading_and_bullet_helpers(self):
        assert parser.heading_key("İŞ DENEYİMİ") == "work"
        assert parser.heading_key("Education") == "education"
        assert parser.heading_key("Rastgele satır") is None
        assert parser.is_bullet("• madde")
        assert parser.is_bullet("- madde")
        assert not parser.is_bullet("madde")
        assert parser.strip_bullet("•  madde") == "madde"


class TestDiffAndHints:
    def test_diff_marks_added_changed_and_removed_lines(self):
        other = copy.deepcopy(FULL_DATA)
        other["basics"]["summary"] = "Yoğun bakım ve acil serviste sekiz yıl çalıştım."
        other["work"][0]["highlights"].append("Yeni personelin oryantasyonunu yürüttüm")
        other["languages"] = []
        diff = diffing.diff_resumes(FULL_DATA, other)
        assert diff.changed
        assert diff.count("add") >= 1
        assert diff.count("remove") >= 1
        assert diff.count("change") >= 1
        by_key = {section.key: section for section in diff.sections}
        assert any(row.kind == "add" and "oryantasyon" in row.right for row in by_key["work"].rows)
        assert all(row.kind == "remove" for row in by_key["languages"].rows)
        assert not diffing.diff_resumes(FULL_DATA, copy.deepcopy(FULL_DATA)).changed

    def test_completeness_hints(self):
        empty = completeness.evaluate(schema.load({}))
        assert empty.passed < empty.total
        assert {hint.section for hint in empty.hints} >= {"basics", "work"}
        full = completeness.evaluate(schema.load(FULL_DATA))
        assert full.passed > empty.passed
        assert completeness.without_numbers(["Ekibi yönettim", "5 kişiyi eğittim"]) == ["Ekibi yönettim"]


class TestMutations:
    def test_first_resume_becomes_base_and_is_prefilled(self, user):
        first = service.create_resume(user.id, name="İlk", language="tr", template_key="classic")
        second = service.create_resume(user.id, name="İkinci", language="en", template_key="yok")
        assert (first.is_base, second.is_base) == (True, False)
        assert first.data["basics"]["email"] == user.email
        assert second.template_key == pdf.DEFAULT_TEMPLATE

    def test_tailored_copy_of_copy_points_to_root(self, user):
        base = factories.make_resume(user, name="Temel", is_base=True)
        child = service.create_tailored(user.id, base.id, job_title="Analist", company="Örnek A.Ş.")
        grandchild = service.create_tailored(user.id, child.id, job_title="Uzman")
        assert (child.parent_id, grandchild.parent_id) == (base.id, base.id)
        assert child.name == "Temel · Örnek A.Ş."
        parent, copy_, _diff = service.diff_with_parent(user.id, grandchild.id)
        assert (parent.id, copy_.id) == (base.id, grandchild.id)

    def test_delete_resume_keeps_versions_used_elsewhere_consistent(self, user):
        resume = factories.make_resume(user)
        factories.make_resume_version(resume)
        counts = service.delete_counts(user.id, resume)
        assert counts.versions == 1
        service.delete_resume(user.id, resume.id)
        assert db.session.scalars(db.select(Resume)).first() is None
        assert db.session.scalars(db.select(ResumeVersion)).first() is None

    def test_update_section_caps_rows(self, user):
        resume = factories.make_resume(user)
        form = {f"items-{n}-position": f"İş {n}" for n in range(schema.MAX_ENTRIES + 30)}
        updated, _problem = service.update_section(user.id, resume.id, "work", form)
        assert len(updated.data["work"]) == schema.MAX_ENTRIES

    def test_unknown_section_and_op_are_rejected(self, user):
        resume = factories.make_resume(user)
        with pytest.raises(Exception):  # noqa: B017 - 404 ya da DomainError; ikisi de kayıt değiştirmez
            service.update_section(user.id, resume.id, "yok", {})
        with pytest.raises(Exception):  # noqa: B017
            service.toggle_section(user.id, resume.id, "basics")
        db.session.refresh(resume)
        assert "meta" not in resume.data

    def test_custom_section_limit(self, user):
        resume = factories.make_resume(user)
        for number in range(schema.MAX_CUSTOM_SECTIONS):
            service.add_custom_section(user.id, resume.id, f"Bölüm {number}")
        with pytest.raises(DomainError):
            service.add_custom_section(user.id, resume.id, "Fazla")

    def test_download_name_is_ascii_slug(self):
        assert service.download_name({"basics": {"name": "Ayşe Yılmaz"}}, "CV", "pdf") == "ayse-yilmaz-cv.pdf"
        assert service.download_name({}, "Genel CV", "docx").endswith(".docx")

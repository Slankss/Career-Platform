"""Beceri sözlüğü (`core.skills`) ve kariyer profili (`core.profile`): meslekten bağımsız çalışmalı."""

from __future__ import annotations

import time

import pytest

from app.core import prefs, profile, skills
from app.core.profile import CareerProfile


def names(text: str, user_id: int | None = None) -> list[str]:
    return skills.skill_names(text, user_id)


class TestDictionary:
    def test_dictionary_is_broad_and_consistent(self):
        assert len(skills.all_skills()) >= 900
        assert skills.dictionary_conflicts() == []

    def test_every_domain_has_entries(self):
        for domain, label in skills.DOMAINS.items():
            assert label
            assert len(skills.all_skills(domain)) >= 25, domain

    def test_required_domains_exist(self):
        assert set(skills.DOMAINS) >= {
            "software",
            "cybersecurity",
            "data_ai",
            "cloud_infra",
            "design",
            "product_project",
            "marketing",
            "sales",
            "finance",
            "hr",
            "legal",
            "operations",
            "engineering",
            "healthcare",
            "education",
            "general",
            "languages",
            "certifications",
        }

    def test_no_single_profession_dominates(self):
        """Platform yalnız yazılımcılar için değildir: yazılım dışı alanlar sözlüğün çoğunluğudur."""
        total = len(skills.all_skills())
        software = len(skills.all_skills("software"))
        assert software / total < 0.25
        assert len(skills.all_skills("cybersecurity")) >= 150
        assert len(skills.all_skills("certifications")) >= 80

    def test_canonical_names_and_domains(self):
        assert skills.canonical("k8s") == "Kubernetes"
        assert skills.canonical("JS") == "JavaScript"
        assert skills.canonical("sızma testi") == "Penetration testing"
        assert skills.canonical("böyle bir şey yok") is None
        assert skills.domain_of("Splunk") == "cybersecurity"
        assert skills.domain_of("CISSP") == "certifications"
        assert skills.domain_of("Bordro") == "hr"
        assert skills.domain_label("cybersecurity") == "Siber güvenlik"
        assert skills.domain_label("custom") == "Kendi terimlerim"

    def test_search_for_autocomplete(self):
        assert skills.search_skills("muh", 5)[0].name == "Muhasebe"
        assert skills.search_skills("pen", 5, domain="cybersecurity")[0].name == "Penetration testing"
        assert skills.search_skills("ISIK") == skills.search_skills("ışık")
        assert skills.search_skills("") == []
        assert len(skills.search_skills("a", 7)) == 7

    def test_extraction_is_fast_on_long_text(self):
        text = ("Python, Splunk, muhasebe, bordro, hasta bakımı ve proje yönetimi deneyimi. " * 400)[:50_000]
        started = time.perf_counter()
        hits = skills.extract_skills(text)
        assert time.perf_counter() - started < 3
        assert {hit.name for hit in hits} >= {"Python", "Splunk", "Muhasebe", "Bordro", "Hasta bakımı"}


class TestSoftware:
    def test_common_stack(self):
        text = (
            "Python, Django ve PostgreSQL ile REST API geliştirdim. "
            "Docker ve Kubernetes'e hakimim; CI/CD kurdum."
        )
        assert names(text) == ["Python", "Django", "PostgreSQL", "REST API", "Docker", "Kubernetes", "CI/CD"]

    def test_names_with_symbols(self):
        text = "C++, C# ve .NET Core; Node.js, Next.js, Vue.js; TypeScript."
        assert names(text) == ["C++", "C#", ".NET", "Node.js", "Next.js", "Vue.js", "TypeScript"]

    def test_longest_match_wins(self):
        assert names("react native ve React") == ["React Native", "React"]
        assert names("JavaScript") == ["JavaScript"]
        assert "Java" not in names("JavaScript ve TypeScript")

    def test_aliases_collapse_to_one_canonical_name_with_count(self):
        hits = skills.extract_skills("javascript JavaScript JS")
        assert [(hit.name, hit.count) for hit in hits] == [("JavaScript", 3)]

    def test_all_occurrences_keep_positions(self):
        text = "Python python PYTHON Django"
        hits = skills.extract_skills(text, all_occurrences=True)
        assert [(hit.name, hit.matched) for hit in hits] == [
            ("Python", "Python"),
            ("Python", "python"),
            ("Python", "PYTHON"),
            ("Django", "Django"),
        ]
        for hit in hits:
            assert text[hit.start : hit.end] == hit.matched


class TestCybersecurity:
    def test_soc_analyst_text(self):
        text = (
            "SOC analisti olarak Splunk ve QRadar üzerinde SIEM kuralları yazdım, "
            "olay müdahalesi (IR) yürüttüm. "
            "MITRE ATT&CK, Burp Suite, Nessus, sızma testi."
        )
        found = names(text)
        assert found == [
            "SOC",
            "Splunk",
            "IBM QRadar",
            "SIEM",
            "Incident response",
            "MITRE ATT&CK",
            "Burp Suite",
            "Nessus",
            "Penetration testing",
        ]
        assert {skills.domain_of(name) for name in found} == {"cybersecurity"}

    def test_short_acronyms_need_exact_case(self):
        assert names("SOC") == ["SOC"]
        assert names("soc") == []
        assert names("IR") == ["Incident response"]


class TestCertifications:
    def test_security_and_management_certificates(self):
        text = (
            "CISSP, CEH, OSCP ve CompTIA Security+ sertifikalarım var. "
            "ISO 27001 baş denetçi, PMP, ITIL 4 Foundation."
        )
        found = names(text)
        assert found[:4] == ["CISSP", "CEH", "OSCP", "CompTIA Security+"]
        assert {"ISO 27001 Lead Auditor", "PMP", "ITIL"} <= set(found)
        assert all(skills.domain_of(name) == "certifications" for name in found[:4])


class TestOtherProfessions:
    @pytest.mark.parametrize(
        ("text", "expected", "domain"),
        [
            (
                "Muhasebede 5 yıl: e-fatura, KDV beyannamesi, Logo Tiger, bilanço, IFRS.",
                ["Muhasebe", "E-fatura", "KDV", "Logo Tiger", "Mali tablolar", "IFRS"],
                "finance",
            ),
            (
                "Yoğun bakım hemşiresi; hasta bakımı, ilaç uygulama, triyaj.",
                ["Yoğun bakım", "Hemşirelik", "Hasta bakımı", "İlaç uygulama", "Triyaj"],
                "healthcare",
            ),
            (
                "İşe alım, bordro, performans yönetimi, İK süreçleri",
                ["İşe alım", "Bordro", "Performans yönetimi", "İnsan kaynakları"],
                "hr",
            ),
            (
                "Sözleşme hukuku, KVKK, GDPR uyumu, dava takibi",
                ["Sözleşmeler hukuku", "KVKK", "GDPR", "Dava takibi"],
                "legal",
            ),
            (
                "AutoCAD, SolidWorks, statik hesap, şantiye yönetimi",
                ["AutoCAD", "SolidWorks", "Yapısal analiz", "Şantiye yönetimi"],
                "engineering",
            ),
            (
                "Figma, Adobe Photoshop, kullanıcı araştırması, wireframe",
                ["Figma", "Adobe Photoshop", "Kullanıcı araştırması", "Wireframe"],
                "design",
            ),
        ],
    )
    def test_domain_texts(self, text, expected, domain):
        found = names(text)
        assert found == expected
        domains = [skills.domain_of(name) for name in found]
        assert domains.count(domain) >= 2
        assert "software" not in domains

    def test_marketing_text(self):
        text = "Dijital pazarlama: SEO, Google Ads, Google Analytics 4, içerik pazarlaması, CRM (HubSpot)"
        assert names(text) == [
            "Dijital pazarlama",
            "SEO",
            "Google Ads",
            "Google Analytics",
            "İçerik pazarlaması",
            "CRM",
            "HubSpot",
        ]

    def test_languages(self):
        assert names("İngilizce (C1), Almanca") == ["İngilizce", "Almanca"]


class TestTurkishText:
    def test_suffixes_and_apostrophes(self):
        assert names("KUBERNETES'TE, python'la, DOCKER'da, sql'i") == [
            "Kubernetes",
            "Python",
            "Docker",
            "SQL",
        ]
        assert names("AWS'de çalıştım") == ["AWS"]
        assert names("MUHASEBEDE deneyim") == ["Muhasebe"]

    def test_dotted_and_dotless_i(self):
        assert names("INSAN KAYNAKLARI") == names("insan kaynakları") == ["İnsan kaynakları"]
        assert names("İSTATİSTİK") == ["İstatistik"]

    def test_matched_text_is_the_original_slice(self):
        hit = skills.extract_skills("Deneyim: Kubernetes'e geçiş")[0]
        assert (hit.name, hit.matched) == ("Kubernetes", "Kubernetes")


class TestAmbiguity:
    def test_common_words_are_not_skills(self):
        assert names("Let's go to the market. I need a rest.") == []
        assert names("go") == []
        assert names("C. Yılmaz ile görüştüm") == []

    def test_ambiguous_terms_match_with_supporting_context(self):
        assert names("Go ile mikroservis yazdım, Rust öğreniyorum.") == ["Go", "Microservices", "Rust"]
        assert names("R ve Python ile istatistiksel analiz")[:2] == ["R", "Python"]

    def test_single_term_input_is_accepted_as_is(self):
        """Beceri alanına tek başına yazılan belirsiz terim (etiket girişi) kabul edilir."""
        assert names("Go") == ["Go"]
        assert names("R") == ["R"]
        assert names("C") == ["C"]

    def test_empty_inputs(self):
        assert skills.extract_skills("") == []
        assert skills.extract_skills(None) == []
        assert skills.extract_skills("   \n\t ") == []
        assert skills.extract_skills("😀 ☕ —") == []


class TestCustomTerms:
    def test_user_terms_are_matched_only_for_that_user(self, user, other_user):
        prefs.set_pref(user.id, skills.CUSTOM_PREFERENCE_KEY, ["Zettelkasten", "Kovan denetimi"])
        text = "Zettelkasten yöntemi ve kovan denetiminde deneyim, ayrıca Python."
        hits = skills.extract_skills(text, user.id)
        assert [(hit.name, hit.domain) for hit in hits] == [
            ("Zettelkasten", "custom"),
            ("Kovan denetimi", "custom"),
            ("Python", "software"),
        ]
        assert names(text, other_user.id) == ["Python"]
        assert names(text) == ["Python"]

    def test_custom_term_with_aliases(self, user):
        prefs.set_pref(
            user.id,
            skills.CUSTOM_PREFERENCE_KEY,
            [{"name": "Gümrük müşavirliği", "aliases": ["customs brokerage"]}],
        )
        assert names("Customs brokerage experience", user.id) == ["Gümrük müşavirliği"]

    def test_malformed_preference_is_ignored(self, user):
        prefs.set_pref(user.id, skills.CUSTOM_PREFERENCE_KEY, {"liste": "değil"})
        assert names("Python", user.id) == ["Python"]
        prefs.set_pref(
            user.id, skills.CUSTOM_PREFERENCE_KEY, [None, 5, "", "   ", {"ad": "x"}, "Lojistik 4.0"]
        )
        assert names("Lojistik 4.0 ve Python", user.id) == ["Lojistik 4.0", "Python"]


class TestKeywordFallback:
    """Sözlükte olmayan alanlar için istatistiksel yedek yöntem."""

    def test_english_text_outside_dictionary(self):
        text = (
            "We are looking for a marine biologist. The marine biologist will study coral reefs, "
            "coral bleaching and reef ecosystems in the field."
        )
        keywords = skills.extract_keywords(text, 6)
        assert keywords[0] == "marine biologist"
        assert "coral" in keywords
        assert not {"the", "and", "we", "are", "for", "will"} & set(keywords)

    def test_turkish_text_outside_dictionary(self):
        text = (
            "Kaynakçı aranıyor. Argon kaynağı ve gazaltı kaynağı yapabilen, "
            "argon kaynağı sertifikalı kaynakçı."
        )
        keywords = skills.extract_keywords(text, 6)
        assert keywords[0] == "argon kaynağı"
        assert "kaynakçı" in keywords
        assert not {"ve", "ile", "bir"} & set(keywords)

    def test_limit_and_empty(self):
        assert skills.extract_keywords("", 5) == []
        assert skills.extract_keywords(None, 5) == []
        assert len(skills.extract_keywords("alfa beta gama delta epsilon zeta eta teta", 3)) == 3

    def test_fallback_covers_what_the_dictionary_misses(self):
        text = "Arıcılık deneyimi: kovan bakımı, ana arı yetiştiriciliği, kovan bakımı ve bal hasadı."
        assert names(text) == []
        assert "kovan bakımı" in skills.extract_keywords(text, 5)


class TestCareerProfile:
    def test_empty_profile_is_the_default(self, user):
        loaded = profile.get_career_profile(user.id)
        assert loaded == CareerProfile()
        assert loaded.is_complete is False
        assert loaded.skills == []

    def test_round_trip_for_a_security_specialist(self, user):
        saved = CareerProfile(
            domains=["cybersecurity", "cloud_infra"],
            target_titles=["SOC Analisti", "Siber Güvenlik Uzmanı"],
            seniority="mid",
            skills=["Splunk", "SIEM", "Incident response"],
            locations=["İstanbul", "Ankara"],
            countries=["tr", "DE"],
            workplace_types=["remote", "hybrid"],
            employment_types=["full_time"],
            languages=["Türkçe", "İngilizce"],
            salary_min=90000,
            salary_currency="try",
            exclude_keywords=["stajyer"],
        )
        profile.set_career_profile(user.id, saved)
        loaded = profile.get_career_profile(user.id)
        assert loaded == saved
        assert loaded.countries == ["TR", "DE"]
        assert loaded.salary_currency == "TRY"
        assert loaded.is_complete is True

    def test_round_trip_for_a_non_technical_profile(self, user):
        saved = CareerProfile(
            domains=["finance"], target_titles=["Muhasebe Uzmanı"], skills=["Muhasebe", "E-fatura"]
        )
        profile.set_career_profile(user.id, saved)
        loaded = profile.get_career_profile(user.id)
        assert loaded.domains == ["finance"]
        assert loaded.is_complete is True

    def test_profiles_are_per_user(self, user, other_user):
        profile.set_career_profile(user.id, CareerProfile(skills=["Python"]))
        assert profile.get_career_profile(other_user.id).skills == []

    def test_values_are_cleaned(self):
        cleaned = CareerProfile(
            domains=["Cybersecurity", "uzay madenciliği"],
            target_titles=["  Hemşire  ", "", "hemşire", None],
            seniority="çok kıdemli",
            workplace_types=["remote", "ay üssü", "unknown"],
            employment_types=["FULL_TIME", "gönüllü"],
            countries=["tr", "Türkiye", "1x"],
            salary_currency="lira",
        )
        assert cleaned.domains == ["cybersecurity"]
        assert cleaned.target_titles == ["Hemşire"]
        assert cleaned.seniority is None
        assert cleaned.workplace_types == ["remote"]
        assert cleaned.employment_types == ["full_time"]
        assert cleaned.countries == ["TR"]
        assert cleaned.salary_currency is None

    def test_is_complete_needs_target_and_skills(self):
        assert not CareerProfile(skills=["Muhasebe"]).is_complete
        assert not CareerProfile(target_titles=["Avukat"]).is_complete
        assert CareerProfile(target_titles=["Avukat"], skills=["Dava takibi"]).is_complete
        assert CareerProfile(domains=["legal"], skills=["Dava takibi"]).is_complete

    def test_corrupt_stored_value_yields_empty_profile(self, user):
        prefs.set_pref(user.id, profile.PREFERENCE_KEY, "bozuk")
        assert profile.get_career_profile(user.id) == CareerProfile()
        prefs.set_pref(user.id, profile.PREFERENCE_KEY, {"salary_min": -5})
        assert profile.get_career_profile(user.id) == CareerProfile()

    def test_unknown_stored_keys_are_ignored(self, user):
        prefs.set_pref(
            user.id, profile.PREFERENCE_KEY, {"skills": ["SQL"], "eski_alan": 1, "is_complete": True}
        )
        loaded = profile.get_career_profile(user.id)
        assert loaded.skills == ["SQL"]
        assert loaded.is_complete is False

    def test_default_profile_assumes_no_profession(self):
        empty = CareerProfile()
        assert empty.domains == []
        assert empty.target_titles == []
        assert empty.skills == []

"""Ön yazı modülünün öteki modüllerle birleştiği yerler: belge dili, bağlantılar, önizleme, önbellek.

Hiçbir karşı modül sahtesiyle değiştirilmez; yalnız çağrı saymak için gerçek işlevi saran sayaç kullanılır.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from app.core.enums import Language
from app.extensions import db
from app.models.cover_letter import CoverLetter
from app.modules import cover_letters
from app.modules.community import registry
from app.modules.community import service as community
from app.modules.cover_letters import bridge, facts, service
from app.modules.settings import service as settings_service
from tests import factories

MODULE_DIR = Path(cover_letters.__file__).parent
ENDPOINT_RE = re.compile(r"""(?:url_for|endpoint_exists)\(\s*["']([a-z_]+\.[a-z_0-9]+)["']""")
NAV_ENDPOINT_RE = re.compile(r"""(?:endpoint=|NavLink\([^,]+,\s*)["']([a-z_]+\.[a-z_0-9]+)["']""")


@pytest.fixture
def as_user(client, login, user):
    return login(client, user)


def _english_documents(user) -> None:
    settings_service.update_profile(
        user.id, display_name=user.display_name, timezone=user.timezone, language="en"
    )


class TestEndpointNames:
    def test_every_linked_endpoint_is_registered(self, app):
        """Şablonlarda ve uçlarda adı geçen her uç (başka modüllerinkiler dahil) gerçekten kayıtlı."""
        found: dict[str, str] = {}
        for path in sorted(MODULE_DIR.rglob("*")):
            if path.suffix not in {".html", ".py"}:
                continue
            text = path.read_text(encoding="utf-8")
            for pattern in (ENDPOINT_RE, NAV_ENDPOINT_RE):
                for name in pattern.findall(text):
                    found.setdefault(name, path.name)
        assert {"settings.ai", "jobs.detail", "companies.detail", "applications.detail"} <= set(found)
        missing = {name: where for name, where in found.items() if name not in app.view_functions}
        assert not missing, f"kayıtlı olmayan uçlar: {missing}"

    def test_contract_query_parameters_reach_the_new_page(self, as_user, user, resume):
        """ARCHITECTURE bölüm 8: `cover_letters.new?job_id=&application_id=&company_id=`."""
        company = factories.make_company(user, "Kuzey Gıda")
        job = factories.make_job(None, "Depo Sorumlusu", company_name="Kuzey Gıda")
        application = factories.make_application(user, title="Depo Sorumlusu", job_id=job.id)
        for query in (f"job_id={job.id}", f"company_id={company.id}", f"application_id={application.id}"):
            response = as_user.get(f"/cover-letters/new?{query}")
            assert response.status_code == 200
            assert "Belirli bir ilan ya da şirket seçilmedi" not in response.get_data(as_text=True)

    def test_detail_links_to_the_real_records(self, as_user, user, resume):
        company = factories.make_company(user, "Kuzey Gıda")
        job = factories.make_job(None, "Depo Sorumlusu", company_name="Kuzey Gıda")
        application = factories.make_application(user, title="Depo Sorumlusu", job_id=job.id)
        letter = service.create_letter(user.id, application_id=application.id, company_id=company.id)
        text = as_user.get(f"/cover-letters/{letter.id}").get_data(as_text=True)
        for href in (f"/jobs/{job.id}", f"/companies/{company.id}", f"/applications/{application.id}"):
            assert f'href="{href}"' in text
            assert as_user.get(href).status_code == 200


class TestOneWordForTheCv:
    """Ürünün her yerinde belgenin adı "CV"dir; ön yazı ekranları "özgeçmiş" demez.

    Üretilen mektup metni ("Özgeçmişim ektedir.") bunun dışındadır: o, kullanıcının imzalayacağı
    doğal yazı dilidir ve `generator.py` ile `service.py` içindeki şablon gövdesinde durur.
    """

    def test_templates_and_form_labels_say_cv(self):
        offenders = []
        paths = [*sorted((MODULE_DIR / "templates").rglob("*.html")), MODULE_DIR / "forms.py"]
        for path in paths:
            for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
                if "özgeçmiş" in line.lower() or "ÖZGEÇMİŞ" in line:
                    offenders.append(f"{path.name}:{number}")
        assert offenders == []

    def test_pages_say_cv(self, as_user, user, resume):
        letter = service.create_letter(user.id)
        letter.body = "Sayın yetkili,\n\nBaşvurmak istiyorum."
        db.session.commit()
        for path in ("/cover-letters/", "/cover-letters/new", f"/cover-letters/{letter.id}"):
            response = as_user.get(path)
            assert response.status_code == 200
            assert "zgeçmiş" not in response.get_data(as_text=True), path

    def test_generated_letter_keeps_natural_prose(self, user, resume):
        assert "Özgeçmişim ektedir" in service.create_letter(user.id, language="tr").body


class TestLlmSettingsLink:
    def test_disabled_hint_links_to_the_ai_settings_page(self, as_user, user, resume):
        letter = service.create_letter(user.id)
        text = as_user.get(f"/cover-letters/{letter.id}").get_data(as_text=True)
        assert "Yapay zekâ yardımı kapalı" in text
        assert 'href="/settings/ai"' in text
        assert as_user.get("/settings/ai").status_code == 200

    def test_no_hint_when_enabled(self, as_user, user, resume, fake_llm):
        letter = service.create_letter(user.id)
        text = as_user.get(f"/cover-letters/{letter.id}").get_data(as_text=True)
        assert "Yapay zekâ yardımı kapalı" not in text


class TestDocumentLanguage:
    def test_service_default_follows_the_setting(self, user, other_user, resume):
        assert service.create_letter(user.id).language == Language.TR
        _english_documents(user)
        assert service.create_letter(user.id).language == Language.EN
        assert service.create_letter(other_user.id).language == Language.TR

    def test_explicit_language_wins(self, user, resume):
        _english_documents(user)
        assert service.create_letter(user.id, language="tr").language == Language.TR

    def test_english_default_writes_an_english_draft(self, user, resume):
        _english_documents(user)
        letter = service.create_letter(user.id)
        assert "Dear" in letter.body

    def test_new_form_preselects_the_setting(self, as_user, user, resume):
        text = as_user.get("/cover-letters/new").get_data(as_text=True)
        assert re.search(r'<option[^>]*selected[^>]*value="tr"|<option[^>]*value="tr"[^>]*selected', text)
        _english_documents(user)
        text = as_user.get("/cover-letters/new").get_data(as_text=True)
        assert re.search(r'<option[^>]*selected[^>]*value="en"|<option[^>]*value="en"[^>]*selected', text)

    def test_posted_language_is_kept(self, as_user, user, resume):
        _english_documents(user)
        response = as_user.post(
            "/cover-letters/new",
            data={"mode": service.MODE_DRAFT, "language": "tr", "tone": "formal", "length": "medium"},
        )
        assert response.status_code == 302
        letter = db.session.scalars(db.select(CoverLetter).order_by(CoverLetter.id.desc())).first()
        assert letter.language == Language.TR


class TestCommunityPreview:
    def test_kind_has_a_preview(self, app):
        assert registry.get_kind("cover_letter").preview_fn is not None

    def test_preview_shows_text_and_style_only(self, client, login, user, other_user, resume):
        company = factories.make_company(user, "Gizli Şirket AŞ")
        letter = service.create_letter(user.id, company_id=company.id, title="Paylaşılan yazı")
        service.update_letter(user.id, letter.id, title="Paylaşılan yazı", body="Eski gizli sürüm metni.")
        service.update_letter(user.id, letter.id, title="Paylaşılan yazı", body="Yayınlanan temiz metin.")
        community.publish(user.id, "cover_letter", letter.id)
        fields = dict(registry.get_kind("cover_letter").preview_of(letter))
        assert fields == {
            "Tür": "Ön yazı",
            "Dil": "Türkçe",
            "Ton": "Resmî",
            "Uzunluk": fields["Uzunluk"],
            "Metin": "Yayınlanan temiz metin.",
        }
        login(client, other_user)
        response = client.get(f"/community/cover_letter/{letter.id}")
        assert response.status_code == 200
        text = response.get_data(as_text=True)
        assert "Yayınlanan temiz metin." in text
        assert "Eski gizli sürüm metni." not in text
        assert "Gizli Şirket" not in text

    def test_private_letter_has_no_preview_page_for_others(self, client, login, user, other_user, resume):
        letter = service.create_letter(user.id)
        login(client, other_user)
        assert client.get(f"/community/cover_letter/{letter.id}").status_code == 404

    def test_publish_confirmation_names_what_is_shared(self, as_user, user, resume):
        letter = service.create_letter(user.id)
        text = as_user.get(f"/cover-letters/{letter.id}").get_data(as_text=True)
        assert "Bu ön yazı tüm kullanıcılara salt-okunur olarak görünecek" in text
        assert 'name="confirm_message"' in text


class TestFactsRequestCache:
    @pytest.fixture
    def counter(self, monkeypatch):
        calls: list[int] = []
        real = bridge.default_resume_data

        def counting(user_id: int):
            calls.append(user_id)
            return real(user_id)

        monkeypatch.setattr(bridge, "default_resume_data", counting)
        return calls

    def test_detail_page_builds_facts_once(self, as_user, user, resume, counter):
        letter = service.create_letter(user.id)
        counter.clear()
        assert as_user.get(f"/cover-letters/{letter.id}").status_code == 200
        assert counter == [user.id]

    def test_cache_is_per_request(self, as_user, user, resumes, counter):
        resumes.set(user)
        letter = service.create_letter(user.id)
        first = as_user.get(f"/cover-letters/{letter.id}/coverage").get_data(as_text=True)
        resumes.clear(user)
        counter.clear()
        second = as_user.get(f"/cover-letters/{letter.id}/coverage").get_data(as_text=True)
        assert counter == [user.id]
        assert first != second

    def test_cache_is_per_user(self, app, user, other_user, resumes, counter):
        resumes.set(user)
        with app.test_request_context("/"):
            mine, theirs = facts.build_facts(user.id), facts.build_facts(other_user.id)
            assert facts.build_facts(user.id) is mine
        assert mine.has_resume
        assert not theirs.has_resume
        assert counter == [user.id, other_user.id]

    def test_nothing_is_cached_outside_a_request(self, user, resumes, counter):
        assert not facts.build_facts(user.id).has_resume
        resumes.set(user)
        assert facts.build_facts(user.id).has_resume
        assert len(counter) == 2


class TestOversizedIds:
    def test_huge_run_id_does_not_crash_the_page(self, as_user, user, resume):
        letter = service.create_letter(user.id)
        huge = 2**63 + 5
        assert as_user.get(f"/cover-letters/{letter.id}?run={huge}").status_code == 200
        assert as_user.get(f"/cover-letters/{letter.id}/proposal?run={huge}").status_code == 200

    def test_huge_link_ids(self, as_user, user, resume):
        huge = 10**30
        letter = service.create_letter(user.id)
        assert as_user.get(f"/cover-letters/{huge}").status_code == 404
        for name in ("job_id", "application_id", "company_id", "template_id"):
            assert as_user.get(f"/cover-letters/new?{name}={huge}").status_code in (200, 404), name
        response = as_user.post(f"/cover-letters/{letter.id}/attach", data={"application_id": str(huge)})
        assert response.status_code == 404
        response = as_user.post(
            "/cover-letters/new",
            data={"mode": service.MODE_TEMPLATE, "template_id": str(huge), "language": "tr"},
        )
        assert response.status_code in (200, 404)

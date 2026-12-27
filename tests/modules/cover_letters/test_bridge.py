"""Başka modüllere açılan kapılar: gerçek CV, ilan, başvuru ve ayar servislerine karşı.

Bu dosyada hiçbir karşı modül işlevi sahtesiyle değiştirilmez. Bir sözleşme adı silinir ya da imzası
değişirse buradaki testler kırılır; kapı sessizce bir yedeğe düşmez.
"""

from __future__ import annotations

import ast
import importlib
import inspect
from pathlib import Path

import pytest
from werkzeug.exceptions import NotFound

from app.core import prefs
from app.core.enums import Language
from app.extensions import db
from app.models.application import ApplicationEvent
from app.modules.applications import service as applications_service
from app.modules.cover_letters import bridge, facts, service
from app.modules.cv import pdf as cv_pdf
from app.modules.cv import service as cv_service
from app.modules.jobs import service as jobs_service
from app.modules.settings import service as settings_service
from tests import factories
from tests.modules.cover_letters.conftest import RESUME

#: Kapının yerel adları -> çağırdığı modül.
ALIASES = {
    "cv_service": "app.modules.cv.service",
    "cv_schema": "app.modules.cv.schema",
    "cv_pdf": "app.modules.cv.pdf",
    "jobs_service": "app.modules.jobs.service",
    "applications_service": "app.modules.applications.service",
    "settings_service": "app.modules.settings.service",
}


def _used_names() -> set[tuple[str, str]]:
    """`bridge.py` kaynağında başka modüllerden okunan her (modül, ad) çifti."""
    tree = ast.parse(Path(bridge.__file__).read_text(encoding="utf-8"))
    return {
        (ALIASES[node.value.id], node.attr)
        for node in ast.walk(tree)
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id in ALIASES
    }


class TestContractNames:
    @pytest.mark.parametrize(("module_path", "name"), bridge.CONTRACT)
    def test_name_exists_and_is_callable(self, module_path, name):
        module = importlib.import_module(module_path)
        assert callable(getattr(module, name, None)), f"{module_path}.{name} artık yok"

    def test_contract_lists_every_name_the_bridge_reads(self):
        used = _used_names()
        assert used, "kaynak taraması hiçbir çağrı bulamadı"
        assert used == set(bridge.CONTRACT)

    def test_signatures_accept_the_calls_the_bridge_makes(self, user):
        job = factories.make_job(None)
        calls = [
            (cv_service.default_resume, (1,), {}),
            (cv_service.resume_plain_text, ({},), {}),
            (cv_service.resume_skills, ({},), {}),
            (jobs_service.job_requirements, (job,), {}),
            (applications_service.update_application, (1, 1), {"cover_letter_id": 1}),
            (settings_service.document_language, (1,), {}),
            (cv_pdf.font_for, ("serif",), {}),
            (cv_pdf.accent_for, ("navy",), {}),
        ]
        for function, args, kwargs in calls:
            inspect.signature(function).bind(*args, **kwargs)

    @pytest.mark.parametrize("name", ["default_resume", "resume_plain_text", "resume_skills"])
    def test_missing_cv_name_is_loud_not_a_silent_fallback(self, monkeypatch, user, resumes, name):
        """Ad kaybolursa ön yazı sessizce ham veriye düşmez; hata görünür olur."""
        resumes.set(user)
        monkeypatch.delattr(cv_service, name)
        with pytest.raises(AttributeError):
            facts.compute_facts(user.id)

    def test_missing_pdf_name_is_loud(self, monkeypatch, user, resumes):
        resumes.set(user)
        monkeypatch.delattr(cv_pdf, "font_for")
        with pytest.raises(AttributeError):
            bridge.cv_style(user.id)

    def test_missing_jobs_and_applications_names_are_loud(self, monkeypatch, user):
        job = factories.make_job(None)
        application = factories.make_application(user)
        monkeypatch.delattr(jobs_service, "job_requirements")
        monkeypatch.delattr(applications_service, "update_application")
        with pytest.raises(AttributeError):
            bridge.job_requirements(job)
        with pytest.raises(AttributeError):
            bridge.attach_to_application(user.id, application.id, None)


class TestRealCvModule:
    def test_base_resume_is_preferred_and_tenant_scoped(self, user, other_user):
        cv_service.create_resume(user.id, name="İlk", data={"basics": {"name": "İlk CV"}})
        second = cv_service.create_resume(user.id, name="İkinci", data={"basics": {"name": "İkinci CV"}})
        cv_service.create_resume(other_user.id, name="Yabancı", data={"basics": {"name": "Başkasının"}})
        assert bridge.default_resume_data(user.id)["basics"]["name"] == "İlk CV"
        cv_service.make_base(user.id, second.id)
        assert bridge.default_resume_data(user.id)["basics"]["name"] == "İkinci CV"
        assert bridge.default_resume_data(other_user.id)["basics"]["name"] == "Başkasının"

    def test_no_resume(self, user):
        assert bridge.default_resume_data(user.id) is None
        assert bridge.cv_style(user.id) == (bridge.DEFAULT_ACCENT, bridge.DEFAULT_FONTS)

    def test_text_and_skills_come_from_the_cv_module(self, user):
        resume = cv_service.create_resume(user.id, name="Muhasebe", data=RESUME)
        data = bridge.default_resume_data(user.id)
        text = bridge.resume_text(data)
        assert text == cv_service.resume_plain_text(dict(resume.data))
        assert "Delta Lojistik" in text
        assert "Aylık bordro sürecini 240 çalışan için yürüttüm" in text
        names = bridge.resume_skills(data, user.id)
        assert names == cv_service.resume_skills(dict(resume.data))
        assert {"Bordro", "KDV", "Logo"} <= set(names)

    def test_unknown_shape_still_yields_text(self):
        assert bridge.resume_text({"x": 3, "y": ["Serbest satır"]}).splitlines() == ["3", "Serbest satır"]

    def test_facts_are_built_from_a_real_resume(self, user):
        cv_service.create_resume(user.id, name="Muhasebe", data=RESUME)
        built = facts.build_facts(user.id)
        assert built.has_resume
        assert built.name == "Zeynep Arslan"
        assert [item.employer for item in built.work] == ["Delta Lojistik", "Bahar Tekstil"]
        assert built.has_skill("bordro")
        assert "SMMM" in built.certificates

    def test_style_follows_the_cv_settings(self, user):
        resume = cv_service.create_resume(user.id, name="Muhasebe", data=RESUME)
        cv_service.update_settings(
            user.id,
            resume.id,
            name=resume.name,
            language="tr",
            template_key=resume.template_key,
            accent="navy",
            font="serif",
        )
        accent, fonts = bridge.cv_style(user.id)
        assert accent == cv_pdf.accent_for("navy") == "#1f3a5f"
        assert fonts == cv_pdf.font_for("serif").families

    def test_every_cv_accent_is_a_safe_colour(self):
        for key in cv_pdf.ACCENTS:
            assert bridge._HEX_COLOR_RE.fullmatch(cv_pdf.accent_for(key))


class TestRealJobsModule:
    def test_requirements_of_a_real_job(self, user):
        job = factories.make_job(
            None, "Muhasebe Uzmanı", skills=[], description_text="Bordro deneyimi aranıyor."
        )
        result = bridge.job_requirements(job)
        assert result == {
            "skills": [str(name) for name in jobs_service.job_requirements(job)["skills"]],
            "text": jobs_service.job_requirements(job)["text"],
        }
        assert "Bordro" in result["skills"]
        assert "Bordro deneyimi aranıyor." in result["text"]

    def test_listed_skills_win(self, user):
        job = factories.make_job(None, "Aşçı", skills=["Menü planlama"], description_text="Mutfak.")
        assert bridge.job_requirements(job)["skills"] == ["Menü planlama"]


class TestRealApplicationsModule:
    def test_attach_writes_through_the_applications_service(self, user):
        application = factories.make_application(user)
        letter = factories.make_cover_letter(user)
        bridge.attach_to_application(user.id, application.id, letter.id)
        db.session.refresh(application)
        assert application.cover_letter_id == letter.id
        kinds = db.session.scalars(
            db.select(ApplicationEvent.kind).where(ApplicationEvent.application_id == application.id)
        ).all()
        assert "document_linked" in kinds

    def test_foreign_application_is_404_and_unchanged(self, user, other_user):
        application = factories.make_application(other_user)
        letter = factories.make_cover_letter(user)
        with pytest.raises(NotFound):
            bridge.attach_to_application(user.id, application.id, letter.id)
        db.session.refresh(application)
        assert application.cover_letter_id is None

    def test_new_letter_from_an_application_becomes_its_document(self, user, resumes):
        resumes.set(user)
        application = factories.make_application(user, title="Muhasebe Uzmanı")
        letter = service.create_letter(user.id, application_id=application.id)
        db.session.refresh(application)
        assert application.cover_letter_id == letter.id
        assert service.is_attached(user.id, letter)


class TestRealSettingsModule:
    def test_default_is_turkish(self, user):
        assert bridge.document_language(user.id) is Language.TR

    def test_follows_the_setting(self, user, other_user):
        settings_service.update_profile(
            user.id, display_name=user.display_name, timezone=user.timezone, language="en"
        )
        assert bridge.document_language(user.id) is Language.EN
        assert bridge.document_language(other_user.id) is Language.TR

    def test_broken_stored_value_falls_back_to_turkish(self, user):
        prefs.set_pref(user.id, settings_service.DOCUMENT_LANGUAGE_PREF, "xx")
        assert bridge.document_language(user.id) is Language.TR

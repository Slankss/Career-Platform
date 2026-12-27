"""Üreticilerin varsayılanları: meslekten bağımsız ilan, gerçek biçimde ATS sonucu."""

from __future__ import annotations

from typing import Any

from app.core import skills
from app.models import SkillTrendSnapshot
from tests import factories


def _shape(value: Any) -> Any:
    """Değerleri atıp yalnız yapıyı (anahtarlar ve türler) bırakır."""
    if isinstance(value, dict):
        return {key: _shape(item) for key, item in sorted(value.items())}
    if isinstance(value, list):
        return [_shape(value[0])] if value else []
    return type(value).__name__


class TestJobDefaults:
    def test_default_job_is_not_tied_to_one_profession(self, user):
        job = factories.make_job()
        text = f"{job.title}\n{job.company_name}\n{job.description_text}"
        # Yalnız her meslekte geçen genel beceriler bulunabilir; alana özgü (ör. güvenlik, yazılım) olmaz.
        assert {hit.domain for hit in skills.extract_skills(text, user.id)} <= {"general"}
        assert job.title == factories.DEFAULT_JOB_TITLE
        assert job.company_name == factories.DEFAULT_JOB_COMPANY

    def test_explicit_values_still_win(self, user):
        job = factories.make_job(
            user, "Hemşire", company_name="Örnek Hastanesi", description_text="Hasta bakımı"
        )
        assert (job.title, job.company_name, job.description_text) == (
            "Hemşire",
            "Örnek Hastanesi",
            "Hasta bakımı",
        )
        assert job.owner_user_id == user.id


class TestAtsReportDefault:
    def test_default_result_has_the_shape_of_a_real_check(self, user):
        from app.modules.ats import coverage, service

        resume = factories.make_resume(user)
        real = service.run_check(
            user.id, kind="resume", source_id=resume.id, job_text=factories.DEFAULT_ATS_JOB_TEXT
        ).result
        sample = factories.ats_result()
        assert sample["schema"] == service.RESULT_SCHEMA == real["schema"]
        assert set(sample) == set(real)
        assert set(sample["coverage"]) == set(real["coverage"])
        assert _shape(sample["source"]) == _shape(real["source"])
        assert real["coverage"]["items"], "örnek ilan metni en az bir gereksinim üretmeli"
        assert _shape(sample["coverage"]["items"]) == _shape(real["coverage"]["items"])
        assert _shape(sample["coverage"]["counts"]) == _shape(real["coverage"]["counts"])
        assert sample["coverage"]["counts"] == coverage.counts(sample["coverage"]["items"])
        assert sample["coverage"]["statements"] == coverage.statements(sample["coverage"]["items"])

    def test_default_report_is_complete_in_the_view(self, user):
        from app.modules.ats import service

        shown = service.view(factories.make_ats_report(user))
        assert shown["complete"] is True
        assert [item["name"] for item in shown["items"]] == ["Raporlama", "Ekip yönetimi"]
        assert shown["title"] == "Ekip Lideri"

    def test_legacy_shape_is_available_explicitly(self, user):
        from app.modules.ats import service

        legacy = factories.make_ats_report(user, result=factories.LEGACY_ATS_RESULT)
        assert service.view(legacy)["complete"] is False

    def test_overrides(self):
        assert factories.ats_result(title="Başka")["title"] == "Başka"
        assert factories.ats_result() is not factories.ats_result()


class TestSkillTrendSnapshot:
    def test_model_is_exported_and_factory_works(self, user):
        row = factories.make_skill_trend_snapshot(user, skill="Raporlama", count=3, sample_size=10)
        assert isinstance(row, SkillTrendSnapshot)
        assert (row.user_id, row.period, row.skill, row.count, row.sample_size) == (
            user.id,
            "week",
            "Raporlama",
            3,
            10,
        )

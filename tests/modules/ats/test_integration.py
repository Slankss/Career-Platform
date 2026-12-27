"""ATS denetiminin öteki modüllerle birleştiği yerler: ilanlar, başvurular, CV; bağlantılar ve arama.

Karşı modüllerin hiçbir işlevi sahtesiyle değiştirilmez.
"""

from __future__ import annotations

import html
import inspect
import re
from pathlib import Path

import pytest

from app.core.enums import SavedJobState, Visibility
from app.extensions import db
from app.models.cv import Resume
from app.modules import ats
from app.modules.applications import service as applications_service
from app.modules.ats import service
from app.modules.cv import service as cv_service
from app.modules.jobs import service as jobs_service
from tests import factories

MODULE_DIR = Path(ats.__file__).parent
ENDPOINT_RE = re.compile(r"""(?:url_for|endpoint_exists)\(\s*["']([a-z_]+\.[a-z_0-9]+)["']""")
NAV_ENDPOINT_RE = re.compile(r"""(?:endpoint=|NavLink\([^,]+,\s*|:\s*)["']((?:ats|cv)\.[a-z_0-9]+)["']""")
JOB_TEXT = "Depo Sorumlusu\n\nAranan nitelikler:\n- Stok yönetimi\n- Excel\n- Forklift ehliyeti\n"
RESUME_DATA = {
    "basics": {"name": "Deniz Aksoy", "label": "Depo Sorumlusu", "email": "deniz@example.com"},
    "work": [
        {
            "name": "Örnek Lojistik",
            "position": "Depo Sorumlusu",
            "startDate": "2020-01",
            "highlights": ["Stok yönetimi süreçlerini yürüttüm", "Sayım raporlarını Excel ile hazırladım"],
        }
    ],
    "skills": [{"name": "Depo", "keywords": ["Stok yönetimi", "Excel"]}],
}


def page(response) -> str:
    return html.unescape(response.get_data(as_text=True))


def selected_option(text: str) -> str | None:
    """Sayfadaki seçili CV kaynağı (`resume:1`, `version:3`)."""
    for tag in re.findall(r"<(?:option|input)\b[^>]*>", text):
        value = re.search(r'value="((?:resume|version|upload):\d+)"', tag)
        if value and re.search(r"\b(?:selected|checked)\b", tag):
            return value.group(1)
    return None


@pytest.fixture
def resume(user):
    return cv_service.create_resume(user.id, name="Depo CV", data=RESUME_DATA)


class TestEndpointNames:
    def test_every_linked_endpoint_is_registered(self, app):
        found: dict[str, str] = {}
        for path in sorted(MODULE_DIR.rglob("*")):
            if path.suffix not in {".html", ".py"}:
                continue
            text = path.read_text(encoding="utf-8")
            for pattern in (ENDPOINT_RE, NAV_ENDPOINT_RE):
                for name in pattern.findall(text):
                    found.setdefault(name, path.name)
        assert {"jobs.detail", "applications.detail", "cv.edit", "cv.version_detail"} <= set(found)
        missing = {name: where for name, where in found.items() if name not in app.view_functions}
        assert not missing, f"kayıtlı olmayan uçlar: {missing}"


class TestRealJobsModule:
    def test_contract_name_and_signature(self):
        assert callable(jobs_service.job_requirements)
        inspect.signature(jobs_service.job_requirements).bind(object())

    def test_missing_contract_name_is_loud(self, monkeypatch, user):
        """Ad kaybolursa ATS sessizce ilan kaydına düşmez."""
        job = factories.make_job(None, "Depo Sorumlusu")
        monkeypatch.delattr(jobs_service, "job_requirements")
        with pytest.raises(AttributeError):
            service.job_requirements(job)

    def test_check_against_a_real_job(self, user, resume):
        job = factories.make_job(
            None,
            "Depo Sorumlusu",
            company_name="Kuzey Gıda",
            skills=["Stok yönetimi", "Excel", "Forklift"],
            description_text="Stok yönetimi, Excel ve forklift deneyimi aranıyor.",
        )
        report = service.run_check(user.id, kind="resume", source_id=resume.id, job_id=job.id)
        assert report.job_id == job.id
        assert report.job_text == jobs_service.job_requirements(job)["text"]
        status = {item["name"]: item["status"] for item in report.result["coverage"]["items"]}
        assert status["Microsoft Excel"] == "match"
        assert status["Stok yönetimi"] == "match"
        assert status["Forklift"] == "missing"

    def test_job_picker_follows_real_save_and_hide(self, client, login, user, resume):
        job = factories.make_job(None, "Depo Sorumlusu", company_name="Kuzey Gıda")
        hidden = factories.make_job(None, "Gizlenen İlan")
        factories.make_saved_job(user, job, state=SavedJobState.SAVED)
        factories.make_saved_job(user, hidden, state=SavedJobState.HIDDEN)
        login(client, user)
        text = page(client.get("/ats/new"))
        assert "Depo Sorumlusu" in text
        assert "Gizlenen İlan" not in text

    def test_new_accepts_the_contract_query_parameters(self, client, login, user, resume):
        """ARCHITECTURE bölüm 8: `ats.new?job_id=&resume_id=` (ayrıca version_id, upload_id)."""
        job = factories.make_job(None, "Depo Sorumlusu", company_name="Kuzey Gıda")
        version = cv_service.create_version(user.id, resume.id, "Gönderilen")
        login(client, user)
        text = page(client.get(f"/ats/new?job_id={job.id}&resume_id={resume.id}"))
        assert "Depo Sorumlusu" in text
        assert selected_option(text) == f"resume:{resume.id}"
        text = page(client.get(f"/ats/new?job_id={job.id}&version_id={version.id}"))
        assert selected_option(text) == f"version:{version.id}"
        response = client.post("/ats/new", data={"source": f"resume:{resume.id}", "job_id": str(job.id)})
        assert response.status_code == 302

    def test_job_page_links_to_the_check(self, client, login, user, resume):
        job = factories.make_job(None, "Depo Sorumlusu", company_name="Kuzey Gıda")
        login(client, user)
        assert f"/ats/new?job_id={job.id}" in page(client.get(f"/jobs/{job.id}"))


class TestRealApplicationsModule:
    def test_report_links_to_applications_for_the_job(self, client, login, user, other_user, resume):
        job = factories.make_job(None, "Depo Sorumlusu", company_name="Kuzey Gıda")
        mine = applications_service.create_application(user.id, title="Depo Sorumlusu", job_id=job.id)
        theirs = applications_service.create_application(other_user.id, title="Depo Sorumlusu", job_id=job.id)
        report = service.run_check(user.id, kind="resume", source_id=resume.id, job_id=job.id)
        assert [item.id for item in service.applications_for(user.id, job.id)] == [mine.id]
        login(client, user)
        text = page(client.get(f"/ats/{report.id}"))
        assert f'href="/applications/{mine.id}"' in text
        assert f'href="/applications/{theirs.id}"' not in text
        assert f'href="/jobs/{job.id}"' in text
        assert client.get(f"/applications/{mine.id}").status_code == 200


class TestRealSettingsModule:
    def test_disabled_ai_hint_links_to_the_ai_settings_page(self, client, login, user, resume):
        report = service.run_check(user.id, kind="resume", source_id=resume.id, job_text=JOB_TEXT)
        login(client, user)
        text = page(client.get(f"/ats/{report.id}"))
        assert "Yapay zekâ desteği kapalı" in text
        assert 'href="/settings/ai"' in text
        assert client.get("/settings/ai").status_code == 200

    def test_no_hint_when_ai_is_enabled(self, client, login, user, resume, fake_llm):
        report = service.run_check(user.id, kind="resume", source_id=resume.id, job_text=JOB_TEXT)
        login(client, user)
        text = page(client.get(f"/ats/{report.id}"))
        assert "Yapay zekâ desteği kapalı" not in text
        assert "Yapay zekâ yorumu iste" in text


class TestRealCvModule:
    def test_tailored_copy_is_made_by_the_cv_service(self, client, login, user, resume):
        job = factories.make_job(None, "Depo Sorumlusu", company_name="Kuzey Gıda")
        report = service.run_check(user.id, kind="resume", source_id=resume.id, job_id=job.id)
        login(client, user)
        response = client.post(f"/ats/{report.id}/tailor")
        assert response.status_code == 302
        copy = db.session.scalars(db.select(Resume).where(Resume.parent_id == resume.id)).one()
        assert response.headers["Location"].endswith(f"/cv/{copy.id}/edit")
        target = cv_service.model_of(copy).meta.target
        assert (target.jobId, target.title, target.company) == (job.id, "Depo Sorumlusu", "Kuzey Gıda")
        assert client.get(f"/cv/{copy.id}/edit").status_code == 200

    def test_version_and_upload_sources_resolve_through_cv(self, user, resume):
        version = cv_service.create_version(user.id, resume.id, "Gönderilen")
        report = service.run_check(user.id, kind="version", source_id=version.id, job_text=JOB_TEXT)
        assert report.resume_version_id == version.id
        assert service.source_ref(report) == (service.KIND_VERSION, version.id)


class TestSearch:
    """Arama Türkçe harflerde de büyük/küçük ve aksan farkı gözetmez; `%` ve `_` joker değildir."""

    @pytest.fixture
    def reports(self, user, resume):
        job = factories.make_job(None, "İş Güvenliği Uzmanı", company_name="Işık Çelik")
        by_job = service.run_check(user.id, kind="resume", source_id=resume.id, job_id=job.id)
        by_text = service.run_check(user.id, kind="resume", source_id=resume.id, job_text=JOB_TEXT)
        return by_job, by_text

    def _ids(self, user, q):
        return {report.id for report in db.session.scalars(service.list_query(user.id, q))}

    @pytest.mark.parametrize(
        "q", ["iş güvenliği", "İŞ GÜVENLİĞİ", "is guvenligi", "ışık", "IŞIK", "isik celik"]
    )
    def test_turkish_letters_match_in_any_case(self, user, reports, q):
        by_job, _by_text = reports
        assert self._ids(user, q) == {by_job.id}

    @pytest.mark.parametrize("q", ["stok yönetimi", "STOK YÖNETİMİ", "stok yonetimi"])
    def test_pasted_text_is_searched_too(self, user, reports, q):
        _by_job, by_text = reports
        assert by_text.id in self._ids(user, q)

    @pytest.mark.parametrize("q", ["%", "_", "100%"])
    def test_wildcards_are_plain_characters(self, user, reports, q):
        assert self._ids(user, q) == set()

    def test_other_users_reports_never_match(self, user, other_user, reports):
        assert self._ids(other_user, "güvenliği") == set()

    def test_index_page_search(self, client, login, user, reports):
        login(client, user)
        text = page(client.get("/ats/?q=IŞIK"))
        assert "İş Güvenliği Uzmanı" in text

    def test_job_that_is_no_longer_visible_is_not_a_search_oracle(
        self, client, login, user, other_user, resume
    ):
        """Yayından kalkan ilanın SONRAKİ unvanı ve kurumu, rapor sahibinin aramasıyla sınanamamalı."""
        job = factories.make_job(
            other_user, "Vardiya Amiri", company_name="Açık Kurum", visibility=Visibility.PUBLISHED
        )
        report = service.run_check(user.id, kind="resume", source_id=resume.id, job_id=job.id)
        assert self._ids(user, "açık kurum") == {report.id}

        job.visibility = Visibility.PRIVATE
        job.title = "GIZLI_BASLIK"
        job.company_name = "GIZLI_KURUM"
        db.session.commit()

        assert self._ids(user, "GIZLI_KURUM") == set()
        assert self._ids(user, "GIZLI_BASLIK") == set()
        # Raporun kendi saklı metni aranmaya devam eder.
        assert self._ids(user, "vardiya amiri") == {report.id}

        login(client, user)
        assert f"/ats/{report.id}" not in page(client.get("/ats/?q=GIZLI_KURUM"))
        palette = client.get("/system/search?q=GIZLI_BASLIK")
        assert palette.status_code == 200
        assert f"/ats/{report.id}" not in page(palette)
        assert f"/ats/{report.id}" in page(client.get("/system/search?q=vardiya+amiri"))

    def test_own_private_job_still_matches(self, user, resume):
        job = factories.make_job(user, "Kalite Kontrol Elemanı", company_name="Özel Atölye")
        report = service.run_check(user.id, kind="resume", source_id=resume.id, job_id=job.id)
        assert self._ids(user, "özel atölye") == {report.id}

"""CV modülünün öteki modüllerle birleştiği yerler: ayarlar, ilanlar, başvurular; bağlantılar ve arama.

Karşı modüllerin hiçbir işlevi sahtesiyle değiştirilmez.
"""

from __future__ import annotations

import html
import inspect
import re
from pathlib import Path

import pytest
from werkzeug.exceptions import NotFound

from app.core import events
from app.core.enums import SavedJobState
from app.core.errors import DomainError
from app.extensions import db
from app.models.cv import Resume
from app.modules import cv
from app.modules.applications import service as applications_service
from app.modules.cv import imports, service
from app.modules.settings import service as settings_service
from tests import factories

MODULE_DIR = Path(cv.__file__).parent
ENDPOINT_RE = re.compile(r"""(?:url_for|endpoint_exists)\(\s*["']([a-z_]+\.[a-z_0-9]+)["']""")
NAV_ENDPOINT_RE = re.compile(r"""(?:endpoint=|NavLink\([^,]+,\s*)["']([a-z_]+\.[a-z_0-9]+)["']""")


def page(response) -> str:
    return html.unescape(response.get_data(as_text=True))


def selected_language(text: str) -> str | None:
    """Sayfadaki "CV dili" seçiminin seçili değeri."""
    block = re.search(r'<select[^>]*name="language".*?</select>', text, re.DOTALL)
    assert block, "dil seçimi sayfada yok"
    for tag in re.findall(r"<option\b[^>]*>", block.group(0)):
        if re.search(r"\bselected\b", tag):
            return re.search(r'value="([^"]*)"', tag).group(1)
    return None


def _english_documents(user) -> None:
    settings_service.update_profile(
        user.id, display_name=user.display_name, timezone=user.timezone, language="en"
    )


@pytest.fixture
def as_user(client, login, user):
    return login(client, user)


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
        assert {"ats.new", "jobs.detail", "cv.edit"} <= set(found)
        missing = {name: where for name, where in found.items() if name not in app.view_functions}
        assert not missing, f"kayıtlı olmayan uçlar: {missing}"

    def test_ats_links_carry_parameters_the_target_accepts(self, as_user, user):
        """CV sayfalarındaki «ATS denetimi» bağlantıları `ats.new`'in okuduğu adlarla gider."""
        resume = service.create_resume(user.id, name="Genel CV")
        text = page(as_user.get(f"/cv/{resume.id}/edit"))
        assert f"/ats/new?resume_id={resume.id}" in text
        assert f"/ats/new?resume_id={resume.id}" in page(as_user.get("/cv/"))
        target = page(as_user.get(f"/ats/new?resume_id={resume.id}"))
        assert re.search(rf'<option[^>]*\bselected\b[^>]*value="resume:{resume.id}"', target) or re.search(
            rf'value="resume:{resume.id}"[^>]*\b(?:selected|checked)\b', target
        )


class TestDocumentLanguage:
    def test_contract_name_and_signature(self):
        assert callable(settings_service.document_language)
        inspect.signature(settings_service.document_language).bind(1)

    def test_missing_settings_name_is_loud(self, monkeypatch, user):
        monkeypatch.delattr(settings_service, "document_language")
        with pytest.raises(AttributeError):
            service.create_resume(user.id, name="Genel CV")

    def test_service_default_follows_the_setting(self, user, other_user):
        assert service.create_resume(user.id, name="İlk").language == "tr"
        _english_documents(user)
        resume = service.create_resume(user.id, name="İkinci")
        assert resume.language == "en"
        assert service.model_of(resume).meta.language == "en"
        assert service.create_resume(other_user.id, name="Onların").language == "tr"

    def test_explicit_language_wins(self, user):
        _english_documents(user)
        assert service.create_resume(user.id, name="Türkçe CV", language="tr").language == "tr"

    def test_new_form_preselects_the_setting(self, as_user, user):
        assert selected_language(page(as_user.get("/cv/new"))) == "tr"
        _english_documents(user)
        assert selected_language(page(as_user.get("/cv/new"))) == "en"

    def test_posted_language_is_kept(self, as_user, user):
        _english_documents(user)
        response = as_user.post(
            "/cv/new", data={"name": "Türkçe CV", "language": "tr", "template_key": "classic"}
        )
        assert response.status_code == 302
        assert db.session.scalars(db.select(Resume)).one().language == "tr"

    def test_english_cv_uses_english_headings(self, user):
        _english_documents(user)
        resume = service.create_resume(user.id, name="CV", data=factories.SAMPLE_RESUME_DATA)
        assert "Experience" in service.resume_plain_text(service.data_of(resume))

    def test_copies_keep_their_source_language(self, user):
        resume = service.create_resume(user.id, name="Türkçe CV")
        _english_documents(user)
        assert service.duplicate_resume(user.id, resume.id).language == "tr"
        assert service.create_tailored(user.id, resume.id, job_title="Depo Sorumlusu").language == "tr"

    def test_import_form_keeps_the_language_of_the_file(self, as_user, user):
        """Dosyadan gelen CV'de dil dosyadan algılanır; ayar yalnız boş başlangıcı belirler."""
        _english_documents(user)
        upload = factories.make_resume_upload(
            user,
            text="Deniz Aksoy\nDepo Sorumlusu\n" + "Stok yönetimi süreçlerini yürüttüm. " * 10,
            parsed={
                "status": imports.STATUS_DONE,
                "data": {"basics": {"name": "Deniz Aksoy"}},
                "language": "tr",
            },
        )
        text = page(as_user.get(f"/cv/uploads/{upload.id}"))
        assert selected_language(text) == "tr"
        # Yapay zekâ kapalıyken ipucu gerçek ayar sayfasına götürür.
        assert "Yapay zekâ desteği kapalı" in text
        assert 'href="/settings/ai"' in text


class TestRealJobsModule:
    def test_tailored_copy_links_to_the_real_job_page(self, as_user, user):
        resume = service.create_resume(user.id, name="Genel CV")
        job = factories.make_job(None, "Depo Sorumlusu", company_name="Kuzey Gıda")
        response = as_user.post(f"/cv/{resume.id}/tailor", data={"job_id": str(job.id)})
        assert response.status_code == 302
        copy = db.session.scalars(db.select(Resume).where(Resume.parent_id == resume.id)).one()
        text = page(as_user.get(f"/cv/{copy.id}/edit"))
        assert f'href="/jobs/{job.id}"' in text
        assert as_user.get(f"/jobs/{job.id}").status_code == 200

    def test_job_picker_lists_saved_but_not_hidden_or_foreign_jobs(self, as_user, user, other_user):
        resume = service.create_resume(user.id, name="Genel CV")
        saved = factories.make_job(None, "Depo Sorumlusu")
        hidden = factories.make_job(None, "Gizlenen İlan")
        private = factories.make_job(other_user, "Başkasının Özel İlanı")
        factories.make_saved_job(user, saved, state=SavedJobState.SAVED)
        factories.make_saved_job(user, hidden, state=SavedJobState.HIDDEN)
        factories.make_saved_job(user, private, state=SavedJobState.SAVED)
        text = page(as_user.get(f"/cv/{resume.id}/tailor"))
        assert "Depo Sorumlusu" in text
        assert "Gizlenen İlan" not in text
        assert "Başkasının Özel İlanı" not in text

    def test_tailor_page_accepts_job_id_from_the_job_page(self, as_user, user):
        resume = service.create_resume(user.id, name="Genel CV")
        job = factories.make_job(None, "Depo Sorumlusu", company_name="Kuzey Gıda")
        text = page(as_user.get(f"/cv/{resume.id}/tailor?job_id={job.id}"))
        assert "Depo Sorumlusu" in text


class TestRealApplicationsModule:
    def test_version_used_by_a_real_application_protects_the_cv(self, as_user, user):
        resume = service.create_resume(user.id, name="Genel CV")
        version = service.create_version(user.id, resume.id, "Gönderilen")
        application = applications_service.create_application(
            user.id, title="Depo Sorumlusu", resume_version_id=version.id
        )
        assert application.resume_version_id == version.id
        assert service.version_usage(user.id, version.id) == 1
        with pytest.raises(DomainError) as error:
            service.delete_resume(user.id, resume.id)
        assert error.value.code == "cv_in_use"
        assert "1 başvuruda kullanıldığı için silinemez" in page(as_user.get(f"/cv/{resume.id}/edit"))
        applications_service.update_application(user.id, application.id, resume_version_id=None)
        service.delete_resume(user.id, resume.id)
        assert db.session.get(Resume, resume.id) is None

    def test_other_users_version_cannot_be_attached(self, user, other_user):
        resume = service.create_resume(other_user.id, name="Onların CV'si")
        version = service.create_version(other_user.id, resume.id, "Gizli")
        with pytest.raises(NotFound):
            applications_service.create_application(user.id, title="Sızma", resume_version_id=version.id)
        assert service.version_usage(other_user.id, version.id) == 0

    def test_version_event_reaches_subscribers(self, user):
        received: list[dict] = []

        def handler(sender, **payload):
            received.append(payload)

        resume = service.create_resume(user.id, name="Genel CV")
        with events.resume_version_created.connected_to(handler):
            version = service.create_version(user.id, resume.id, "Gönderilen")
        assert received == [{"user_id": user.id, "resume_version_id": version.id}]


class TestSearch:
    """Arama Türkçe harflerde de büyük/küçük ve aksan farkı gözetmez; `%` ve `_` joker değildir."""

    @pytest.fixture
    def resumes(self, user, other_user):
        first = service.create_resume(user.id, name="İngilizce CV")
        second = service.create_resume(user.id, name="Işık Çelik başvurusu")
        service.create_resume(other_user.id, name="İngilizce gizli CV")
        return first, second

    def _names(self, user, q):
        return {resume.name for resume in db.session.scalars(service.list_query(user.id, q))}

    @pytest.mark.parametrize("q", ["ingilizce", "İNGİLİZCE", "Ingilizce", "İngilizce"])
    def test_dotted_i(self, user, resumes, q):
        assert self._names(user, q) == {"İngilizce CV"}

    @pytest.mark.parametrize("q", ["ışık çelik", "IŞIK ÇELİK", "isik celik", "başvurusu", "BASVURUSU"])
    def test_other_turkish_letters(self, user, resumes, q):
        assert self._names(user, q) == {"Işık Çelik başvurusu"}

    @pytest.mark.parametrize("q", ["%", "_", "c_", "%cv"])
    def test_wildcards_are_plain_characters(self, user, resumes, q):
        assert self._names(user, q) == set()

    def test_index_page(self, as_user, resumes):
        text = page(as_user.get("/cv/?q=ISIK"))
        assert "Işık Çelik başvurusu" in text
        assert "İngilizce CV" not in text

    def test_versions_search_matches_label_and_cv_name(self, user, resumes):
        first, second = resumes
        one = service.create_version(user.id, first.id, "Şubat gönderimi")
        two = service.create_version(user.id, second.id, "v1")

        def ids(q):
            return {version.id for version in db.session.scalars(service.versions_query(user.id, q))}

        assert ids("ŞUBAT") == {one.id}
        assert ids("subat") == {one.id}
        assert ids("ışık") == {two.id}
        assert ids("%") == set()

    def test_uploads_search(self, user, other_user):
        mine = factories.make_resume_upload(user, filename="Özgeçmiş_İngilizce.pdf")
        factories.make_resume_upload(user, filename="eski.pdf")
        factories.make_resume_upload(other_user, filename="özgeçmiş.pdf")

        def ids(q):
            return {upload.id for upload in db.session.scalars(imports.uploads_query(user.id, q))}

        assert ids("ÖZGEÇMİŞ") == {mine.id}
        assert ids("ozgecmis_ingilizce") == {mine.id}
        assert ids("ozgecmis%") == set()

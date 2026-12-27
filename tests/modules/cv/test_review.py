"""CV modülü gözden geçirme testleri: bulunan hataların kanıtı ve ek yalıtım/güvenlik denetimleri."""

from __future__ import annotations

import html
import io
import time
import zipfile

import pytest

from app.core import files
from app.core.errors import DomainError
from app.core.tasks import start_task
from app.extensions import db
from app.models.cv import Resume, ResumeVersion
from app.modules.cv import extract, imports, parser, service, tasks
from tests import factories


def page(response) -> str:
    return html.unescape(response.get_data(as_text=True))


@pytest.fixture
def mine(user):
    return factories.make_resume(user, name="Genel CV", is_base=True)


@pytest.fixture
def theirs(other_user):
    return factories.make_resume(other_user, name="Gizli CV")


# --- Ayrıştırıcı ----------------------------------------------------------------------------------


class TestParserLimits:
    def _text(self, skills: int, bullets: int) -> str:
        keywords = ", ".join(f"Beceri{i}" for i in range(skills))
        lines = "\n".join(f"• {i} numaralı işi tamamladım" for i in range(bullets))
        return (
            "Zeynep Kaya\nMuhasebe Uzmanı\nzeynep@example.com\n\nDENEYİM\nUzman — Örnek A.Ş.\n"
            f"Mart 2021 – Halen\n{lines}\n\nBECERİLER\n{keywords}\n"
        )

    def test_long_lists_are_truncated_not_dropped(self):
        """Sınırı aşan liste tümüyle atılmaz: ilk kayıtlar korunur ve kullanıcı uyarılır."""
        result = parser.parse_resume_text(self._text(skills=70, bullets=65))
        assert len(result.data["skills"][0]["keywords"]) == 60
        assert len(result.data["work"][0]["highlights"]) == 60
        assert "truncated" in [warning["code"] for warning in result.warnings]

    def test_normal_lists_have_no_truncation_warning(self):
        result = parser.parse_resume_text(self._text(skills=10, bullets=5))
        assert len(result.data["skills"][0]["keywords"]) == 10
        assert "truncated" not in [warning["code"] for warning in result.warnings]


class TestRegexCost:
    """Yüklenen dosyanın metni güvenilmezdir; tek bir uzun sözcük isteği dakikalarca kilitlememeli."""

    def test_email_search_is_linear_on_one_long_token(self):
        started = time.perf_counter()
        assert extract.EMAIL_RE.search("a" * 200_000) is None
        assert time.perf_counter() - started < 2

    def test_email_is_still_found(self):
        text = "İletişim: zeynep.kaya+is@example.com.tr, tel 0555"
        assert extract.EMAIL_RE.search(text).group(0) == "zeynep.kaya+is@example.com.tr"
        assert extract.EMAIL_RE.search("<ayse@example.com>").group(0) == "ayse@example.com"
        assert extract.EMAIL_RE.search("E-posta:ayse@example.com").group(0) == "ayse@example.com"

    def test_parsing_hostile_text_is_fast(self):
        started = time.perf_counter()
        parser.parse_resume_text("\n".join(["www." + "a" * 5000] * 30))
        assert time.perf_counter() - started < 2


# --- Dosya okuma ----------------------------------------------------------------------------------


def _docx_with_entry(tmp_path, size: int):
    """`word/document.xml` içeriği `size` bayt sıfır olan, sıkıştırılmış küçük bir DOCX kabuğu."""
    target = tmp_path / "bomba.docx"
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")
        archive.writestr("word/document.xml", b"\0" * size)
    return target


class TestDocxLimits:
    def test_decompression_bomb_is_refused_before_parsing(self, tmp_path, monkeypatch):
        opened = []
        monkeypatch.setattr(extract, "_extract_docx", lambda path, result: opened.append(path))
        target = _docx_with_entry(tmp_path, extract.MAX_DOCX_UNPACKED_BYTES + 1)
        assert target.stat().st_size < 1024 * 1024
        result = extract.extract(target)
        assert opened == []
        assert result.text == ""
        assert "büyük" in result.error

    def test_normal_docx_is_still_read(self, tmp_path):
        from docx import Document

        document = Document()
        document.add_paragraph("Zeynep Kaya")
        document.add_paragraph("Muhasebe uzmanı, zeynep@example.com")
        target = tmp_path / "cv.docx"
        document.save(str(target))
        result = extract.extract(target)
        assert result.error == ""
        assert "Zeynep Kaya" in result.text


# --- Silme ve sürümler ----------------------------------------------------------------------------


class TestDeleteGuards:
    def test_resume_with_version_used_by_application_is_not_deleted(self, client, user, login, mine):
        """Sürüm tek başına silinemiyorsa CV'si silinerek de yok edilememeli."""
        version = factories.make_resume_version(mine)
        application = factories.make_application(user, resume_version_id=version.id)
        with pytest.raises(DomainError) as caught:
            service.delete_resume(user.id, mine.id)
        assert caught.value.status_code == 409
        assert "1 başvuruda" in caught.value.message
        login(client, user)
        response = client.post(f"/cv/{mine.id}/delete", follow_redirects=True)
        assert "başvuruda kullanılıyor" in page(response)
        db.session.expire_all()
        assert db.session.get(Resume, mine.id) is not None
        assert db.session.get(ResumeVersion, version.id) is not None
        assert application.resume_version_id == version.id

    def test_resume_with_unused_versions_is_deleted_with_files(self, user, mine):
        version = factories.make_resume_version(mine)
        stored = files.save_bytes(user.id, service.PDF_AREA, b"%PDF-1.4 deneme", "cv.pdf")
        version.pdf_file = stored.stored_name
        db.session.commit()
        service.delete_resume(user.id, mine.id)
        assert db.session.get(Resume, mine.id) is None
        assert not files.exists(user.id, service.PDF_AREA, stored.stored_name)

    def test_other_users_application_does_not_block_delete(self, user, other_user, mine):
        version = factories.make_resume_version(mine)
        # Bozuk veri: başka kullanıcının başvurusu bu sürümü gösteriyor olsa bile sayılmaz.
        factories.make_application(other_user, resume_version_id=version.id)
        service.delete_resume(user.id, mine.id)
        assert db.session.get(Resume, mine.id) is None

    def test_delete_confirm_states_blocking_applications(self, client, user, login, mine):
        version = factories.make_resume_version(mine)
        factories.make_application(user, resume_version_id=version.id)
        login(client, user)
        body = page(client.get(f"/cv/{mine.id}/edit"))
        assert "CV'yi sil" not in body
        assert "1 başvuruda kullanıldığı için silinemez" in body


# --- Düzenleyici ----------------------------------------------------------------------------------


class TestEditorKeepsData:
    def test_project_type_survives_section_save(self, client, user, login, mine):
        """Düzenleyicide alanı olmayan şema alanı kayıtta sessizce silinmemeli."""
        data = dict(mine.data)
        data["projects"] = [{"name": "Arşiv taşıma", "type": "gönüllü proje", "entity": "Dernek"}]
        mine.data = data
        db.session.commit()
        login(client, user)
        form = page(client.get(f"/cv/{mine.id}/edit?section=projects"))
        assert 'name="items-0-type"' in form
        assert "gönüllü proje" in form
        client.post(
            f"/cv/{mine.id}/section/projects",
            data={"items-0-name": "Arşiv taşıma projesi", "items-0-type": "gönüllü proje"},
        )
        db.session.refresh(mine)
        assert mine.data["projects"][0]["name"] == "Arşiv taşıma projesi"
        assert mine.data["projects"][0]["type"] == "gönüllü proje"

    def test_every_schema_field_has_an_editor_field(self):
        from app.modules.cv import schema, sections

        for key, model in schema.ITEM_MODELS.items():
            editable = {spec.name for spec in sections.SECTIONS[key].fields}
            assert set(model.model_fields) == editable, key
        assert set(schema.CustomItem.model_fields) == {spec.name for spec in sections.CUSTOM_FIELDS}
        assert set(schema.Profile.model_fields) == {spec.name for spec in sections.PROFILE_FIELDS}


# --- Kiracı yalıtımı (ek) -------------------------------------------------------------------------


class TestIsolationExtras:
    def test_foreign_task_run_is_not_shown(self, client, user, other_user, login, mine):
        """`?run=` başkasının görevini gösteriyorsa günlüğü (dosya adı, hata metni) sızar."""
        version = factories.make_resume_version(mine)
        upload = factories.make_resume_upload(user, parsed={"status": "done"})
        foreign = factories.make_task_run(
            other_user,
            title="Gizli görev başlığı",
            log=[{"at": "2026-01-01T00:00:00+00:00", "level": "info", "message": "gizli günlük satırı"}],
        )
        login(client, user)
        for url in (
            f"/cv/versions/{version.id}?run={foreign.id}",
            f"/cv/uploads/{upload.id}?run={foreign.id}",
        ):
            response = client.get(url)
            assert response.status_code == 200
            body = page(response)
            assert "Gizli görev başlığı" not in body
            assert "gizli günlük satırı" not in body

    def test_tasks_started_with_foreign_ids_change_nothing(self, user, other_user, theirs, fake_llm):
        version = factories.make_resume_version(theirs)
        stored = files.save_bytes(other_user.id, imports.UPLOAD_AREA, b"gizli metin " * 20, "cv.txt")
        upload = factories.make_resume_upload(
            other_user,
            filename="gizli.txt",
            stored_name=stored.stored_name,
            text="",
            parsed={"status": "pending"},
        )
        runs = [
            start_task(user.id, "cv.render_pdf", "PDF", tasks.render_version_pdf, version_id=version.id),
            start_task(user.id, "cv.parse_upload", "Okuma", tasks.process_upload, upload_id=upload.id),
            start_task(user.id, "cv.structure_upload", "LLM", tasks.structure_upload, upload_id=upload.id),
        ]
        db.session.expire_all()
        assert [run.status for run in runs] == ["failed", "failed", "failed"]
        assert db.session.get(ResumeVersion, version.id).pdf_file is None
        fresh = db.session.get(type(upload), upload.id)
        assert fresh.text == ""
        assert fresh.parsed == {"status": "pending"}
        assert fake_llm.calls == []
        assert files.user_dir(user.id, service.PDF_AREA).exists() is False or not any(
            files.user_dir(user.id, service.PDF_AREA).iterdir()
        )

    def test_service_functions_refuse_foreign_ids(self, user, theirs):
        from werkzeug.exceptions import NotFound

        version = factories.make_resume_version(theirs)
        for call in (
            lambda: service.create_version(user.id, theirs.id),
            lambda: service.render_pdf(user.id, version.id),
            lambda: service.duplicate_resume(user.id, theirs.id),
            lambda: service.create_tailored(user.id, theirs.id, job_title="x"),
            lambda: service.export_json(user.id, theirs.id),
            lambda: service.delete_version(user.id, version.id),
        ):
            with pytest.raises(NotFound):
                call()
        assert db.session.scalars(db.select(Resume).where(Resume.user_id == user.id)).first() is None

    def test_tailored_copy_cannot_be_linked_to_unpublished_job(self, client, user, other_user, login, mine):
        job = factories.make_job(other_user, title="Yayından kalkan ilan")
        factories.publish(job)
        factories.make_saved_job(user, job)
        login(client, user)
        assert "Yayından kalkan ilan" in page(client.get(f"/cv/{mine.id}/tailor"))
        job.visibility = "private"
        db.session.commit()
        assert "Yayından kalkan ilan" not in page(client.get(f"/cv/{mine.id}/tailor"))
        response = client.post(f"/cv/{mine.id}/tailor", data={"job_choice": str(job.id)})
        assert response.status_code == 404
        assert db.session.scalars(db.select(Resume).where(Resume.parent_id == mine.id)).first() is None

    def test_tailor_with_saved_job_choice(self, client, user, login, mine):
        job = factories.make_job(title="Satın Alma Uzmanı", company_name="Örnek Gıda A.Ş.")
        factories.make_saved_job(user, job)
        hidden = factories.make_job(title="Gizlenen ilan")
        factories.make_saved_job(user, hidden, state="hidden")
        login(client, user)
        body = page(client.get(f"/cv/{mine.id}/tailor"))
        assert "Satın Alma Uzmanı · Örnek Gıda A.Ş." in body
        assert "Gizlenen ilan" not in body
        response = client.post(f"/cv/{mine.id}/tailor", data={"job_choice": str(job.id)})
        assert response.status_code == 302
        clone = db.session.scalars(db.select(Resume).where(Resume.parent_id == mine.id)).one()
        assert clone.data["meta"]["target"] == {
            "jobId": job.id,
            "title": "Satın Alma Uzmanı",
            "company": "Örnek Gıda A.Ş.",
        }


# --- CSRF ve yükleme ------------------------------------------------------------------------------


POST_PATHS = (
    "/cv/new",
    "/cv/{rid}/section/basics",
    "/cv/{rid}/sections",
    "/cv/{rid}/settings",
    "/cv/{rid}/duplicate",
    "/cv/{rid}/tailor",
    "/cv/{rid}/base",
    "/cv/{rid}/delete",
    "/cv/{rid}/versions",
    "/cv/versions/{vid}/render",
    "/cv/versions/{vid}/delete",
    "/cv/uploads",
    "/cv/uploads/{uid}/create",
    "/cv/uploads/{uid}/llm",
    "/cv/uploads/{uid}/delete",
)


class TestCsrf:
    def test_post_paths_cover_every_post_route(self, app):
        rules = {
            rule.rule
            for rule in app.url_map.iter_rules()
            if rule.endpoint.startswith("cv.") and "POST" in rule.methods
        }
        normalised = {
            path.replace("{rid}", "<int:id>").replace("{vid}", "<int:id>").replace("{uid}", "<int:id>")
            for path in POST_PATHS
        }
        assert {rule.replace("/section/<string:key>", "/section/basics") for rule in rules} == normalised

    def test_every_post_needs_a_csrf_token(self, app_factory, login):
        app = app_factory(WTF_CSRF_ENABLED=True)
        owner = factories.make_user()
        resume = factories.make_resume(owner, name="Dokunulmaz")
        version = factories.make_resume_version(resume)
        upload = factories.make_resume_upload(owner, parsed={"status": "done"})
        client = login(app.test_client(), owner)
        assert client.get("/cv/").status_code == 200
        for template in POST_PATHS:
            path = template.format(rid=resume.id, vid=version.id, uid=upload.id)
            assert client.post(path, data={"name": "x"}).status_code == 400, path
        assert client.post(f"/cv/{resume.id}/sections", json={"keys": ["work"]}).status_code == 400
        db.session.expire_all()
        assert db.session.get(Resume, resume.id).name == "Dokunulmaz"
        assert db.session.get(ResumeVersion, version.id) is not None
        assert len(db.session.scalars(db.select(Resume)).all()) == 1


class TestUploadDisplay:
    def test_small_file_size_is_not_shown_as_zero(self, client, user, login):
        login(client, user)
        body = "Zeynep Kaya\nzeynep@example.com\n" + "Muhasebe uzmanı olarak çalıştım. " * 6
        response = client.post(
            "/cv/uploads",
            data={"file": (io.BytesIO(body.encode("utf-8")), "kisa.txt")},
            follow_redirects=True,
        )
        shown = page(response)
        assert "0 KB" not in shown
        assert f"{len(body.encode('utf-8'))} bayt" in shown


class TestNeverPublishable:
    """CV, sürüm, yüklenen dosya ve ATS raporu hiçbir yoldan yayınlanamaz ya da kopyalanamaz."""

    def test_no_cv_model_is_a_publishable_kind(self, app):
        from app.models.cv import AtsReport, ResumeUpload
        from app.modules.community import registry

        private_models = {Resume, ResumeVersion, ResumeUpload, AtsReport}
        assert not private_models & {kind.model for kind in registry.kinds()}
        for model in private_models:
            assert not hasattr(model, "visibility")

    @pytest.mark.parametrize("kind", ["cv", "resume", "resume_version", "resume_upload", "ats_report"])
    def test_community_endpoints_refuse_cv_kinds(self, client, user, other_user, login, theirs, kind):
        login(client, user)
        for action in ("publish", "unpublish", "clone"):
            assert client.post(f"/community/{kind}/{theirs.id}/{action}").status_code == 404
        assert db.session.scalars(db.select(Resume).where(Resume.user_id == user.id)).first() is None


HUGE = "99999999999999999999999"


class TestHostileIds:
    """SQLite 64 bitten büyük tam sayıyı bağlayamaz; adresteki dev kimlik 500 değil 404 olmalı."""

    @pytest.mark.parametrize(
        "path",
        [
            f"/cv/{HUGE}/edit",
            f"/cv/{HUGE}/preview",
            f"/cv/versions/{HUGE}",
            f"/cv/versions/{HUGE}/pdf",
            f"/cv/uploads/{HUGE}",
            f"/cv/versions?resume_id={HUGE}",
        ],
    )
    def test_get_with_huge_id_is_404(self, client, user, login, path):
        login(client, user)
        assert client.get(path).status_code == 404

    def test_post_with_huge_id_is_404(self, client, user, login, mine):
        login(client, user)
        assert client.post(f"/cv/{HUGE}/delete").status_code == 404
        assert client.post(f"/cv/{mine.id}/tailor", data={"job_id": HUGE}).status_code == 404
        assert client.post(f"/cv/{mine.id}/tailor", data={"job_choice": HUGE}).status_code == 404
        response = client.post(
            "/cv/new", data={"name": "x", "source_id": HUGE, "language": "tr", "template_key": "classic"}
        )
        assert response.status_code == 404

    def test_foreign_run_id_of_any_size_is_ignored(self, client, user, login, mine):
        login(client, user)
        version = factories.make_resume_version(mine)
        assert client.get(f"/cv/versions/{version.id}?run={HUGE}").status_code == 200


class TestCorruptUploadRow:
    def test_unexpected_parsed_shape_does_not_break_pages(self, client, user, login):
        """Eski ya da bozuk bir ayrıştırma kaydı sayfayı düşürmemeli; boş sayılır."""
        upload = factories.make_resume_upload(
            user,
            parsed={"status": "done", "data": "bozuk", "file": "x", "unknown_headings": "abc"},
            parse_warnings=["x", {"a": 1}],
        )
        login(client, user)
        assert imports.parsed_data(upload) == {}
        assert client.get(f"/cv/uploads/{upload.id}").status_code == 200
        assert client.get(f"/ats/new?upload_id={upload.id}").status_code == 200
        response = client.post(
            "/ats/new", data={"source": f"upload:{upload.id}", "job_text": "Aranan nitelikler: Python " * 5}
        )
        assert response.status_code < 500

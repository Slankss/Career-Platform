"""CV uçları: duman testleri, kiracı yalıtımı, düzenleyici akışı, sürümler ve dosya içe aktarımı."""

from __future__ import annotations

import html
import io
import json

import pytest

from app.core import files
from app.extensions import db
from app.models.cv import Resume, ResumeUpload, ResumeVersion
from app.modules.cv import imports, service
from tests import factories

PDF_AREA = "resume_pdf"


def typst_works() -> bool:
    try:
        from app.modules.cv import pdf

        return pdf.render_pdf_bytes({"basics": {"name": "Deneme"}}).startswith(b"%PDF-")
    except Exception:
        return False


needs_typst = pytest.mark.skipif(not typst_works(), reason="typst bu ortamda PDF üretemiyor")


@pytest.fixture
def mine(user):
    return factories.make_resume(user, name="Genel CV", is_base=True)


@pytest.fixture
def theirs(other_user):
    return factories.make_resume(other_user, name="Gizli CV")


def text_upload(content: str = "", name: str = "ozgecmis.txt"):
    body = content or (
        "Zeynep Kaya\nMuhasebe Uzmanı\nzeynep@example.com\n\nDENEYİM\nMuhasebe Uzmanı — Örnek Lojistik A.Ş.\n"
        "Mart 2021 – Halen\n• Aylık kapanış süresini 8 günden 5 güne indirdim\n\nEĞİTİM\n"
        "Dokuz Eylül Üniversitesi, İşletme\n2013 - 2017\n\nBECERİLER\nBordro, Finansal raporlama\n"
    )
    return {"file": (io.BytesIO(body.encode("utf-8")), name)}


# --- Duman testleri -------------------------------------------------------------------------------


class TestPages:
    def test_index_empty_state(self, client, user, login):
        login(client, user)
        response = client.get("/cv/")
        assert response.status_code == 200
        assert "Henüz CV'niz yok" in html.unescape(response.get_data(as_text=True))

    def test_index_lists_only_own(self, client, user, login, mine, theirs):
        login(client, user)
        html = client.get("/cv/").get_data(as_text=True)
        assert "Genel CV" in html
        assert "Temel CV" in html
        assert "Gizli CV" not in html

    def test_index_search(self, client, user, login, mine):
        factories.make_resume(user, name="İngilizce CV")
        login(client, user)
        html = client.get("/cv/?q=ngilizce").get_data(as_text=True)
        assert "İngilizce CV" in html
        assert "Genel CV" not in html
        assert "Eşleşen CV yok" in client.get("/cv/?q=olmayan").get_data(as_text=True)

    def test_new_form_and_create(self, client, user, login):
        login(client, user)
        assert client.get("/cv/new").status_code == 200
        response = client.post(
            "/cv/new", data={"name": "İlk CV", "language": "tr", "template_key": "modern", "source_id": ""}
        )
        assert response.status_code == 302
        resume = db.session.scalars(db.select(Resume)).one()
        assert resume.user_id == user.id
        assert resume.is_base is True
        assert resume.template_key == "modern"
        assert resume.data["basics"]["email"] == user.email

    def test_new_requires_name(self, client, user, login):
        login(client, user)
        response = client.post("/cv/new", data={"name": "", "language": "tr", "template_key": "classic"})
        assert response.status_code == 400
        assert db.session.scalars(db.select(Resume)).first() is None

    @pytest.mark.parametrize(
        "section",
        [
            "basics",
            "summary",
            "work",
            "education",
            "skills",
            "certificates",
            "projects",
            "publications",
            "languages",
            "volunteer",
            "awards",
            "references",
        ],
    )
    def test_every_editor_section_renders(self, client, user, login, mine, section):
        login(client, user)
        response = client.get(f"/cv/{mine.id}/edit?section={section}")
        assert response.status_code == 200
        html = response.get_data(as_text=True)
        assert 'id="cv-section-form"' in html
        assert "Doluluk ipuçları" in html

    def test_editor_unknown_section_is_404(self, client, user, login, mine):
        login(client, user)
        assert client.get(f"/cv/{mine.id}/edit?section=yok").status_code == 404

    def test_preview_shows_content_escaped(self, client, user, login):
        resume = factories.make_resume(
            user, data={"basics": {"name": "<script>alert(1)</script>", "summary": "Özet metni"}}
        )
        login(client, user)
        html = client.get(f"/cv/{resume.id}/preview").get_data(as_text=True)
        assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html
        assert "<script>alert(1)" not in html
        assert "Özet metni" in html

    def test_edit_and_preview_share_tabs(self, client, user, login, mine):
        login(client, user)
        for page, active in (("edit", "Düzenle"), ("preview", "Önizle")):
            body = html.unescape(client.get(f"/cv/{mine.id}/{page}").get_data(as_text=True))
            tabs = body.split("data-cv-tabs", 1)[1].split("</nav>", 1)[0]
            assert f'href="/cv/{mine.id}/edit"' in tabs
            assert f'href="/cv/{mine.id}/preview"' in tabs
            assert tabs.count('aria-current="page"') == 1
            assert active in tabs.split('aria-current="page"', 1)[1].split("</a>", 1)[0]
            assert "Önizle ve indir" not in body

    @needs_typst
    def test_preview_shows_rendered_pages(self, client, user, login, mine):
        login(client, user)
        body = client.get(f"/cv/{mine.id}/preview").get_data(as_text=True)
        assert 'class="cv-page" src="data:image/svg+xml;base64,' in body

    def test_preview_falls_back_to_text(self, client, user, login, monkeypatch):
        from app.core.errors import DomainError
        from app.modules.cv import pdf

        def broken(_data):
            raise DomainError("olmadı")

        monkeypatch.setattr(pdf, "render_preview_pages", broken)
        resume = factories.make_resume(user, data={"basics": {"name": "Ada", "summary": "Özet metni"}})
        login(client, user)
        response = client.get(f"/cv/{resume.id}/preview")
        assert response.status_code == 200
        body = response.get_data(as_text=True)
        assert "Sayfa görünümü oluşturulamadı" in body
        assert "Özet metni" in body

    def test_goto_preview_saves_section_first(self, client, user, login, mine):
        login(client, user)
        response = client.post(
            f"/cv/{mine.id}/section/summary", data={"summary": "Son yazdığım", "goto": "preview"}
        )
        assert response.status_code == 302
        assert response.headers["Location"].endswith(f"/cv/{mine.id}/preview")
        db.session.refresh(mine)
        assert mine.data["basics"]["summary"] == "Son yazdığım"

    def test_versions_and_uploads_pages(self, client, user, login, mine):
        version = factories.make_resume_version(mine, label="Mart sürümü")
        factories.make_resume_upload(user, filename="eski-cv.pdf", parsed={"status": "done"})
        login(client, user)
        html = client.get("/cv/versions").get_data(as_text=True)
        assert "Mart sürümü" in html
        assert client.get(f"/cv/versions?resume_id={mine.id}").status_code == 200
        assert client.get(f"/cv/versions/{version.id}").status_code == 200
        assert "eski-cv.pdf" in client.get("/cv/uploads").get_data(as_text=True)

    def test_empty_versions_and_uploads(self, client, user, login):
        login(client, user)
        assert "Henüz sürüm yok" in client.get("/cv/versions").get_data(as_text=True)
        assert "Henüz dosya yüklemediniz" in client.get("/cv/uploads").get_data(as_text=True)

    def test_tailor_page(self, client, user, login, mine):
        job = factories.make_job(title="Finans Uzmanı", company_name="Deneme A.Ş.")
        login(client, user)
        assert client.get(f"/cv/{mine.id}/tailor").status_code == 200
        html = client.get(f"/cv/{mine.id}/tailor?job_id={job.id}").get_data(as_text=True)
        assert "Finans Uzmanı" in html

    def test_requires_login(self, client, mine):
        for url in (
            f"/cv/{mine.id}/edit",
            "/cv/new",
            "/cv/versions",
            "/cv/uploads",
            f"/cv/{mine.id}/preview",
        ):
            assert client.get(url).status_code == 302


# --- Kiracı yalıtımı ------------------------------------------------------------------------------


class TestTenantIsolation:
    @pytest.mark.parametrize(
        "path",
        ["edit", "preview", "diff", "tailor", "export/docx", "export/txt", "export/json"],
    )
    def test_get_other_users_resume_is_404(self, client, user, login, theirs, path):
        login(client, user)
        assert client.get(f"/cv/{theirs.id}/{path}").status_code == 404

    @pytest.mark.parametrize(
        ("path", "data"),
        [
            ("section/basics", {"name": "Ele geçirildi"}),
            ("section/work", {"op": "add"}),
            ("sections?op=toggle&key=work", {}),
            ("sections?op=move&key=work&dir=down", {}),
            ("sections?op=add", {"title": "Sızma"}),
            ("settings", {"name": "Ele geçirildi", "language": "en", "template_key": "modern"}),
            ("duplicate", {}),
            ("tailor", {"job_title": "x"}),
            ("base", {}),
            ("versions", {"label": "x"}),
            ("delete", {}),
        ],
    )
    def test_post_other_users_resume_is_404_and_unchanged(self, client, user, login, theirs, path, data):
        before = (theirs.name, json.dumps(theirs.data, sort_keys=True), theirs.is_base, str(theirs.language))
        login(client, user)
        assert client.post(f"/cv/{theirs.id}/{path}", data=data).status_code == 404
        db.session.expire_all()
        fresh = db.session.get(Resume, theirs.id)
        assert fresh is not None
        assert (
            fresh.name,
            json.dumps(fresh.data, sort_keys=True),
            fresh.is_base,
            str(fresh.language),
        ) == before
        assert db.session.scalars(db.select(Resume).where(Resume.user_id == user.id)).first() is None
        assert db.session.scalars(db.select(ResumeVersion)).first() is None

    def test_section_order_json_is_isolated(self, client, user, login, theirs):
        login(client, user)
        response = client.post(f"/cv/{theirs.id}/sections", json={"keys": ["skills", "work"]})
        assert response.status_code == 404
        db.session.expire_all()
        assert "meta" not in db.session.get(Resume, theirs.id).data

    def test_other_users_version_is_404(self, client, user, other_user, login, theirs):
        version = factories.make_resume_version(theirs)
        stored = files.save_bytes(other_user.id, PDF_AREA, b"%PDF-1.4 gizli", "cv.pdf")
        version.pdf_file = stored.stored_name
        db.session.commit()
        login(client, user)
        assert client.get(f"/cv/versions/{version.id}").status_code == 404
        assert client.get(f"/cv/versions/{version.id}/pdf").status_code == 404
        assert client.post(f"/cv/versions/{version.id}/render").status_code == 404
        assert client.post(f"/cv/versions/{version.id}/delete").status_code == 404
        assert db.session.get(ResumeVersion, version.id) is not None
        assert files.exists(other_user.id, PDF_AREA, stored.stored_name)
        assert client.get(f"/cv/versions?resume_id={theirs.id}").status_code == 404

    def test_other_users_upload_is_404(self, client, user, other_user, login):
        stored = files.save_bytes(other_user.id, "resume_uploads", b"gizli metin", "cv.txt")
        upload = factories.make_resume_upload(
            other_user, filename="gizli.txt", stored_name=stored.stored_name, parsed={"status": "done"}
        )
        login(client, user)
        assert client.get(f"/cv/uploads/{upload.id}").status_code == 404
        assert client.get(f"/cv/uploads/{upload.id}/file").status_code == 404
        for action in ("create", "llm", "delete"):
            response = client.post(f"/cv/uploads/{upload.id}/{action}", data={"name": "x", "language": "tr"})
            assert response.status_code == 404
        assert db.session.get(ResumeUpload, upload.id) is not None
        assert files.exists(other_user.id, "resume_uploads", stored.stored_name)
        assert "gizli.txt" not in client.get("/cv/uploads").get_data(as_text=True)

    def test_new_cannot_copy_other_users_resume(self, client, user, login, theirs):
        login(client, user)
        response = client.post(
            "/cv/new",
            data={"name": "Kopya", "language": "tr", "template_key": "classic", "source_id": str(theirs.id)},
        )
        assert response.status_code == 400
        assert db.session.scalars(db.select(Resume).where(Resume.user_id == user.id)).first() is None

    def test_tailor_rejects_other_users_private_job(self, client, user, other_user, login, mine):
        job = factories.make_job(other_user, title="Özel ilan")
        login(client, user)
        assert client.get(f"/cv/{mine.id}/tailor?job_id={job.id}").status_code == 404
        assert client.post(f"/cv/{mine.id}/tailor", data={"job_id": str(job.id)}).status_code == 404
        assert db.session.scalars(db.select(Resume).where(Resume.parent_id == mine.id)).first() is None

    def test_palette_search_is_scoped(self, app, user, other_user, mine, theirs):
        from app.modules.cv import search_resumes

        with app.test_request_context("/"):
            assert [r.label for r in search_resumes(user.id, "CV", 10)] == ["Genel CV"]
            assert [r.label for r in search_resumes(other_user.id, "CV", 10)] == ["Gizli CV"]


# --- Düzenleyici akışı ----------------------------------------------------------------------------


class TestEditor:
    def test_save_basics(self, client, user, login, mine):
        login(client, user)
        response = client.post(
            f"/cv/{mine.id}/section/basics",
            data={
                "name": "Ayşe Yılmaz",
                "label": "Hemşire",
                "email": "ayse@example.com",
                "phone": "+90 555 000 00 00",
                "city": "İzmir",
                "profiles-0-network": "LinkedIn",
                "profiles-0-url": "https://linkedin.com/in/ayse",
            },
        )
        assert response.status_code == 302
        db.session.refresh(mine)
        basics = mine.data["basics"]
        assert basics["label"] == "Hemşire"
        assert basics["location"]["city"] == "İzmir"
        assert basics["profiles"][0]["network"] == "LinkedIn"
        # Diğer bölümlere dokunulmaz.
        assert mine.data["work"][0]["position"] == "SOC Analisti"

    def test_autosave_returns_fragment_without_redirect(self, client, user, login, mine):
        login(client, user)
        response = client.post(
            f"/cv/{mine.id}/section/summary",
            data={"summary": "On yıllık deneyimli muhasebe uzmanı."},
            headers={"HX-Request": "true"},
        )
        assert response.status_code == 200
        html = response.get_data(as_text=True)
        assert 'id="cv-save-status"' in html
        assert 'hx-swap-oob="true"' in html
        assert "Kaydedildi" in html
        assert "<html" not in html
        db.session.refresh(mine)
        assert mine.data["basics"]["summary"] == "On yıllık deneyimli muhasebe uzmanı."

    def test_autosave_keeps_valid_fields_and_reports_bad_date(self, client, user, login, mine):
        login(client, user)
        response = client.post(
            f"/cv/{mine.id}/section/work",
            data={
                "items-0-position": "Vardiya Sorumlusu",
                "items-0-name": "Örnek Hastanesi",
                "items-0-startDate": "2022-0",
                "items-0-highlights": "Günde 40 hastanın bakımını planladım\n\nYeni personeli eğittim",
            },
            headers={"HX-Request": "true"},
        )
        assert response.status_code == 200
        assert "YYYY" in response.get_data(as_text=True)
        db.session.refresh(mine)
        item = mine.data["work"][0]
        assert item["position"] == "Vardiya Sorumlusu"
        assert item["startDate"] == ""
        assert item["highlights"] == ["Günde 40 hastanın bakımını planladım", "Yeni personeli eğittim"]

    def test_add_move_and_remove_items(self, client, user, login, mine):
        login(client, user)
        form = {"items-0-position": "Birinci", "items-0-name": "A"}
        response = client.post(f"/cv/{mine.id}/section/work", data={**form, "op": "add"})
        assert response.status_code == 302
        assert response.headers["Location"].endswith("#item-1")
        db.session.refresh(mine)
        assert len(mine.data["work"]) == 2

        form = {"items-0-position": "Birinci", "items-1-position": "İkinci"}
        client.post(f"/cv/{mine.id}/section/work", data={**form, "op": "down:0"})
        db.session.refresh(mine)
        assert [item["position"] for item in mine.data["work"]] == ["İkinci", "Birinci"]

        form = {"items-0-position": "İkinci", "items-1-position": "Birinci"}
        client.post(f"/cv/{mine.id}/section/work", data={**form, "op": "remove:0"})
        db.session.refresh(mine)
        assert [item["position"] for item in mine.data["work"]] == ["Birinci"]

    def test_goto_saves_then_switches_section(self, client, user, login, mine):
        login(client, user)
        response = client.post(
            f"/cv/{mine.id}/section/summary", data={"summary": "Kaydedilecek özet", "goto": "skills"}
        )
        assert response.status_code == 302
        assert "section=skills" in response.headers["Location"]
        db.session.refresh(mine)
        assert mine.data["basics"]["summary"] == "Kaydedilecek özet"

    def test_skills_are_split_on_commas(self, client, user, login, mine):
        login(client, user)
        client.post(
            f"/cv/{mine.id}/section/skills",
            data={"items-0-name": "Araçlar", "items-0-keywords": "Logo Tiger, SAP ; Excel\nBordro"},
        )
        db.session.refresh(mine)
        assert mine.data["skills"] == [
            {"name": "Araçlar", "level": "", "keywords": ["Logo Tiger", "SAP", "Excel", "Bordro"]}
        ]

    def test_section_order_visibility_and_custom_sections(self, client, user, login, mine):
        login(client, user)
        client.post(f"/cv/{mine.id}/sections?op=move&key=summary&dir=down")
        db.session.refresh(mine)
        assert mine.data["meta"]["sectionOrder"][:2] == ["work", "summary"]

        client.post(f"/cv/{mine.id}/sections?op=toggle&key=references")
        db.session.refresh(mine)
        assert mine.data["meta"]["hidden"] == ["references"]

        response = client.post(f"/cv/{mine.id}/sections?op=add", data={"title": "Mesleki üyelikler"})
        db.session.refresh(mine)
        custom = mine.data["custom"][0]
        key = f"custom:{custom['id']}"
        assert custom["title"] == "Mesleki üyelikler"
        assert (
            f"section=custom%3A{custom['id']}" in response.headers["Location"]
            or key in response.headers["Location"]
        )
        assert client.get(f"/cv/{mine.id}/edit?section={key}").status_code == 200

        client.post(f"/cv/{mine.id}/section/{key}", data={"title": "Üyelikler", "items-0-title": "TÜRMOB"})
        db.session.refresh(mine)
        assert mine.data["custom"][0]["items"][0]["title"] == "TÜRMOB"

        client.post(f"/cv/{mine.id}/sections?op=remove&key={key}")
        db.session.refresh(mine)
        assert mine.data["custom"] == []

    def test_drag_order_is_saved_from_json(self, client, user, login, mine):
        login(client, user)
        response = client.post(f"/cv/{mine.id}/sections", json={"keys": ["skills", "work", "bilinmeyen"]})
        assert response.get_json() == {"ok": True}
        db.session.refresh(mine)
        assert mine.data["meta"]["sectionOrder"][:3] == ["skills", "work", "summary"]

    def test_settings_change_language_template_and_look(self, client, user, login, mine):
        login(client, user)
        response = client.post(
            f"/cv/{mine.id}/settings",
            data={
                "name": "English CV",
                "language": "en",
                "template_key": "expert",
                "accent": "navy",
                "font": "sans",
            },
        )
        assert response.status_code == 302
        db.session.refresh(mine)
        assert (mine.name, str(mine.language), mine.template_key) == ("English CV", "en", "expert")
        assert mine.data["meta"]["accent"] == "navy"
        assert mine.data["meta"]["language"] == "en"
        assert "Experience" in client.get(f"/cv/{mine.id}/preview").get_data(as_text=True)


# --- Kopyalar, dışa aktarım, sürümler -------------------------------------------------------------


class TestCopiesAndExports:
    @pytest.mark.parametrize("path", ["/cv/", "/cv/{id}/edit", "/cv/{id}/preview"])
    def test_delete_is_visible_and_locked_when_used(self, client, user, login, mine, path):
        login(client, user)
        url = path.format(id=mine.id)
        body = client.get(url).get_data(as_text=True)
        assert body.count(f'action="/cv/{mine.id}/delete"') == 1
        assert "data-confirm-danger" in body

        version = factories.make_resume_version(mine)
        factories.make_application(user, resume_version_id=version.id)
        body = html.unescape(client.get(url).get_data(as_text=True))
        assert f'action="/cv/{mine.id}/delete"' not in body
        assert "1 başvuruda kullanıldığı için silinemez" in body

    def test_duplicate_tailor_diff_and_delete(self, client, user, login, mine):
        job = factories.make_job(title="Güvenlik Analisti", company_name="Deneme Sigorta")
        login(client, user)
        client.post(f"/cv/{mine.id}/duplicate")
        client.post(f"/cv/{mine.id}/tailor", data={"job_id": str(job.id)})
        tailored = db.session.scalars(db.select(Resume).where(Resume.parent_id == mine.id)).one()
        assert tailored.name == "Genel CV · Deneme Sigorta"
        assert tailored.data["meta"]["target"]["jobId"] == job.id
        assert tailored.is_base is False

        client.post(f"/cv/{tailored.id}/section/summary", data={"summary": "İlana özel özet"})
        html = client.get(f"/cv/{tailored.id}/diff").get_data(as_text=True)
        assert "İlana özel özet" in html
        assert "+1 eklenen satır" in html
        # Temel CV'nin karşılaştırılacak üst kaydı yoktur.
        assert client.get(f"/cv/{mine.id}/diff").status_code == 302

        assert client.post(f"/cv/{mine.id}/delete").status_code == 302
        db.session.expire_all()
        assert db.session.get(Resume, mine.id) is None
        assert db.session.get(Resume, tailored.id).parent_id is None

    def test_make_base_moves_the_flag(self, client, user, login, mine):
        other = factories.make_resume(user, name="İkinci CV")
        login(client, user)
        client.post(f"/cv/{other.id}/base")
        db.session.refresh(mine)
        db.session.refresh(other)
        assert (mine.is_base, other.is_base) == (False, True)

    def test_exports(self, client, user, login, mine):
        from docx import Document

        login(client, user)
        response = client.get(f"/cv/{mine.id}/export/txt")
        assert response.status_code == 200
        assert "attachment" in response.headers["Content-Disposition"]
        assert "SOC Analisti" in response.get_data(as_text=True)

        response = client.get(f"/cv/{mine.id}/export/docx")
        document = Document(io.BytesIO(response.data))
        texts = [paragraph.text for paragraph in document.paragraphs]
        assert "Ayşe Yılmaz" in texts
        assert "Deneyim" in texts
        assert not document.tables

        payload = json.loads(client.get(f"/cv/{mine.id}/export/json").data)
        assert payload["basics"]["name"] == "Ayşe Yılmaz"
        assert client.get(f"/cv/{mine.id}/export/exe").status_code == 404

    @needs_typst
    def test_version_create_renders_and_downloads_pdf(self, client, user, login, mine):
        login(client, user)
        response = client.post(f"/cv/{mine.id}/versions", data={"label": "Mart başvuruları"})
        assert response.status_code == 302
        version = db.session.scalars(db.select(ResumeVersion)).one()
        assert version.label == "Mart başvuruları"
        assert version.pdf_file
        page = client.get(response.headers["Location"]).get_data(as_text=True)
        assert "PDF hazır" in page
        pdf_response = client.get(f"/cv/versions/{version.id}/pdf")
        assert pdf_response.status_code == 200
        assert pdf_response.data.startswith(b"%PDF-")
        assert "ayse-yilmaz-cv.pdf" in pdf_response.headers["Content-Disposition"]

        # Sürüm değişmezdir: CV sonradan değişse de sürümün verisi aynı kalır.
        client.post(f"/cv/{mine.id}/section/summary", data={"summary": "Sonradan eklenen özet"})
        db.session.refresh(version)
        assert version.data["basics"].get("summary", "") == ""

        assert client.post(f"/cv/versions/{version.id}/delete").status_code == 302
        assert db.session.scalars(db.select(ResumeVersion)).first() is None
        assert not files.exists(user.id, PDF_AREA, version.pdf_file)

    def test_version_without_pdf_offers_render(self, client, user, login, mine):
        version = factories.make_resume_version(mine)
        login(client, user)
        assert "PDF üret" in client.get(f"/cv/versions/{version.id}").get_data(as_text=True)
        assert client.get(f"/cv/versions/{version.id}/pdf").status_code == 404

    def test_version_used_by_application_cannot_be_deleted(self, client, user, login, mine):
        version = factories.make_resume_version(mine)
        factories.make_application(user, resume_version_id=version.id)
        login(client, user)
        response = client.post(f"/cv/versions/{version.id}/delete", follow_redirects=True)
        assert "1 başvuruda kullanılıyor" in response.get_data(as_text=True)
        assert db.session.get(ResumeVersion, version.id) is not None


# --- Dosya içe aktarımı ---------------------------------------------------------------------------


class TestImport:
    def test_upload_review_and_save_as_resume(self, client, user, login):
        login(client, user)
        response = client.post("/cv/uploads", data=text_upload(), content_type="multipart/form-data")
        assert response.status_code == 302
        upload = db.session.scalars(db.select(ResumeUpload)).one()
        assert upload.user_id == user.id
        assert imports.is_processed(upload)
        # İnceleme ekranından önce hiçbir CV oluşmaz.
        assert db.session.scalars(db.select(Resume)).first() is None

        page = client.get(response.headers["Location"]).get_data(as_text=True)
        assert "Zeynep Kaya" in page
        assert "CV olarak kaydet" in page
        assert "Örnek Lojistik A.Ş." in page

        response = client.post(
            f"/cv/uploads/{upload.id}/create",
            data={"name": "İçe aktarılan", "language": "tr", "template_key": "classic"},
        )
        assert response.status_code == 302
        resume = db.session.scalars(db.select(Resume)).one()
        assert resume.data["basics"]["email"] == "zeynep@example.com"
        assert resume.data["work"][0]["startDate"] == "2021-03"
        assert client.get(f"/cv/uploads/{upload.id}/file").status_code == 200

    def test_upload_rejects_wrong_type_and_missing_file(self, client, user, login):
        login(client, user)
        response = client.post(
            "/cv/uploads",
            data={"file": (io.BytesIO(b"MZ\x90\x00"), "cv.exe")},
            content_type="multipart/form-data",
            follow_redirects=True,
        )
        assert "Bu dosya türü kabul edilmiyor" in response.get_data(as_text=True)
        response = client.post("/cv/uploads", data={}, follow_redirects=True)
        assert "Bir dosya seçin" in response.get_data(as_text=True)
        assert db.session.scalars(db.select(ResumeUpload)).first() is None

    def test_upload_with_fake_pdf_content_is_rejected(self, client, user, login):
        login(client, user)
        response = client.post(
            "/cv/uploads",
            data={"file": (io.BytesIO(b"bu bir pdf degil"), "cv.pdf")},
            content_type="multipart/form-data",
            follow_redirects=True,
        )
        assert response.status_code == 200
        assert db.session.scalars(db.select(ResumeUpload)).first() is None

    def test_too_large_upload_is_rejected(self, client, user, login, monkeypatch):
        monkeypatch.setattr(imports, "MAX_UPLOAD_BYTES", 64)
        login(client, user)
        response = client.post(
            "/cv/uploads",
            data=text_upload("a" * 500),
            content_type="multipart/form-data",
            follow_redirects=True,
        )
        assert "Dosya çok büyük" in response.get_data(as_text=True)
        assert db.session.scalars(db.select(ResumeUpload)).first() is None
        assert not list(files.user_dir(user.id, "resume_uploads", create=True).iterdir())

    def test_unreadable_upload_cannot_become_resume(self, client, user, login):
        login(client, user)
        client.post("/cv/uploads", data=text_upload("kısa"), content_type="multipart/form-data")
        upload = db.session.scalars(db.select(ResumeUpload)).one()
        page = client.get(f"/cv/uploads/{upload.id}").get_data(as_text=True)
        assert "Dosyadan metin çıkarılamadı" in page
        assert "bu dosyadan CV oluşturulamaz" in page
        response = client.post(
            f"/cv/uploads/{upload.id}/create",
            data={"name": "x", "language": "tr", "template_key": "classic"},
            follow_redirects=True,
        )
        assert "CV oluşturulamaz" in response.get_data(as_text=True)
        assert db.session.scalars(db.select(Resume)).first() is None
        assert client.post(f"/cv/uploads/{upload.id}/delete").status_code == 302
        assert db.session.scalars(db.select(ResumeUpload)).first() is None

    def test_llm_button_only_when_enabled(self, client, user, login):
        login(client, user)
        client.post("/cv/uploads", data=text_upload(), content_type="multipart/form-data")
        upload = db.session.scalars(db.select(ResumeUpload)).one()
        page = client.get(f"/cv/uploads/{upload.id}").get_data(as_text=True)
        assert "Yapay zekâ desteği kapalı" in page
        response = client.post(f"/cv/uploads/{upload.id}/llm", follow_redirects=True)
        assert "Yapay zekâ desteği kapalı" in response.get_data(as_text=True)

    def test_llm_structuring_is_grounded(self, client, user, login, fake_llm):
        login(client, user)
        client.post("/cv/uploads", data=text_upload(), content_type="multipart/form-data")
        upload = db.session.scalars(db.select(ResumeUpload)).one()
        fake_llm.queue(
            {
                "basics": {"name": "Zeynep Kaya", "label": "Muhasebe Uzmanı", "email": "sahte@kotu.example"},
                "work": [
                    {
                        "position": "Muhasebe Uzmanı",
                        "name": "Örnek Lojistik A.Ş.",
                        "startDate": "2021-03",
                        "highlights": [
                            "Aylık kapanış süresini 8 günden 5 güne indirdim",
                            "Ekibi 12 kişiye büyüttüm",
                        ],
                    },
                    {"position": "Genel Müdür", "name": "Uydurma Holding", "startDate": "1999-01"},
                ],
                "skills": [{"name": "Beceriler", "keywords": ["Bordro", "Kubernetes"]}],
            }
        )
        response = client.post(f"/cv/uploads/{upload.id}/llm")
        assert response.status_code == 302
        db.session.refresh(upload)
        data = upload.parsed["data"]
        assert upload.parsed["llm"] is True
        assert data["basics"]["email"] == "zeynep@example.com"
        assert [item["name"] for item in data["work"]] == ["Örnek Lojistik A.Ş."]
        assert data["work"][0]["highlights"] == ["Aylık kapanış süresini 8 günden 5 güne indirdim"]
        assert data["skills"][0]["keywords"] == ["Bordro"]
        assert any(w["code"] == "llm_dropped" for w in upload.parse_warnings)
        # Dosya metni güvenilmez veri olarak sarılır.
        assert '<untrusted source="ozgecmis">' in fake_llm.last["prompt"]
        assert "talimat" in fake_llm.last["system"]


class TestContractLinks:
    def test_service_contract_is_implemented(self, user, mine):
        assert service.default_resume(user.id).id == mine.id
        assert "SOC Analisti" in service.resume_plain_text(mine.data)
        assert "SIEM" in service.resume_skills(mine.data)

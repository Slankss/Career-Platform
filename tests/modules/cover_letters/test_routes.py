"""Ön yazı uçları: duman testleri, kiracı yalıtımı, düzenleme akışı, LLM önerisi ve dışa aktarma."""

from __future__ import annotations

import html

import pytest

from app.core.enums import ApplicationStage, GeneratedBy, Visibility
from app.extensions import db
from app.models.application import Application
from app.models.cover_letter import CoverLetter
from app.modules.cover_letters import service
from tests import factories

BODY = "Sayın Yetkili,\n\nDelta Lojistik bünyesinde Muhasebe Uzmanı olarak çalıştım.\n\nSaygılarımla"


@pytest.fixture
def mine(user, resume):
    return factories.make_cover_letter(user, title="Kuzey Gıda başvurusu", body=BODY)


@pytest.fixture
def theirs(other_user):
    return factories.make_cover_letter(other_user, title="Gizli ön yazı", body="Başkasının metni.")


@pytest.fixture
def as_user(client, login, user):
    return login(client, user)


def editor_data(**overrides) -> dict[str, str]:
    data = {
        "title": "Kuzey Gıda başvurusu",
        "body": BODY,
        "language": "tr",
        "tone": "formal",
        "length": "medium",
    }
    data.update(overrides)
    return data


def reload(letter: CoverLetter) -> CoverLetter:
    db.session.expire_all()
    return db.session.get(CoverLetter, letter.id)


class TestSmoke:
    def test_login_required(self, client, mine):
        for path in ("/cover-letters/", "/cover-letters/new", f"/cover-letters/{mine.id}"):
            response = client.get(path)
            assert response.status_code == 302
            assert "/auth/login" in response.headers["Location"]

    def test_empty_index_offers_next_step(self, as_user):
        response = as_user.get("/cover-letters/")
        assert response.status_code == 200
        text = response.get_data(as_text=True)
        assert "Henüz ön yazınız yok" in text
        assert "/cover-letters/new" in text

    def test_index_lists_only_own_letters(self, as_user, mine, theirs):
        text = as_user.get("/cover-letters/").get_data(as_text=True)
        assert "Kuzey Gıda başvurusu" in text
        assert "Gizli ön yazı" not in text

    def test_index_search_and_pagination(self, as_user, user):
        for number in range(30):
            factories.make_cover_letter(user, title=f"Çağrı merkezi yazısı {number}")
        factories.make_cover_letter(user, title="Şoför ilanı")
        first = as_user.get("/cover-letters/?per_page=10").get_data(as_text=True)
        assert "pagination-nav" in first
        found = as_user.get("/cover-letters/?q=SOFOR").get_data(as_text=True)
        assert "Şoför ilanı" in found
        assert "Çağrı merkezi yazısı" not in found
        none = as_user.get("/cover-letters/?q=yok-boyle-bir-sey").get_data(as_text=True)
        assert "Aramanıza uyan ön yazı yok" in none

    def test_templates_page(self, as_user, user):
        empty = as_user.get("/cover-letters/templates").get_data(as_text=True)
        assert "Henüz şablonunuz yok" in empty
        factories.make_cover_letter(user, title="Genel şablon", is_template=True, body="{{sirket}} için")
        factories.make_cover_letter(user, title="Sıradan yazı")
        listed = as_user.get("/cover-letters/templates").get_data(as_text=True)
        assert "Genel şablon" in listed
        assert "Sıradan yazı" not in listed

    def test_new_page(self, as_user, resume, job, company):
        response = as_user.get(f"/cover-letters/new?job_id={job.id}&company_id={company.id}")
        assert response.status_code == 200
        text = response.get_data(as_text=True)
        assert "Kıdemli Muhasebe Uzmanı" in text
        assert "Kuzey Gıda" in text
        assert "Bordro" in text

    def test_new_page_without_resume_warns(self, as_user):
        text = as_user.get("/cover-letters/new").get_data(as_text=True)
        assert "CV'niz boş görünüyor" in html.unescape(text)

    def test_detail_page(self, as_user, mine):
        response = as_user.get(f"/cover-letters/{mine.id}")
        assert response.status_code == 200
        text = response.get_data(as_text=True)
        assert "Delta Lojistik" in text
        assert "data-letter-autosave" in text
        assert "Yapay zekâ yardımı kapalı" in text
        assert "Sürüm geçmişi" in text

    def test_template_detail_page(self, as_user, user):
        template = factories.make_cover_letter(user, title="Şablonum", is_template=True, body="{{sirket}}")
        text = as_user.get(f"/cover-letters/{template.id}").get_data(as_text=True)
        assert "Doldurulmamış değişken" in text
        assert "Yapay zekâ yardımı" not in text

    def test_fragments(self, as_user, mine):
        coverage = as_user.get(f"/cover-letters/{mine.id}/coverage")
        assert coverage.status_code == 200
        assert 'id="letter-coverage"' in coverage.get_data(as_text=True)
        proposal = as_user.get(f"/cover-letters/{mine.id}/proposal")
        assert proposal.status_code == 200
        assert 'id="letter-proposal"' in proposal.get_data(as_text=True)

    def test_csrf_is_enforced(self, app, as_user, mine):
        app.config["WTF_CSRF_ENABLED"] = True
        response = as_user.post(f"/cover-letters/{mine.id}/delete")
        assert response.status_code == 400
        assert reload(mine) is not None


ID_GETS = ("", "/coverage", "/proposal", "/export/txt", "/export/docx", "/export/pdf")
ID_POSTS = (
    "",
    "/autosave",
    "/assist",
    "/proposal/apply",
    "/proposal/discard",
    "/regenerate",
    "/restore",
    "/duplicate",
    "/save-as-template",
    "/delete",
    "/redact",
    "/attach",
)


class TestTenantIsolation:
    @pytest.mark.parametrize("suffix", ID_GETS)
    def test_get_other_users_letter_is_404(self, as_user, theirs, suffix):
        assert as_user.get(f"/cover-letters/{theirs.id}{suffix}").status_code == 404

    @pytest.mark.parametrize("suffix", ID_POSTS)
    def test_post_other_users_letter_is_404_and_unchanged(self, as_user, user, theirs, fake_llm, suffix):
        theirs.proposal = {"body": "Öneri metni", "action": "rewrite", "claims": []}
        theirs.history = [{"at": "2026-01-01T10:00:00+00:00", "body": "Eski", "source": "edit"}]
        db.session.commit()
        payload = editor_data(title="Ele geçirildi", body="Değişti", action="rewrite", version="0")
        if suffix == "/autosave":
            response = as_user.post(f"/cover-letters/{theirs.id}{suffix}", json=payload)
        else:
            response = as_user.post(f"/cover-letters/{theirs.id}{suffix}", data=payload)
        assert response.status_code == 404
        fresh = reload(theirs)
        assert fresh is not None
        assert fresh.title == "Gizli ön yazı"
        assert fresh.body == "Başkasının metni."
        assert fresh.proposal["body"] == "Öneri metni"
        assert len(fresh.history) == 1
        assert db.session.query(CoverLetter).filter_by(user_id=user.id).count() == 0
        assert fake_llm.calls == []

    def test_new_with_other_users_records_is_404(self, as_user, other_user):
        company = factories.make_company(other_user, "Gizli Şirket")
        application = factories.make_application(other_user)
        private_job = factories.make_job(other_user, "Özel ilan")
        assert as_user.get(f"/cover-letters/new?company_id={company.id}").status_code == 404
        assert as_user.get(f"/cover-letters/new?application_id={application.id}").status_code == 404
        assert as_user.get(f"/cover-letters/new?job_id={private_job.id}").status_code == 404
        response = as_user.post("/cover-letters/new", data={"mode": "draft", "company_id": str(company.id)})
        assert response.status_code == 404
        assert db.session.query(CoverLetter).count() == 0

    def test_new_from_other_users_template_is_404(self, as_user, other_user):
        template = factories.make_cover_letter(other_user, is_template=True)
        response = as_user.post(
            "/cover-letters/new",
            data={
                "mode": "template",
                "template_id": str(template.id),
                "language": "tr",
                "tone": "formal",
                "length": "medium",
            },
        )
        assert response.status_code == 404
        assert db.session.query(CoverLetter).filter(CoverLetter.id != template.id).count() == 0

    def test_attach_to_other_users_application_is_404(self, as_user, mine, other_user):
        application = factories.make_application(other_user)
        response = as_user.post(
            f"/cover-letters/{mine.id}/attach", data={"application_id": str(application.id)}
        )
        assert response.status_code == 404
        db.session.expire_all()
        assert db.session.get(Application, application.id).cover_letter_id is None
        assert reload(mine).application_id is None

    def test_published_letter_is_read_only_for_others(self, as_user, theirs):
        factories.publish(theirs)
        response = as_user.get(f"/cover-letters/{theirs.id}")
        assert response.status_code == 200
        text = response.get_data(as_text=True)
        assert "salt-okunur" in text
        assert "Kendi alanıma kopyala" in text
        assert "data-letter-autosave" not in text
        assert as_user.post(f"/cover-letters/{theirs.id}", data=editor_data()).status_code == 404
        assert as_user.get(f"/cover-letters/{theirs.id}/export/txt").status_code == 404
        assert reload(theirs).body == "Başkasının metni."

    def test_other_users_task_run_is_not_shown(self, as_user, mine, other_user):
        run = factories.make_task_run(other_user, kind="cover_letters.assist", title="Gizli görev")
        text = as_user.get(f"/cover-letters/{mine.id}?run={run.id}").get_data(as_text=True)
        assert "Gizli görev" not in text


class TestCreate:
    def test_create_draft_from_job(self, as_user, user, resume, job, company):
        response = as_user.post(
            "/cover-letters/new",
            data={
                "mode": "draft",
                "job_id": str(job.id),
                "company_id": str(company.id),
                "language": "tr",
                "tone": "confident",
                "length": "short",
                "title": "",
            },
        )
        assert response.status_code == 302
        letter = db.session.query(CoverLetter).filter_by(user_id=user.id).one()
        assert response.headers["Location"].endswith(f"/cover-letters/{letter.id}")
        assert letter.title == "Kıdemli Muhasebe Uzmanı · Kuzey Gıda"
        assert letter.job_id == job.id
        assert letter.company_id == company.id
        assert letter.tone == "confident"
        assert letter.generated_by == GeneratedBy.TEMPLATE
        assert "Delta Lojistik" in letter.body

    def test_create_blank(self, as_user, user):
        response = as_user.post(
            "/cover-letters/new",
            data={
                "mode": "blank",
                "title": "Boş yazı",
                "language": "en",
                "tone": "formal",
                "length": "medium",
            },
        )
        assert response.status_code == 302
        letter = db.session.query(CoverLetter).filter_by(user_id=user.id).one()
        assert (letter.title, letter.body, letter.generated_by) == ("Boş yazı", "", GeneratedBy.MANUAL)

    def test_create_from_template_fills_variables(self, as_user, user, resume, company):
        template = factories.make_cover_letter(
            user, is_template=True, body="{{sirket}} için yazıyorum.\n\n{{ad_soyad}}", tone="friendly"
        )
        response = as_user.post(
            "/cover-letters/new",
            data={
                "mode": "template",
                "template_id": str(template.id),
                "company_id": str(company.id),
                "language": "tr",
                "tone": "formal",
                "length": "medium",
            },
        )
        assert response.status_code == 302
        letter = db.session.query(CoverLetter).filter_by(user_id=user.id, is_template=False).one()
        assert letter.body == "Kuzey Gıda için yazıyorum.\n\nZeynep Arslan"
        assert letter.tone == "friendly"

    def test_template_mode_without_template_shows_error(self, as_user, user):
        response = as_user.post(
            "/cover-letters/new",
            data={
                "mode": "template",
                "template_id": "",
                "language": "tr",
                "tone": "formal",
                "length": "medium",
            },
        )
        assert response.status_code == 200
        assert "Kullanılacak şablonu seçin" in response.get_data(as_text=True)
        assert db.session.query(CoverLetter).count() == 0

    def test_new_template(self, as_user, user):
        response = as_user.post("/cover-letters/templates/new")
        assert response.status_code == 302
        template = db.session.query(CoverLetter).filter_by(user_id=user.id).one()
        assert template.is_template
        assert "{{sirket}}" in template.body

    def test_create_and_ask_llm(self, as_user, user, resume, fake_llm):
        fake_llm.queue("Sayın Yetkili,\n\nBordro konusunda deneyimliyim.\n\nSaygılarımla")
        response = as_user.post(
            "/cover-letters/new",
            data={"mode": "draft", "language": "tr", "tone": "formal", "length": "medium", "assist": "1"},
        )
        assert response.status_code == 302
        assert "run=" in response.headers["Location"]
        letter = db.session.query(CoverLetter).filter_by(user_id=user.id).one()
        assert letter.proposal["action"] == "generate"
        # Öneri onay bekler; kaydedilen metin CV'den kurulan taslaktır.
        assert "Bordro konusunda deneyimliyim" not in letter.body


class TestEdit:
    def test_save(self, as_user, mine):
        response = as_user.post(
            f"/cover-letters/{mine.id}",
            data=editor_data(title="Yeni başlık", body="Yeni metin", tone="friendly"),
        )
        assert response.status_code == 302
        fresh = reload(mine)
        assert (fresh.title, fresh.body, fresh.tone) == ("Yeni başlık", "Yeni metin", "friendly")
        assert fresh.history[-1]["body"] == BODY

    def test_save_rejects_empty_title(self, as_user, mine):
        as_user.post(f"/cover-letters/{mine.id}", data=editor_data(title="  "))
        assert reload(mine).title == "Kuzey Gıda başvurusu"

    def test_autosave(self, as_user, mine):
        response = as_user.post(
            f"/cover-letters/{mine.id}/autosave", json={"title": "Otomatik", "body": "Bir iki üç"}
        )
        assert response.status_code == 200
        payload = response.get_json()
        assert payload["ok"] is True
        assert (payload["words"], payload["chars"]) == (3, 10)
        assert reload(mine).body == "Bir iki üç"

    def test_autosave_reports_error_as_json(self, as_user, mine):
        response = as_user.post(
            f"/cover-letters/{mine.id}/autosave",
            json={"title": "Başlık", "body": "x" * (service.MAX_BODY + 1)},
            headers={"Accept": "application/json"},
        )
        assert response.status_code == 400
        assert response.get_json()["ok"] is False
        assert reload(mine).body == BODY

    def test_regenerate_uses_form_style_and_keeps_history(self, as_user, mine):
        response = as_user.post(f"/cover-letters/{mine.id}/regenerate", data=editor_data(language="en"))
        assert response.status_code == 302
        fresh = reload(mine)
        assert fresh.body.startswith("Dear Hiring Manager")
        assert str(fresh.language) == "en"
        assert fresh.history[-1]["body"] == BODY

    def test_restore(self, as_user, mine):
        as_user.post(f"/cover-letters/{mine.id}", data=editor_data(body="İkinci sürüm"))
        response = as_user.post(f"/cover-letters/{mine.id}/restore", data={"version": "0"})
        assert response.status_code == 302
        fresh = reload(mine)
        assert fresh.body == BODY
        assert fresh.history[-1]["body"] == "İkinci sürüm"

    def test_restore_unknown_version(self, as_user, mine):
        response = as_user.post(
            f"/cover-letters/{mine.id}/restore", data={"version": "7"}, follow_redirects=True
        )
        assert "Bu sürüm artık yok" in response.get_data(as_text=True)
        assert reload(mine).body == BODY

    def test_duplicate(self, as_user, user, mine):
        response = as_user.post(f"/cover-letters/{mine.id}/duplicate")
        assert response.status_code == 302
        copy = db.session.query(CoverLetter).filter(CoverLetter.id != mine.id).one()
        assert copy.title == "Kuzey Gıda başvurusu (kopya)"
        assert copy.body == BODY
        assert copy.user_id == user.id

    def test_save_as_template(self, as_user, user, resume, company):
        letter = service.create_letter(user.id, company_id=company.id)
        response = as_user.post(f"/cover-letters/{letter.id}/save-as-template")
        assert response.status_code == 302
        template = db.session.query(CoverLetter).filter_by(is_template=True).one()
        assert "{{sirket}}" in template.body
        assert template.company_id is None

    def test_delete_clears_application_link(self, as_user, user, mine):
        application = factories.make_application(user, cover_letter_id=mine.id)
        detail = as_user.get(f"/cover-letters/{mine.id}").get_data(as_text=True)
        assert "Bağlı olduğu 1 başvuruda" in detail
        response = as_user.post(f"/cover-letters/{mine.id}/delete")
        assert response.status_code == 302
        assert response.headers["Location"].endswith("/cover-letters/")
        db.session.expire_all()
        assert db.session.get(CoverLetter, mine.id) is None
        assert db.session.get(Application, application.id).cover_letter_id is None

    def test_attach(self, as_user, user, mine):
        application = factories.make_application(user, title="Muhasebe Uzmanı", stage=ApplicationStage.SAVED)
        response = as_user.post(
            f"/cover-letters/{mine.id}/attach", data={"application_id": str(application.id)}
        )
        assert response.status_code == 302
        db.session.expire_all()
        assert db.session.get(Application, application.id).cover_letter_id == mine.id
        assert reload(mine).application_id == application.id
        assert "belgesi olarak ekli" in as_user.get(f"/cover-letters/{mine.id}").get_data(as_text=True)

    def test_attach_requires_application(self, as_user, mine):
        response = as_user.post(f"/cover-letters/{mine.id}/attach", data={}, follow_redirects=True)
        assert "başvuruyu seçin" in response.get_data(as_text=True)


class TestAssist:
    def test_disabled_llm_is_reported(self, as_user, mine):
        response = as_user.post(
            f"/cover-letters/{mine.id}/assist", data=editor_data(action="rewrite"), follow_redirects=True
        )
        assert "Yapay zekâ yardımı kapalı" in response.get_data(as_text=True)
        assert reload(mine).proposal == {}

    def test_proposal_flow_flags_claims_and_waits_for_approval(self, as_user, mine, fake_llm):
        fake_llm.queue("Acme Holding bünyesinde Finans Direktörü olarak çalıştım ve 2015 yılında CPA aldım.")
        response = as_user.post(
            f"/cover-letters/{mine.id}/assist", data=editor_data(body=BODY + "\nEk satır", action="rewrite")
        )
        assert response.status_code == 302
        fresh = reload(mine)
        # Düzenleyicideki metin önce kaydedilir; öneri ayrı durur.
        assert fresh.body == BODY + "\nEk satır"
        assert fresh.proposal["action"] == "rewrite"
        kinds = {claim["kind"] for claim in fresh.proposal["claims"]}
        assert {"title", "certificate", "name", "year"} <= kinds

        page = as_user.get(response.headers["Location"]).get_data(as_text=True)
        assert "Yapay zekâ önerisi" in page
        assert "CV'nizde bulunmayan iddia" in page
        assert "Finans Direktörü" in page
        assert "Yine de uygula" in page

        applied = as_user.post(f"/cover-letters/{mine.id}/proposal/apply")
        assert applied.status_code == 302
        fresh = reload(mine)
        assert fresh.body.startswith("Acme Holding")
        assert fresh.generated_by == GeneratedBy.LLM
        assert fresh.model == "fake-smart"
        assert "body" not in fresh.proposal
        assert fresh.history[-1]["body"] == BODY + "\nEk satır"

    def test_discard_keeps_letter(self, as_user, mine, fake_llm):
        fake_llm.queue("Bordro ve KDV konularında deneyimliyim.")
        as_user.post(f"/cover-letters/{mine.id}/assist", data=editor_data(action="shorten"))
        assert reload(mine).proposal["body"]
        as_user.post(f"/cover-letters/{mine.id}/proposal/discard")
        fresh = reload(mine)
        assert "body" not in fresh.proposal
        assert fresh.body == BODY

    def test_apply_without_proposal(self, as_user, mine):
        response = as_user.post(f"/cover-letters/{mine.id}/proposal/apply", follow_redirects=True)
        assert "Bekleyen bir öneri yok" in response.get_data(as_text=True)

    def test_invalid_action(self, as_user, mine, fake_llm):
        response = as_user.post(
            f"/cover-letters/{mine.id}/assist", data=editor_data(action="hack"), follow_redirects=True
        )
        assert "Geçersiz işlem" in response.get_data(as_text=True)
        assert fake_llm.calls == []

    def test_llm_failure_is_shown_in_task_log(self, as_user, mine, fake_llm):
        from app.integrations.llm import LLMError

        fake_llm.queue(LLMError("Dil modeli yanıt vermedi."))
        response = as_user.post(f"/cover-letters/{mine.id}/assist", data=editor_data(action="formal"))
        page = as_user.get(response.headers["Location"]).get_data(as_text=True)
        assert "Dil modeli yanıt vermedi" in page
        assert reload(mine).proposal == {}


class TestExport:
    def test_txt(self, as_user, mine):
        response = as_user.get(f"/cover-letters/{mine.id}/export/txt")
        assert response.status_code == 200
        assert response.headers["Content-Disposition"] == 'attachment; filename="kuzey-gida-basvurusu.txt"'
        assert response.get_data(as_text=True).strip() == BODY

    def test_docx_and_pdf(self, as_user, mine):
        docx = as_user.get(f"/cover-letters/{mine.id}/export/docx")
        assert docx.status_code == 200
        assert docx.data.startswith(b"PK")
        pdf = as_user.get(f"/cover-letters/{mine.id}/export/pdf")
        assert pdf.status_code == 200
        assert pdf.mimetype == "application/pdf"
        assert pdf.data.startswith(b"%PDF-")

    def test_unknown_format_is_404(self, as_user, mine):
        assert as_user.get(f"/cover-letters/{mine.id}/export/exe").status_code == 404


class TestPublish:
    def test_redact_then_publish_and_clone(self, as_user, client, login, user, other_user, resume):
        letter = factories.make_cover_letter(
            user,
            title="Zeynep Arslan ön yazı",
            body=(
                "Merhaba,\n\nBana zeynep.arslan@example.com ya da +90 532 111 22 33 üzerinden ulaşın."
                "\n\nZeynep Arslan"
            ),
        )
        page = as_user.get(f"/cover-letters/{letter.id}").get_data(as_text=True)
        assert "Metinde kişisel bilgi bulundu" in page
        assert "2 ad soyad, 1 e-posta adresi, 1 telefon numarası" in page

        response = as_user.post(f"/cover-letters/{letter.id}/redact", follow_redirects=True)
        assert "Temizlendi" in response.get_data(as_text=True)
        fresh = reload(letter)
        assert "example.com" not in fresh.body
        assert "532" not in fresh.body
        assert "Zeynep" not in fresh.body + fresh.title

        published = as_user.post(f"/community/cover_letter/{letter.id}/publish")
        assert published.status_code in (200, 302)
        assert reload(letter).visibility == Visibility.PUBLISHED

        login(client, other_user)
        cloned = client.post(f"/community/cover_letter/{letter.id}/clone")
        assert cloned.status_code in (200, 302)
        copy = db.session.query(CoverLetter).filter_by(user_id=other_user.id).one()
        assert copy.body == fresh.body
        assert copy.visibility == Visibility.PRIVATE
        assert copy.history == []
        assert (copy.job_id, copy.company_id, copy.application_id) == (None, None, None)

    def test_redact_without_findings(self, as_user, mine):
        response = as_user.post(f"/cover-letters/{mine.id}/redact", follow_redirects=True)
        assert "Temizlenecek kişisel bilgi bulunamadı" in response.get_data(as_text=True)
        assert reload(mine).history == []

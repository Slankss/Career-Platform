"""Akış 2: ilan kaynağı çekimi (sahte HTTP) -> ortak katalog -> arama / süzgeç / kariyer profiline göre
eşleşme (teknik olmayan bir meslek ve bir güvenlik mesleği için) -> kaydet -> başvuruyu başlat ->
başvuru anı arşivi.

Kaynak gerçek Greenhouse sağlayıcısıdır; yalnız HTTP yanıtı sahtedir.
"""

from __future__ import annotations

import re

import responses

from app.core.enums import ApplicationChannel, ApplicationStage, SavedJobState
from app.extensions import db
from app.models import Application, ApplicationSnapshot
from app.models.job import AtsBoard, JobPosting, SavedJob
from app.modules.jobs import service as jobs_service
from tests import factories

BOARD_URL = "https://boards-api.greenhouse.io/v1/boards/cinarholding/jobs"


def _job(number: int, title: str, location: str, content: str, department: str) -> dict:
    return {
        "id": number,
        "title": title,
        "absolute_url": f"https://boards.greenhouse.io/cinarholding/jobs/{number}",
        "company_name": "Çınar Holding",
        "location": {"name": location},
        "first_published": "2026-01-10T08:00:00+03:00",
        "updated_at": "2026-01-12T08:00:00+03:00",
        "content": content,
        "departments": [{"id": number, "name": department}],
        "offices": [],
    }


BOARD_JSON = {
    "jobs": [
        _job(
            101,
            "Muhasebe Uzmanı",
            "İstanbul, Türkiye",
            "&lt;p&gt;Bordro, e-fatura ve genel muhasebe süreçlerini yürütecek, Excel ve Logo Tiger "
            "kullanan bir çalışma arkadaşı arıyoruz. KDV beyannamesi deneyimi beklenir.&lt;/p&gt;",
            "Finans",
        ),
        _job(
            102,
            "SOC Analisti",
            "Ankara, Türkiye",
            "&lt;p&gt;SIEM ve Splunk ile alarm inceleme, olay müdahale ve zafiyet yönetimi. "
            "ISO 27001 bilgisi tercih edilir.&lt;/p&gt;",
            "Bilgi Güvenliği",
        ),
        _job(
            103,
            "Depo Sorumlusu",
            "İzmir, Türkiye",
            "&lt;p&gt;Depo yönetimi, stok sayımı ve sevkiyat planlama deneyimi.&lt;/p&gt;",
            "Lojistik",
        ),
        _job(
            104,
            "Yazılım Geliştirici",
            "Remote",
            "&lt;p&gt;Python, Django ve PostgreSQL ile servis geliştirme.&lt;/p&gt;",
            "Teknoloji",
        ),
    ],
    "meta": {"total": 4},
}


def _titles(html: str) -> set[str]:
    return {
        title
        for title in ("Muhasebe Uzmanı", "SOC Analisti", "Depo Sorumlusu", "Yazılım Geliştirici")
        if title in html
    }


def _fetch_board(client) -> AtsBoard:
    added = client.post(
        "/jobs/boards",
        data={"target": "https://boards.greenhouse.io/cinarholding", "company_name": "Çınar Holding"},
    )
    assert added.status_code == 302
    board = db.session.query(AtsBoard).one()
    assert (board.ats_type, board.slug) == ("greenhouse", "cinarholding")
    fetched = client.post(f"/jobs/boards/{board.id}/fetch")
    assert fetched.status_code == 302
    assert client.get(fetched.headers["Location"]).status_code == 200
    return board


@responses.activate
def test_fetch_catalogue_match_save_apply_snapshot(client, user, other_user, login, frozen_time):
    responses.get(BOARD_URL, json=BOARD_JSON)
    # Ayşe muhasebeci (teknik olmayan meslek), Mehmet güvenlik uzmanı.
    factories.make_career_profile(
        user,
        domains=["finance"],
        target_titles=["Muhasebe Uzmanı"],
        skills=["Muhasebe", "Bordro", "E-fatura"],
        locations=["İstanbul"],
    )
    factories.make_career_profile(
        other_user,
        domains=["cybersecurity"],
        target_titles=["SOC Analisti"],
        skills=["SIEM", "Splunk"],
        locations=["Ankara"],
    )
    login(client, user)
    board = _fetch_board(client)

    jobs = {job.title: job for job in db.session.query(JobPosting)}
    assert set(jobs) == {"Muhasebe Uzmanı", "SOC Analisti", "Depo Sorumlusu", "Yazılım Geliştirici"}
    assert all(job.owner_user_id is None and job.board_id == board.id for job in jobs.values())
    accounting, soc = jobs["Muhasebe Uzmanı"], jobs["SOC Analisti"]
    assert {"Muhasebe", "Bordro", "E-fatura"} <= set(accounting.skills)
    assert {"SIEM", "Splunk"} <= set(soc.skills)
    assert accounting.city == "İstanbul"
    assert "<script" not in (accounting.description_html or "")

    # --- Katalog, arama, süzgeç --------------------------------------------------------------------
    assert _titles(client.get("/jobs/").get_data(as_text=True)) == set(jobs)
    assert _titles(client.get("/jobs/?q=muhasebe").get_data(as_text=True)) == {"Muhasebe Uzmanı"}
    assert _titles(client.get("/jobs/?q=MUHASEBE UZMANI").get_data(as_text=True)) == {"Muhasebe Uzmanı"}
    assert _titles(client.get("/jobs/?q=konum:izmir").get_data(as_text=True)) == {"Depo Sorumlusu"}
    assert _titles(client.get("/jobs/?q=konum:İSTANBUL").get_data(as_text=True)) == {"Muhasebe Uzmanı"}
    assert _titles(client.get("/jobs/?q=beceri:siem").get_data(as_text=True)) == {"SOC Analisti"}
    assert _titles(client.get("/jobs/?q=uzaktan:evet").get_data(as_text=True)) == {"Yazılım Geliştirici"}
    assert _titles(client.get("/jobs/?workplace=remote").get_data(as_text=True)) == {"Yazılım Geliştirici"}
    assert _titles(client.get("/jobs/?q=-yazılım -depo").get_data(as_text=True)) == {
        "Muhasebe Uzmanı",
        "SOC Analisti",
    }
    assert _titles(client.get("/jobs/?q=şirket:çınar").get_data(as_text=True)) == set(jobs)
    assert _titles(client.get("/jobs/?q=bulunmayan-sozcuk").get_data(as_text=True)) == set()

    # --- Eşleşme: muhasebeci ------------------------------------------------------------------------
    mine = jobs_service.recommended(user.id)
    assert mine[0][0].title == "Muhasebe Uzmanı"
    assert "SOC Analisti" not in {job.title for job, _ in mine}
    assert "Yazılım Geliştirici" not in {job.title for job, _ in mine}
    result = mine[0][1]
    assert result.basis == "skills"
    assert {"Muhasebe", "Bordro", "E-fatura"} <= set(result.matched)
    assert "Logo Tiger" in result.missing
    recommended_page = client.get("/jobs/recommended").get_data(as_text=True)
    assert _titles(recommended_page) == {"Muhasebe Uzmanı"}
    by_match = client.get("/jobs/?sort=match").get_data(as_text=True)
    assert by_match.index("Muhasebe Uzmanı") < by_match.index("Yazılım Geliştirici")
    detail = client.get(f"/jobs/{accounting.id}")
    assert detail.status_code == 200
    detail_html = detail.get_data(as_text=True)
    assert "Logo Tiger" in detail_html
    assert "Greenhouse" in detail_html

    # --- Eşleşme: güvenlik uzmanı --------------------------------------------------------------------
    theirs = jobs_service.recommended(other_user.id)
    assert [job.title for job, _ in theirs] == ["SOC Analisti"]
    assert {"SIEM", "Splunk"} <= set(theirs[0][1].matched)

    # --- Kaydet -------------------------------------------------------------------------------------
    assert client.post(f"/jobs/{accounting.id}/save").status_code in (200, 302)
    saved = db.session.query(SavedJob).filter_by(user_id=user.id).one()
    assert (saved.job_id, saved.state) == (accounting.id, SavedJobState.SAVED)
    assert {"Muhasebe", "Bordro"} <= set((saved.match or {}).get("matched", []))
    assert _titles(client.get("/jobs/saved").get_data(as_text=True)) == {"Muhasebe Uzmanı"}
    assert db.session.query(SavedJob).filter_by(user_id=other_user.id).count() == 0

    # --- Başvuruyu başlat ----------------------------------------------------------------------------
    assert f"/applications/new?job_id={accounting.id}" in detail_html
    form = client.get(f"/applications/new?job_id={accounting.id}")
    form_html = form.get_data(as_text=True)
    assert form.status_code == 200
    assert 'value="Muhasebe Uzmanı"' in form_html
    assert 'value="Çınar Holding"' in form_html
    created = client.post(
        "/applications/new",
        data={
            "title": "Muhasebe Uzmanı",
            "company_name": "Çınar Holding",
            "channel": "job_posting",
            "stage": "applied",
            "job_id": str(accounting.id),
        },
    )
    assert created.status_code == 302, created.get_data(as_text=True)[:800]
    application = db.session.query(Application).one()
    assert (application.user_id, application.job_id) == (user.id, accounting.id)
    assert (application.channel, application.stage) == (
        ApplicationChannel.JOB_POSTING,
        ApplicationStage.APPLIED,
    )
    assert application.company_name == "Çınar Holding"
    db.session.expire_all()
    assert db.session.query(SavedJob).filter_by(user_id=user.id).one().state == SavedJobState.APPLIED

    # --- Başvuru anı arşivi ---------------------------------------------------------------------------
    snapshot = db.session.query(ApplicationSnapshot).one()
    assert (snapshot.application_id, snapshot.user_id) == (application.id, user.id)
    assert snapshot.job_title == "Muhasebe Uzmanı"
    assert snapshot.company_name == "Çınar Holding"
    assert "Logo Tiger" in snapshot.job_description_text
    assert snapshot.job_url == "https://boards.greenhouse.io/cinarholding/jobs/101"
    archive = client.get("/applications/archive?q=MUHASEBE").get_data(as_text=True)
    assert "Çınar Holding" in archive
    page = client.get(f"/applications/archive/{snapshot.id}")
    assert page.status_code == 200
    assert "Logo Tiger" in page.get_data(as_text=True)

    # İlan kaynakta kapansa da arşiv metni kalır.
    responses.replace(responses.GET, BOARD_URL, json={"jobs": BOARD_JSON["jobs"][1:], "meta": {}})
    frozen_time.tick(60 * 60 * 24)
    client.post(f"/jobs/boards/{board.id}/fetch")
    db.session.expire_all()
    assert str(db.session.get(JobPosting, accounting.id).status) == "closed"
    assert "Logo Tiger" in client.get(f"/applications/archive/{snapshot.id}").get_data(as_text=True)
    assert client.get(f"/applications/{application.id}").status_code == 200
    assert _titles(client.get("/jobs/").get_data(as_text=True)) == {
        "SOC Analisti",
        "Depo Sorumlusu",
        "Yazılım Geliştirici",
    }

    # --- Yalıtım --------------------------------------------------------------------------------------
    login(client, other_user)
    assert client.get(f"/applications/{application.id}").status_code == 404
    assert client.get(f"/applications/archive/{snapshot.id}").status_code == 404
    assert _titles(client.get("/jobs/recommended").get_data(as_text=True)) == {"SOC Analisti"}
    assert _titles(client.get("/jobs/saved").get_data(as_text=True)) == set()
    # Ortak katalogdaki ilan Mehmet'e "başvuruldu" görünmez.
    soc_page = client.get(f"/jobs/{soc.id}").get_data(as_text=True)
    assert re.search(rf"/applications/new\?job_id={soc.id}\b", soc_page)


@responses.activate
def test_profile_without_skills_still_gets_title_matches_and_no_tech_default(client, user, login):
    """Profili yalnız hedef unvan taşıyan (beceri girmemiş) bir depo çalışanı da öneri alır."""
    responses.get(BOARD_URL, json=BOARD_JSON)
    factories.make_career_profile(
        user, domains=["operations"], target_titles=["Depo Sorumlusu"], skills=[], locations=["İzmir"]
    )
    login(client, user)
    _fetch_board(client)
    titles = [job.title for job, _ in jobs_service.recommended(user.id)]
    assert titles == ["Depo Sorumlusu"]
    page = client.get("/jobs/recommended").get_data(as_text=True)
    assert _titles(page) == {"Depo Sorumlusu"}


@responses.activate
def test_empty_profile_gets_a_prompt_not_software_jobs(client, user, login):
    responses.get(BOARD_URL, json=BOARD_JSON)
    login(client, user)
    _fetch_board(client)
    assert jobs_service.recommended(user.id) == []
    page = client.get("/jobs/recommended")
    assert page.status_code == 200
    html = page.get_data(as_text=True)
    assert _titles(html) == set()
    assert "/settings/career-profile" in html

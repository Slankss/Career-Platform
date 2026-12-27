"""İlanlar modülünün diğer modüllerle bütünleşmesi. Bu dosyada monkeypatch yoktur: CV, şirket, topluluk,
ayarlar, posta ve çekirdek bildirim yardımcılarının GERÇEK uçları ve servisleri çalışır.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from sqlalchemy import event, func, select
from sqlalchemy.exc import IntegrityError

from app.core.enums import SavedJobState, Visibility
from app.extensions import db
from app.integrations.job_sources import email_alerts
from app.models import Notification
from app.models.job import AtsBoard, JobPosting, SavedJob
from app.modules.community import service as community
from app.modules.jobs import alerts, bridge, ingest, matching, polling, service
from app.modules.settings import service as settings_service
from tests import factories
from tests.modules.jobs.conftest import make_normalized

MODULES_DIR = Path(__file__).resolve().parents[3] / "app" / "modules"
FIXTURES = Path(__file__).resolve().parents[1] / "job_sources" / "fixtures"
#: Bu alanın sahip olduğu modüller; hepsinin bağlantıları aynı taramayla denetlenir.
OWNED_MODULES = ("jobs", "dashboard", "settings", "admin", "community")
BLUEPRINTS = (
    "auth|dashboard|companies|outreach|jobs|applications|cv|ats|cover_letters|interviews|reminders|"
    "community|settings|admin|system"
)
#: Şablonda tırnak içinde tek başına duran uç adı: url_for("x.y"), endpoint_exists("x.y").
TEMPLATE_ENDPOINT_RE = re.compile(rf"""["']((?:{BLUEPRINTS})\.[a-z_]+)["']""")
#: Python'da yalnız uç olarak kullanılan yerler (görev, bildirim ve denetim türleri de "modül.ad"
#: biçimindedir): adres üreten çağrılar, `NavLink("Etiket", "x.y")`, `endpoint="x.y"`, `X_ENDPOINT = "x.y"`.
PYTHON_ENDPOINT_RE = re.compile(
    r"""\b(?:url_for|endpoint_exists|url_path|site_path|flashes_domain_errors|flash_domain_errors|link)"""
    rf"""\(\s*["']((?:{BLUEPRINTS})\.[a-z_]+)["']"""
    rf"""|NavLink\(\s*["'][^"']*["'],\s*["']((?:{BLUEPRINTS})\.[a-z_]+)["']"""
    rf"""|endpoint=["']((?:{BLUEPRINTS})\.[a-z_]+)["']"""
    rf"""|_ENDPOINT\s*=\s*["']((?:{BLUEPRINTS})\.[a-z_]+)["']"""
)
#: Uç olmayan "modül.ad" değerleri: şablonda karşılaştırılan görev türü.
NOT_ENDPOINTS = frozenset({"jobs.import_url"})


def endpoints_used(module: str) -> dict[str, set[str]]:
    """Modülün şablon ve Python dosyalarında adı geçen uçlar -> geçtiği dosyalar."""
    found: dict[str, set[str]] = {}
    root = MODULES_DIR / module
    for path in sorted(root.rglob("*.html")):
        for name in TEMPLATE_ENDPOINT_RE.findall(path.read_text(encoding="utf-8")):
            found.setdefault(name, set()).add(path.name)
    for path in sorted(root.glob("*.py")):
        for groups in PYTHON_ENDPOINT_RE.findall(path.read_text(encoding="utf-8")):
            for name in filter(None, groups):
                found.setdefault(name, set()).add(path.name)
    return {name: files for name, files in found.items() if name not in NOT_ENDPOINTS}


def _count(model, *where) -> int:
    return int(db.session.scalar(select(func.count()).select_from(model).where(*where)) or 0)


class QueryCounter:
    def __init__(self) -> None:
        self.count = 0

    def __call__(self, *_args) -> None:
        self.count += 1

    def __enter__(self) -> QueryCounter:
        event.listen(db.engine, "before_cursor_execute", self)
        return self

    def __exit__(self, *_exc) -> None:
        event.remove(db.engine, "before_cursor_execute", self)


# --- Uç adları --------------------------------------------------------------------------------------


class TestEndpointNames:
    @pytest.mark.parametrize("module", OWNED_MODULES)
    def test_every_endpoint_named_in_the_module_is_registered(self, app, module):
        used = endpoints_used(module)
        assert any(name.startswith(f"{module}.") for name in used), "tarama hiçbir uç bulamadı"
        missing = {name: sorted(files) for name, files in used.items() if name not in app.view_functions}
        assert missing == {}

    def test_scan_sees_the_cross_module_links(self, app):
        """Tarama gerçekten çalışıyor: başka modüllere verilen bağlantılar bulunmalı."""
        jobs = set(endpoints_used("jobs"))
        assert {
            "applications.new",
            "ats.new",
            "cover_letters.new",
            "interviews.new_set",
            "companies.detail",
            "settings.career_profile",
            "outreach.accounts",
            "admin.job_sources",
        } <= jobs
        dashboard = set(endpoints_used("dashboard"))
        assert {
            "applications.index",
            "applications.detail",
            "jobs.detail",
            "jobs.recommended",
            "jobs.trend",
            "outreach.replies",
            "interviews.review",
            "reminders.index",
            "cv.new",
            "settings.career_profile",
        } <= dashboard
        assert "outreach.accounts" in endpoints_used("settings")
        assert "auth.reset_password" in endpoints_used("admin")

    def test_settings_hub_rows_point_at_registered_pages(self, app, client, user, login):
        """Ayarlar > Entegrasyonlar'daki "başka modülde duran ayarlar" tablosu: uç yoksa satır sessizce
        gizlenir; bu yüzden her satırın ucu ayrıca denetlenir ve sayfada gerçekten görünür."""
        from app.modules.settings.routes import MODULE_SETTINGS

        names = [row[0] for row in MODULE_SETTINGS]
        assert {"outreach.accounts", "jobs.sources", "jobs.alerts_index", "applications.settings"} <= set(
            names
        )
        assert [name for name in names if name not in app.view_functions] == []
        login(client, user)
        html = client.get("/settings/integrations").get_data(as_text=True)
        with app.test_request_context():
            from flask import url_for

            paths = [url_for(name) for name in names]
        for path, row in zip(paths, MODULE_SETTINGS, strict=True):
            assert f'href="{path}"' in html, row[1]
            assert client.get(path).status_code == 200, path

    def test_no_link_goes_through_the_old_settings_redirect(self):
        """Posta hesapları Outreach modülündedir; ilan sayfaları oraya doğrudan bağlanır."""
        assert "settings.mail_accounts" not in endpoints_used("jobs")

    def test_job_page_next_step_links_open_real_pages(self, client, user, login):
        """İlan sayfasındaki "sonraki adım" bağlantıları hedef modülün gerçek sayfasını ilanla açar."""
        job = factories.make_job(user, title="Diyetisyen", company_name="Örnek Klinik")
        company = factories.make_company(user, "Örnek Klinik")
        factories.make_resume(user, is_base=True)  # CV denetimi sayfası CV'siz kullanıcıya form göstermez
        login(client, user)
        html = client.get(f"/jobs/{job.id}").get_data(as_text=True)
        targets = {
            f"/applications/new?job_id={job.id}",
            f"/ats/new?job_id={job.id}",
            f"/cover-letters/new?job_id={job.id}",
            f"/interviews/sets/new?job_id={job.id}",
            f"/companies/{company.id}",
            f"/jobs/?company_id={company.id}",
        }
        hrefs = set(re.findall(r'href="([^"]+)"', html))
        resolved = {target for target in targets if target in hrefs}
        # Yol adları hedef modüle aittir; burada sabitlenmez. Aranan: ilanı taşıyan bağlantılar.
        carrying = {href for href in hrefs if f"job_id={job.id}" in href}
        assert len(carrying) >= 4, sorted(hrefs)
        assert {f"/companies/{company.id}", f"/jobs/?company_id={company.id}"} <= resolved
        for href in sorted(carrying | resolved):
            response = client.get(href)
            assert response.status_code == 200, href
            # Hedef sayfa ilanı tanıdı: unvan, kurum ya da ilanın kimliği formda/başlıkta görünür.
            page = response.get_data(as_text=True)
            assert "Diyetisyen" in page or "Örnek Klinik" in page or f'value="{job.id}"' in page, href

    def test_alerts_page_links_straight_to_mail_accounts(self, client, user, login):
        login(client, user)
        html = client.get("/jobs/alerts").get_data(as_text=True)
        assert 'href="/outreach/accounts"' in html
        assert client.get("/outreach/accounts").status_code == 200
        assert "/settings/mail-accounts" not in html

    def test_job_save_shortcut_is_a_supported_value(self, client, user, login):
        job = factories.make_job()
        login(client, user)
        html = client.get(f"/jobs/{job.id}").get_data(as_text=True)
        shortcuts = set(re.findall(r'data-shortcut="([^"]+)"', html))
        assert "save" in shortcuts
        assert all(value in {"n", "e", "save"} or value.startswith("g ") for value in shortcuts), shortcuts


# --- CV köprüsü (gerçek cv servisi) -----------------------------------------------------------------


class TestResumeBridge:
    def test_matching_reads_skills_from_the_real_base_resume(self, user, other_user):
        assert bridge.resume_skills(user.id) == []
        assert bridge.resume_text(user.id) == ""
        factories.make_resume(user, is_base=True)
        factories.make_resume(other_user, data={"skills": [{"name": "Diğer", "keywords": ["Excel"]}]})
        skills = bridge.resume_skills(user.id)
        assert "SIEM" in skills
        assert "Excel" not in skills
        assert "Splunk" in bridge.resume_text(user.id)
        job = factories.make_job(title="Analist", skills=["SIEM", "Excel"], description_text="SIEM ve Excel.")
        match = matching.match_job(job, matching.build_context(user.id))
        assert "SIEM" in match.matched
        assert "Excel" in match.missing


# --- Öneriler (pano bu işlevi kullanır) -------------------------------------------------------------


class TestRecommended:
    def test_returns_ranked_pairs_like_the_recommended_page(self, client, user, other_user, login):
        factories.make_career_profile(
            user, target_titles=["Muhasebe uzmanı"], skills=["Muhasebe"], exclude_keywords=["gece"]
        )
        best = factories.make_job(
            title="Muhasebe Uzmanı", skills=["Muhasebe"], description_text="Muhasebe deneyimi."
        )
        weaker = factories.make_job(title="Muhasebe Uzmanı Yardımcısı", skills=["Bordro"])
        factories.make_job(title="Aşçı", skills=["Mutfak"])
        excluded = factories.make_job(title="Muhasebe Uzmanı", description_text="Gece vardiyası.")
        hidden = factories.make_job(title="Muhasebe Uzmanı (gizlenen)", skills=["Muhasebe"])
        service.hide_job(user.id, hidden.id)
        foreign = factories.make_job(other_user, title="Muhasebe Uzmanı (özel)", skills=["Muhasebe"])

        pairs = service.recommended(user.id, 10)
        ids = [job.id for job, _ in pairs]
        assert ids[0] == best.id
        assert set(ids) == {best.id, weaker.id}
        assert not {excluded.id, hidden.id, foreign.id} & set(ids)
        assert all(isinstance(match, matching.MatchResult) for _, match in pairs)
        assert pairs[0][1].matched == ["Muhasebe"]
        assert [job.id for job, _ in service.recommended(user.id, 1)] == [best.id]
        assert service.recommended(user.id, 0) == []

        login(client, user)
        html = client.get("/jobs/recommended").get_data(as_text=True)
        assert html.index("Muhasebe Uzmanı</a>") < html.index("Muhasebe Uzmanı Yardımcısı")
        assert "gizlenen" not in html

    def test_empty_profile_gives_nothing(self, user):
        factories.make_job(title="Muhasebe Uzmanı")
        assert service.recommended(user.id) == []


# --- Kaydetme: çift gönderim ------------------------------------------------------------------------


class TestDoubleSubmit:
    """İki istek aynı anda "kayıt yok" görürse ikincisi benzersiz kısıta takılır; hata sayfası yerine
    ilk isteğin satırı kullanılmalıdır."""

    @pytest.fixture
    def race(self, monkeypatch):
        """`_saved_row`'un ilk çağrısını "kayıt yok" yanıtlatır (öbür isteğin satırı henüz görünmüyordu)."""
        real = service._saved_row
        calls = {"n": 0}

        def stale(user_id, job_id):
            calls["n"] += 1
            return None if calls["n"] == 1 else real(user_id, job_id)

        monkeypatch.setattr(service, "_saved_row", stale)
        return calls

    def test_unique_constraint_really_exists(self, user):
        job = factories.make_job()
        factories.make_saved_job(user, job)
        db.session.add(SavedJob(user_id=user.id, job_id=job.id, state=SavedJobState.SAVED))
        with pytest.raises(IntegrityError):
            db.session.flush()
        db.session.rollback()

    def test_save_returns_the_existing_row(self, user, race):
        job = factories.make_job()
        first = factories.make_saved_job(user, job, note="ilk isteğin notu")
        row = service.save_job(user.id, job.id)
        assert row.id == first.id
        assert (row.state, row.note) == (SavedJobState.SAVED, "ilk isteğin notu")
        assert _count(SavedJob) == 1

    def test_hide_and_note_survive_the_same_race(self, user, race):
        job = factories.make_job()
        factories.make_saved_job(user, job)
        assert service.hide_job(user.id, job.id).state == SavedJobState.HIDDEN
        race["n"] = 0
        assert service.set_note(user.id, job.id, "yeni not").note == "yeni not"
        assert _count(SavedJob) == 1

    def test_route_shows_a_clean_message(self, client, user, login, race):
        job = factories.make_job()
        factories.make_saved_job(user, job)
        login(client, user)
        response = client.post(f"/jobs/{job.id}/save", follow_redirects=True)
        assert response.status_code == 200
        assert "İlan kaydedildi." in response.get_data(as_text=True)
        assert _count(SavedJob) == 1


# --- Kayıtlı aramalar: sayfa başına tek sayım sorgusu -----------------------------------------------


class TestSavedSearchCounts:
    def _world(self, user, frozen_time, searches: int):
        rows = [
            factories.make_saved_search(user, name=f"Arama {index}", query=query, notify=True)
            for index, query in zip(range(searches), ("muhasebe", "hemşire", "şoför excel") * 9, strict=False)
        ]
        for row in rows:
            row.last_checked_at = frozen_time.now
        db.session.commit()
        frozen_time.tick(60)
        factories.make_job(title="Muhasebe Uzmanı", first_seen_at=frozen_time.now)
        factories.make_job(title="Muhasebe Müdürü", first_seen_at=frozen_time.now)
        factories.make_job(title="Hemşire", first_seen_at=frozen_time.now)
        factories.make_job(
            title="Şoför", description_text="Excel bilen şoför aranıyor.", first_seen_at=frozen_time.now
        )
        return rows

    @staticmethod
    def _loaded(rows):
        """Satırları oturuma yükler (commit sonrası süresi dolan satırın yeniden okunması sayılmasın)."""
        for row in rows:
            assert row.id
            assert row.name
        return rows

    def test_batch_equals_single_counts(self, user, frozen_time):
        rows = self._world(user, frozen_time, 3)
        batch = service.new_match_counts(rows)
        assert batch == {row.id: service.new_match_count(row) for row in rows}
        # Aynı ifadede üç ayrı sorgu metni: adlandırılmış parametreler birbirine karışmamalı.
        assert [batch[row.id] for row in rows] == [2, 1, 1]
        assert service.new_match_counts([]) == {}

    def test_one_query_however_many_searches(self, user, frozen_time):
        few = self._world(user, frozen_time, 2)
        service.new_match_counts(few)  # tam metin dizini ilk aramada kurulur; ölçüme katılmaz
        many = self._loaded([*few, *self._world(user, frozen_time, 12)])
        with QueryCounter() as small:
            service.new_match_counts(many[:2])
        with QueryCounter() as large:
            counts = service.new_match_counts(many)
        assert len(counts) == 14
        assert small.count == large.count == 1

    def test_page_query_count_does_not_grow_with_searches(self, client, user, login, frozen_time):
        login(client, user)
        self._world(user, frozen_time, 2)
        client.get("/jobs/searches")
        with QueryCounter() as small:
            assert client.get("/jobs/searches").status_code == 200
        self._world(user, frozen_time, 12)
        client.get("/jobs/searches")  # commit sonrası kullanıcı satırının yeniden okunması ölçüme katılmaz
        with QueryCounter() as large:
            html = client.get("/jobs/searches").get_data(as_text=True)
        assert "yeni ilan" in html
        # 2 arama ile 14 arama aynı sayıda sorguyla çizilir (eskiden bildirimi açık arama başına +1).
        assert large.count == small.count


# --- E-posta uyarıları ------------------------------------------------------------------------------


class TestAlertIngestion:
    @pytest.fixture
    def account(self, user):
        account = factories.make_mail_account(user)
        alerts.save_settings(user.id, enabled=True, mail_account_id=account.id, senders=[])
        return account

    def test_html_only_alert_is_parsed_from_body_html(self, user, account, fake_mail):
        """Uyarı iletileri çoğunlukla yalnız HTML'dir; bağlantılar düz metin gövdede yoktur."""
        html = (FIXTURES / "alert_linkedin.html").read_text(encoding="utf-8")
        fake_mail.add_reply(
            "jobalerts-noreply@linkedin.com", "Sizin için yeni ilanlar", body_text="", body_html=html
        )
        expected = email_alerts.parse_alert(sender="jobalerts-noreply@linkedin.com", html=html)
        assert expected, "fikstür en az bir ilan içermeli"
        result = alerts.scan(user.id)
        assert (result.alerts, result.found, result.created) == (1, len(expected), len(expected))
        stored = db.session.scalars(select(JobPosting).order_by(JobPosting.id)).all()
        assert {job.title for job in stored} == {job.title for job in expected}
        assert all("trackingId" not in (job.url or "") for job in stored)

    def test_alert_jobs_are_strictly_owner_private(self, client, user, other_user, account, fake_mail, login):
        html = (FIXTURES / "alert_linkedin.html").read_text(encoding="utf-8")
        fake_mail.add_reply("jobalerts-noreply@linkedin.com", "Yeni ilanlar", body_html=html)
        alerts.scan(user.id)
        stored = db.session.scalars(select(JobPosting)).all()
        assert stored
        for job in stored:
            assert job.owner_user_id == user.id
            assert job.visibility == Visibility.PRIVATE
            assert job.board_id is None
            assert job.source in ingest.OWNER_ONLY_SOURCES
        assert _count(JobPosting, JobPosting.owner_user_id.is_(None)) == 0
        login(client, other_user)
        assert client.get(f"/jobs/{stored[0].id}").status_code == 404
        listing = client.get("/jobs/").get_data(as_text=True)
        assert all(job.title not in listing for job in stored)
        assert service.search_jobs(other_user.id, stored[0].title, 10) == []

    def test_alert_sources_can_never_enter_the_shared_catalogue(self, app):
        """Yanlışlıkla sahipsiz çağrılsa da posta kutusundan gelen ilan ortak kataloğa yazılmaz."""
        jobs = [
            make_normalized(source, number, title=f"Uyarı ilanı {number}")
            for number, source in enumerate(sorted(ingest.OWNER_ONLY_SOURCES), start=1)
        ]
        jobs.append(make_normalized("fake_feed", 9, title="Katalog ilanı"))
        stats = ingest.upsert_jobs(jobs)
        assert stats.created == 1
        assert stats.skipped == len(ingest.OWNER_ONLY_SOURCES)
        assert stats.errors
        assert [job.title for job in db.session.scalars(select(JobPosting))] == ["Katalog ilanı"]

    def test_only_alert_senders_are_requested_from_the_mailbox(self, user, account, fake_mail):
        """Kişisel yazışmalar posta kutusundan hiç istenmez (gönderen süzgeci okuyucuya verilir)."""
        text = "Diş Hekimi\nÖrnek Klinik\nhttps://www.linkedin.com/jobs/view/3999999999/"
        fake_mail.add_reply("arkadas@example.com", "Bu ilana bak", body_text=text)
        fake_mail.add_reply("biri@linkedin.com.sahte.example", "Yeni ilan", body_text=text)
        fake_mail.add_reply("jobs-noreply@eposta.linkedin.com", "Yeni ilan", body_text=text)
        result = alerts.scan(user.id)
        assert (result.mails, result.alerts, result.created) == (1, 1, 1)

    def test_muted_job_notifications_are_not_written(self, user, other_user, fake_mail):
        """Bildirim çekirdek yardımcıyla yazılır: Ayarlar'da ilan bildirimini kapatan kullanıcıya gitmez."""
        text = "Diş Hekimi\nÖrnek Klinik\nhttps://www.linkedin.com/jobs/view/3999999999/"
        for person in (user, other_user):
            mail_account = factories.make_mail_account(person)
            alerts.save_settings(person.id, enabled=True, mail_account_id=mail_account.id, senders=[])
        enabled = {group.key for group in settings_service.NOTIFICATION_GROUPS} - {"jobs"}
        settings_service.set_enabled_notification_groups(user.id, enabled)
        fake_mail.add_reply("jobalerts-noreply@linkedin.com", "Yeni ilan", body_text=text)
        alerts.scan_all()
        kinds = dict(db.session.execute(select(Notification.user_id, Notification.kind)).all())
        assert kinds == {other_user.id: "jobs.email_alerts"}
        note = db.session.scalar(select(Notification))
        assert note.url == "/jobs/mine"

    def test_job_page_shows_where_the_link_goes(self, client, user, login):
        """Uyarıdaki bağlantı bilinen bir siteye benzeyen başka bir adres olabilir; site adı görünür."""
        job = factories.make_job(
            user, source="email_alert", url="https://www.linkedin.com.sahte.example/jobs/1234567"
        )
        assert service.link_host(job) == "linkedin.com.sahte.example"
        login(client, user)
        assert "linkedin.com.sahte.example</span>" in client.get(f"/jobs/{job.id}").get_data(as_text=True)


# --- Topluluk: kopyalama, önizleme ve onay metni ----------------------------------------------------


class TestCommunity:
    def test_second_clone_through_the_route_reuses_the_copy(self, client, user, other_user, login):
        job = factories.make_job(user, title="Diyetisyen")
        community.publish(user.id, "job", job.id)
        login(client, other_user)
        first = client.post(f"/community/job/{job.id}/clone")
        second = client.post(f"/community/job/{job.id}/clone")
        assert first.status_code == second.status_code == 302
        assert first.headers["Location"] == second.headers["Location"]
        assert _count(JobPosting, JobPosting.owner_user_id == other_user.id) == 1
        forced = client.post(f"/community/job/{job.id}/clone", data={"force": "1"})
        assert forced.status_code == 302
        assert forced.headers["Location"] != first.headers["Location"]
        assert _count(JobPosting, JobPosting.owner_user_id == other_user.id) == 2
        assert client.get(forced.headers["Location"]).status_code == 200

    def test_job_preview_shows_content_but_never_private_data(self, client, user, other_user, login):
        company = factories.make_company(user, "Örnek Klinik", notes="şirket notum gizli")
        job = factories.make_job(
            user,
            title="Diyetisyen",
            company_name="Örnek Klinik",
            company_id=company.id,
            location_raw="İzmir",
            skills=["Beslenme"],
            description_text="Kurum içi <b>beslenme</b> danışmanlığı.",
            attribution="Örnek Kaynak",
        )
        service.set_note(user.id, job.id, "ilan notum gizli")
        community.publish(user.id, "job", job.id)
        fields = dict(service.job_preview(job))
        assert fields["Kurum"] == "Örnek Klinik"
        assert fields["Aranan beceriler"] == "Beslenme"
        login(client, other_user)
        html = client.get(f"/community/job/{job.id}").get_data(as_text=True)
        for text in ("Örnek Klinik", "İzmir", "Beslenme", "Örnek Kaynak"):
            assert text in html
        assert "&lt;b&gt;beslenme&lt;/b&gt;" in html
        assert "<b>beslenme</b>" not in html
        assert "gizli" not in html

    def test_saved_search_preview_shows_query_and_filters_only(self, client, user, other_user, login):
        row = service.create_search(
            user.id, "Uzaktan muhasebe", {"q": "muhasebe", "remote": "1"}, notify=True
        )
        community.publish(user.id, "saved_search", row.id)
        fields = dict(service.search_preview(row))
        assert fields["Arama"] == "muhasebe"
        assert fields["Süzgeçler"]
        login(client, other_user)
        html = client.get(f"/community/saved_search/{row.id}").get_data(as_text=True)
        assert "muhasebe" in html
        assert "Süzgeçler" in html
        assert [label for label, _ in service.search_preview(row)] == ["Arama", "Süzgeçler"]

    def test_publish_confirm_says_what_is_shared_and_survives_the_htmx_swap(self, client, user, login):
        job = factories.make_job(user, title="Diyetisyen")
        login(client, user)
        page = client.get(f"/jobs/{job.id}").get_data(as_text=True)
        message = "İlana yazdığınız not, kayıt durumunuz ve başvurularınız paylaşılmaz."
        assert message in page
        swapped = client.post(
            f"/community/job/{job.id}/publish",
            data={"next": f"/jobs/{job.id}", "confirm_message": f"İlan görünecek. {message}"},
            headers={"HX-Request": "true"},
        ).get_data(as_text=True)
        assert "Yayından kaldır" in swapped
        assert f'name="next" value="/jobs/{job.id}"' in swapped
        back = client.post(
            f"/community/job/{job.id}/unpublish",
            data={"next": "https://kotu.example/", "confirm_message": f'"><script>x</script> {message}'},
            headers={"HX-Request": "true"},
        ).get_data(as_text=True)
        assert message in back
        assert "<script>x" not in back
        assert "kotu.example" not in back


# --- Pano araması -----------------------------------------------------------------------------------


class TestBoardSearch:
    def test_company_name_search_is_turkish_aware_and_literal(self, app):
        factories.make_ats_board(ats_type="lever", slug="isik", company_name="IŞIK Holding")
        factories.make_ats_board(ats_type="lever", slug="yuzde", company_name="%100 Doğal Gıda")
        factories.make_ats_board(ats_type="lever", slug="diger", company_name="Diğer Kurum")

        def names(q):
            return [board.company_name for board in db.session.scalars(polling.boards_query(q))]

        assert names("ışık") == ["IŞIK Holding"]
        assert names("doğal") == ["%100 Doğal Gıda"]
        assert names("%") == ["%100 Doğal Gıda"]
        assert names("_") == []
        assert len(names("")) == _count(AtsBoard) == 3

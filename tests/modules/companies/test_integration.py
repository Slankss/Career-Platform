"""Şirketler modülünün diğer modüllerle bütünleşmesi. Bu dosyada monkeypatch yoktur: ilan, başvuru,
outreach, topluluk, ön yazı, mülakat ve hatırlatma modüllerinin GERÇEK uçları ve servisleri çalışır.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from sqlalchemy import func, select

from app.core import events
from app.core.enums import ApplicationChannel, VerifyStatus, Visibility
from app.core.errors import DomainError
from app.extensions import db
from app.models import Application, ApplicationEvent, AtsBoard, Company, CompanyNote, Contact
from app.modules.applications import service as applications_service
from app.modules.community import service as community_service
from app.modules.companies import merge, queries, service
from app.modules.jobs import bridge as jobs_bridge
from tests import factories

MODULES_DIR = Path(__file__).resolve().parents[3] / "app" / "modules"
BLUEPRINTS = (
    "auth|dashboard|companies|outreach|jobs|applications|cv|ats|cover_letters|interviews|reminders|"
    "community|settings|admin|system"
)
#: Şablonda tırnak içinde tek başına duran uç adı: url_for("x.y"), endpoint_exists("x.y"), ("x.y", {...}).
TEMPLATE_ENDPOINT_RE = re.compile(rf"""["']((?:{BLUEPRINTS})\.[a-z_]+)["']""")
#: Python'da yalnız uç olarak kullanılan yerler (görev ve bildirim türleri de "modül.ad" biçimindedir).
PYTHON_ENDPOINT_RE = re.compile(
    rf"""(?:url_for|endpoint_exists|url_path|site_path|flashes_domain_errors)\(\s*["']((?:{BLUEPRINTS})\.[a-z_]+)["']"""
    rf"""|endpoint=["']((?:{BLUEPRINTS})\.[a-z_]+)["']"""
)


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
    return found


def _count(model, *where) -> int:
    return int(db.session.scalar(select(func.count()).select_from(model).where(*where)) or 0)


class TestEndpointNames:
    def test_every_endpoint_named_in_the_module_is_registered(self, app):
        used = endpoints_used("companies")
        # Tarama gerçekten çalışıyor: kendi uçlarımız ve başka modüllere bağlantılar bulunmalı.
        assert {"companies.detail", "jobs.detect_ats", "applications.new", "outreach.new_campaign"} <= set(
            used
        )
        missing = {name: sorted(files) for name, files in used.items() if name not in app.view_functions}
        assert missing == {}

    def test_cross_module_links_cover_the_contract(self, app):
        other = {name for name in endpoints_used("companies") if not name.startswith("companies.")}
        assert {
            "applications.new",
            "applications.detail",
            "outreach.new_campaign",
            "jobs.index",
            "jobs.detail",
            "jobs.detect_ats",
            "cover_letters.new",
            "interviews.new_set",
            "reminders.new",
            "community.index",
        } <= other


class TestNextSteps:
    @pytest.fixture
    def company(self, user):
        company = factories.make_company(
            user, "Deniz Lojistik", domain="denizlojistik.example", website="https://denizlojistik.example"
        )
        factories.make_contact(company, "ik@denizlojistik.example")
        return company

    def test_every_next_step_link_is_shown_and_opens(self, client, user, login, company):
        login(client, user)
        page = client.get(f"/companies/{company.id}").get_data(as_text=True)
        links = {
            "Başvuru kaydı oluştur": f"/applications/new?company_id={company.id}",
            "Bu şirkete e-posta gönder": f"/outreach/campaigns/new?company_ids={company.id}",
            "İlanlarına bak": f"/jobs/?company_id={company.id}",
            "Ön yazı hazırla": f"/cover-letters/new?company_id={company.id}",
            "Mülakat hazırlığı başlat": f"/interviews/sets/new?company_id={company.id}",
            "Hatırlatma ekle": f"/reminders/new?company_id={company.id}",
        }
        for label, href in links.items():
            assert label in page, label
            assert f'href="{href}"' in page, href
            response = client.get(href)
            assert response.status_code == 200, href
            # Hedef sayfa parametreyi gerçekten tanıyor: şirketin adı sayfada görünür.
            assert "Deniz Lojistik" in response.get_data(as_text=True), href

    def test_next_step_targets_refuse_a_foreign_company(self, client, other_user, login, company):
        login(client, other_user)
        for href in (
            f"/applications/new?company_id={company.id}",
            f"/jobs/?company_id={company.id}",
            f"/reminders/new?company_id={company.id}",
        ):
            assert client.get(href).status_code == 404, href
        # Kampanya sihirbazı yabancı seçimi "herkes"e çevirmez: kimse seçilmez.
        wizard = client.get(f"/outreach/campaigns/new?company_ids={company.id}").get_data(as_text=True)
        assert "Deniz Lojistik" not in wizard

    def test_bulk_outreach_opens_the_real_wizard_with_the_selection(self, client, user, login, company):
        other = factories.make_company(user, "Başka Kurum")
        factories.make_contact(other, "ik@baskakurum.example")
        login(client, user)
        response = client.post("/companies/bulk", data={"ids": [company.id], "action": "outreach"})
        assert response.status_code == 302
        wizard = client.get(response.headers["Location"]).get_data(as_text=True)
        assert "ik@denizlojistik.example" in wizard
        assert "ik@baskakurum.example" not in wizard


class TestSetAts:
    def test_sets_fields_and_check_time(self, user, frozen_time):
        company = factories.make_company(user)
        service.set_ats(user.id, company.id, "Greenhouse", " acme ")
        db.session.refresh(company)
        assert (company.ats_type, company.ats_slug, company.ats_checked_at) == (
            "greenhouse",
            "acme",
            frozen_time.now,
        )

    def test_nothing_found_keeps_the_known_board_but_records_the_check(self, user, frozen_time):
        company = factories.make_company(user, ats_type="lever", ats_slug="acme")
        service.set_ats(user.id, company.id, None, None)
        db.session.refresh(company)
        assert (company.ats_type, company.ats_slug) == ("lever", "acme")
        assert company.ats_checked_at == frozen_time.now

    def test_foreign_company_is_404_and_untouched(self, user, other_user):
        theirs = factories.make_company(other_user)
        with pytest.raises(Exception, match="404"):
            service.set_ats(user.id, theirs.id, "greenhouse", "acme")
        db.session.refresh(theirs)
        assert (theirs.ats_type, theirs.ats_checked_at) == (None, None)

    def test_jobs_bridge_reaches_the_real_service(self, user):
        company = factories.make_company(user)
        assert jobs_bridge.set_company_ats(user.id, company.id, "lever", "deniz") is True
        db.session.refresh(company)
        assert (company.ats_type, company.ats_slug) == ("lever", "deniz")

    def test_button_on_the_company_page_drives_the_real_jobs_route(self, client, user, login):
        """Sayfadaki form ile `jobs.detect_ats` aynı alan adında anlaşır: form alanı okunup gönderilir."""
        company = factories.make_company(
            user, "Kıyı Bankası", careers_url="https://boards.greenhouse.io/kiyibankasi"
        )
        login(client, user)
        page = client.get(f"/companies/{company.id}").get_data(as_text=True)
        form = re.search(r'<form method="post" action="/jobs/detect-ats".*?</form>', page, re.S)
        assert form is not None
        field = re.search(r'<input type="hidden" name="([a-z_]+)" value="(\d+)">', form.group(0))
        assert field is not None
        assert field.groups() == ("company_id", str(company.id))
        response = client.post("/jobs/detect-ats", data={field.group(1): field.group(2)})
        assert response.status_code == 302
        assert response.headers["Location"].endswith(f"/companies/{company.id}")
        db.session.refresh(company)
        assert (company.ats_type, company.ats_slug) == ("greenhouse", "kiyibankasi")
        assert company.ats_checked_at is not None
        board = db.session.scalar(select(AtsBoard).where(AtsBoard.slug == "kiyibankasi"))
        assert board is not None
        assert board.ats_type == "greenhouse"
        after = client.get(f"/companies/{company.id}").get_data(as_text=True)
        assert "greenhouse / kiyibankasi" in after
        assert "son denetim" in after

    def test_detect_for_a_foreign_company_is_404(self, client, user, other_user, login):
        theirs = factories.make_company(other_user, careers_url="https://boards.greenhouse.io/baskasi")
        login(client, user)
        assert client.post("/jobs/detect-ats", data={"company_id": theirs.id}).status_code == 404
        db.session.refresh(theirs)
        assert theirs.ats_type is None


class TestTurkishSearch:
    def test_contact_search_ignores_turkish_case_and_accents(self, user):
        company = factories.make_company(user, "Örnek Yayınevi")
        wanted = factories.make_contact(company, "sukru@ornek.example", name="Şükrü IŞIK", role="İK Müdürü")
        factories.make_contact(company, "diger@ornek.example", name="Ayşe Demir", role="Editör")

        def found(q: str) -> list[int]:
            return [row.id for row in db.session.scalars(service.contacts_query(user.id, q=q))]

        for q in ("ışık", "IŞIK", "isik", "şükrü", "sukru", "ik müdürü", "İK MÜDÜRÜ"):
            assert found(q) == [wanted.id], q

    def test_contact_search_treats_wildcards_literally(self, user):
        company = factories.make_company(user)
        factories.make_contact(company, "a@ornek.example", name="Yüzde yok")
        percent = factories.make_contact(company, "b@ornek.example", name="%50 indirim sorumlusu")
        under = factories.make_contact(company, "c_d@ornek.example", name="Alt çizgi")
        assert [c.id for c in db.session.scalars(service.contacts_query(user.id, q="%"))] == [percent.id]
        assert [c.id for c in db.session.scalars(service.contacts_query(user.id, q="_"))] == [under.id]

    def test_company_list_search_matches_the_written_name_too(self, user):
        company = factories.make_company(user, "Işık Çağrı Merkezi A.Ş.", city="İstanbul")
        factories.make_company(user, "Başka Kurum", city="Ankara")

        def found(q: str) -> list[int]:
            params = queries.parse_params({"q": q})
            return [row.id for row in db.session.scalars(queries.list_query(user.id, params))]

        for q in ("ışık", "ISIK", "çağrı", "CAGRI", "a.ş.", "şehir:istanbul", "şehir:İSTANBUL"):
            assert found(q) == [company.id], q
        assert found("%") == []

    def test_palette_search_finds_people_and_companies_by_folded_text(self, user):
        company = factories.make_company(user, "Çınar İnşaat")
        factories.make_contact(company, "ik@cinar.example", name="Gülşen Öztürk")
        assert [c.id for c in service.search_companies(user.id, "CINAR", 5)] == [company.id]
        assert [c.id for c in service.search_companies(user.id, "çınar", 5)] == [company.id]
        assert [c.name for c in service.search_contacts(user.id, "gulsen", 5)] == ["Gülşen Öztürk"]
        assert service.search_contacts(user.id, "%%", 5) == []

    def test_search_never_crosses_tenants(self, user, other_user):
        theirs = factories.make_company(other_user, "Işık Çağrı Merkezi")
        factories.make_contact(theirs, "ik@isik.example", name="Şükrü IŞIK")
        assert list(db.session.scalars(service.contacts_query(user.id, q="ışık"))) == []
        assert service.search_companies(user.id, "ışık", 5) == []
        assert service.search_contacts(user.id, "ışık", 5) == []


class TestNoteSourceUrl:
    @pytest.mark.parametrize(
        "bad", ["javascript:alert(1)", "data:text/html,<b>x</b>", "ftp://ornek.example/a"]
    )
    def test_non_http_source_is_rejected_on_create_and_update(self, user, bad):
        company = factories.make_company(user)
        with pytest.raises(DomainError):
            service.create_note(user.id, company.id, "Not", "Metin", bad)
        note = service.create_note(user.id, company.id, "Not", "Metin", "https://ornek.example/haber")
        with pytest.raises(DomainError):
            service.update_note(user.id, note.id, "Not", "Metin", bad)
        db.session.refresh(note)
        assert note.source_url == "https://ornek.example/haber"

    def test_bare_host_becomes_https(self, user):
        company = factories.make_company(user)
        note = service.create_note(user.id, company.id, "Not", "", "ornek.example/haber")
        assert note.source_url == "https://ornek.example/haber"

    def test_route_shows_the_error_and_saves_nothing(self, client, user, login):
        company = factories.make_company(user)
        login(client, user)
        client.post(
            f"/companies/{company.id}/notes",
            data={"title": "Not", "body": "x", "source_url": "javascript:alert(1)"},
        )
        assert _count(CompanyNote) == 0

    def test_stored_unsafe_value_is_never_rendered_as_a_link(self, client, user, other_user, login):
        """Doğrulamadan önce yazılmış (ya da başka yoldan gelmiş) değer bağlantıya dönüşmez."""
        company = factories.make_company(user, visibility=Visibility.PUBLISHED)
        note = factories.make_company_note(
            company, source_url="javascript:alert(1)", visibility=Visibility.PUBLISHED
        )
        login(client, user)
        for url in (f"/companies/{company.id}?tab=notes", f"/companies/notes/{note.id}"):
            assert 'href="javascript:' not in client.get(url).get_data(as_text=True), url
        login(client, other_user)
        for url in (f"/companies/{company.id}", f"/companies/notes/{note.id}"):
            assert 'href="javascript:' not in client.get(url).get_data(as_text=True), url

    def test_clone_drops_an_unsafe_source(self, user, other_user):
        company = factories.make_company(user, visibility=Visibility.PUBLISHED)
        note = factories.make_company_note(
            company, source_url="javascript:alert(1)", visibility=Visibility.PUBLISHED
        )
        copy = community_service.clone(other_user.id, "company_note", note.id)
        assert copy.user_id == other_user.id
        assert copy.source_url is None


class TestMergeAndColdEmailApplication:
    def test_two_direct_applications_survive_and_the_oldest_keeps_receiving(self, user):
        """Belgelenmiş hoşgörü: birleştirme iki "doğrudan başvuru"yu tek şirkette bırakabilir."""
        target = factories.make_company(user, "Deniz Lojistik")
        source = factories.make_company(user, "Deniz Lojistik A.Ş.")
        first = applications_service.get_or_create_for_outreach(user.id, target.id)
        second = applications_service.get_or_create_for_outreach(user.id, source.id)
        contact = factories.make_contact(source, "ik@denizlojistik.example")
        message = factories.make_outreach_message(
            user, contact.email, company_id=source.id, contact_id=contact.id, status="sent"
        )
        merge.merge_companies(user.id, target.id, [source.id])

        cold = (Application.user_id == user.id, Application.channel == ApplicationChannel.COLD_EMAIL)
        assert _count(Application, *cold) == 2
        assert _count(Application, *cold, Application.company_id == target.id) == 2
        again = applications_service.get_or_create_for_outreach(user.id, target.id)
        assert again.id == min(first.id, second.id)
        assert _count(Application, *cold) == 2  # üçüncüsü açılmaz

        db.session.refresh(message)
        assert message.company_id == target.id
        payload = {
            "user_id": user.id,
            "message_id": message.id,
            "company_id": target.id,
            "contact_id": contact.id,
        }
        events.emit(events.outreach_message_sent, **payload)
        events.emit(events.outreach_message_sent, **payload)  # yinelenen olay satır çoğaltmaz
        sent = db.session.scalars(select(ApplicationEvent).where(ApplicationEvent.kind == "email_sent")).all()
        assert [(row.application_id, row.data["message_id"]) for row in sent] == [(again.id, message.id)]

    def test_merge_leaves_other_users_applications_alone(self, user, other_user):
        target = factories.make_company(user, "Deniz Lojistik")
        source = factories.make_company(user, "Deniz Lojistik A.Ş.")
        theirs = factories.make_company(other_user, "Deniz Lojistik")
        other_app = applications_service.get_or_create_for_outreach(other_user.id, theirs.id)
        merge.merge_companies(user.id, target.id, [source.id])
        db.session.refresh(other_app)
        assert other_app.company_id == theirs.id


class TestPublishNotesTogether:
    @pytest.fixture
    def company(self, user):
        company = factories.make_company(user, "Örnek Yayınevi", notes="Yalnız bana ait not")
        factories.make_contact(company, "ik@ornekyayinevi.example", name="Gizli Kişi")
        factories.make_contact(company, "kapali@ornekyayinevi.example", is_enabled=False)
        factories.make_contact(company, "bozuk@ornekyayinevi.example", verify_status=VerifyStatus.INVALID)
        factories.make_company_note(company, title="Görüşme süreci", body="İki aşamalı")
        factories.make_company_note(company, title="Çalışma düzeni", body="Hibrit")
        return company

    def test_publish_confirm_states_how_many_addresses_are_shared(self, client, user, login, company):
        login(client, user)
        page = client.get(f"/companies/{company.id}").get_data(as_text=True)
        assert "Kurum bilgisi ve 1 e-posta adresi tüm kullanıcılara salt-okunur görünecek." in page
        assert 'name="confirm_message"' in page

    def test_published_company_offers_its_private_notes(self, client, user, login, company):
        login(client, user)
        assert "Notları da yayınla" not in client.get(f"/companies/{company.id}").get_data(as_text=True)
        community_service.publish(user.id, "company", company.id)
        page = client.get(f"/companies/{company.id}").get_data(as_text=True)
        assert "Notları da yayınla" in page
        assert "Yayında olmayan 2 araştırma notunuz var." in page
        assert f'action="/companies/{company.id}/notes/publish"' in page

    def test_publishes_and_unpublishes_all_notes_in_one_step(self, client, user, other_user, login, company):
        community_service.publish(user.id, "company", company.id)
        login(client, user)
        response = client.post(f"/companies/{company.id}/notes/publish", data={"action": "publish"})
        assert response.status_code == 302
        assert _count(CompanyNote, CompanyNote.visibility == Visibility.PUBLISHED) == 2
        assert "Notları da yayınla" not in client.get(f"/companies/{company.id}").get_data(as_text=True)
        notes_tab = client.get(f"/companies/{company.id}?tab=notes").get_data(as_text=True)
        assert "Tümünü yayından kaldır (2)" in notes_tab

        login(client, other_user)
        public = client.get(f"/companies/{company.id}").get_data(as_text=True)
        assert "Görüşme süreci" in public
        assert "Çalışma düzeni" in public
        assert "Yalnız bana ait not" not in public
        assert "Gizli Kişi" not in public

        login(client, user)
        client.post(f"/companies/{company.id}/notes/publish", data={"action": "unpublish"})
        assert _count(CompanyNote, CompanyNote.visibility == Visibility.PUBLISHED) == 0

    def test_requires_post_and_ownership(self, client, user, other_user, login, company):
        login(client, other_user)
        assert client.post(f"/companies/{company.id}/notes/publish").status_code == 404
        assert _count(CompanyNote, CompanyNote.visibility == Visibility.PUBLISHED) == 0
        assert client.get(f"/companies/{company.id}/notes/publish").status_code == 405

    def test_notes_of_another_company_are_not_touched(self, client, user, login, company):
        other = factories.make_company(user, "Başka Kurum")
        untouched = factories.make_company_note(other, title="Ayrı not")
        login(client, user)
        client.post(f"/companies/{company.id}/notes/publish", data={"action": "publish"})
        db.session.refresh(untouched)
        assert untouched.visibility == Visibility.PRIVATE


class TestCommunityPreview:
    def test_company_preview_shows_only_share_safe_fields(self, client, user, other_user, login):
        company = factories.make_company(
            user,
            "Örnek Yayınevi",
            city="İzmir",
            website="https://ornekyayinevi.example",
            description="Çocuk kitapları yayıncısı",
            tech_stack=["Dizgi", "Editörlük"],
            notes="Yalnız bana ait not",
            priority=4,
        )
        tag = factories.make_tag(user, "gizli-etiket")
        company.tags.append(tag)
        factories.make_contact(company, "ik@ornekyayinevi.example", name="Gizli Kişi")
        factories.make_company_note(company, title="Özel araştırma notu")
        db.session.commit()
        community_service.publish(user.id, "company", company.id)
        login(client, other_user)
        response = client.get(f"/community/company/{company.id}")
        assert response.status_code == 200
        page = response.get_data(as_text=True)
        for shown in (
            "İzmir",
            "https://ornekyayinevi.example",
            "Çocuk kitapları yayıncısı",
            "Dizgi",
            "1 adres",
        ):
            assert shown in page, shown
        for hidden in ("Yalnız bana ait not", "gizli-etiket", "Gizli Kişi", "Özel araştırma notu"):
            assert hidden not in page, hidden

    def test_note_preview_shows_the_note_and_its_company_name(self, client, user, other_user, login):
        company = factories.make_company(user, "Örnek Yayınevi", notes="Yalnız bana ait not")
        note = factories.make_company_note(
            company, title="Görüşme süreci", body="İki aşamalı", source_url="https://ornek.example/haber"
        )
        community_service.publish(user.id, "company_note", note.id)
        login(client, other_user)
        page = client.get(f"/community/company_note/{note.id}").get_data(as_text=True)
        for shown in ("Örnek Yayınevi", "İki aşamalı", "https://ornek.example/haber"):
            assert shown in page, shown
        assert "Yalnız bana ait not" not in page

    def test_private_records_have_no_preview_for_others(self, client, user, other_user, login):
        company = factories.make_company(user)
        note = factories.make_company_note(company)
        login(client, other_user)
        assert client.get(f"/community/company/{company.id}").status_code == 404
        assert client.get(f"/community/company_note/{note.id}").status_code == 404


class TestIdGuards:
    """Yerel `before_request` kaldırıldı; sığmayan kimlikleri artık çekirdek 404'e çevirir."""

    HUGE = "9" * 30

    def test_oversized_ids_are_404_on_every_kind_of_route(self, client, user, login):
        login(client, user)
        assert client.get(f"/companies/{self.HUGE}").status_code == 404
        assert client.get(f"/companies/notes/{self.HUGE}").status_code == 404
        assert client.post(f"/companies/{self.HUGE}/notes/publish").status_code == 404
        assert client.post("/jobs/detect-ats", data={"company_id": self.HUGE}).status_code == 404

    def test_import_column_zero_is_still_a_valid_choice(self):
        assert service.to_index("0") == 0
        assert service.to_index(" 12 ") == 12
        for bad in ("", "²", "-1", "1.5", "9" * 30, None):
            assert service.to_index(bad) is None


class TestCsrf:
    def test_every_post_route_requires_a_token(self, app_factory):
        app = app_factory(WTF_CSRF_ENABLED=True)
        owner = factories.make_user("csrf-sirket@example.com")
        client = app.test_client()
        with client.session_transaction() as session:
            session["_user_id"] = owner.get_id()
            session["_fresh"] = True
        checked = []
        for rule in app.url_map.iter_rules():
            if rule.endpoint.startswith("companies.") and "POST" in rule.methods:
                path = re.sub(r"<int:[a-z_]+>", "1", rule.rule).replace("<token>", "a" * 32 + ".csv")
                assert client.post(path, data={}).status_code == 400, rule.endpoint
                checked.append(rule.endpoint)
        assert "companies.notes_publish" in checked
        assert len(checked) >= 20


class TestSendableContacts:
    def test_rule_and_bulk_template_lookup(self, user, other_user):
        template_a = factories.make_mail_template(user, name="A şablonu")
        template_b = factories.make_mail_template(user, name="B şablonu")
        tags = [
            factories.make_tag(user, "zeytin", template_id=template_b.id),
            factories.make_tag(user, "çınar", template_id=template_a.id),
            factories.make_tag(user, "ardıç"),
        ]
        their_template = factories.make_mail_template(other_user)
        their_tag = factories.make_tag(other_user, "onların", template_id=their_template.id)
        tagged = factories.make_company(user, "Etiketli")
        plain = factories.make_company(user, "Etiketsiz")
        theirs = factories.make_company(other_user, "Yabancı")
        tagged.tags.extend(tags)
        theirs.tags.append(their_tag)
        db.session.commit()
        # Alfabetik ilk şablonlu etiket: "ardıç" şablonsuz, sıradaki "çınar".
        assert service.template_id_for_company(user.id, tagged.id) == template_a.id
        assert service.template_ids_for_companies(user.id, [tagged.id, plain.id, theirs.id, 10**12]) == {
            tagged.id: template_a.id
        }
        assert service.template_ids_for_companies(user.id, []) == {}
        assert _count(Contact) == 0
        assert _count(Company) == 3

"""Şirketler: gözden geçirmede bulunan hataların testleri (düşmanca girdi, yalıtım, tutarlılık)."""

from __future__ import annotations

import io
import zipfile

import pytest
from sqlalchemy import func, select

from app.core import files
from app.core.enums import TaskStatus, VerifyStatus
from app.core.errors import DomainError
from app.extensions import db
from app.models import Company, CompanyNote, Contact, TaskRun
from app.modules.companies import exporter, importer, merge, queries, service, verification
from tests import factories

HUGE = "9" * 30
#: `str.isdigit()` doğru der ama `int()` çeviremez.
SUPERSCRIPT = "²"


def _count(model) -> int:
    return db.session.scalar(select(func.count()).select_from(model))


@pytest.fixture
def mine(user):
    company = factories.make_company(user, "Örnek Lojistik", domain="orneklojistik.com.tr", city="Mersin")
    contact = factories.make_contact(company, "ik@orneklojistik.com.tr")
    return company, contact


@pytest.fixture
def theirs(other_user):
    company = factories.make_company(other_user, "Yabancı Kurum", domain="yabanci-kurum.com", notes="Gizli")
    contact = factories.make_contact(company, "ik@yabanci-kurum.com", name="Gizli Kişi")
    note = factories.make_company_note(company, title="Yabancı not")
    return company, contact, note


class TestHostileInput:
    """Sayı beklenen yere gelen bozuk değer 500 değil, yok sayılan bir süzgeç ya da 4xx olmalı."""

    @pytest.mark.parametrize("value", [HUGE, SUPERSCRIPT, "-1", "1e3", "٣"])
    def test_list_filters(self, client, user, login, mine, value):
        login(client, user)
        for url in (
            f"/companies/?tag={value}",
            f"/companies/?priority={value}",
            f"/companies/?q=öncelik:{value}",
            f"/companies/merge?ids={value},{mine[0].id}",
            f"/companies/export?tag={value}",
            f"/companies/contacts?verify={value}&enabled={value}",
        ):
            assert client.get(url).status_code == 200, url

    def test_oversized_path_ids_are_404(self, client, user, login):
        login(client, user)
        for url in (f"/companies/{HUGE}", f"/companies/notes/{HUGE}", f"/companies/tags/{HUGE}/edit"):
            assert client.get(url).status_code == 404, url
        for url in (f"/companies/{HUGE}/delete", f"/companies/contacts/{HUGE}/toggle"):
            assert client.post(url).status_code == 404, url

    @pytest.mark.parametrize("value", [HUGE, SUPERSCRIPT])
    def test_bulk_ids(self, client, user, login, mine, value):
        login(client, user)
        company, contact = mine
        tag = factories.make_tag(user, "liman")
        posts = (
            ("/companies/bulk", {"ids": [value, company.id], "action": "disable"}),
            ("/companies/bulk", {"ids": [company.id], "action": "tag_add", "tag_id": value}),
            ("/companies/bulk", {"ids": [company.id], "action": "priority", "priority": value}),
            ("/companies/contacts/bulk", {"ids": [value, contact.id], "action": "disable"}),
            ("/companies/merge", {"ids": [value, company.id], "target_id": company.id}),
            ("/companies/merge", {"ids": [company.id], "target_id": value}),
        )
        for url, data in posts:
            # Kural hatası bildirim olur ve geri dönülür (çekirdek yardımcı 303 kullanır); asla 500 değil.
            assert client.post(url, data=data).status_code in (302, 303, 404), (url, data)
        db.session.refresh(company)
        db.session.refresh(contact)
        assert (company.is_enabled, contact.is_enabled) == (False, False)
        assert tag not in company.tags

    @pytest.mark.parametrize(
        "q",
        ['"', "-", ":", "etiket:", '-"', 'şehir:""', "%", "_", "a" * 400, "-etiket:yok -şehir:x", "ats:var"],
    )
    def test_filter_box_never_breaks(self, client, user, login, mine, q):
        login(client, user)
        assert client.get("/companies/", query_string={"q": q}).status_code == 200
        assert client.get("/companies/export", query_string={"q": q}).status_code == 200

    def test_like_wildcards_are_literal(self, user, mine):
        params = queries.parse_params({"q": "%"})
        assert db.session.scalars(queries.list_query(user.id, params)).all() == []

    def test_import_mapping_values(self, client, user, login):
        stored = files.save_bytes(user.id, "imports", b"Ad;E-posta\nKurum;ik@kurum-ornek.com\n", "liste.csv")
        login(client, user)
        for value in (HUGE, SUPERSCRIPT, "-1"):
            url = f"/companies/import/{stored.stored_name}?col_name={value}&col_email=1"
            assert client.get(url).status_code == 200, value


class TestBrokenFiles:
    def _upload(self, client, data: bytes, name: str):
        return client.post(
            "/companies/import",
            data={"file": (io.BytesIO(data), name)},
            content_type="multipart/form-data",
        )

    def _zip(self, members: dict[str, str]) -> bytes:
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            for name, text in members.items():
                archive.writestr(name, text)
        return buffer.getvalue()

    def test_zip_that_is_not_a_workbook(self, client, user, login):
        login(client, user)
        broken = self._zip(
            {
                "[Content_Types].xml": "<Types><bozuk",
                "xl/workbook.xml": "<workbook><sheets><sheet",
                "_rels/.rels": "<Relationships",
            }
        )
        for data in (broken, self._zip({"not.txt": "merhaba"})):
            response = self._upload(client, data, "liste.xlsx")
            assert response.status_code == 400
            assert "okunamadı" in response.get_data(as_text=True)
        assert files.user_dir(user.id, "imports").exists() is False or not any(
            files.user_dir(user.id, "imports").iterdir()
        )

    def test_binary_csv(self, client, user, login):
        login(client, user)
        response = self._upload(client, b"\x00\x01\x02\xff\xfe" * 50, "liste.csv")
        assert response.status_code in (302, 400)


class TestFailedUpdateLeavesNoTrace:
    def test_duplicate_on_update_is_rolled_back(self, user, mine):
        company, _ = mine
        other = factories.make_company(user, "Başka Kurum", domain="baska-kurum.com", city="Adana")
        data = service.input_from_company(other)
        data.name, data.domain, data.city = company.name, None, "Sızan şehir"
        data.website = "https://orneklojistik.com.tr"
        with pytest.raises(DomainError):
            service.update_company(user.id, other.id, data)
        # İsteğin devamında başka bir şey commit edilse bile yarım değişiklik yazılmamalı.
        db.session.commit()
        db.session.expire_all()
        assert (other.name, other.domain, other.city) == ("Başka Kurum", "baska-kurum.com", "Adana")

    def test_invalid_url_on_update_is_rolled_back(self, user, mine):
        company, _ = mine
        data = service.input_from_company(company)
        data.name, data.careers_url = "Yeni ad", "kariyer sayfası yok"
        with pytest.raises(DomainError):
            service.update_company(user.id, company.id, data)
        db.session.commit()
        db.session.expire_all()
        assert company.name == "Örnek Lojistik"

    def test_edit_page_after_duplicate_keeps_record(self, client, user, login, mine):
        company, _ = mine
        other = factories.make_company(user, "Başka Kurum", domain="baska-kurum.com")
        login(client, user)
        response = client.post(
            f"/companies/{other.id}/edit",
            data={"name": company.name, "website": "orneklojistik.com.tr", "priority": "0"},
        )
        assert response.status_code == 400
        assert "zaten kayıtlı" in response.get_data(as_text=True)
        db.session.commit()
        db.session.expire_all()
        assert other.domain == "baska-kurum.com"


class TestPrivateRecordsStayPrivate:
    def test_private_records_cannot_be_cloned_or_published(self, client, user, login, theirs):
        company, _, note = theirs
        login(client, user)
        before = (_count(Company), _count(Contact), _count(CompanyNote))
        for url in (
            f"/community/company/{company.id}/clone",
            f"/community/company_note/{note.id}/clone",
            f"/community/company/{company.id}/publish",
            f"/community/company_note/{note.id}/publish",
            f"/community/company/{company.id}/unpublish",
        ):
            assert client.post(url).status_code == 404, url
        assert (_count(Company), _count(Contact), _count(CompanyNote)) == before
        db.session.refresh(company)
        assert company.is_published is False

    def test_unpublished_company_disappears_again(self, client, user, other_user, login, theirs):
        company, _, _ = theirs
        factories.publish(company)
        login(client, user)
        assert client.get(f"/companies/{company.id}").status_code == 200
        login(client, other_user)
        client.post(f"/community/company/{company.id}/unpublish")
        login(client, user)
        assert client.get(f"/companies/{company.id}").status_code == 404
        assert client.post(f"/community/company/{company.id}/clone").status_code == 404

    def test_public_page_and_clone_hide_person_names(self, client, user, login, theirs):
        company, contact, _ = theirs
        factories.publish(company)
        login(client, user)
        html = client.get(f"/companies/{company.id}").get_data(as_text=True)
        assert contact.email in html
        assert "Gizli Kişi" not in html
        assert "Gizli" not in html.replace("Gizli Kişi", "")
        client.post(f"/community/company/{company.id}/clone")
        copy = db.session.scalars(select(Company).where(Company.origin_id == company.id)).one()
        assert [c.name for c in copy.contacts] == [""]
        assert copy.is_enabled is True

    def test_published_note_does_not_expose_its_private_company(self, client, user, login, theirs):
        company, contact, note = theirs
        factories.publish(note)
        login(client, user)
        html = client.get(f"/companies/notes/{note.id}").get_data(as_text=True)
        assert f"/companies/{company.id}" not in html
        assert contact.email not in html
        client.post(f"/community/company_note/{note.id}/clone")
        copy = db.session.scalars(select(CompanyNote).where(CompanyNote.origin_id == note.id)).one()
        target = db.session.get(Company, copy.company_id)
        assert (target.user_id, target.notes, target.contacts) == (user.id, "", [])

    def test_palette_search_and_preview_are_scoped(self, client, user, login, theirs):
        login(client, user)
        html = client.get("/companies/address-preview?website=yabanci-kurum.com&prefixes=ik").get_data(
            as_text=True
        )
        # Başkasının aynı adresi kayıtlı olması benim önizlememi etkilemez.
        assert "zaten kayıtlı" not in html
        assert service.search_contacts(user.id, "yabanci", 10) == []
        assert service.search_companies(user.id, "yabanci", 10) == []

    def test_same_address_can_exist_for_two_users(self, user, theirs):
        company = factories.make_company(user, "Benim kaydım", domain="yabanci-kurum.com")
        contact = service.add_contact(user.id, company.id, "ik@yabanci-kurum.com")
        assert contact.user_id == user.id

    def test_tasks_ignore_foreign_ids(self, client, user, login, theirs, monkeypatch):
        company, contact, _ = theirs
        mine = factories.make_company(user, "Benim kurumum", domain="benim-kurumum.com")
        calls: list[str] = []

        def fake_verify(api_key, email, **_):
            calls.append(email)
            raise AssertionError("yabancı adres doğrulamaya gitmemeli")

        monkeypatch.setattr(verification.zeruh, "verify_email", fake_verify)
        verification.set_api_key(user.id, "test-anahtari-123")
        assert verification.target_ids(user.id, company_ids=[company.id], contact_ids=None) == []
        assert verification.target_ids(user.id, contact_ids=[contact.id]) == []
        login(client, user)
        client.post("/companies/bulk", data={"ids": [company.id, mine.id], "action": "verify"})
        client.post("/companies/contacts/bulk", data={"ids": [contact.id], "action": "verify"})
        assert calls == []
        db.session.refresh(contact)
        assert contact.verify_status is VerifyStatus.UNKNOWN
        for run in db.session.scalars(select(TaskRun)):
            assert run.user_id == user.id
            assert run.status is not TaskStatus.FAILED

    def test_merge_never_touches_foreign_rows(self, user, other_user, mine, theirs):
        company, _ = mine
        duplicate = factories.make_company(user, "Örnek Lojistik A.Ş.")
        foreign, _, _ = theirs
        application = factories.make_application(other_user, "Depo sorumlusu", company_id=foreign.id)
        with pytest.raises(DomainError):
            merge.merge_companies(user.id, company.id, [foreign.id])
        merge.merge_companies(user.id, company.id, [duplicate.id, foreign.id])
        db.session.refresh(application)
        assert application.company_id == foreign.id
        assert db.session.get(Company, foreign.id) is not None


class TestExportSafety:
    @pytest.mark.parametrize("value", ["=1+1", "+1", "-1", "@SUM(A1)", "\t=1", " =1+1", "\n=1"])
    def test_formula_cells_are_neutralised(self, value):
        assert not str(exporter.safe_cell(value)).lstrip("'").startswith("'")
        assert str(exporter.safe_cell(value)).startswith("'")

    def test_plain_cells_are_untouched(self):
        assert exporter.safe_cell("Örnek Kurum") == "Örnek Kurum"
        assert exporter.safe_cell(3) == 3
        assert exporter.safe_cell("") == ""

    def test_export_never_contains_secrets(self, client, user, login, mine):
        verification.set_api_key(user.id, "cok-gizli-anahtar-123")
        login(client, user)
        text = client.get("/companies/export").get_data().decode("utf-8-sig")
        assert "cok-gizli-anahtar-123" not in text
        assert "cok-gizli-anahtar-123" not in client.get("/companies/verify").get_data(as_text=True)


class TestImportIdentity:
    def _table(self, rows: list[list[str]]) -> importer.Table:
        return importer.Table(headers=["Ad", "E-posta", "Web"], rows=rows, has_header=True)

    @property
    def mapping(self) -> importer.ColumnMap:
        return dict.fromkeys(importer.FIELDS) | {"name": 0, "email": 1, "website": 2}

    def test_reimport_after_partial_run_creates_no_duplicates(self, user):
        rows = [[f"Kurum {i}", f"ik@kurum-{i}.com", ""] for i in range(5)]
        plan = importer.build_plan(user.id, self._table(rows[:2]), self.mapping)
        importer.apply_plan(user.id, plan)
        plan = importer.build_plan(user.id, self._table(rows), self.mapping)
        importer.apply_plan(user.id, plan)
        plan = importer.build_plan(user.id, self._table(rows), self.mapping)
        assert plan.is_empty
        assert (_count(Company), _count(Contact)) == (5, 5)

    def test_unnamed_free_mail_rows_stay_separate(self, user):
        rows = [["", "ayse@gmail.com", ""], ["", "mehmet@gmail.com", ""], ["", "can@hotmail.com", ""]]
        plan = importer.build_plan(user.id, self._table(rows), self.mapping)
        importer.apply_plan(user.id, plan)
        assert _count(Company) == 3
        assert db.session.scalars(select(Company.domain)).all() == [None, None, None]

    def test_import_keeps_existing_values_and_history(self, user):
        company = factories.make_company(user, "Kurum 1", domain="kurum-1.com", city="Sivas", priority=4)
        company.is_enabled = False
        contact = factories.make_contact(company, "ik@kurum-1.com", verify_status=VerifyStatus.INVALID)
        contact.is_enabled = False
        db.session.commit()
        table = importer.Table(
            headers=["Ad", "E-posta", "Şehir"],
            rows=[["KURUM 1 A.Ş.", "ik@kurum-1.com; yeni@kurum-1.com", "Ankara"]],
            has_header=True,
        )
        mapping = dict.fromkeys(importer.FIELDS) | {"name": 0, "email": 1, "city": 2}
        importer.apply_plan(user.id, importer.build_plan(user.id, table, mapping))
        db.session.expire_all()
        assert _count(Company) == 1
        assert (company.city, company.priority, company.is_enabled) == ("Sivas", 4, False)
        assert (contact.verify_status, contact.is_enabled) == (VerifyStatus.INVALID, False)
        assert sorted(c.email for c in company.contacts) == ["ik@kurum-1.com", "yeni@kurum-1.com"]
        # Pasif şirkete sonradan eklenen adres de gönderim dışında kalır.
        assert db.session.scalars(service.sendable_contacts(user.id)).all() == []


class TestConcurrency:
    """Çift tıklama ve eşzamanlı istek: ikinci iş başlamaz, benzersizlik hatası 500 olmaz."""

    def _upload(self, user) -> str:
        data = b"Ad;E-posta\nKurum;ik@kurum-ornek.com\n"
        return files.save_bytes(user.id, "imports", data, "liste.csv").stored_name

    def test_second_import_is_refused_while_one_runs(self, client, user, other_user, login):
        token = self._upload(user)
        factories.make_task_run(other_user, kind="companies.import", status=TaskStatus.RUNNING)
        running = factories.make_task_run(user, kind="companies.import", status=TaskStatus.RUNNING)
        login(client, user)
        response = client.post(f"/companies/import/{token}/start", data={"header": "1"})
        assert response.status_code == 302
        assert f"/system/tasks/{running.id}" in response.headers["Location"]
        assert (_count(TaskRun), _count(Company)) == (2, 0)
        assert files.exists(user.id, "imports", token)

        running.status = TaskStatus.DONE
        db.session.commit()
        client.post(f"/companies/import/{token}/start", data={"header": "1"})
        assert _count(Company) == 1

    def test_second_verification_is_refused_while_one_runs(self, client, user, login, mine, monkeypatch):
        calls: list[str] = []
        monkeypatch.setattr(verification.zeruh, "verify_email", lambda key, email, **_: calls.append(email))
        verification.set_api_key(user.id, "test-anahtari-123")
        running = factories.make_task_run(user, kind="companies.verify", status=TaskStatus.QUEUED)
        login(client, user)
        posts = (
            ("/companies/verify/start", {}),
            ("/companies/bulk", {"ids": [mine[0].id], "action": "verify"}),
            ("/companies/contacts/bulk", {"ids": [mine[1].id], "action": "verify"}),
        )
        for url, data in posts:
            response = client.post(url, data=data)
            assert f"/system/tasks/{running.id}" in response.headers["Location"], url
        assert (calls, _count(TaskRun)) == ([], 1)

    def test_lost_race_on_address_is_a_domain_error(self, user, mine, monkeypatch):
        company, contact = mine
        # Denetim ile yazma arasında aynı adres başka bir istekle eklenmiş gibi.
        monkeypatch.setattr(service, "_check_email", lambda user_id, email, **_: email)
        with pytest.raises(DomainError) as caught:
            service.add_contact(user.id, company.id, contact.email)
        assert caught.value.status_code == 409
        other = factories.make_contact(company, "kariyer@orneklojistik.com.tr")
        with pytest.raises(DomainError):
            service.update_contact(user.id, other.id, email=contact.email)
        db.session.expire_all()
        assert other.email == "kariyer@orneklojistik.com.tr"
        assert _count(Contact) == 2

    def test_lost_race_on_tag_name_is_a_domain_error(self, user, monkeypatch):
        factories.make_tag(user, "kamu")
        monkeypatch.setattr(service, "list_tags", lambda user_id: [])
        with pytest.raises(DomainError):
            service.create_tag(user.id, "kamu")


class TestCopyAndControls:
    def test_free_mail_website_without_name_explains_itself(self, client, user, login):
        login(client, user)
        response = client.post("/companies/new", data={"website": "gmail.com", "priority": "0"})
        html = response.get_data(as_text=True)
        assert response.status_code == 400
        assert "genel bir e-posta sağlayıcısı" in html
        assert _count(Company) == 0

    def test_contact_rows_have_a_one_click_toggle(self, client, user, login, mine):
        company, contact = mine
        login(client, user)
        html = client.get(f"/companies/{company.id}?tab=contacts").get_data(as_text=True)
        assert f'formaction="/companies/contacts/{contact.id}/toggle"' in html
        client.post(f"/companies/contacts/{contact.id}/toggle", data={"ids": [contact.id], "action": ""})
        db.session.refresh(contact)
        assert contact.is_enabled is False

    def test_published_company_tells_the_owner_what_is_shared(self, client, user, login, mine):
        company, _ = mine
        factories.make_contact(company, "kapali@orneklojistik.com.tr", is_enabled=False)
        login(client, user)
        assert "tüm kullanıcılara görünüyor" not in client.get(f"/companies/{company.id}").get_data(
            as_text=True
        )
        factories.publish(company)
        html = client.get(f"/companies/{company.id}").get_data(as_text=True)
        assert "1 etkin adres" in html
        assert "tüm kullanıcılara görünüyor" in html


class TestDefenceInDepth:
    def test_foreign_tag_ids_are_never_attached(self, client, user, other_user, login, mine):
        company, _ = mine
        foreign_tag = factories.make_tag(other_user, "yabancı-etiket")
        data = service.input_from_company(company)
        data.tag_ids = [foreign_tag.id]
        service.update_company(user.id, company.id, data)
        assert company.tags == []
        login(client, user)
        response = client.post(
            f"/companies/{company.id}/edit",
            data={"name": company.name, "priority": "0", "tag_ids": [str(foreign_tag.id)]},
        )
        assert response.status_code == 400
        db.session.refresh(company)
        assert company.tags == []
        assert foreign_tag.companies == []

    def test_merge_repoints_only_the_users_own_rows(self, user, other_user, mine):
        company, _ = mine
        duplicate = factories.make_company(user, "Örnek Lojistik Ltd.")
        own = factories.make_application(user, "Depo sorumlusu", company_id=duplicate.id)
        # Bozuk veri: başka kullanıcının kaydı benim şirketime bakıyor. Birleştirme onu taşımamalı.
        stray = factories.make_application(other_user, "Yabancı başvuru", company_id=duplicate.id)
        merge.merge_companies(user.id, company.id, [duplicate.id])
        db.session.expire_all()
        assert own.company_id == company.id
        assert stray.company_id is None

    def test_stale_uploads_are_purged(self, client, user, other_user, login):
        import os

        old = files.save_bytes(user.id, "imports", b"Ad;E-posta\nKurum;ik@kurum-ornek.com\n", "eski.csv")
        fresh = files.save_bytes(user.id, "imports", b"Ad;E-posta\nKurum;ik@kurum-ornek.com\n", "yeni.csv")
        foreign = files.save_bytes(other_user.id, "imports", b"Ad;E-posta\nK;ik@k-ornek.com\n", "eski.csv")
        two_days_ago = old.path.stat().st_mtime - 2 * 24 * 3600
        os.utime(old.path, (two_days_ago, two_days_ago))
        os.utime(foreign.path, (two_days_ago, two_days_ago))
        login(client, user)
        assert client.get("/companies/import").status_code == 200
        assert not files.exists(user.id, "imports", old.stored_name)
        assert files.exists(user.id, "imports", fresh.stored_name)
        assert files.exists(other_user.id, "imports", foreign.stored_name)

    def test_upload_cannot_be_cancelled_while_its_import_runs(self, client, user, login):
        stored = files.save_bytes(user.id, "imports", b"Ad;E-posta\nKurum;ik@kurum-ornek.com\n", "liste.csv")
        factories.make_task_run(user, kind="companies.import", status=TaskStatus.QUEUED)
        login(client, user)
        assert client.post(f"/companies/import/{stored.stored_name}/cancel").status_code == 302
        assert files.exists(user.id, "imports", stored.stored_name)

"""İçe aktarma (dosya okuma, sütun tanıma, plan, uygulama, görev) ve dışa aktarma."""

from __future__ import annotations

import io
from pathlib import Path

import pytest
from openpyxl import Workbook, load_workbook
from sqlalchemy import func, select

from app.core import files
from app.core.enums import TaskStatus, VerifyStatus
from app.core.errors import DomainError
from app.core.tasks import start_task
from app.extensions import db
from app.models import Company, Contact, Tag
from app.modules.companies import exporter, importer, queries, service, tasks
from tests import factories


def write_xlsx(path: Path, rows: list[list], sheets: dict[str, list[list]] | None = None) -> Path:
    workbook = Workbook()
    first = workbook.active
    first.title = "Liste"
    for row in rows:
        first.append(row)
    for title, extra in (sheets or {}).items():
        sheet = workbook.create_sheet(title)
        for row in extra:
            sheet.append(row)
    workbook.save(path)
    return path


def write_csv(path: Path, text: str, encoding: str = "utf-8") -> Path:
    path.write_bytes(text.encode(encoding))
    return path


def plan_for(user, path: Path, **read_args) -> tuple[importer.Table, importer.ImportPlan]:
    table = importer.read_table(path, **read_args)
    return table, importer.build_plan(user.id, table, importer.detect_mapping(table))


def _count(model) -> int:
    return db.session.scalar(select(func.count()).select_from(model))


class TestReadTable:
    def test_xlsx_with_header(self, tmp_path):
        path = write_xlsx(
            tmp_path / "liste.xlsx",
            [["Kurum", "E-posta"], ["Örnek Hastanesi", "ik@ornekhastane.com"], [None, None]],
        )
        table = importer.read_table(path)
        assert table.has_header is True
        assert table.headers == ["Kurum", "E-posta"]
        assert table.rows == [["Örnek Hastanesi", "ik@ornekhastane.com"]]
        assert table.sheets == ["Liste"]

    def test_headerless_file_gets_column_letters(self, tmp_path):
        path = write_csv(
            tmp_path / "liste.csv", "Örnek Okul,mudur@ornekokul.org\nÖrnek Depo,depo@ornekdepo.com\n"
        )
        table = importer.read_table(path)
        assert table.has_header is False
        assert table.headers == ["Sütun A", "Sütun B"]
        assert len(table.rows) == 2

    def test_header_choice_can_be_overridden(self, tmp_path):
        path = write_csv(tmp_path / "liste.csv", "Kurum;Adres\nÖrnek;ik@ornek-kurum.com\n")
        assert importer.read_table(path, has_header=False).rows[0] == ["Kurum", "Adres"]

    def test_semicolon_csv_in_windows_turkish_encoding(self, tmp_path):
        path = write_csv(
            tmp_path / "liste.csv", "Şirket;E-posta\nÇağrı Merkezi;ik@cagri-merkezi.com\n", "cp1254"
        )
        table = importer.read_table(path)
        assert table.headers == ["Şirket", "E-posta"]
        assert table.rows == [["Çağrı Merkezi", "ik@cagri-merkezi.com"]]

    def test_first_non_empty_sheet_is_used_and_sheet_can_be_chosen(self, tmp_path):
        path = write_xlsx(
            tmp_path / "liste.xlsx",
            [],
            sheets={"Kurumlar": [["Kurum"], ["Örnek Müze"]], "Diğer": [["Kurum"], ["Örnek Arşiv"]]},
        )
        assert importer.read_table(path).sheet == "Kurumlar"
        chosen = importer.read_table(path, sheet="Diğer")
        assert chosen.rows == [["Örnek Arşiv"]]
        assert chosen.sheets == ["Liste", "Kurumlar", "Diğer"]

    def test_numbers_and_trailing_empty_columns(self, tmp_path):
        path = write_xlsx(tmp_path / "liste.xlsx", [["Kurum", "Kod", None], ["Örnek", 42.0, None]])
        assert importer.read_table(path).rows == [["Örnek", "42"]]

    def test_empty_and_broken_files(self, tmp_path):
        with pytest.raises(DomainError) as empty:
            importer.read_table(write_csv(tmp_path / "bos.csv", "\n\n"))
        assert empty.value.code == "import_empty"
        broken = tmp_path / "bozuk.xlsx"
        broken.write_bytes(b"bu bir excel dosyasi degil")
        with pytest.raises(DomainError) as unreadable:
            importer.read_table(broken)
        assert unreadable.value.code == "import_unreadable"

    def test_row_limit(self, tmp_path, monkeypatch):
        monkeypatch.setattr(importer, "MAX_ROWS", 3)
        path = write_csv(tmp_path / "liste.csv", "Kurum\n" + "".join(f"Kurum {i}\n" for i in range(10)))
        table = importer.read_table(path)
        assert len(table.rows) == 3
        assert table.truncated is True


class TestHostileFiles:
    """Küçük yüklenip açılınca büyüyen ya da boş satırlarla dolu dosyalar isteği kilitlememeli."""

    def test_inflating_workbook_is_refused_before_it_is_parsed(self, tmp_path, monkeypatch):
        path = write_xlsx(tmp_path / "sisen.xlsx", [["A" * 1000] * 20 for _ in range(200)])
        assert path.stat().st_size < 100_000  # ~4 MB'lık içerik sıkışınca küçücük kalır
        monkeypatch.setattr(importer, "MAX_XLSX_UNPACKED_BYTES", 1_000_000, raising=False)
        opened: list[Path] = []
        real_load = importer.load_workbook

        def spy(source, *args, **kwargs):
            opened.append(source)
            return real_load(source, *args, **kwargs)

        monkeypatch.setattr(importer, "load_workbook", spy)
        with pytest.raises(DomainError) as refused:
            importer.read_table(path)
        assert refused.value.code == "import_too_large"
        assert "büyük" in refused.value.message
        assert opened == []  # denetim, openpyxl dosyayı belleğe almadan önce yapılır

    def test_default_unpacked_limit_allows_a_full_size_list(self, tmp_path):
        assert importer.MAX_XLSX_UNPACKED_BYTES >= 20 * 1024 * 1024
        path = write_xlsx(tmp_path / "liste.xlsx", [["Kurum"], ["Örnek Kütüphane"]])
        assert importer.read_table(path).rows == [["Örnek Kütüphane"]]

    def test_archive_with_a_broken_directory_is_unreadable(self, tmp_path):
        path = write_xlsx(tmp_path / "liste.xlsx", [["Kurum"], ["Örnek"]])
        path.write_bytes(path.read_bytes()[:-40])
        with pytest.raises(DomainError) as unreadable:
            importer.read_table(path)
        assert unreadable.value.code == "import_unreadable"

    def test_sheet_of_empty_rows_stops_at_the_scan_limit(self, tmp_path, monkeypatch):
        monkeypatch.setattr(importer, "MAX_SCANNED_ROWS", 50, raising=False)
        seen: list[int] = []
        real_cell_text = importer._cell_text

        def counting(value):
            seen.append(1)
            return real_cell_text(value)

        monkeypatch.setattr(importer, "_cell_text", counting)
        # Tek hücre 5000. satırda: aradaki 4999 satır openpyxl tarafından boş satır olarak üretilir.
        workbook = Workbook()
        workbook.active.cell(row=5000, column=1, value="Örnek Kurum")
        path = tmp_path / "bos.xlsx"
        workbook.save(path)
        with pytest.raises(DomainError) as empty:
            importer.read_table(path)
        assert empty.value.code == "import_empty"
        assert len(seen) <= 50 * importer.MAX_COLUMNS

    def test_rows_after_the_scan_limit_are_reported_as_truncated(self, tmp_path, monkeypatch):
        monkeypatch.setattr(importer, "MAX_SCANNED_ROWS", 50, raising=False)
        workbook = Workbook()
        sheet = workbook.active
        sheet.append(["Kurum"])
        sheet.append(["Örnek Müze"])
        sheet.cell(row=5000, column=1, value="Uzaktaki Kurum")
        path = tmp_path / "seyrek.xlsx"
        workbook.save(path)
        table = importer.read_table(path)
        assert table.rows == [["Örnek Müze"]]
        assert table.truncated is True

    def test_scan_limit_is_shared_by_all_sheets(self, tmp_path, monkeypatch):
        monkeypatch.setattr(importer, "MAX_SCANNED_ROWS", 50, raising=False)
        workbook = Workbook()
        workbook.active.cell(row=40, column=1, value=None)
        for index in range(5):
            workbook.create_sheet(f"Boş {index}").cell(row=5000, column=2, value=" ")
        workbook.create_sheet("Son").append(["Örnek Kurum"])
        path = tmp_path / "cok-sayfa.xlsx"
        workbook.save(path)
        scanned: list[str] = []
        real_rows = importer._sheet_rows

        def spy(worksheet, *args, **kwargs):
            scanned.append(worksheet.title)
            return real_rows(worksheet, *args, **kwargs)

        monkeypatch.setattr(importer, "_sheet_rows", spy)
        with pytest.raises(DomainError) as empty:
            importer.read_table(path)
        assert empty.value.code == "import_empty"
        assert len(scanned) <= 2  # bütçe bitince kalan sayfalar açılmaz

    def test_csv_of_empty_rows_stops_at_the_scan_limit(self, tmp_path, monkeypatch):
        monkeypatch.setattr(importer, "MAX_SCANNED_ROWS", 50, raising=False)
        path = write_csv(tmp_path / "bos.csv", "Kurum\nÖrnek Müze\n" + ";\n" * 500 + "Uzaktaki Kurum\n")
        table = importer.read_table(path)
        assert table.rows == [["Örnek Müze"]]
        assert table.truncated is True

    def test_wide_rows_are_cut_at_the_column_limit_while_reading(self, tmp_path):
        path = write_xlsx(tmp_path / "genis.xlsx", [["Kurum"] + [None] * 200 + ["uzak"], ["Örnek"]])
        workbook = load_workbook(path, read_only=True)
        try:
            rows, truncated, _ = importer._sheet_rows(workbook["Liste"], importer.MAX_SCANNED_ROWS)
        finally:
            workbook.close()
        assert rows == [["Kurum"] + [""] * (importer.MAX_COLUMNS - 1), ["Örnek"] + [""] * 39]
        assert truncated is False

    @pytest.mark.parametrize("suffix", ["xlsx", "csv"])
    def test_cell_text_is_truncated(self, tmp_path, suffix):
        long_text = "N" * (importer.MAX_CELL_CHARS + 500)
        if suffix == "xlsx":
            path = write_xlsx(tmp_path / "uzun.xlsx", [["Kurum", "Not"], ["Örnek", long_text]])
        else:
            path = write_csv(tmp_path / "uzun.csv", f"Kurum,Not\nÖrnek,{long_text}\n")
        table = importer.read_table(path)
        assert table.rows == [["Örnek", "N" * importer.MAX_CELL_CHARS]]


class TestDetection:
    def test_email_column_is_found_by_data_not_by_header(self, tmp_path):
        path = write_xlsx(
            tmp_path / "liste.xlsx",
            [
                ["Firma Adı", "Mail sunucusu", "İletişim"],
                ["Örnek Gıda", "mx.ornekgida.com", "satis@ornekgida.com"],
            ],
        )
        mapping = importer.detect_mapping(importer.read_table(path))
        assert mapping["email"] == 2
        assert mapping["name"] == 0

    def test_address_header_is_not_mistaken_for_the_name(self, tmp_path):
        """Eski BUG-20: "ad" ipucu "Adres" başlığıyla eşleşiyor, adres sütunu şirket adı oluyordu."""
        path = write_xlsx(
            tmp_path / "liste.xlsx",
            [
                ["Kurum", "Adres", "E-posta"],
                ["Örnek Noterliği", "Atatürk Cad. No: 5", "bilgi@orneknoter.com"],
            ],
        )
        mapping = importer.detect_mapping(importer.read_table(path))
        assert mapping["name"] == 0
        assert mapping["email"] == 2
        assert 1 not in mapping.values()

    def test_all_known_columns(self, tmp_path):
        headers = ["Şirket", "Web sitesi", "Şehir", "Yetkili Adı", "Görev", "E-posta", "Etiketler", "Notlar"]
        row = [
            "Örnek Tersane",
            "ornektersane.com",
            "Kocaeli",
            "Deniz Kaya",
            "İK",
            "ik@ornektersane.com",
            "sanayi",
            "x",
        ]
        mapping = importer.detect_mapping(
            importer.read_table(write_xlsx(tmp_path / "l.xlsx", [headers, row]))
        )
        assert mapping == {
            "name": 0,
            "website": 1,
            "city": 2,
            "contact_name": 3,
            "role": 4,
            "email": 5,
            "tags": 6,
            "notes": 7,
        }

    def test_headerless_guess(self, tmp_path):
        path = write_csv(tmp_path / "l.csv", "Örnek Fırın,https://ornekfirin.com,siparis@ornekfirin.com\n")
        mapping = importer.detect_mapping(importer.read_table(path))
        assert (mapping["name"], mapping["website"], mapping["email"]) == (0, 1, 2)

    def test_mapping_from_form_values(self, tmp_path):
        table = importer.read_table(write_csv(tmp_path / "l.csv", "A,B\nÖrnek,ik@ornek-kurum.com\n"))
        mapping = importer.mapping_from_args(
            {"col_name": "0", "col_email": "1", "col_city": "9", "col_role": "x"}, table
        )
        assert (mapping["name"], mapping["email"], mapping["city"], mapping["role"]) == (0, 1, None, None)
        assert importer.mapping_from_args({}, table) == importer.detect_mapping(table)
        assert importer.clean_mapping({"name": 0, "email": 7, "city": "1"}, table)["name"] == 0
        assert importer.clean_mapping({"name": 0, "email": 7}, table)["email"] is None

    def test_split_emails(self):
        assert importer.split_emails("a@x.org; b@y.org , <c@z.org>") == ["a@x.org", "b@y.org", "c@z.org"]
        assert importer.split_emails("Deniz Kaya <deniz@x.org>") == ["deniz@x.org"]
        assert importer.split_emails("mailto:bilgi@x.org.") == ["bilgi@x.org"]
        assert importer.split_emails("yok") == ["yok"]
        assert importer.split_emails("  ") == []


class TestPlan:
    def test_counts_and_preview(self, user, other_user, tmp_path):
        existing = factories.make_company(user, "Örnek Banka", domain="ornekbanka.com.tr")
        factories.make_contact(existing, "ik@ornekbanka.com.tr")
        factories.make_suppression(user, "yazma@ornekvakif.org")
        factories.make_contact(factories.make_company(other_user), "ik@ornekmuze.org")
        path = write_xlsx(
            tmp_path / "liste.xlsx",
            [
                ["Kurum", "E-posta"],
                ["Örnek Banka A.Ş.", "ik@ornekbanka.com.tr, kariyer@ornekbanka.com.tr"],
                ["Örnek Müze", "ik@ornekmuze.org"],
                ["Örnek Müze", "IK@ornekmuze.org; bozuk-adres@"],
                ["Örnek Vakfı", "yazma@ornekvakif.org"],
                [None, "telefonla ulaşın"],
            ],
        )
        _, plan = plan_for(user, path)
        assert plan.total_rows == 5
        assert (plan.new_companies, plan.matched_companies) == (2, 1)
        assert plan.new_contacts == 2
        assert (plan.existing, plan.repeated, plan.invalid, plan.suppressed) == (1, 1, 2, 1)
        assert plan.skipped_rows == 1
        first = plan.preview[0]
        assert (first.company, first.company_is_new) == ("Örnek Banka", False)
        assert first.emails == [("ik@ornekbanka.com.tr", "existing"), ("kariyer@ornekbanka.com.tr", "new")]
        assert plan.preview[-1].skipped is True
        assert _count(Company) == 2, "plan veritabanına yazmaz"

    def test_suppressed_domain(self, user, tmp_path):
        factories.make_suppression(user, None, domain="ornekdernek.org")
        path = write_csv(tmp_path / "l.csv", "Kurum,E-posta\nÖrnek Dernek,bilgi@iletisim.ornekdernek.org\n")
        _, plan = plan_for(user, path)
        assert plan.suppressed == 1
        assert plan.new_contacts == 0

    def test_rows_without_name_are_not_merged(self, user, tmp_path):
        """Eski BUG-20: adsız satırlar tek şirkette toplanmaz."""
        path = write_csv(
            tmp_path / "l.csv",
            "E-posta\nik@birinci-kurum.com\nbilgi@ikinci-kurum.com\nayse.yilmaz@gmail.com\nmehmet.demir@gmail.com\n",
        )
        _, plan = plan_for(user, path)
        assert [c.name for c in plan.companies] == [
            "Birinci Kurum",
            "İkinci Kurum",
            "ayse.yilmaz@gmail.com",
            "mehmet.demir@gmail.com",
        ]
        assert plan.unnamed == 2
        assert plan.new_contacts == 4

    def test_same_company_rows_are_grouped_by_domain_and_name(self, user, tmp_path):
        path = write_csv(
            tmp_path / "l.csv",
            "Kurum,Web,E-posta,Şehir,Etiket\n"
            "Örnek Liman,orneklimani.com,ik@orneklimani.com,Mersin,lojistik\n"
            'Örnek Liman İşletmesi,www.orneklimani.com,operasyon@orneklimani.com,,"lojistik, deniz"\n'
            "Örnek Liman,,,,\n",
        )
        _, plan = plan_for(user, path)
        assert len(plan.companies) == 1
        company = plan.companies[0]
        assert (company.name, company.domain, company.city) == ("Örnek Liman", "orneklimani.com", "Mersin")
        assert company.tags == ["lojistik", "deniz"]
        assert [c.email for c in company.contacts] == ["ik@orneklimani.com", "operasyon@orneklimani.com"]

    def test_mapping_without_identity_columns_is_refused(self, user, tmp_path):
        table = importer.read_table(write_csv(tmp_path / "l.csv", "Şehir\nAnkara\n"))
        with pytest.raises(DomainError) as error:
            importer.build_plan(user.id, table, dict.fromkeys(importer.FIELDS))
        assert error.value.code == "import_no_columns"


class TestApply:
    ROWS = (
        ["Şirket", "Web sitesi", "Şehir", "Kişi", "Görev", "E-posta", "Etiketler", "Not"],
        [
            "Örnek Banka",
            "ornekbanka.com.tr",
            "İstanbul",
            "Deniz Kaya",
            "İşe alım",
            "ik@ornekbanka.com.tr",
            "finans",
            "Şube ağı geniş",
        ],
        ["Örnek Banka", "", "", "", "", "kariyer@ornekbanka.com.tr", "öncelikli", ""],
        ["Örnek Çiftlik", "", "Konya", "", "", "", "", ""],
    )

    def test_creates_companies_contacts_and_tags(self, user, tmp_path):
        _, plan = plan_for(user, write_xlsx(tmp_path / "l.xlsx", self.ROWS))
        result = importer.apply_plan(user.id, plan)
        assert result.as_dict() == {
            "companies_created": 2,
            "companies_matched": 0,
            "contacts_added": 2,
            "contacts_skipped": 0,
            "tags_created": 2,
        }
        bank = service.find_company(user.id, "Örnek Banka")
        assert (bank.domain, bank.website, bank.city) == (
            "ornekbanka.com.tr",
            "https://ornekbanka.com.tr",
            "İstanbul",
        )
        assert bank.notes == "Şube ağı geniş"
        assert sorted(tag.name for tag in bank.tags) == ["finans", "öncelikli"]
        contact = db.session.scalars(
            select(Contact).where(Contact.email_norm == "ik@ornekbanka.com.tr")
        ).one()
        assert (contact.name, contact.role, contact.source) == ("Deniz Kaya", "İşe alım", "import")
        assert service.find_company(user.id, "Örnek Çiftlik").city == "Konya"

    def test_reimport_never_duplicates_or_resets(self, user, tmp_path, frozen_time):
        path = write_xlsx(tmp_path / "l.xlsx", self.ROWS)
        importer.apply_plan(user.id, plan_for(user, path)[1])
        bank = service.find_company(user.id, "Örnek Banka")
        bank.city, bank.priority, bank.is_enabled, bank.notes = "Ankara", 5, False, "kendi notum"
        contact = db.session.scalars(
            select(Contact).where(Contact.email_norm == "ik@ornekbanka.com.tr")
        ).one()
        contact.verify_status, contact.verify_checked_at, contact.is_enabled = (
            VerifyStatus.INVALID,
            frozen_time.now,
            False,
        )
        db.session.commit()

        _, plan = plan_for(user, path)
        assert plan.is_empty
        assert (plan.new_companies, plan.new_contacts, plan.existing) == (0, 0, 2)
        result = importer.apply_plan(user.id, plan)
        assert (result.companies_created, result.contacts_added) == (0, 0)
        assert (_count(Company), _count(Contact), _count(Tag)) == (2, 2, 2)
        db.session.refresh(bank)
        db.session.refresh(contact)
        assert (bank.city, bank.priority, bank.is_enabled, bank.notes) == ("Ankara", 5, False, "kendi notum")
        assert (contact.verify_status, contact.is_enabled) == (VerifyStatus.INVALID, False)

    def test_existing_company_gets_only_missing_fields_and_new_addresses(self, user, tmp_path):
        bank = factories.make_company(user, "Örnek Banka", domain=None, city="Bursa")
        result = importer.apply_plan(user.id, plan_for(user, write_xlsx(tmp_path / "l.xlsx", self.ROWS))[1])
        assert (result.companies_created, result.companies_matched, result.contacts_added) == (1, 1, 2)
        db.session.refresh(bank)
        assert (bank.city, bank.domain) == ("Bursa", "ornekbanka.com.tr")
        assert bank.notes == "", "var olan şirketin notuna dokunulmaz"
        assert len(bank.contacts) == 2

    def test_other_users_data_is_untouched(self, user, other_user, tmp_path):
        theirs = factories.make_company(other_user, "Örnek Banka", domain="ornekbanka.com.tr")
        factories.make_contact(theirs, "ik@ornekbanka.com.tr")
        result = importer.apply_plan(user.id, plan_for(user, write_xlsx(tmp_path / "l.xlsx", self.ROWS))[1])
        assert (result.companies_created, result.contacts_added) == (2, 2)
        assert len(theirs.contacts) == 1
        assert all(
            c.user_id == user.id for c in db.session.scalars(select(Company).where(Company.id != theirs.id))
        )

    def test_progress_and_cancel_between_chunks(self, user, tmp_path, monkeypatch):
        monkeypatch.setattr(importer, "CHUNK", 2)
        text = "Kurum,E-posta\n" + "".join(f"Kurum {i},ik@kurum-{i}.com\n" for i in range(5))
        _, plan = plan_for(user, write_csv(tmp_path / "l.csv", text))
        seen: list[tuple[int, int]] = []
        importer.apply_plan(user.id, plan, progress=lambda done, total: seen.append((done, total)))
        assert seen == [(2, 5), (4, 5), (5, 5)]


class TestImportTask:
    def _upload(self, user, tmp_path, rows) -> str:
        data = write_xlsx(tmp_path / "yukleme.xlsx", rows).read_bytes()
        return files.save_bytes(user.id, tasks.IMPORT_AREA, data, "liste.xlsx").stored_name

    def test_task_imports_logs_and_removes_the_file(self, user, tmp_path):
        stored = self._upload(user, tmp_path, TestApply.ROWS)
        run = start_task(
            user.id, "companies.import", "Şirket içe aktarma", tasks.import_companies, stored_name=stored
        )
        assert run.status == TaskStatus.DONE
        assert run.result["companies_created"] == 2
        assert run.result["contacts_added"] == 2
        assert any("2 yeni şirket" in line["msg"] for line in run.log)
        assert not files.exists(user.id, tasks.IMPORT_AREA, stored)

    def test_task_respects_the_chosen_mapping(self, user, tmp_path):
        stored = self._upload(user, tmp_path, [["A", "B"], ["Örnek Atölye", "Örnek Atölye Ltd."]])
        run = start_task(
            user.id,
            "companies.import",
            "Şirket içe aktarma",
            tasks.import_companies,
            stored_name=stored,
            mapping={"name": 1},
            has_header=True,
        )
        assert run.status == TaskStatus.DONE
        assert [c.name for c in db.session.scalars(select(Company))] == ["Örnek Atölye Ltd."]

    def test_task_cannot_read_another_users_file(self, user, other_user, tmp_path):
        stored = self._upload(other_user, tmp_path, TestApply.ROWS)
        run = start_task(
            user.id, "companies.import", "Şirket içe aktarma", tasks.import_companies, stored_name=stored
        )
        assert run.status == TaskStatus.FAILED
        assert _count(Company) == 0
        assert files.exists(other_user.id, tasks.IMPORT_AREA, stored)


class TestExport:
    def _data(self, user, other_user):
        bank = factories.make_company(
            user, "Örnek Banka", domain="ornekbanka.com.tr", city="İstanbul", priority=3
        )
        factories.make_contact(bank, "ik@ornekbanka.com.tr", name="Deniz Kaya", role="İşe alım")
        factories.make_company(user, "=Tehlikeli()", domain=None, is_enabled=False)
        service.add_tag_to_companies(user.id, [bank.id], factories.make_tag(user, "finans").id)
        factories.make_contact(factories.make_company(other_user, "Başkasının"), "gizli@baska.example.org")

    def test_rows_cover_companies_without_contacts(self, user, other_user):
        self._data(user, other_user)
        rows = list(exporter.export_rows(user.id, queries.parse_params({})))
        assert rows == [
            [
                "Örnek Banka",
                "",
                "ornekbanka.com.tr",
                "İstanbul",
                "finans",
                3,
                "Aktif",
                "Deniz Kaya",
                "ik@ornekbanka.com.tr",
                "İşe alım",
                "Doğrulanmadı",
            ],
            ["=Tehlikeli()", "", "", "", "", 0, "Pasif", "", "", "", ""],
        ]

    def test_csv_is_excel_friendly_and_formula_safe(self, user, other_user):
        self._data(user, other_user)
        data = exporter.to_csv(exporter.export_rows(user.id, queries.parse_params({})))
        text = data.decode("utf-8-sig")
        assert data.startswith(b"\xef\xbb\xbf")
        assert text.splitlines()[0] == ";".join(exporter.HEADERS)
        assert "'=Tehlikeli()" in text
        assert "gizli@baska.example.org" not in text

    def test_xlsx_respects_filters(self, user, other_user):
        self._data(user, other_user)
        data = exporter.to_xlsx(exporter.export_rows(user.id, queries.parse_params({"q": "etiket:finans"})))
        sheet = load_workbook(io.BytesIO(data)).active
        rows = list(sheet.iter_rows(values_only=True))
        assert rows[0] == exporter.HEADERS
        assert [row[0] for row in rows[1:]] == ["Örnek Banka"]

    def test_export_round_trips_through_import(self, user, other_user, tmp_path):
        self._data(user, other_user)
        data = exporter.to_xlsx(exporter.export_rows(user.id, queries.parse_params({})))
        path = tmp_path / "geri.xlsx"
        path.write_bytes(data)
        table = importer.read_table(path)
        mapping = importer.detect_mapping(table)
        assert (mapping["name"], mapping["website"], mapping["city"], mapping["email"]) == (0, 1, 3, 8)
        assert importer.build_plan(other_user.id, table, mapping).new_contacts == 1
        assert importer.build_plan(user.id, table, mapping).is_empty

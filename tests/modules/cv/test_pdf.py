"""PDF üretimi (Typst), enjeksiyon güvenliği, DOCX çıktısı ve dosyadan metin/düzen çıkarımı.

PDF gerektiren testler, Typst bu ortamda çalışmıyorsa atlanır. Sınanan dosyalar testin içinde üretilir.
"""

from __future__ import annotations

import io
import json
from pathlib import Path

import pytest

from app.core import files
from app.extensions import db
from app.modules.cv import docx_export, extract, imports, pdf, service
from tests import factories

DATA = {
    "basics": {
        "name": "Çağrı Öztürk",
        "label": "Şantiye Şefi",
        "email": "cagri@example.com",
        "phone": "+90 555 123 45 67",
        "summary": "İzmir ve Muğla'da on iki yıl üstyapı şantiyesi yönettim.",
        "location": {"city": "İzmir"},
    },
    "work": [
        {
            "name": "Örnek Yapı A.Ş.",
            "position": "Şantiye Şefi",
            "startDate": "2018-06",
            "highlights": [
                "48 daireli projeyi 3 hafta erken teslim ettim",
                "İş güvenliği denetimlerini yürüttüm",
            ],
        }
    ],
    "education": [{"institution": "Ege Üniversitesi", "area": "İnşaat Mühendisliği", "endDate": "2012"}],
    "skills": [{"name": "Araçlar", "keywords": ["AutoCAD", "MS Project"]}],
}

#: Typst'te kod, içe aktarma, dosya okuma ve biçim anlamı taşıyan girdiler. Hepsi düz metin kalmalıdır.
HOSTILE = [
    '#read("/etc/passwd")',
    '#import "@preview/evil:1.0.0": *',
    '#include "../../../../etc/hosts"',
    "#sys.inputs",
    "#{ let x = 1; panic(x) }",
    "*kalın* _eğik_ `kod` $x^2$",
    "] #text(red)[sızdı",
    "\\u{41} <etiket> @atif // yorum /* blok */",
    '"; #panic("x"); "',
    "= Başlık\n- madde\n+ sıra",
]


def render(data: dict) -> bytes | None:
    try:
        return pdf.render_pdf_bytes(data)
    except Exception:
        return None


typst_ok = render({"basics": {"name": "Deneme"}}) is not None
needs_typst = pytest.mark.skipif(not typst_ok, reason="typst bu ortamda PDF üretemiyor")


def pdf_text(content: bytes) -> str:
    from pypdf import PdfReader

    return "\n".join(page.extract_text() or "" for page in PdfReader(io.BytesIO(content)).pages)


def squash(text: str) -> str:
    return "".join(text.split())


class TestPayload:
    def test_user_text_travels_only_as_json_data(self):
        data = {
            "basics": {"name": HOSTILE[0], "summary": HOSTILE[1]},
            "meta": {"accent": "navy", "font": "sans"},
        }
        payload = pdf.payload_for(data)
        encoded = json.dumps(payload, ensure_ascii=False)
        assert HOSTILE[0] in json.loads(encoded)["name"]
        # Şablon kaynakları sabittir; kullanıcı verisi hiçbir .typ dosyasına yazılmaz.
        for source in pdf.TYPST_DIR.glob("*.typ"):
            text = source.read_text(encoding="utf-8")
            assert "sys.inputs" in text or source.name != "_base.typ"
            assert "eval(" not in text
            assert "/etc/passwd" not in text

    def test_look_values_come_from_safe_lists(self):
        payload = pdf.payload_for(
            {"meta": {"accent": '"); #panic("x', "font": "../x", "template": "../../x"}}
        )
        encoded = json.dumps(payload)
        assert "panic" not in encoded
        assert "../" not in encoded

    def test_every_template_has_a_source_file(self):
        assert len(pdf.TEMPLATES) >= 4
        for spec in pdf.TEMPLATES.values():
            assert (pdf.TYPST_DIR / f"{spec.key}.typ").is_file()


@needs_typst
class TestRender:
    @pytest.mark.parametrize("template", sorted(pdf.TEMPLATES))
    def test_each_template_renders_a4_with_turkish_text(self, template):
        from pypdf import PdfReader

        content = pdf.render_pdf_bytes({**DATA, "meta": {"template": template, "accent": "teal"}})
        assert content.startswith(b"%PDF-")
        reader = PdfReader(io.BytesIO(content))
        box = reader.pages[0].mediabox
        assert (round(float(box.width)), round(float(box.height))) == (595, 842)
        text = squash(pdf_text(content))
        for expected in (
            "ÇağrıÖztürk",
            "ŞantiyeŞefi",
            "İzmir",
            "ÖrnekYapıA.Ş.",
            "EgeÜniversitesi",
            "AutoCAD",
        ):
            assert expected in text, (template, expected)

    @pytest.mark.parametrize("font", sorted(pdf.FONTS))
    def test_each_font_renders(self, font):
        content = pdf.render_pdf_bytes({**DATA, "meta": {"font": font}})
        assert "ÇağrıÖztürk" in squash(pdf_text(content))

    @pytest.mark.parametrize("template", sorted(pdf.TEMPLATES))
    def test_hostile_text_is_printed_literally(self, template):
        data = {
            "basics": {"name": HOSTILE[0], "label": HOSTILE[6], "summary": HOSTILE[1] + " " + HOSTILE[2]},
            "work": [
                {
                    "position": HOSTILE[3],
                    "name": HOSTILE[4],
                    "startDate": "2020-01",
                    "summary": HOSTILE[7],
                    "highlights": [HOSTILE[5], HOSTILE[8], HOSTILE[9]],
                }
            ],
            "skills": [{"name": "#panic(1)", "keywords": ['#read("/etc/hosts")', "$a$"]}],
            "custom": [
                {"id": "x1", "title": '#include "x.typ"', "items": [{"title": "#panic(2)", "summary": "*x*"}]}
            ],
            "meta": {"template": template},
        }
        content = pdf.render_pdf_bytes(data)  # kod çalışsaydı panic derlemeyi düşürürdü
        text = squash(pdf_text(content))
        assert squash('#read("/etc/passwd")') in text
        assert squash('#import "@preview/evil:1.0.0": *') in text
        assert "#sys.inputs" in text
        assert "*kalın*" in text
        assert "$x^2$" in text
        assert squash("] #text(red)[sızdı") in text
        assert "root:" not in text
        assert "localhost" not in text

    def test_hostile_link_is_not_a_link(self):
        content = pdf.render_pdf_bytes(
            {"basics": {"name": "A", "url": "javascript:alert(1)", "email": "a@example.com"}}
        )
        assert b"javascript:" not in content

    def test_empty_resume_renders(self):
        assert pdf.render_pdf_bytes({}).startswith(b"%PDF-")

    def test_long_resume_flows_to_more_pages(self):
        from pypdf import PdfReader

        work = [
            {"position": f"Görev {n}", "name": "Kurum", "highlights": ["Uzun bir madde metni " * 8] * 5}
            for n in range(14)
        ]
        reader = PdfReader(io.BytesIO(pdf.render_pdf_bytes({**DATA, "work": work})))
        assert len(reader.pages) >= 2

    def test_render_pdf_stores_file_and_replaces_old_one(self, user):
        resume = factories.make_resume(user, data=DATA)
        version = service.create_version(user.id, resume.id)
        path = service.render_pdf(user.id, version.id)
        assert path.is_file()
        assert path.read_bytes().startswith(b"%PDF-")
        first_name = version.pdf_file
        assert files.resolve(user.id, "resume_pdf", first_name) == path
        again = service.render_pdf(user.id, version.id)
        db.session.refresh(version)
        assert again.is_file()
        assert version.pdf_file != first_name
        assert not files.exists(user.id, "resume_pdf", first_name)

    def test_render_pdf_of_other_users_version_is_404(self, user, other_user):
        version = factories.make_resume_version(factories.make_resume(other_user))
        with pytest.raises(Exception) as caught:
            service.render_pdf(user.id, version.id)
        assert getattr(caught.value, "code", None) == 404
        db.session.refresh(version)
        assert not version.pdf_file

    def test_generated_pdf_is_parseable_by_our_own_importer(self, tmp_path):
        """Uçtan uca: ürettiğimiz PDF tek sütunlu, tablosuz okunur ve içe aktarıcı bölümleri bulur."""
        path = tmp_path / "cv.pdf"
        path.write_bytes(pdf.render_pdf_bytes({**DATA, "meta": {"template": "classic"}}))
        extraction = extract.extract(path)
        assert extraction.error == ""
        assert (extraction.file_type, extraction.pages) == ("pdf", 1)
        layout = extraction.layout
        assert (layout.columns, layout.tables, layout.images, layout.encrypted) == (1, 0, 0, False)
        assert "cagri@example.com" in extraction.text
        from app.modules.cv import parser

        result = parser.parse_resume_text(extraction.text)
        assert result.data["basics"]["email"] == "cagri@example.com"
        assert {"work", "education", "skills"} <= set(result.found_sections)
        assert result.data["work"][0]["startDate"] == "2018-06"


def typst_pdf(tmp_path: Path, source: str) -> Path | None:
    """Testte küçük bir PDF üretir (çok sütunlu ve tablolu düzenleri sınamak için)."""
    try:
        import typst

        src = tmp_path / "ornek.typ"
        src.write_text(source, encoding="utf-8")
        out = tmp_path / "ornek.pdf"
        out.write_bytes(typst.compile(str(src), format="pdf"))
        return out
    except Exception:
        return None


@needs_typst
class TestPdfLayoutDetection:
    def test_two_column_pdf_is_detected(self, tmp_path):
        body = "Deneyim ve beceri metni burada uzun uzun devam eder. " * 60
        path = typst_pdf(tmp_path, f'#set page(paper: "a4", columns: 2)\n#set text(lang: "tr")\n{body}')
        if path is None:
            pytest.skip("typst örnek PDF üretemedi")
        extraction = extract.extract(path)
        assert extraction.layout.columns == 2
        assert extraction.layout.tables == 0

    def test_table_and_header_are_detected(self, tmp_path):
        source = (
            '#set page(paper: "a4", header: [Ali Veli — ali\\@example.com])\n'
            "#table(columns: 2, [Beceri], [Düzey], [Excel], [İleri], [SAP], [Orta])\n"
            + "Gövde metni burada devam eder. "
            * 30
        )
        path = typst_pdf(tmp_path, source)
        if path is None:
            pytest.skip("typst örnek PDF üretemedi")
        extraction = extract.extract(path)
        assert extraction.layout.tables >= 1
        assert extraction.layout.contact_in_header_footer is True
        assert any("example.com" in line for line in extraction.layout.header_footer_text)


class TestDocx:
    def make_docx(self, tmp_path: Path) -> Path:
        from docx import Document

        document = Document()
        document.sections[0].header.is_linked_to_previous = False
        document.sections[0].header.paragraphs[0].text = "Zeynep Kaya — zeynep@example.com"
        document.add_paragraph("Zeynep Kaya")
        document.add_paragraph("Muhasebe Uzmanı")
        document.add_paragraph("DENEYİM")
        document.add_paragraph("Muhasebe Uzmanı — Örnek Lojistik A.Ş.")
        document.add_paragraph("Mart 2021 – Halen")
        document.add_paragraph("Aylık kapanış süresini 8 günden 5 güne indirdim", style="List Bullet")
        document.add_paragraph("EĞİTİM")
        document.add_paragraph("Dokuz Eylül Üniversitesi, İşletme")
        document.add_paragraph("2013 - 2017")
        table = document.add_table(rows=2, cols=2)
        table.cell(0, 0).text, table.cell(0, 1).text = "Beceri", "Düzey"
        table.cell(1, 0).text, table.cell(1, 1).text = "Bordro", "İleri"
        path = tmp_path / "cv.docx"
        document.save(str(path))
        return path

    def test_docx_text_and_layout(self, tmp_path):
        extraction = extract.extract(self.make_docx(tmp_path))
        assert extraction.error == ""
        assert extraction.file_type == "docx"
        assert "Aylık kapanış süresini 8 günden 5 güne indirdim" in extraction.text
        assert "Bordro | İleri" in extraction.text
        assert extraction.layout.tables == 1
        assert extraction.layout.contact_in_header_footer is True
        facts = extraction.facts()
        assert facts["type"] == "docx"
        assert facts["tables"] == 1
        assert facts["size"] > 0

    def test_docx_upload_is_processed_with_layout_warnings(self, user, tmp_path):
        from werkzeug.datastructures import FileStorage

        with self.make_docx(tmp_path).open("rb") as handle:
            record = imports.save_upload(user.id, FileStorage(stream=handle, filename="Özgeçmiş 2024.docx"))
        processed = imports.process_upload(user.id, record.id)
        assert imports.is_processed(processed)
        assert processed.parsed["file"]["tables"] == 1
        codes = {warning["code"] for warning in processed.parse_warnings}
        assert "tables" in codes
        assert "header_contact" in codes
        data = imports.parsed_data(processed)
        assert data["work"][0]["name"] == "Örnek Lojistik A.Ş."
        assert data["work"][0]["startDate"] == "2021-03"
        assert data["education"][0]["institution"] == "Dokuz Eylül Üniversitesi"

    def test_corrupt_files_report_an_error_instead_of_raising(self, tmp_path):
        for name in ("bozuk.pdf", "bozuk.docx"):
            path = tmp_path / name
            path.write_bytes(b"%PDF-1.4 bozuk" if name.endswith("pdf") else b"PK\x03\x04bozuk")
            extraction = extract.extract(path)
            assert extraction.text == ""
            assert extraction.error
        other = tmp_path / "cv.rtf"
        other.write_bytes(b"{\\rtf1}")
        assert extract.extract(other).error == "Bu dosya türü okunamıyor."

    def test_docx_export_is_plain_and_round_trips(self, tmp_path):
        from docx import Document

        content = docx_export.render_docx_bytes(pdf.document_for(DATA))
        path = tmp_path / "cikti.docx"
        path.write_bytes(content)
        document = Document(str(path))
        assert not document.tables
        texts = [paragraph.text for paragraph in document.paragraphs]
        assert "Çağrı Öztürk" in texts
        assert "Deneyim" in texts
        extraction = extract.extract(path)
        layout = extraction.layout
        assert (layout.tables, layout.images, layout.text_boxes, layout.columns) == (0, 0, 0, 1)
        assert "48 daireli projeyi 3 hafta erken teslim ettim" in extraction.text

    def test_docx_export_keeps_hostile_text_as_text(self):
        from docx import Document

        data = {"basics": {"name": '<w:p>enjeksiyon</w:p> & "tırnak"'}, "work": [{"position": "]]><x/>"}]}
        document = Document(io.BytesIO(docx_export.render_docx_bytes(pdf.document_for(data))))
        texts = [paragraph.text for paragraph in document.paragraphs]
        assert '<w:p>enjeksiyon</w:p> & "tırnak"' in texts


class TestGrounding:
    def test_llm_output_not_in_source_is_dropped(self):
        source = "Zeynep Kaya\nMuhasebe Uzmanı — Örnek Lojistik A.Ş.\nBordro süreçlerini yürüttüm"
        data = {
            "basics": {"name": "Zeynep Kaya", "label": "Genel Müdür"},
            "work": [
                {
                    "position": "Muhasebe Uzmanı",
                    "name": "Örnek Lojistik A.Ş.",
                    "highlights": ["Bordro süreçlerini yürüttüm", "Halka arzı yönettim"],
                },
                {"position": "CEO", "name": "Uydurma Holding"},
            ],
        }
        grounded, dropped = imports.ground_to_source(data, source)
        assert grounded["basics"] == {"name": "Zeynep Kaya"} or grounded["basics"].get("label", "") == ""
        assert [item["name"] for item in grounded["work"]] == ["Örnek Lojistik A.Ş."]
        assert grounded["work"][0]["highlights"] == ["Bordro süreçlerini yürüttüm"]
        assert dropped >= 3

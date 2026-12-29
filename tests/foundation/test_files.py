"""Kullanıcı dosyaları (`core.files`): beyaz liste, içerik denetimi, yol kaçışı."""

from __future__ import annotations

import io
from pathlib import Path

import pytest
from werkzeug.datastructures import FileStorage

from app.core import files

PDF = b"%PDF-1.7\n%test\n1 0 obj\n<<>>\nendobj\n"
DOCX = b"PK\x03\x04" + b"\x00" * 64


def _upload(data: bytes, filename: str) -> FileStorage:
    return FileStorage(stream=io.BytesIO(data), filename=filename)


class TestSave:
    def test_upload_is_stored_under_user_area_with_random_name(self, app, user):
        stored = files.save_upload(user.id, "attachments", _upload(PDF, "Özgeçmiş Ayşe.pdf"))
        data_dir = Path(app.config["DATA_DIR"])
        assert stored.path == data_dir / "users" / str(user.id) / "attachments" / stored.stored_name
        assert stored.path.read_bytes() == PDF
        assert len(stored.stored_name) == 36
        assert stored.stored_name.endswith(".pdf")
        assert "zge" not in stored.stored_name
        assert stored.size == len(PDF)
        assert stored.mime == "application/pdf"
        assert stored.filename.endswith(".pdf")
        assert "/" not in stored.filename

    def test_same_filename_never_overwrites(self, user):
        first = files.save_upload(user.id, "attachments", _upload(PDF, "cv.pdf"))
        second = files.save_upload(user.id, "attachments", _upload(PDF + b"2", "cv.pdf"))
        assert first.stored_name != second.stored_name
        assert first.path.read_bytes() == PDF

    def test_save_bytes(self, user):
        stored = files.save_bytes(user.id, "resume_pdf", PDF, "cv-v1.pdf")
        assert files.read_bytes(user.id, "resume_pdf", stored.stored_name) == PDF

    @pytest.mark.parametrize(
        "filename", ["zararli.exe", "betik.html", "arsiv.pdf.sh", "uzantisiz", ".pdf.php"]
    )
    def test_extension_whitelist(self, user, filename):
        with pytest.raises(files.FileError) as info:
            files.save_upload(user.id, "attachments", _upload(PDF, filename))
        assert info.value.code == "file_type"

    def test_area_specific_whitelist(self, user):
        with pytest.raises(files.FileError):
            files.save_upload(user.id, "resume_pdf", _upload(DOCX, "cv.docx"))
        assert files.save_upload(user.id, "resume_uploads", _upload(DOCX, "cv.docx")).stored_name.endswith(
            ".docx"
        )

    def test_content_must_match_extension(self, user):
        with pytest.raises(files.FileError) as info:
            files.save_upload(user.id, "attachments", _upload(b"MZ\x90\x00 bu bir exe", "masum.pdf"))
        assert info.value.code == "file_content_mismatch"
        with pytest.raises(files.FileError):
            files.save_upload(user.id, "imports", _upload(b"ad;soyad\x00\x01", "liste.csv"))

    def test_empty_and_missing_uploads(self, user):
        with pytest.raises(files.FileError) as info:
            files.save_upload(user.id, "attachments", _upload(b"", "bos.pdf"))
        assert info.value.code == "file_empty"
        with pytest.raises(files.FileError) as info:
            files.save_upload(user.id, "attachments", _upload(PDF, ""))
        assert info.value.code == "file_missing"

    def test_size_limit_removes_partial_file(self, app, user):
        with pytest.raises(files.FileError) as info:
            files.save_upload(user.id, "attachments", _upload(PDF + b"x" * 5000, "buyuk.pdf"), max_bytes=1000)
        assert info.value.code == "file_too_large"
        assert info.value.status_code == 413
        assert list(files.user_dir(user.id, "attachments").glob("*")) == []

    def test_unknown_area_is_a_programming_error(self, user):
        with pytest.raises(ValueError):
            files.save_bytes(user.id, "olmayan_alan", PDF, "x.pdf")

    def test_register_area(self, user):
        files.register_area("test_alani", {"txt", ".MD"}, max_bytes=10)
        assert files.areas()["test_alani"].extensions == {".txt", ".md"}
        assert files.save_bytes(user.id, "test_alani", b"merhaba", "not.txt").size == 7
        with pytest.raises(ValueError):
            files.register_area("Geçersiz Ad", {".txt"})
        with pytest.raises(ValueError):
            files.register_area("baska", {".exe"})


class TestUnwritableStorage:
    @pytest.mark.parametrize("method", ["mkdir", "open"])
    def test_permission_error_becomes_clear_message(self, app, monkeypatch, caplog, method):
        def denied(self, *args, **kwargs):
            raise PermissionError(13, "Permission denied", str(self))

        monkeypatch.setattr(Path, method, denied)
        with pytest.raises(files.FileError) as caught:
            files.save_bytes(1, "exports", b"{}", "veri.json")

        assert caught.value.code == "storage_not_writable"
        assert "yazma izni yok" in caught.value.message
        assert str(app.config["DATA_DIR"]) not in caught.value.message
        assert str(app.config["DATA_DIR"]) in caplog.text


class TestResolve:
    def test_resolve_and_exists(self, user):
        stored = files.save_bytes(user.id, "attachments", PDF, "cv.pdf")
        assert files.resolve(user.id, "attachments", stored.stored_name) == stored.path.resolve()
        assert files.exists(user.id, "attachments", stored.stored_name)
        assert not files.exists(user.id, "attachments", None)

    def test_other_user_cannot_resolve(self, user, other_user):
        stored = files.save_bytes(user.id, "attachments", PDF, "cv.pdf")
        with pytest.raises(files.FileError) as info:
            files.resolve(other_user.id, "attachments", stored.stored_name)
        assert info.value.status_code == 404
        assert not files.exists(other_user.id, "attachments", stored.stored_name)

    def test_other_area_cannot_resolve(self, user):
        stored = files.save_bytes(user.id, "attachments", PDF, "cv.pdf")
        with pytest.raises(files.FileError):
            files.resolve(user.id, "resume_pdf", stored.stored_name)

    @pytest.mark.parametrize(
        "name",
        [
            "../../../app.db",
            "..",
            "../1/attachments/x.pdf",
            "/etc/passwd",
            "..%2F..%2Fapp.db",
            "a/b.pdf",
            "\\..\\app.db",
            "cv.pdf",
            "0123456789abcdef0123456789abcdef.pdf\x00.txt",
            "0123456789ABCDEF0123456789ABCDEF.pdf",
            "",
        ],
    )
    def test_path_escape_attempts_are_404(self, app, user, other_user, name):
        victim = files.save_bytes(other_user.id, "attachments", PDF, "gizli.pdf")
        with pytest.raises(files.FileError) as info:
            files.resolve(user.id, "attachments", name)
        assert info.value.status_code == 404
        assert not files.exists(user.id, "attachments", name)
        assert files.delete(user.id, "attachments", name) is False
        assert victim.path.exists()
        assert (Path(app.config["DATA_DIR"]) / "app.db").exists()

    def test_symlink_out_of_user_dir_is_rejected(self, app, user, tmp_path):
        outside = tmp_path / "disarida.pdf"
        outside.write_bytes(PDF)
        area_dir = files.user_dir(user.id, "attachments", create=True)
        link = area_dir / ("a" * 32 + ".pdf")
        link.symlink_to(outside)
        with pytest.raises(files.FileError):
            files.resolve(user.id, "attachments", link.name)


class TestDelete:
    def test_delete(self, user):
        stored = files.save_bytes(user.id, "attachments", PDF, "cv.pdf")
        assert files.delete(user.id, "attachments", stored.stored_name) is True
        assert not stored.path.exists()
        assert files.delete(user.id, "attachments", stored.stored_name) is False

    def test_delete_user_files_only_touches_that_user(self, app, user, other_user):
        mine = files.save_bytes(user.id, "attachments", PDF, "cv.pdf")
        theirs = files.save_bytes(other_user.id, "attachments", PDF, "cv.pdf")
        files.delete_user_files(user.id)
        assert not mine.path.exists()
        assert theirs.path.exists()
        assert (Path(app.config["DATA_DIR"]) / "users").is_dir()

    def test_safe_filename_and_mime(self):
        assert files.safe_filename("../../etc/passwd") == "passwd"
        assert files.safe_filename("") == "dosya"
        assert (
            files.mime_for("rapor.XLSX")
            == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        )
        assert files.mime_for("bilinmeyen.xyz") == "application/octet-stream"

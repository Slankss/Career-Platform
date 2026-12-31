"""Akış 7: hesabın verisini dışa aktarma ve hesabı silme.

Kullanıcıya her sahipli tabloda en az bir kayıt ve diskte dosyalar oluşturulur. Dışa aktarım hepsini
içermeli, sır ve başkasının verisini içermemeli; silme sonrası veritabanında ve diskte kullanıcıya ait
hiçbir iz kalmamalı, diğer kullanıcının verisi olduğu gibi durmalıdır.
"""

from __future__ import annotations

import io
import json
import zipfile
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import func, select, text

from app.core import credentials, files
from app.core.enums import ApplicationStage, MessageStatus
from app.core.timeutil import utcnow
from app.extensions import db
from app.models.job import PageWatch, PageWatchItem
from app.models.system import LLMCall, TaskRun
from app.models.user import User
from app.modules.applications import service as applications_service
from app.modules.cv import service as cv_service
from tests import factories

MARKER = "AYSE-OZEL-ISARET-9X"
OTHER_MARKER = "MEHMET-OZEL-ISARET-4K"
MAIL_PASSWORD = "posta-parolasi-cok-gizli"
API_KEY = "sk-sahte-anahtar-cok-gizli"
OWNER_COLUMNS = ("user_id", "owner_user_id")
#: Kullanıcıya ait olmayan (ortak ya da sistem) tablolar.
GLOBAL_TABLES = {"users", "login_attempts", "system_settings", "job_source_states", "ats_boards", "invites"}
LINK_TABLES = {"company_tags", "template_attachments"}


def _populate(user: User, marker: str) -> dict[str, Any]:
    """Her sahipli tabloda en az bir kayıt ve diskte dosyalar."""
    factories.make_career_profile(user, target_titles=[f"{marker} unvan"])
    factories.enable_fake_llm(user, api_key=API_KEY)
    credentials.set_credential(user.id, "zeruh", {"api_key": API_KEY})
    factories.make_notification(user, title=f"{marker} bildirim")
    factories.make_task_run(user, title=f"{marker} iş")

    company = factories.make_company(user, f"{marker} Şirket", notes=f"{marker} not")
    tag = factories.make_tag(user, f"{marker}-etiket")
    company.tags.append(tag)
    contact = factories.make_contact(company, f"ik-{marker.lower()}@sirket.example")
    factories.make_company_note(company, title=f"{marker} şirket notu")

    account = factories.make_mail_account(
        user, password=MAIL_PASSWORD, email=f"{marker.lower()}@posta.example"
    )
    template = factories.make_mail_template(user, name=f"{marker} şablon")
    stored = files.save_bytes(user.id, "attachments", b"%PDF-1.4 ek", "ozgecmis.pdf")
    attachment = factories.make_attachment(user, stored_name=stored.stored_name, filename=f"{marker}.pdf")
    template.attachments.append(attachment)
    campaign = factories.make_campaign(user, mail_account_id=account.id, template_id=template.id)
    factories.make_outreach_message(
        user,
        contact.email,
        campaign_id=campaign.id,
        company_id=company.id,
        contact_id=contact.id,
        status=MessageStatus.SENT,
        sent_at=utcnow(),
        body=f"{marker} ileti",
    )
    factories.make_suppression(user, f"istemeyen-{marker.lower()}@example.com")

    private_job = factories.make_job(user, f"{marker} özel ilan")
    shared_job = factories.make_job(None, "Ortak Katalog İlanı")
    factories.make_saved_job(user, shared_job, note=f"{marker} ilan notu")
    factories.make_saved_search(user, name=f"{marker} arama")
    watch = PageWatch(
        user_id=user.id, name=f"{marker} takip", url=f"https://kariyer.example/{marker.lower()}"
    )
    db.session.add(watch)
    db.session.flush()
    db.session.add(PageWatchItem(user_id=user.id, watch_id=watch.id, key="k1", title=f"{marker} sayfa ilanı"))
    db.session.commit()
    factories.make_skill_trend_snapshot(user, skill=f"{marker} beceri", count=1, sample_size=1)

    resume = factories.make_resume(user, name=f"{marker} CV")
    version = cv_service.create_version(user.id, resume.id, "v1")
    cv_service.render_pdf(user.id, version.id)
    upload_file = files.save_bytes(user.id, "resume_uploads", f"{marker} özgeçmiş".encode(), "cv.txt")
    upload = factories.make_resume_upload(user, stored_name=upload_file.stored_name, text=f"{marker} metin")
    factories.make_ats_report(user, resume_id=resume.id, job_text=f"{marker} ilan metni")
    letter = factories.make_cover_letter(user, body=f"{marker} ön yazı")

    application = applications_service.create_application(
        user.id,
        title=f"{marker} başvuru",
        company_id=company.id,
        job_id=private_job.id,
        resume_version_id=version.id,
        cover_letter_id=letter.id,
        stage=ApplicationStage.APPLIED,
        notes=f"{marker} başvuru notu",
    )
    interview = applications_service.schedule_interview(
        user.id, application.id, scheduled_at=utcnow() + timedelta(days=2), notes=f"{marker} mülakat"
    )
    factories.make_reminder(user, title=f"{marker} hatırlatma", application_id=application.id)
    question_set = factories.make_question_set(user, title=f"{marker} set", application_id=application.id)
    factories.make_question(question_set, f"{marker} soru?")
    factories.make_star_story(user, title=f"{marker} hikâye")
    db.session.add(
        LLMCall(
            user_id=user.id, feature="cover_letter", provider="fake", response_text=f"{marker} LLM yanıtı"
        )
    )
    db.session.commit()
    return {
        "company": company,
        "template": template,
        "application": application,
        "interview": interview,
        "upload": upload,
        "version": version,
    }


def _owned_counts(user_id: int) -> dict[str, int]:
    counts: dict[str, int] = {}
    for table in db.metadata.sorted_tables:
        column = next((table.c[name] for name in OWNER_COLUMNS if name in table.c), None)
        if column is not None:
            counts[table.name] = int(
                db.session.scalar(select(func.count()).select_from(table).where(column == user_id)) or 0
            )
    return counts


def _rows_mentioning(*needles: str) -> dict[str, int]:
    """Herhangi bir sütununda verilen metinlerden biri geçen satırlar: tablo -> satır sayısı."""
    lowered = [needle.lower() for needle in needles]
    found: dict[str, int] = {}
    for table in db.metadata.sorted_tables:
        for row in db.session.execute(select(table)):
            blob = " ".join(
                json.dumps(value, ensure_ascii=False, default=str) for value in row._mapping.values()
            ).lower()
            if any(needle in blob for needle in lowered):
                found[table.name] = found.get(table.name, 0) + 1
    return found


def _user_references(user_id: int) -> dict[str, int]:
    """`users.id`e bağlı herhangi bir sütunda bu kimliği taşıyan satırlar."""
    found: dict[str, int] = {}
    for table in db.metadata.sorted_tables:
        for column in table.c:
            if any(key.column.table.name == "users" for key in column.foreign_keys):
                count = db.session.scalar(select(func.count()).select_from(table).where(column == user_id))
                if count:
                    found[f"{table.name}.{column.name}"] = int(count)
    return found


@pytest.fixture
def world(app, user, other_user):
    mine = _populate(user, MARKER)
    theirs = _populate(other_user, OTHER_MARKER)
    return mine, theirs


def test_populate_touches_every_owned_table(world, user):
    """Bu dosyadaki diğer testlerin iddiası buna dayanır: yeni bir sahipli tablo eklenirse burada görünür."""
    counts = _owned_counts(user.id)
    known = set(counts) | GLOBAL_TABLES | LINK_TABLES
    assert {table.name for table in db.metadata.sorted_tables} - known == set()
    assert {name for name, count in counts.items() if count == 0} == {"audit_logs"}
    assert files.user_dir(user.id).is_dir()


def test_export_contains_everything_of_mine_and_nothing_else(client, user, other_user, login, world):
    counts = _owned_counts(user.id)
    login(client, user)
    assert client.get("/settings/data").status_code == 200
    started = client.post("/settings/data/export")
    assert started.status_code == 302
    run = db.session.query(TaskRun).filter_by(user_id=user.id, kind="settings.export").one()
    assert (run.status, run.error) == ("done", None)
    download = client.get(f"/settings/data/exports/{run.id}")
    assert download.status_code == 200
    assert download.mimetype == "application/zip"
    archive = zipfile.ZipFile(io.BytesIO(download.data))
    names = set(archive.namelist())

    account = json.loads(archive.read("hesap.json"))
    assert account["email"] == "ayse@example.com"

    # Her sahipli tablo arşivde, satır sayıları veritabanıyla aynı.
    exported = {}
    for table_name in counts:
        member = f"veri/{table_name}.json"
        assert member in names, member
        exported[table_name] = len(json.loads(archive.read(member)))
    expected = _owned_counts(user.id)
    # Arşiv, işin kendisi bitmeden yazılır; iş satırı da sayıya dahildir.
    assert exported == expected
    assert exported["companies"] == 1
    assert exported["questions"] == 1
    assert exported["application_events"] >= 2
    for link_table in LINK_TABLES:
        assert len(json.loads(archive.read(f"veri/{link_table}.json"))) == 1, link_table

    # İçerik: benim işaretim var; başkasının verisi ve sırlar yok.
    blob = b"\n".join(archive.read(name) for name in names)
    text_blob = blob.decode("utf-8", errors="ignore")
    assert f"{MARKER} başvuru notu" in text_blob
    assert f"{MARKER} ön yazı" in text_blob
    assert f"{MARKER} unvan" in text_blob  # kariyer profili (tercihler)
    assert OTHER_MARKER not in text_blob
    assert "mehmet@example.com" not in text_blob
    for secret in (MAIL_PASSWORD, API_KEY, user.password_hash, user.session_nonce or "yok-yok"):
        assert secret not in text_blob
    for forbidden_key in (
        '"password_hash"',
        '"password_enc"',
        '"payload_enc"',
        '"ics_token"',
        '"session_nonce"',
    ):
        assert forbidden_key not in text_blob, forbidden_key

    # Dosyalar: PDF, ek ve yüklenen CV arşivdedir; başkasınınki değildir.
    file_members = {name for name in names if name.startswith("dosyalar/")}
    assert {name.split("/")[1] for name in file_members} >= {
        "attachments",
        "resume_pdf",
        "resume_uploads",
        "snapshots",
    }
    mine, theirs = world
    assert f"dosyalar/resume_pdf/{mine['version'].pdf_file}" in names
    assert f"dosyalar/resume_pdf/{theirs['version'].pdf_file}" not in names
    assert archive.read(f"dosyalar/resume_pdf/{mine['version'].pdf_file}").startswith(b"%PDF")

    # Başkası bu arşivi indiremez.
    login(client, other_user)
    assert client.get(f"/settings/data/exports/{run.id}").status_code == 404
    assert client.post(f"/settings/data/exports/{run.id}/delete").status_code == 404


def test_delete_account_leaves_no_rows_and_no_files(client, user, other_user, admin_user, login, world):
    mine, _theirs = world
    # Kullanıcı davetle gelmişti; bir kaydını yayınlamış, diğer kullanıcı onu kopyalamıştı.
    factories.make_invite(admin_user, email=user.email, used_by_id=user.id, used_at=utcnow())
    shared = factories.make_mail_template(user, name="Paylaşılan şablon", body="Herkese açık metin.")
    login(client, user)
    assert client.post(f"/community/mail_template/{shared.id}/publish").status_code == 302
    login(client, other_user)
    assert client.post(f"/community/mail_template/{shared.id}/clone").status_code == 302
    other_before = _owned_counts(other_user.id)
    user_id, user_dir = user.id, files.user_dir(user.id)
    company_id = mine["company"].id
    assert any(user_dir.rglob("*.pdf"))

    login(client, user)
    client.post("/settings/data/export")
    # Yanlış parola ya da onay metniyle hiçbir şey silinmez.
    wrong = client.post(
        "/settings/data/delete-account",
        data={"password": "yanlis-parola", "confirmation": "ayse@example.com"},
    )
    assert wrong.status_code in (400, 403)
    mismatch = client.post(
        "/settings/data/delete-account",
        data={"password": factories.DEFAULT_PASSWORD, "confirmation": "baskasi@example.com"},
    )
    assert mismatch.status_code == 400
    assert db.session.get(User, user_id) is not None
    assert _owned_counts(user_id)["companies"] == 1

    deleted = client.post(
        "/settings/data/delete-account",
        data={"password": factories.DEFAULT_PASSWORD, "confirmation": "ayse@example.com"},
    )
    assert deleted.status_code == 302, deleted.get_data(as_text=True)[:800]
    assert "/auth/login" in deleted.headers["Location"]
    db.session.expire_all()

    assert db.session.get(User, user_id) is None
    assert {name: count for name, count in _owned_counts(user_id).items() if count} == {}
    assert _user_references(user_id) == {}
    assert db.session.execute(text("PRAGMA foreign_key_check")).all() == []
    for link_table in LINK_TABLES:
        table = db.metadata.tables[link_table]
        # Diğer kullanıcının bağlantı satırı durur, silinenin gider.
        assert db.session.scalar(select(func.count()).select_from(table)) == 1, link_table
    assert not user_dir.exists()

    # Oturum kapanmıştır; eski çerezle hiçbir sayfa açılmaz.
    assert client.get("/", follow_redirects=False).status_code == 302
    assert client.get(f"/companies/{company_id}").status_code in (302, 404)

    # Diğer kullanıcının verisi ve aldığı kopya yerinde.
    assert _owned_counts(other_user.id) == other_before
    assert files.user_dir(other_user.id).is_dir()
    login(client, other_user)
    assert "Paylaşılan şablon" in client.get("/outreach/templates").get_data(as_text=True)
    assert client.get("/community/").status_code == 200
    assert client.get("/").status_code == 200

    # Silinen hesaba ait hiçbir metin hiçbir tabloda kalmaz.
    assert _rows_mentioning(MARKER) == {}


def test_delete_account_leaves_no_trace_of_the_email_address(client, user, admin_user, login):
    factories.make_invite(admin_user, email=user.email, used_by_id=user.id, used_at=utcnow())
    login(client, user)
    deleted = client.post(
        "/settings/data/delete-account",
        data={"password": factories.DEFAULT_PASSWORD, "confirmation": "ayse@example.com"},
    )
    assert deleted.status_code == 302
    db.session.expire_all()
    assert _rows_mentioning("ayse@example.com") == {}


def test_delete_account_after_email_change_removes_old_login_attempts(client, user):
    # Gerçek giriş: deneme satırı eski adresle yazılır.
    logged = client.post(
        "/auth/login", data={"email": "ayse@example.com", "password": factories.DEFAULT_PASSWORD}
    )
    assert logged.status_code == 302
    changed = client.post(
        "/settings/email", data={"new_email": "ayse.yeni@example.com", "password": factories.DEFAULT_PASSWORD}
    )
    assert changed.status_code == 302, changed.get_data(as_text=True)[:600]
    deleted = client.post(
        "/settings/data/delete-account",
        data={"password": factories.DEFAULT_PASSWORD, "confirmation": "ayse.yeni@example.com"},
    )
    assert deleted.status_code == 302
    db.session.expire_all()
    assert _rows_mentioning("ayse@example.com", "ayse.yeni@example.com") == {}

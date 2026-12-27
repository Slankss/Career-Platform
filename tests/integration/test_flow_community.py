"""Akış 5: yayınlanabilir her türü A kullanıcısı yayınlar -> B toplulukta görür -> kopyalar ->
B'nin kopyası özeldir ve sahibine özel alanlardan arınmıştır; yayından kaldırınca kaynak gizlenir.

Yayınla / kaldır / kopyala adımları topluluk uçlarından geçer; kayıtlar her modülün kendi modelidir.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import pytest

from app.core.enums import MessageStatus, SavedJobState
from app.core.timeutil import utcnow
from app.extensions import db
from app.models import (
    Company,
    CompanyNote,
    Contact,
    CoverLetter,
    JobPosting,
    MailTemplate,
    OutreachMessage,
    Question,
    QuestionSet,
    SavedJob,
    SavedSearch,
)
from app.models.user import AuditLog
from app.modules.community.registry import kinds
from tests import factories

#: Sahibine özel her alana yazılan işaret; B'nin gördüğü hiçbir sayfada ve kopyasında bulunmamalı.
SECRET = "GIZLI-ISARET-7Q"

ALL_KINDS = (
    "company",
    "company_note",
    "mail_template",
    "job",
    "saved_search",
    "question_set",
    "cover_letter",
)


@dataclass
class Case:
    record: Any
    #: Toplulukta görünmesi beklenen, paylaşılması güvenli metin.
    public_text: str
    check_copy: Callable[[Any, Any], None]


def _company(owner, other) -> Case:
    company = factories.make_company(
        owner,
        "Çınar Lojistik",
        domain="cinarlojistik.example",
        city="İzmir",
        description="Soğuk zincir taşımacılığı yapan bir lojistik şirketi.",
        notes=f"{SECRET} mülakatta maaş konuşuldu",
        priority=5,
    )
    tag = factories.make_tag(owner, f"{SECRET}-etiket")
    company.tags.append(tag)
    contact = factories.make_contact(company, "ik@cinarlojistik.example", name="İnsan Kaynakları")
    factories.make_contact(company, "kapali@cinarlojistik.example", is_enabled=False)
    factories.make_company_note(company, title=f"{SECRET} özel not", body=f"{SECRET} gövde")
    factories.make_outreach_message(
        owner,
        contact.email,
        company_id=company.id,
        contact_id=contact.id,
        status=MessageStatus.SENT,
        sent_at=utcnow(),
        replied_at=utcnow(),
        reply_subject=f"{SECRET} yanıt",
        subject=f"{SECRET} konu",
    )
    db.session.commit()

    def check(copy: Company, _source: Company) -> None:
        assert (copy.name, copy.domain, copy.city) == ("Çınar Lojistik", "cinarlojistik.example", "İzmir")
        assert copy.description == "Soğuk zincir taşımacılığı yapan bir lojistik şirketi."
        assert not copy.notes
        assert copy.priority in (0, None)
        assert list(copy.tags) == []
        emails = [row.email for row in db.session.query(Contact).filter_by(company_id=copy.id)]
        assert "ik@cinarlojistik.example" in emails
        assert db.session.query(CompanyNote).filter_by(company_id=copy.id).count() == 0
        assert db.session.query(OutreachMessage).filter_by(user_id=other.id).count() == 0

    return Case(company, "Soğuk zincir", check)


def _company_note(owner, other) -> Case:
    company = factories.make_company(
        owner, "Işık Muhasebe", domain="isikmuhasebe.example", notes=f"{SECRET} şirket notu"
    )
    factories.make_company_note(company, title=f"{SECRET} yayınlanmayan not")
    note = factories.make_company_note(
        company, title="Mülakat süreci", body="İki aşamalı görüşme; ikinci aşamada vaka çalışması var."
    )

    def check(copy: CompanyNote, _source: CompanyNote) -> None:
        assert (copy.title, copy.body) == (
            "Mülakat süreci",
            "İki aşamalı görüşme; ikinci aşamada vaka çalışması var.",
        )
        mine = db.session.get(Company, copy.company_id)
        assert (mine.user_id, mine.name) == (other.id, "Işık Muhasebe")
        assert not mine.notes
        assert db.session.query(CompanyNote).filter_by(user_id=other.id).count() == 1

    return Case(note, "vaka çalışması", check)


def _mail_template(owner, other) -> Case:
    template = factories.make_mail_template(
        owner,
        name="Kısa tanışma",
        subject="{{sirket}} ekibine merhaba",
        body="Merhaba, kısaca tanışmak isterim.",
        is_default=True,
    )
    attachment = factories.make_attachment(owner, filename=f"{SECRET}-ozgecmis.pdf")
    template.attachments.append(attachment)
    db.session.commit()

    def check(copy: MailTemplate, _source: MailTemplate) -> None:
        assert (copy.name, copy.subject, copy.body) == (
            "Kısa tanışma",
            "{{sirket}} ekibine merhaba",
            "Merhaba, kısaca tanışmak isterim.",
        )
        assert copy.is_default is False
        assert list(copy.attachments) == []

    return Case(template, "kısaca tanışmak", check)


def _job(owner, other) -> Case:
    job = factories.make_job(
        owner,
        "Depo Sorumlusu",
        company_name="Güneş Dağıtım",
        description_text="Depo yönetimi ve sevkiyat planlama deneyimi aranıyor.",
        raw={"not": SECRET},
    )
    factories.make_saved_job(owner, job, state=SavedJobState.APPLIED, note=f"{SECRET} ilan notu")

    def check(copy: JobPosting, _source: JobPosting) -> None:
        assert (copy.owner_user_id, copy.title, copy.company_name) == (
            other.id,
            "Depo Sorumlusu",
            "Güneş Dağıtım",
        )
        assert copy.description_text == "Depo yönetimi ve sevkiyat planlama deneyimi aranıyor."
        assert not copy.raw
        assert db.session.query(SavedJob).filter_by(user_id=other.id, job_id=copy.id).count() == 0

    return Case(job, "sevkiyat planlama", check)


def _saved_search(owner, other) -> Case:
    search = factories.make_saved_search(
        owner,
        name="İzmir depo ilanları",
        query="depo konum:izmir",
        filters={"workplace": "onsite"},
        notify=True,
    )

    def check(copy: SavedSearch, _source: SavedSearch) -> None:
        assert (copy.name, copy.query) == ("İzmir depo ilanları", "depo konum:izmir")
        assert dict(copy.filters) == {"workplace": "onsite"}
        assert copy.notify is False

    return Case(search, "depo konum:izmir", check)


def _question_set(owner, other) -> Case:
    application = factories.make_application(owner, f"{SECRET} başvuru")
    company = factories.make_company(owner, f"{SECRET} A.Ş.")
    story = factories.make_star_story(owner, title=f"{SECRET} hikâye")
    question_set = factories.make_question_set(
        owner,
        title="Muhasebe mülakatı soruları",
        description="Ön muhasebe görüşmelerinde sık sorulanlar.",
        application_id=application.id,
        company_id=company.id,
        checklist=[{"id": "x", "group": "önce", "text": f"{SECRET} liste", "done": True}],
        research={"about": f"{SECRET} araştırma"},
    )
    factories.make_question(
        question_set,
        "KDV iadesi sürecini anlatır mısınız?",
        category="technical",
        hint="Adımları sırayla anlatın.",
        answer_notes=f"{SECRET} yanıt notu",
        story_id=story.id,
        box=4,
        review_count=7,
        last_grade="good",
        position=1,
    )

    def check(copy: QuestionSet, _source: QuestionSet) -> None:
        assert (copy.title, copy.description) == (
            "Muhasebe mülakatı soruları",
            "Ön muhasebe görüşmelerinde sık sorulanlar.",
        )
        assert (copy.application_id, copy.company_id, copy.job_id) == (None, None, None)
        assert SECRET not in str(copy.checklist)
        assert not copy.research
        (question,) = db.session.query(Question).filter_by(set_id=copy.id)
        assert (question.user_id, question.text) == (other.id, "KDV iadesi sürecini anlatır mısınız?")
        assert question.hint == "Adımları sırayla anlatın."
        assert not question.answer_notes
        assert question.story_id is None
        assert (question.box, question.review_count or 0, question.last_grade) == (1, 0, None)

    return Case(question_set, "Muhasebe mülakatı soruları", check)


def _cover_letter(owner, other) -> Case:
    application = factories.make_application(owner, f"{SECRET} başvuru")
    job = factories.make_job(owner, f"{SECRET} ilan")
    company = factories.make_company(owner, f"{SECRET} Holding")
    letter = factories.make_cover_letter(
        owner,
        title="Genel başvuru ön yazısı",
        body="Sayın yetkili,\n\nEkibinize katkı sağlamak isterim.\n\nSaygılarımla",
        application_id=application.id,
        job_id=job.id,
        company_id=company.id,
        history=[{"body": f"{SECRET} eski sürüm", "source": "manual", "at": "2026-01-01T00:00:00"}],
        proposal={"body": f"{SECRET} öneri"},
    )

    def check(copy: CoverLetter, _source: CoverLetter) -> None:
        assert copy.body == "Sayın yetkili,\n\nEkibinize katkı sağlamak isterim.\n\nSaygılarımla"
        assert (copy.application_id, copy.job_id, copy.company_id) == (None, None, None)
        assert not copy.history
        assert not copy.proposal

    return Case(letter, "Ekibinize katkı", check)


BUILDERS: dict[str, Callable[[Any, Any], Case]] = {
    "company": _company,
    "company_note": _company_note,
    "mail_template": _mail_template,
    "job": _job,
    "saved_search": _saved_search,
    "question_set": _question_set,
    "cover_letter": _cover_letter,
}


def _owner_of(record: Any) -> int:
    return record.user_id if hasattr(record, "user_id") else record.owner_user_id


def _columns(record: Any) -> str:
    return " ".join(str(getattr(record, column.key)) for column in record.__table__.columns)


def test_every_registered_kind_is_covered(app):
    assert {entry.kind for entry in kinds()} == set(ALL_KINDS)


@pytest.mark.parametrize("kind", ALL_KINDS)
def test_publish_browse_clone_unpublish(client, user, other_user, login, kind):
    case = BUILDERS[kind](user, other_user)
    record, model = case.record, type(case.record)
    title = next(entry for entry in kinds() if entry.kind == kind).title_of(record)

    # --- Yayınlanmadan önce B göremez, kopyalayamaz, yayınlayamaz -------------------------------------
    login(client, other_user)
    assert client.get(f"/community/{kind}/{record.id}").status_code == 404
    assert client.post(f"/community/{kind}/{record.id}/clone").status_code == 404
    assert client.post(f"/community/{kind}/{record.id}/publish").status_code == 404
    assert title not in client.get(f"/community/?kind={kind}").get_data(as_text=True)
    db.session.expire_all()
    assert str(record.visibility) == "private"

    # --- A yayınlar ------------------------------------------------------------------------------------
    login(client, user)
    assert client.get(f"/community/{kind}/{record.id}/publish").status_code == 405
    published = client.post(f"/community/{kind}/{record.id}/publish")
    assert published.status_code == 302
    db.session.expire_all()
    assert str(record.visibility) == "published"
    assert record.published_at is not None
    assert title in client.get(f"/community/mine?kind={kind}").get_data(as_text=True)
    assert client.post(f"/community/{kind}/{record.id}/clone").status_code == 400  # kendi kaydı

    # --- B toplulukta görür ------------------------------------------------------------------------------
    login(client, other_user)
    listing = client.get(f"/community/?kind={kind}").get_data(as_text=True)
    assert title in listing
    assert "Ayşe Yılmaz" in listing
    assert SECRET not in listing
    preview = client.get(f"/community/{kind}/{record.id}")
    assert preview.status_code == 200
    preview_html = preview.get_data(as_text=True)
    assert case.public_text in preview_html
    assert SECRET not in preview_html
    assert title not in client.get(f"/community/mine?kind={kind}").get_data(as_text=True)
    # B, A'nın kaydını değiştiremez.
    assert client.post(f"/community/{kind}/{record.id}/unpublish").status_code == 404

    # --- B kopyalar ----------------------------------------------------------------------------------------
    cloned = client.post(f"/community/{kind}/{record.id}/clone")
    assert cloned.status_code == 302, cloned.get_data(as_text=True)[:600]
    db.session.expire_all()
    owner_column = model.user_id if hasattr(model, "user_id") else model.owner_user_id
    (copy,) = db.session.query(model).filter(owner_column == other_user.id, model.origin_id == record.id)
    assert copy.id != record.id
    assert str(copy.visibility) == "private"
    assert copy.published_at is None
    assert copy.origin_user_id == user.id
    assert SECRET not in _columns(copy)
    case.check_copy(copy, record)
    copy_page = client.get(cloned.headers["Location"], follow_redirects=True)
    assert copy_page.status_code == 200
    assert SECRET not in copy_page.get_data(as_text=True)
    audit = db.session.query(AuditLog).filter_by(action="community.clone", user_id=other_user.id).one()
    assert (audit.target_type, audit.target_id) == (kind, copy.id)
    # İkinci tıklama yeni kopya açmaz.
    again = client.post(f"/community/{kind}/{record.id}/clone")
    assert again.status_code == 302
    assert (
        db.session.query(model).filter(owner_column == other_user.id, model.origin_id == record.id).count()
        == 1
    )
    assert client.get(f"/community/{kind}/{record.id}").status_code == 200

    # --- Kopya B'ye özeldir: A göremez, toplulukta da çıkmaz ---
    login(client, user)
    assert client.get(f"/community/{kind}/{copy.id}").status_code == 404
    assert client.post(f"/community/{kind}/{copy.id}/publish").status_code == 404
    assert client.post(f"/community/{kind}/{copy.id}/clone").status_code == 404
    db.session.expire_all()
    assert _owner_of(record) == user.id
    assert str(record.visibility) == "published"

    # --- A yayından kaldırır ---
    assert client.post(f"/community/{kind}/{record.id}/unpublish").status_code == 302
    db.session.expire_all()
    assert str(record.visibility) == "private"
    assert record.published_at is None

    login(client, other_user)
    # B'nin kendi kopyası aynı başlığı taşır ama özeldir; toplulukta görünmez.
    assert title not in client.get(f"/community/?kind={kind}").get_data(as_text=True)
    assert client.get(f"/community/{kind}/{record.id}").status_code == 404
    assert client.post(f"/community/{kind}/{record.id}/clone", data={"force": "1"}).status_code == 404
    # B'nin kopyası yerinde durur.
    db.session.expire_all()
    assert db.session.get(model, copy.id) is not None
    assert client.get(cloned.headers["Location"], follow_redirects=True).status_code == 200


@pytest.mark.parametrize("kind", ALL_KINDS)
def test_published_record_page_shows_other_users_nothing_private(client, user, other_user, login, kind):
    """Türün kendi ayrıntı sayfası (salt-okunur) B'ye açıldığında sahibine özel hiçbir şey göstermez;
    yayından kalkınca 404 olur."""
    case = BUILDERS[kind](user, other_user)
    record = case.record
    entry = next(item for item in kinds() if item.kind == kind)
    login(client, user)
    client.post(f"/community/{kind}/{record.id}/publish")
    with client.application.test_request_context():
        from flask import url_for

        detail = url_for(entry.detail_endpoint, **{entry.detail_arg: record.id})

    login(client, other_user)
    page = client.get(detail, follow_redirects=True)
    assert page.status_code == 200, detail
    html = page.get_data(as_text=True)
    assert SECRET not in html

    login(client, user)
    client.post(f"/community/{kind}/{record.id}/unpublish")
    login(client, other_user)
    assert client.get(detail).status_code == 404

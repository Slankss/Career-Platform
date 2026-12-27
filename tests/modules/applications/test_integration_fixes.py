"""Bütünleştirme aşamasında bulunan hataların geri dönmemesi için testler.

- tenancy-1 / flows-05: başvurunun bağlı olduğu ilan yayından kalkınca hiçbir yoldan okunmaz.
- flows-03: gönderilen e-posta açtığı başvuruya bağlanır; arşive başka başvurunun iletisi yazılmaz.
- security-07: CSV formül koruması baştaki boşluğu da atlar.
- ux-missing-h1, ux-board-page-weight: pano ve liste sayfalarının iskeleti.
"""

from __future__ import annotations

import io
import re
import zipfile
from datetime import timedelta

import pytest

from app.core.enums import ApplicationChannel, ApplicationStage, MessageStatus, Visibility
from app.core.timeutil import utcnow
from app.extensions import db
from app.models.application import ApplicationSnapshot
from app.modules.applications import analytics, links, listing, service
from tests import factories

SECRET = "SONRADAN-YAZILAN-OZEL-7Q"


@pytest.fixture
def linked(user, other_user):
    """`user` ilanını yayınlar, `other_user` başvuru bağlar; ilan yayından kalkar ve metni değişir."""
    job = factories.publish(factories.make_job(user, "Depo Sorumlusu", company_name="Güneş Dağıtım"))
    application = service.create_application(
        other_user.id, title="Depo Sorumlusu", job_id=job.id, source_url=""
    )
    assert service.visible_job(other_user.id, application) is not None
    job.visibility = Visibility.PRIVATE
    job.published_at = None
    job.title = f"{SECRET} unvan"
    job.company_name = f"{SECRET} kurum"
    job.description_text = f"{SECRET} iç not"
    job.url = f"https://ornek.example/{SECRET}"
    job.source = f"{SECRET}-kaynak"
    db.session.commit()
    return job, application


class TestUnpublishedJobIsNotRead:
    def test_visible_job_returns_none_after_unpublish(self, other_user, linked):
        _job, application = linked
        assert application.job_id is not None
        assert service.visible_job(other_user.id, application) is None

    def test_owner_still_sees_own_private_job(self, user):
        job = factories.make_job(user, "Özel ilan")
        application = service.create_application(user.id, title="Özel ilan", job_id=job.id)
        assert service.visible_job(user.id, application).id == job.id

    def test_application_without_job(self, user):
        application = service.create_application(user.id, title="İlansız")
        assert service.visible_job(user.id, application) is None
        assert service.visible_job_sources(user.id, [application]) == {}

    def test_detail_page_hides_the_job_and_its_links(self, client, login, other_user, linked):
        job, application = linked
        login(client, other_user)
        page = client.get(f"/applications/{application.id}")
        assert page.status_code == 200
        text = page.get_data(as_text=True)
        assert SECRET not in text
        assert f"/jobs/{job.id}" not in text
        # Görünmeyen ilanın kimliği başka modüllerin "yeni" sayfalarına taşınmaz (orada 404 verirdi).
        assert f"job_id={job.id}" not in text

    def test_detail_links_drop_the_job_id(self, app, other_user, linked):
        job, application = linked
        with app.test_request_context():
            hidden = links.detail_links(application, None, None, job=None)
            shown = links.detail_links(application, None, None, job=job)
        assert hidden["job"] is None
        assert all(f"job_id={job.id}" not in (url or "") for url in hidden.values())
        assert shown["job"] is not None

    def test_manual_snapshot_does_not_copy_the_text(self, client, login, other_user, linked):
        _job, application = linked
        login(client, other_user)
        assert client.post(f"/applications/{application.id}/snapshot").status_code == 302
        snapshot = db.session.query(ApplicationSnapshot).filter_by(user_id=other_user.id).one()
        blob = (
            f"{snapshot.job_title} {snapshot.company_name} {snapshot.job_url} {snapshot.job_description_text}"
        )
        assert SECRET not in blob
        bundle = client.get(f"/applications/{application.id}/export.zip")
        assert bundle.status_code == 200
        with zipfile.ZipFile(io.BytesIO(bundle.data)) as archive:
            for name in archive.namelist():
                assert SECRET.encode() not in archive.read(name), name

    def test_automatic_snapshot_does_not_copy_the_text(self, other_user, linked):
        _job, application = linked
        service.change_stage(other_user.id, application.id, ApplicationStage.APPLIED)
        snapshots = db.session.query(ApplicationSnapshot).filter_by(user_id=other_user.id).all()
        assert snapshots
        for row in snapshots:
            assert (
                SECRET not in f"{row.job_title} {row.company_name} {row.job_url} {row.job_description_text}"
            )

    def test_snapshot_taken_while_published_is_kept(self, user, other_user):
        job = factories.publish(factories.make_job(user, "Açık ilan", description_text="Herkese açık metin"))
        application = service.create_application(other_user.id, title="Açık ilan", job_id=job.id)
        snapshot = service.create_snapshot(other_user.id, application.id)
        assert snapshot.job_description_text == "Herkese açık metin"

    def test_analytics_source_falls_back_when_job_is_hidden(self, other_user, linked):
        _job, application = linked
        application.source_url = "https://kariyer.kurum.example/ilan/1"
        db.session.commit()
        service.change_stage(other_user.id, application.id, ApplicationStage.APPLIED)
        today = utcnow().date()
        report = analytics.build_report(other_user.id, today - timedelta(days=30), today, None, "UTC")
        labels = {row.label for row in report.by_source}
        assert not any(SECRET in label for label in labels)
        assert any("kurum.example" in label for label in labels)

    def test_analytics_page_does_not_show_hidden_source(self, client, login, other_user, linked):
        _job, application = linked
        service.change_stage(other_user.id, application.id, ApplicationStage.APPLIED)
        login(client, other_user)
        page = client.get("/applications/analytics")
        assert page.status_code == 200
        text = page.get_data(as_text=True)
        assert SECRET not in text
        assert "Kaynak belirtilmemiş" in text

    def test_analytics_still_uses_visible_job_source(self, user):
        job = factories.make_job(None, "Ortak ilan", source="ornek_pano")
        service.create_application(
            user.id, title="Ortak ilan", job_id=job.id, source_url="", stage=ApplicationStage.APPLIED
        )
        today = utcnow().date()
        report = analytics.build_report(user.id, today - timedelta(days=30), today, None, "UTC")
        assert {row.label for row in report.by_source} == {"ornek_pano"}


class TestOutreachMessageLink:
    def _sent(self, user, company, body, **fields):
        fields.setdefault("sent_at", utcnow())
        return factories.make_outreach_message(
            user, company_id=company.id, status=MessageStatus.SENT, body=body, **fields
        )

    def test_sent_message_is_linked_to_its_application(self, user):
        company = factories.make_company(user, "Deniz Sigorta")
        message = self._sent(user, company, "Merhaba")
        application = service.record_outreach_sent(user.id, company.id, message.id)
        db.session.expire_all()
        assert message.application_id == application.id

    def test_repeated_event_backfills_the_link(self, user):
        company = factories.make_company(user, "Deniz Sigorta")
        message = self._sent(user, company, "Merhaba")
        application = service.record_outreach_sent(user.id, company.id, message.id)
        message.application_id = None
        db.session.commit()
        service.record_outreach_sent(user.id, company.id, message.id)
        db.session.expire_all()
        assert message.application_id == application.id

    def test_another_users_message_is_never_linked(self, user, other_user):
        company = factories.make_company(user, "Deniz Sigorta")
        foreign = factories.make_outreach_message(other_user, status=MessageStatus.SENT)
        service.record_outreach_sent(user.id, company.id, foreign.id)
        db.session.expire_all()
        assert foreign.application_id is None

    def test_snapshot_uses_only_the_applications_own_message(self, user):
        """Şirket birleşince tek şirkette iki doğrudan başvuru kalabilir; iletiler karışmamalı."""
        company = factories.make_company(user, "Deniz Sigorta")
        first = factories.make_application(user, "Birinci", company_id=company.id, channel="cold_email")
        second = factories.make_application(user, "İkinci", company_id=company.id, channel="cold_email")
        now = utcnow()
        self._sent(user, company, "BIRINCI-METIN", application_id=first.id, sent_at=now - timedelta(days=2))
        self._sent(user, company, "IKINCI-METIN", application_id=second.id, sent_at=now)
        assert service.create_snapshot(user.id, first.id).cover_letter_text == "BIRINCI-METIN"
        assert service.create_snapshot(user.id, second.id).cover_letter_text == "IKINCI-METIN"

    def test_unlinked_application_does_not_borrow_a_linked_message(self, user):
        company = factories.make_company(user, "Deniz Sigorta")
        first = factories.make_application(user, "Birinci", company_id=company.id, channel="cold_email")
        second = factories.make_application(user, "İkinci", company_id=company.id, channel="cold_email")
        self._sent(user, company, "BIRINCI-METIN", application_id=first.id)
        assert service.create_snapshot(user.id, second.id).cover_letter_text == ""

    def test_legacy_unlinked_message_is_still_found_by_company(self, user):
        company = factories.make_company(user, "Deniz Sigorta")
        application = factories.make_application(
            user, "Doğrudan", company_id=company.id, channel=ApplicationChannel.COLD_EMAIL
        )
        self._sent(user, company, "ESKI-METIN")
        assert service.create_snapshot(user.id, application.id).cover_letter_text == "ESKI-METIN"


class TestCsvFormulaGuard:
    @pytest.mark.parametrize(
        "payload", [" =1+1", "\n=1+1", "  +90 555", "\t=1", "\r@komut", ' =HYPERLINK("http://x")']
    )
    def test_leading_whitespace_does_not_bypass_the_guard(self, payload):
        assert listing._csv_cell(payload) == "'" + payload

    @pytest.mark.parametrize("payload", ["=1+1", "+90 555", "-5", "@komut", "\tsekme", "\rsatır"])
    def test_plain_prefixes_are_still_neutralised(self, payload):
        assert listing._csv_cell(payload) == "'" + payload

    @pytest.mark.parametrize("value", ["Muhasebe uzmanı", " boşlukla başlayan", "a=b", "", None, 5])
    def test_ordinary_values_are_untouched(self, value):
        assert listing._csv_cell(value) == ("" if value is None else str(value))


class TestPageSkeleton:
    @pytest.mark.parametrize("path", ["/applications/", "/applications/list"])
    def test_page_has_exactly_one_h1(self, client, login, user, path):
        factories.make_application(user, "Bordro uzmanı")
        login(client, user)
        text = client.get(path).get_data(as_text=True)
        assert len(re.findall(r"<h1[\s>]", text)) == 1

    def test_empty_board_has_one_h1(self, client, login, user):
        login(client, user)
        assert len(re.findall(r"<h1[\s>]", client.get("/applications/").get_data(as_text=True))) == 1

    def test_card_has_one_move_form_for_all_stages(self, client, login, user):
        application = factories.make_application(user, "Bordro uzmanı", stage=ApplicationStage.APPLIED)
        login(client, user)
        card = client.get(f"/applications/{application.id}/card").get_data(as_text=True)
        targets = service.allowed_targets(ApplicationStage.APPLIED)
        assert len(targets) >= 3
        # Taşıma için tek form, arşiv için tek form: hedef aşama sayısı kadar form ve CSRF alanı yok.
        assert card.count("<form") == 2
        assert card.count('name="csrf_token"') == 2
        assert card.count("data-move-form") == 1
        form_id = re.search(r'<form[^>]*id="([^"]+)"[^>]*data-move-form', card).group(1)
        for stage in targets:
            assert re.search(
                rf'<button[^>]*form="{form_id}"[^>]*name="stage"[^>]*value="{stage.value}"', card
            ), stage
        assert len(card.encode()) < 5000

    def test_card_menu_button_moves_the_card(self, client, login, user):
        """Tarayıcı, gönderen düğmenin `name=value` çiftini forma ekler; sunucu ucu aynı alanı okur."""
        application = factories.make_application(user, "Bordro uzmanı", stage=ApplicationStage.APPLIED)
        login(client, user)
        response = client.post(f"/applications/{application.id}/move", data={"stage": "interview"})
        assert response.status_code == 302
        db.session.expire_all()
        assert application.stage == ApplicationStage.INTERVIEW

    def test_board_weight_per_card_is_bounded(self, client, login, user):
        for number in range(30):
            factories.make_application(user, f"Başvuru {number}", stage=ApplicationStage.APPLIED)
        login(client, user)
        empty_ish = len(client.get("/applications/?q=hicbiri-eslesmez").data)
        full = len(client.get("/applications/").data)
        assert (full - empty_ish) / 30 < 5000

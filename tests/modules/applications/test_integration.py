"""Başvurular, hatırlatmalar ve mülakat modüllerinin öbür modüllerle bütünleşmesi.

Buradaki testlerde karşı modül yamalanmaz: bağlantılar gerçek uçlara, çağrılar gerçek servislere gider.
"""

from __future__ import annotations

import re
from datetime import timedelta
from pathlib import Path

import pytest

from app.core import events
from app.core.enums import ApplicationStage, MessageStatus, ReminderKind, Visibility
from app.core.notify import MUTED_PREF_KEY
from app.core.prefs import set_pref
from app.core.timeutil import utcnow
from app.extensions import db
from app.models.application import Application, ApplicationEvent, ApplicationSnapshot
from app.models.company import Company, CompanyNote
from app.models.reminder import Reminder
from app.models.system import Notification
from app.modules.applications import links, service, timeline
from app.modules.applications.service import EventKind, Rules
from app.modules.community import registry
from app.modules.interviews import bridge, day
from app.modules.interviews import service as interviews_service
from app.modules.interviews import stories as interview_stories
from app.modules.outreach import replies as outreach_replies
from app.modules.reminders import service as reminders_service
from tests import factories

S = ApplicationStage
APP_ROOT = Path(__file__).resolve().parents[3] / "app"
OWN_MODULES = ("applications", "reminders", "interviews")
#: Şablon ve Python kaynaklarında tırnak içinde geçen `modül.uç` adları.
_ENDPOINT = re.compile(r"""["']([a-z_]+\.[a-z_]+)["']""")


def _hrefs(html: str) -> list[str]:
    return [value.replace("&amp;", "&") for value in re.findall(r'href="([^"]+)"', html)]


# --- Uç adları --------------------------------------------------------------------------------------


def _referenced_endpoints(module: str) -> dict[str, set[str]]:
    """Modülün şablon ve Python dosyalarında adı geçen uçlar -> geçtiği dosyalar."""
    found: dict[str, set[str]] = {}
    root = APP_ROOT / "modules" / module
    for path in [*root.rglob("*.html"), *root.rglob("*.py")]:
        for name in _ENDPOINT.findall(path.read_text(encoding="utf-8")):
            found.setdefault(name, set()).add(path.name)
    return found


@pytest.mark.parametrize("module", OWN_MODULES)
def test_every_referenced_endpoint_is_registered(app, module):
    """`url_for`, `endpoint_exists`, `safe_url` ve gezinme girdilerindeki her uç adı gerçekten kayıtlıdır.

    Yanlış yazılmış bir ad `endpoint_exists` korumasının arkasında sessizce gizlenir; bağlantı hiç
    görünmez. Blueprint adıyla başlayan her tırnaklı `ad.uç` dizgesi kayıtlı uçlara karşı denetlenir.
    """
    blueprints = set(app.blueprints)
    references = {
        name: files
        for name, files in _referenced_endpoints(module).items()
        if name.split(".")[0] in blueprints
    }
    cross_module = {name for name in references if name.split(".")[0] != module}
    assert cross_module, "modül başka modüllere bağlantı vermiyor görünüyor; desen bozulmuş olabilir"
    # Bildirim türleri (`applications.reply`), tercih anahtarları, görev türleri ve dosya adı uç değildir.
    not_endpoints = {
        "cv.pdf",
        "applications.reply",
        "applications.no_response",
        "applications.rules",
        "applications.saved_filters",
        "reminders.due",
        "interviews.due",
        "interviews.fetch_about",
        "interviews.summarize",
        "interviews.practice_days",
    }
    missing = {
        name: sorted(files)
        for name, files in references.items()
        if name not in app.view_functions and name not in not_endpoints
    }
    assert not missing


def test_contract_link_names_exist(app):
    """Sözleşmedeki (bölüm 8) modüller arası uçlar ve bu modüllerin kullandığı ek uçlar kayıtlıdır."""
    wanted = {
        "ats.new",
        "cv.tailor",
        "cv.edit",
        "cv.version_detail",
        "cover_letters.new",
        "cover_letters.detail",
        "interviews.new_set",
        "interviews.day",
        "reminders.new",
        "companies.detail",
        "jobs.detail",
        "jobs.index",
        "applications.detail",
        "community.index",
    }
    assert wanted <= set(app.view_functions)


# --- Başvuru sayfasındaki sonraki adım bağlantıları -------------------------------------------------


@pytest.fixture
def linked(user):
    """İlanı, şirketi, CV sürümü, ön yazısı ve mülakatı olan başvuru."""
    company = factories.make_company(user, "Kuzey Lojistik")
    job = factories.make_job(user, "Depo planlama uzmanı", company_name="Kuzey Lojistik")
    resume = factories.make_resume(user, name="Ana CV")
    version = factories.make_resume_version(resume, label="Kuzey için")
    letter = factories.make_cover_letter(user, title="Kuzey ön yazısı")
    application = service.create_application(
        user.id,
        title="Depo planlama uzmanı",
        company_id=company.id,
        job_id=job.id,
        resume_version_id=version.id,
        cover_letter_id=letter.id,
    )
    interview = service.schedule_interview(
        user.id, application.id, scheduled_at=utcnow() + timedelta(days=2), duration_minutes=45
    )
    return {
        "application": application,
        "company": company,
        "job": job,
        "resume": resume,
        "version": version,
        "letter": letter,
        "interview": interview,
    }


class TestDetailLinks:
    def test_next_step_links_carry_the_right_ids_and_open(self, client, user, login, linked):
        application, job, company = linked["application"], linked["job"], linked["company"]
        version, resume, interview = linked["version"], linked["resume"], linked["interview"]
        login(client, user)
        response = client.get(f"/applications/{application.id}")
        assert response.status_code == 200
        hrefs = _hrefs(response.get_data(as_text=True))
        expected = [
            f"/ats/new?job_id={job.id}&version_id={version.id}",
            f"/cv/{resume.id}/tailor?job_id={job.id}",
            f"/cover-letters/new?job_id={job.id}&application_id={application.id}&company_id={company.id}",
            f"/interviews/sets/new?application_id={application.id}&job_id={job.id}&company_id={company.id}",
            f"/interviews/day/{interview.id}",
            f"/companies/{company.id}",
            f"/jobs/{job.id}",
            f"/cv/{resume.id}/edit",
            f"/cv/versions/{version.id}",
            f"/cover-letters/{linked['letter'].id}",
        ]
        for url in expected:
            assert url in hrefs, url
            assert client.get(url).status_code == 200, url
        reminder_url = next(href for href in hrefs if href.startswith("/reminders/new?"))
        assert f"application_id={application.id}" in reminder_url
        assert f"company_id={company.id}" in reminder_url
        assert client.get(reminder_url).status_code == 200

    def test_target_pages_really_use_the_ids(self, client, user, login, linked):
        """Sorgu parametre adları karşı ucun okuduğu adlardır: kayıt sayfada seçili gelir."""
        application, job, version = linked["application"], linked["job"], linked["version"]
        login(client, user)
        ats = client.get(f"/ats/new?job_id={job.id}&version_id={version.id}").get_data(as_text=True)
        assert job.title in ats
        option = re.search(rf'<option[^>]*value="version:{version.id}"[^>]*>', ats)
        assert option is not None
        assert "selected" in option.group(0)
        tailor = client.get(f"/cv/{linked['resume'].id}/tailor?job_id={job.id}").get_data(as_text=True)
        assert job.title in tailor
        letter = client.get(f"/cover-letters/new?job_id={job.id}&application_id={application.id}").get_data(
            as_text=True
        )
        assert job.title in letter
        new_set = client.get(f"/interviews/sets/new?application_id={application.id}").get_data(as_text=True)
        assert application.title in new_set

    def test_tailor_link_falls_back_to_the_default_resume(self, client, user, other_user, login):
        application = factories.make_application(user, "Satın alma uzmanı")
        factories.make_resume(other_user, name="Yabancı CV", is_base=True)
        login(client, user)
        html = client.get(f"/applications/{application.id}").get_data(as_text=True)
        assert "/tailor" not in html  # CV'si olmayan kullanıcıya uyarlama adımı gösterilmez
        resume = factories.make_resume(user, name="Temel CV", is_base=True)
        hrefs = _hrefs(client.get(f"/applications/{application.id}").get_data(as_text=True))
        assert f"/cv/{resume.id}/tailor" in hrefs
        assert "/ats/new" in hrefs
        assert service.tailor_resume_id(user.id, None) == resume.id

    def test_links_never_point_to_another_users_records(self, client, user, other_user, login, linked):
        login(client, other_user)
        for url in (
            f"/ats/new?job_id={linked['job'].id}",
            f"/cv/{linked['resume'].id}/tailor",
            f"/cover-letters/new?application_id={linked['application'].id}",
            f"/interviews/sets/new?application_id={linked['application'].id}",
            f"/interviews/day/{linked['interview'].id}",
        ):
            assert client.get(url).status_code == 404, url

    def test_interview_day_urls(self, app, user, linked):
        with app.test_request_context():
            urls = links.interview_day_urls([linked["interview"]])
        assert urls == {linked["interview"].id: f"/interviews/day/{linked['interview'].id}"}


# --- Mülakat değerlendirmesi zaman çizelgesinde ----------------------------------------------------


class TestDebriefTimeline:
    def test_debrief_written_by_interviews_gets_its_own_presentation(self, client, user, login, linked):
        application, interview = linked["application"], linked["interview"]
        login(client, user)
        response = client.post(
            f"/interviews/day/{interview.id}/debrief",
            data={
                "feeling": "good",
                "went_well": "Vardiya planlamasını örnekle anlattım.",
                "asked_questions": "Stok sayımını nasıl yaparsınız?\nEn zor sevkiyatınız neydi?",
            },
        )
        assert response.status_code == 302
        event = db.session.query(ApplicationEvent).filter_by(kind=EventKind.INTERVIEW_DEBRIEF).one()
        assert event.application_id == application.id
        html = client.get(f"/applications/{application.id}").get_data(as_text=True)
        assert "Mülakat değerlendirmesi · İyi geçti · 2 soru not edildi" in html
        assert "Vardiya planlamasını örnekle anlattım." in html
        title = "Mülakat değerlendirmesi · İyi geçti · 2 soru not edildi"
        assert f'<a href="/interviews/day/{interview.id}">{title}</a>' in html
        assert "timeline-green" in html

    def test_presenter_tones_and_generic_fallback(self, user):
        application = factories.make_application(user, "Uzman")
        rows = [
            factories.make_application_event(
                application,
                EventKind.INTERVIEW_DEBRIEF,
                data={"title": "x", "text": "Zordu.", "feeling": "bad", "interview_id": 7, "asked": []},
            ),
            factories.make_application_event(
                application, EventKind.INTERVIEW_DEBRIEF, data={"text": "Not.", "feeling": "uydurma"}
            ),
            factories.make_application_event(application, "baska_modul", data={"title": "Özel", "text": "m"}),
        ]
        bad, plain, generic = timeline.present(rows, None, {7: "/interviews/day/7"})
        assert (bad["title"], bad["tone"], bad["icon"]) == (
            "Mülakat değerlendirmesi · Kötü geçti",
            "red",
            "circle-x",
        )
        assert (bad["body"], bad["url"]) == ("Zordu.", "/interviews/day/7")
        assert (plain["title"], plain["tone"], plain["body"]) == ("Mülakat değerlendirmesi", "purple", "Not.")
        assert not {"url", "interview_id"} & set(plain)
        assert (generic["title"], generic["icon"]) == ("Özel", "circle-dot")
        # Adres verilmezse (dışa aktarım, mülakat özeti) ya da mülakat silinmişse bağlantı kurulmaz.
        assert "url" not in timeline.present(rows, None)[0]
        assert "url" not in timeline.present(rows, None, {8: "/interviews/day/8"})[0]

    def test_deleted_interview_leaves_no_dead_link(self, client, user, login, linked):
        application, interview = linked["application"], linked["interview"]
        day.save_debrief(user.id, interview.id, feeling="mixed", went_well="İdare eder.")
        service.delete_interview(user.id, interview.id)
        login(client, user)
        html = client.get(f"/applications/{application.id}").get_data(as_text=True)
        assert "Mülakat değerlendirmesi · Karışık" in html
        assert f"/interviews/day/{interview.id}" not in html

    def test_event_kind_is_in_the_dictionary(self):
        assert EventKind.INTERVIEW_DEBRIEF == day.DEBRIEF_EVENT == "interview_debrief"


# --- Outreach olayları: yanıt, takip hatırlatması, yinelenen olay ----------------------------------


def _sent_message(user, company):
    return factories.make_outreach_message(
        user,
        company_id=company.id,
        status=MessageStatus.SENT,
        sent_at=utcnow(),
        subject="Açık pozisyonlarınız",
    )


def _emit_sent(user, company, message):
    events.emit(
        events.outreach_message_sent,
        user_id=user.id,
        message_id=message.id,
        company_id=company.id,
        contact_id=None,
    )


def _emit_reply(user, company, message):
    events.emit(
        events.outreach_reply_received,
        user_id=user.id,
        message_id=message.id,
        company_id=company.id,
        reply_at=utcnow(),
        from_email="ik@example.com",
        subject="Ynt: Açık pozisyonlarınız",
    )


def _follow_ups(application_id: int) -> list[Reminder]:
    return (
        db.session.query(Reminder)
        .filter_by(application_id=application_id, kind=ReminderKind.FOLLOW_UP)
        .order_by(Reminder.id)
        .all()
    )


class TestReplyResolvesFollowUp:
    def test_reply_in_applied_stage_completes_the_auto_follow_up(self, user):
        company = factories.make_company(user, "Çınar Koleji")
        message = _sent_message(user, company)
        _emit_sent(user, company, message)
        application = db.session.query(Application).one()
        assert application.stage == S.APPLIED
        (reminder,) = _follow_ups(application.id)
        assert (reminder.auto, reminder.done_at) == (True, None)
        mine = reminders_service.create_reminder(
            user.id, title="Referansı ara", due_at=utcnow() + timedelta(days=1), application_id=application.id
        )

        _emit_reply(user, company, message)

        db.session.expire_all()
        assert application.stage == S.APPLIED  # tercih kapalı: aşama kullanıcıya bırakılır
        (reminder,) = _follow_ups(application.id)
        assert reminder.done_at is not None
        assert db.session.get(Reminder, mine.id).done_at is None  # elle eklenene dokunulmaz
        assert reminders_service.upcoming(user.id) == [mine]
        done = db.session.query(ApplicationEvent).filter_by(kind=EventKind.REMINDER_DONE).one()
        assert (done.source, done.data["reminder_id"]) == ("system", reminder.id)
        # Kapanan hatırlatma artık zamanı gelince bildirim de üretmez.
        assert reminders_service.notify_due(utcnow() + timedelta(days=30)) == 1
        assert [row.title for row in db.session.query(Notification).filter_by(kind="reminders.due")] == [
            "Referansı ara"
        ]

    def test_moving_to_screening_still_removes_it(self, user):
        service.set_rules(user.id, Rules(reply_moves_to_screening=True))
        company = factories.make_company(user, "Çınar Koleji")
        message = _sent_message(user, company)
        _emit_sent(user, company, message)
        application = db.session.query(Application).one()
        assert len(_follow_ups(application.id)) == 1
        _emit_reply(user, company, message)
        db.session.expire_all()
        assert application.stage == S.SCREENING
        assert _follow_ups(application.id) == []

    def test_resolve_follow_up_is_scoped_to_owner_and_application(self, user, other_user):
        mine = service.create_application(user.id, title="Benim", stage=S.APPLIED)
        other = service.create_application(user.id, title="Öbürü", stage=S.APPLIED)
        theirs = service.create_application(other_user.id, title="Onun", stage=S.APPLIED)
        assert reminders_service.resolve_follow_up(other_user.id, mine.id) == 0
        assert reminders_service.resolve_follow_up(user.id, mine.id) == 1
        assert reminders_service.resolve_follow_up(user.id, mine.id) == 0
        assert [row.done_at is None for row in _follow_ups(mine.id)] == [False]
        assert [row.done_at is None for row in _follow_ups(other.id)] == [True]
        assert [row.done_at is None for row in _follow_ups(theirs.id)] == [True]

    def test_real_outreach_reply_marking_reaches_the_application(self, client, user, login):
        """Yama yok: outreach modülünün "yanıt geldi" ucu olayı yayar, başvuru ve hatırlatma güncellenir."""
        company = factories.make_company(user, "Deniz Sigorta")
        message = _sent_message(user, company)
        _emit_sent(user, company, message)
        application = db.session.query(Application).one()
        login(client, user)
        assert client.post(f"/outreach/messages/{message.id}/replied").status_code == 302
        assert client.post(f"/outreach/messages/{message.id}/unreplied").status_code == 302
        assert client.post(f"/outreach/messages/{message.id}/replied").status_code == 302
        db.session.expire_all()
        replies = db.session.query(ApplicationEvent).filter_by(kind=EventKind.REPLY_RECEIVED).all()
        assert [(row.application_id, row.data["message_id"]) for row in replies] == [
            (application.id, message.id)
        ]
        assert db.session.query(Notification).filter_by(kind="applications.reply").count() == 1
        assert [row.done_at is not None for row in _follow_ups(application.id)] == [True]
        html = client.get(f"/applications/{application.id}").get_data(as_text=True)
        assert "Yanıt geldi" in html
        assert "Hatırlatma tamamlandı" in html


class TestOutreachListenersAreIdempotent:
    """`outreach_message_sent` elle doğrulanan gönderimde de yayılır; aynı `message_id` iki kez gelebilir."""

    def test_sent_twice_changes_nothing_the_second_time(self, user):
        company = factories.make_company(user, "Çınar Koleji")
        message = _sent_message(user, company)
        _emit_sent(user, company, message)
        before = self._state(user)
        _emit_sent(user, company, message)
        _emit_sent(user, company, message)
        assert self._state(user) == before
        assert before["events"][EventKind.EMAIL_SENT] == 1
        assert before["events"][EventKind.STAGE_CHANGED] == 1
        assert (before["applications"], before["snapshots"], before["reminders"]) == (1, 1, 1)

    def test_repeated_sent_does_not_reopen_a_record_the_user_moved_on(self, user):
        company = factories.make_company(user, "Çınar Koleji")
        message = _sent_message(user, company)
        _emit_sent(user, company, message)
        application = db.session.query(Application).one()
        service.change_stage(user.id, application.id, S.NO_RESPONSE)
        service.archive_application(user.id, application.id)
        _emit_sent(user, company, message)  # aynı ileti: yeni bir gönderim değil
        db.session.expire_all()
        assert application.stage == S.NO_RESPONSE
        assert application.archived_at is not None
        second = _sent_message(user, company)
        _emit_sent(user, company, second)  # gerçekten yeni ileti: bekleyiş yeniden başlar
        db.session.expire_all()
        assert application.stage == S.APPLIED
        assert application.archived_at is None

    def test_reply_twice_changes_nothing_the_second_time(self, user):
        company = factories.make_company(user, "Çınar Koleji")
        message = _sent_message(user, company)
        _emit_sent(user, company, message)
        _emit_reply(user, company, message)
        before = self._state(user)
        _emit_reply(user, company, message)
        _emit_reply(user, company, message)
        assert self._state(user) == before
        assert before["events"][EventKind.REPLY_RECEIVED] == 1
        assert before["events"][EventKind.REMINDER_DONE] == 1
        assert before["notifications"] == 1

    def test_reply_twice_moves_stage_once_when_the_rule_is_on(self, user):
        service.set_rules(user.id, Rules(reply_moves_to_screening=True))
        company = factories.make_company(user, "Çınar Koleji")
        message = _sent_message(user, company)
        _emit_sent(user, company, message)
        _emit_reply(user, company, message)
        application = db.session.query(Application).one()
        service.change_stage(user.id, application.id, S.APPLIED)  # kullanıcı geri aldı
        _emit_reply(user, company, message)
        db.session.expire_all()
        assert application.stage == S.APPLIED

    def test_real_outreach_bulk_marking_emits_once_per_message(self, user):
        """Yama yok: `outreach.replies.mark_many_replied` aynı iletiler için iki kez çağrılır."""
        company = factories.make_company(user, "Çınar Koleji")
        first, second = _sent_message(user, company), _sent_message(user, company)
        _emit_sent(user, company, first)
        _emit_sent(user, company, second)
        assert outreach_replies.mark_many_replied(user.id, [first.id, second.id]) == 2
        assert outreach_replies.mark_many_replied(user.id, [first.id, second.id]) == 0
        replies = db.session.query(ApplicationEvent).filter_by(kind=EventKind.REPLY_RECEIVED).all()
        assert sorted(row.data["message_id"] for row in replies) == [first.id, second.id]
        assert db.session.query(Application).count() == 1

    @staticmethod
    def _state(user) -> dict:
        db.session.expire_all()
        kinds: dict[str, int] = {}
        for (kind,) in db.session.query(ApplicationEvent.kind).filter_by(user_id=user.id):
            kinds[kind] = kinds.get(kind, 0) + 1
        return {
            "events": kinds,
            "applications": db.session.query(Application).filter_by(user_id=user.id).count(),
            "stages": [row.stage for row in db.session.query(Application).filter_by(user_id=user.id)],
            "snapshots": db.session.query(ApplicationSnapshot).filter_by(user_id=user.id).count(),
            "reminders": db.session.query(Reminder).filter_by(user_id=user.id).count(),
            "notifications": db.session.query(Notification).filter_by(user_id=user.id).count(),
        }


# --- Bildirimler çekirdek yardımcıdan geçer ---------------------------------------------------------


class TestMutedNotifications:
    def test_muted_groups_get_no_rows(self, user, other_user):
        set_pref(user.id, MUTED_PREF_KEY, ["applications", "reminders"])
        for owner in (user, other_user):
            company = factories.make_company(owner, "Çınar Koleji")
            message = _sent_message(owner, company)
            _emit_sent(owner, company, message)
            _emit_reply(owner, company, message)
            factories.make_reminder(owner, title="Zamanı geldi", due_at=utcnow() - timedelta(hours=1))
        assert reminders_service.notify_due() == 1  # yalnız yazılan bildirim sayılır
        assert db.session.query(Notification).filter_by(user_id=user.id).count() == 0
        assert sorted(
            row.kind for row in db.session.query(Notification).filter_by(user_id=other_user.id)
        ) == [
            "applications.reply",
            "reminders.due",
        ]
        # Susturulan hatırlatma da "bildirildi" sayılır; sonraki turda yeniden denenmez.
        assert (
            db.session.query(Reminder)
            .filter(Reminder.notified_at.is_(None), Reminder.auto.is_(False))
            .count()
            == 0
        )
        assert reminders_service.notify_due() == 0

    def test_no_response_suggestion_respects_mute(self, user, frozen_time):
        set_pref(user.id, MUTED_PREF_KEY, ["applications"])
        service.create_application(user.id, title="Uzman", stage=S.APPLIED)
        frozen_time.tick(timedelta(days=30))
        assert service.apply_no_response_rule(user.id).suggested == 1
        assert db.session.query(Notification).count() == 0
        assert db.session.query(ApplicationEvent).filter_by(kind=EventKind.NO_RESPONSE_SUGGESTED).count() == 1


# --- Pano kartı süzgeçli panoya döner ---------------------------------------------------------------


class TestBoardCardKeepsFilter:
    def test_card_fragment_uses_the_board_url_it_is_given(self, client, user, login):
        application = factories.make_application(user, "Bordro uzmanı")
        login(client, user)
        board_url = "/applications/?q=bordro&column=saved"
        html = client.get(f"/applications/{application.id}/card", query_string={"board": board_url}).get_data(
            as_text=True
        )
        nexts = re.findall(r'name="next" value="([^"]+)"', html)
        assert len(nexts) >= 2  # en az bir "Taşı" seçeneği ve "Arşive taşı"
        assert {value.replace("&amp;", "&") for value in nexts} == {board_url}
        reminder_link = next(href for href in _hrefs(html) if href.startswith("/reminders/new"))
        assert reminder_link.endswith("next=/applications/?q%3Dbordro%26column%3Dsaved")
        # Kart, panodaki ilk çizimle aynı adresi taşır.
        board = client.get(board_url).get_data(as_text=True)
        assert f'data-board-url="{board_url.replace("&", "&amp;")}"' in board
        assert set(re.findall(r'name="next" value="([^"]+)"', board)) == set(nexts)

    @pytest.mark.parametrize("bad", ["https://kotu.example/", "//kotu.example/", "/\\kotu.example", ""])
    def test_card_fragment_ignores_foreign_board_urls(self, client, user, login, bad):
        application = factories.make_application(user, "Bordro uzmanı")
        login(client, user)
        html = client.get(f"/applications/{application.id}/card", query_string={"board": bad}).get_data(
            as_text=True
        )
        assert set(re.findall(r'name="next" value="([^"]+)"', html)) == {"/applications/"}
        assert "kotu.example" not in html

    def test_board_script_sends_the_board_url_when_refreshing_a_card(self):
        script = (APP_ROOT / "static" / "js" / "modules" / "applications.js").read_text(encoding="utf-8")
        assert "dataset.boardUrl" in script
        assert "board: boardUrl" in script
        assert re.search(r'htmx\.ajax\("GET", card\.dataset\.cardUrl, \{[^}]*\bvalues\b', script)


# --- Kimlik ve tarih korumaları ---------------------------------------------------------------------

HUGE = "9" * 40


class TestOutOfRangeIds:
    @pytest.mark.parametrize(
        "path",
        [
            f"/applications/?company_id={HUGE}",
            f"/applications/list?company_id={HUGE}",
            f"/applications/export.csv?company_id={HUGE}",
            f"/reminders/new?application_id={HUGE}&company_id={HUGE}",
            f"/interviews/?run={HUGE}",
            f"/interviews/review?skip={HUGE},1",
            f"/interviews/sets/new?application_id={HUGE}&job_id={HUGE}&company_id={HUGE}",
        ],
    )
    def test_query_ids_that_do_not_fit_the_database_are_ignored(self, client, user, login, path):
        factories.make_application(user, "Bordro uzmanı")
        question_set = factories.make_question_set(user)
        factories.make_question(question_set, "Soru", next_review_at=utcnow() - timedelta(days=1))
        login(client, user)
        assert client.get(path).status_code == 200

    @pytest.mark.parametrize(
        "path",
        [
            f"/applications/{HUGE}",
            f"/applications/{HUGE}/card",
            f"/applications/new?job_id={HUGE}",
            f"/reminders/{HUGE}/edit",
            f"/interviews/sets/{HUGE}",
            f"/interviews/day/{HUGE}",
        ],
    )
    def test_record_ids_that_do_not_fit_are_404(self, client, user, login, path):
        login(client, user)
        assert client.get(path).status_code == 404


# --- Mülakat: arama, topluluk önizlemesi, gerçek servisler ------------------------------------------


class TestInterviewSearch:
    def test_set_search_is_turkish_aware_and_escapes_wildcards(self, user, other_user):
        istanbul = factories.make_question_set(user, title="İSTANBUL Şube görüşmesi", description="")
        isik = factories.make_question_set(user, title="Hazırlık", description="Işık Enerji için %50 hazır")
        factories.make_question_set(other_user, title="İstanbul yabancı set")

        def found(q):
            return {row.id for row in db.session.scalars(interviews_service.sets_query(user.id, q))}

        assert found("istanbul") == {istanbul.id}
        assert found("ISTANBUL sube") == {istanbul.id}
        assert found("ışık") == found("ISIK") == {isik.id}
        assert found("%") == {isik.id}  # joker değil, düz karakter
        assert found("_") == set()
        assert found("  ") == {istanbul.id, isik.id}

    def test_palette_search_and_story_search(self, user, other_user):
        question_set = factories.make_question_set(user, title="Çağrı merkezi görüşmesi")
        story = factories.make_star_story(user, title="Şikâyet çözümü", result="Çağrı süresi %20 kısaldı")
        factories.make_star_story(other_user, title="Çağrı yabancı")
        assert interviews_service.search(user.id, "CAGRI", 10) == [
            ("set", question_set.id, question_set.title)
        ]
        assert interviews_service.search(user.id, "sikayet", 10) == [("story", story.id, story.title)]
        assert interviews_service.search(user.id, "cagri", 0) == []
        rows = db.session.scalars(interview_stories.stories_query(user.id, "ÇAĞRI %20")).all()
        assert [row.id for row in rows] == [story.id]
        assert db.session.scalars(interview_stories.stories_query(user.id, "%")).all() == [story]


class TestQuestionSetPreview:
    def test_preview_shows_questions_but_nothing_private(self, client, user, other_user, login):
        company = factories.make_company(user, "Gizli Şirket A.Ş.")
        application = factories.make_application(user, "Gizli başvuru", company_id=company.id)
        question_set = factories.make_question_set(
            user,
            title="Depo yönetimi soruları",
            description="Vardiya ve stok üzerine.",
            application_id=application.id,
            company_id=company.id,
            research={"summary": "Gizli araştırma özeti"},
            checklist=[{"id": "a", "group": "before", "text": "Gizli hazırlık maddesi", "done": False}],
            visibility=Visibility.PUBLISHED,
            published_at=utcnow(),
        )
        story = factories.make_star_story(user, title="Gizli hikâye")
        for index in range(7):
            factories.make_question(
                question_set,
                f"Alan sorusu {index + 1}?",
                category="technical",
                position=index + 1,
                answer_notes="Gizli yanıt notum",
                story_id=story.id,
            )
        factories.make_question(question_set, "Zor bir vardiyayı anlatın.", category="behavioral", position=8)

        entry = registry.get_kind("question_set")
        assert entry.preview_fn is not None
        fields = dict(entry.preview_of(question_set))
        assert fields["Açıklama"] == "Vardiya ve stok üzerine."
        assert fields["Dil"] == "Türkçe"
        technical = fields["Alan bilgisi (7 soru)"]
        assert technical.splitlines()[0] == "- Alan sorusu 1?"
        assert technical.splitlines()[-1] == "… ve 2 soru daha"
        assert fields["Davranışsal (1 soru)"] == "- Zor bir vardiyayı anlatın."

        login(client, other_user)
        response = client.get(f"/community/question_set/{question_set.id}")
        assert response.status_code == 200
        html = response.get_data(as_text=True)
        assert "Alan sorusu 1?" in html
        assert "Zor bir vardiyayı anlatın." in html
        for secret in (
            "Gizli yanıt notum",
            "Gizli hikâye",
            "Gizli araştırma",
            "Gizli hazırlık",
            "Gizli Şirket",
            "Gizli başvuru",
        ):
            assert secret not in html, secret

    def test_publish_confirm_names_what_is_shared(self, client, user, login):
        question_set = factories.make_question_set(user, title="Depo yönetimi soruları")
        factories.make_question(question_set, "Soru?")
        login(client, user)
        html = client.get(f"/interviews/sets/{question_set.id}").get_data(as_text=True)
        assert "1 sorusu ve yanıt iskeletleri tüm kullanıcılara salt-okunur görünecek." in html
        assert "Yanıt notlarınız, hikâye bağlantılarınız" in html
        assert 'name="confirm_message"' in html


class TestInterviewsUseRealServices:
    """Mülakat köprüsü yamasız, gerçek şirket / ilan / başvuru servisleriyle çalışır."""

    def test_company_and_job_bridges(self, user, other_user):
        company = factories.make_company(user, "Kuzey Lojistik", city="İzmir")
        job = factories.make_job(
            None, "Depo planlama uzmanı", company_name="Kuzey Lojistik", skills=["Excel", "SAP"]
        )
        assert bridge.company_brief(user.id, company.id)["name"] == "Kuzey Lojistik"
        assert [row.id for row in bridge.open_jobs(user.id, company)] == [job.id]
        assert bridge.job_requirements(job)["skills"] == ["Excel", "SAP"]
        note_id = bridge.save_company_note(
            user.id, company.id, "Tanıtım", "İlk metin", "https://kuzey.example/"
        )
        assert (
            bridge.save_company_note(user.id, company.id, "Tanıtım", "Yeni metin", None, note_id) == note_id
        )
        note = db.session.query(CompanyNote).one()
        assert (note.user_id, note.company_id, note.body) == (user.id, company.id, "Yeni metin")
        # Şirketler modülünün reddettiği not (geçersiz kaynak adresi) yazılmaz, hata da yükselmez.
        assert bridge.save_company_note(user.id, company.id, "Tanıtım", "x", "javascript:alert(1)") is None
        assert db.session.query(CompanyNote).count() == 1
        assert db.session.query(Company).filter_by(user_id=other_user.id).count() == 0

    def test_application_timeline_bridge_works_outside_a_request(self, user):
        """Şirket özeti arka plan görevinde hazırlanır: zaman çizelgesi istek bağlamı olmadan da kurulur.

        "Başvuruldu" aşamasındaki her başvurunun arşiv kaydı (bağlantılı satır) vardır; bağlantı
        `url_for` ile kurulurken işçi sürecinde görev hata veriyordu.
        """
        application = service.create_application(user.id, title="Depo planlama uzmanı", stage=S.APPLIED)
        interview = service.schedule_interview(
            user.id, application.id, scheduled_at=utcnow() - timedelta(hours=2)
        )
        day.save_debrief(user.id, interview.id, feeling="good", went_well="İyi hazırlanmıştım.")
        titles = [item["title"] for item in bridge.application_timeline(user.id, application.id, None)]
        assert titles[0] == "Mülakat değerlendirmesi · İyi geçti"
        assert "Mülakat planlandı" in titles
        assert all(
            "url" not in item or item["url"].startswith("/applications/")
            for item in bridge.application_timeline(user.id, application.id, None)
        )

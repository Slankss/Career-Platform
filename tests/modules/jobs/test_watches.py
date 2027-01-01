"""Sayfa takibi: sayfa okuma, yeni ilan saptama, bildirim/e-posta, uçlar ve hesap yalıtımı."""

from __future__ import annotations

import json
from datetime import timedelta

import pytest
import responses

from app.core.errors import DomainError
from app.core.timeutil import utcnow
from app.extensions import db
from app.integrations.job_sources import page_watch
from app.models import Notification
from app.models.job import PageWatch, PageWatchItem
from app.modules.jobs import tasks, watches
from tests import factories

PAGE = "https://kariyer.ornekbanka.example/acik-pozisyonlar"
ROBOTS = "https://kariyer.ornekbanka.example/robots.txt"


def listing(*jobs: tuple[str, str]) -> str:
    links = "".join(f'<li><a href="{href}">{title}</a></li>' for href, title in jobs)
    return (
        "<html><head><title>Kariyer</title><script>var a = '<a href=\\'/x\\'>gizli</a>';</script></head>"
        '<body><nav><a href="/">Ana sayfa</a><a href="/hakkimizda">Hakkımızda</a></nav>'
        f"<h1>Açık pozisyonlar</h1><ul>{links}</ul></body></html>"
    )


FIRST = listing(("/pozisyon/1", "Kredi Analisti"), ("/pozisyon/2", "Şube Yetkilisi"))
SECOND = listing(
    ("/pozisyon/1", "Kredi Analisti"),
    ("/pozisyon/2", "Şube Yetkilisi"),
    ("/pozisyon/3?utm_source=site", "Siber Güvenlik Uzmanı"),
    ("/pozisyon/4", "Yazılım Geliştirici"),
)
SHELL = '<html><body><app-root></app-root><script src="main.js"></script></body></html>'
NAV = '<nav><a href="/">Ana sayfa</a><a href="/hakkimizda">Hakkımızda</a></nav>'
GREENHOUSE_EMBED = '<script src="https://boards.greenhouse.io/embed/job_board/js?for=ornekbanka"></script>'


def app_shell(*jobs: tuple[str, str], extra: str = "", links: str = "") -> str:
    """İlanlarını tarayıcıda çizen sayfa: görünürde yalnız menü, ilanlar `__NEXT_DATA__` içinde."""
    rows = [
        {"id": n, "title": title, "url": href, "location": "İstanbul"} for n, (href, title) in enumerate(jobs)
    ]
    data = json.dumps({"props": {"pageProps": {"jobs": rows}}}, ensure_ascii=False)
    return (
        f'<html><body>{NAV}{links}<div id="__next"></div>'
        f'<script id="__NEXT_DATA__" type="application/json">{data}</script>{extra}</body></html>'
    )


EMBEDDED_FIRST = app_shell(("/p/1", "Kredi Analisti"), ("/p/2", "Şube Yetkilisi"), ("/p/3", "Hazine Uzmanı"))
EMBEDDED_SECOND = app_shell(
    ("/p/1", "Kredi Analisti"),
    ("/p/2", "Şube Yetkilisi"),
    ("/p/3", "Hazine Uzmanı"),
    ("/p/4", "Siber Güvenlik Uzmanı"),
)


def serve(body: str, *, status: int = 200, content_type: str = "text/html; charset=utf-8") -> None:
    responses.reset()
    responses.get(ROBOTS, status=404)
    responses.get(PAGE, body=body, status=status, content_type=content_type)


def make_watch(user, **fields) -> PageWatch:
    data = watches.WatchInput(
        name=fields.pop("name", "Örnek Banka"),
        url=fields.pop("url", PAGE),
        interval_minutes=fields.pop("interval_minutes", 60),
        keywords=fields.pop("keywords", ""),
        notify_email=fields.pop("notify_email", True),
    )
    return watches.create_watch(user.id, data)


def new_titles(watch: PageWatch) -> list[str]:
    rows = db.session.scalars(watches.new_items_query(watch.user_id, watch.id))
    return sorted(item.title for item in rows)


def notification_count(user) -> int:
    return db.session.query(Notification).filter_by(user_id=user.id).count()


class TestSnapshot:
    def test_links_are_absolute_and_tracking_is_stripped(self):
        snapshot = page_watch.snapshot_from(SECOND, PAGE)
        assert snapshot.kind == "links"
        urls = {item.url for item in snapshot.items}
        assert "https://kariyer.ornekbanka.example/pozisyon/3" in urls
        assert "https://kariyer.ornekbanka.example/pozisyon/1" in urls

    def test_script_content_is_not_read_as_links(self):
        snapshot = page_watch.snapshot_from(FIRST, PAGE)
        assert all("gizli" not in item.title for item in snapshot.items)
        assert all(not item.url.endswith("/x") for item in snapshot.items)

    def test_non_http_and_fragment_links_are_skipped(self):
        body = (
            '<a href="mailto:ik@ornek.example">Bize yazın</a><a href="#ust">Yukarı çık</a>'
            '<a href="javascript:void(0)">Menüyü aç</a><a href="/ilan/9">Hazine Uzmanı</a>'
        )
        snapshot = page_watch.snapshot_from(body, PAGE)
        assert [item.title for item in snapshot.items] == ["Hazine Uzmanı"]

    def test_same_address_keeps_the_longest_text(self):
        body = '<a href="/ilan/9">Git</a><a href="/ilan/9">Hazine Uzmanı - İstanbul</a>'
        snapshot = page_watch.snapshot_from(body, PAGE)
        assert [item.title for item in snapshot.items] == ["Hazine Uzmanı - İstanbul"]

    def test_empty_javascript_shell_is_not_readable(self):
        snapshot = page_watch.snapshot_from(SHELL, PAGE)
        assert snapshot.items == []
        assert snapshot.readable is False

    def test_text_only_page_is_readable_and_hash_follows_the_text(self):
        first = page_watch.snapshot_from("<p>" + "Şu an açık pozisyon yok. " * 20 + "</p>", PAGE)
        second = page_watch.snapshot_from("<p>" + "Yeni pozisyon: Analist. " * 20 + "</p>", PAGE)
        assert first.kind == "text"
        assert first.readable is True
        assert first.text_hash != second.text_hash

    def test_json_list_becomes_items(self):
        jobs = '[{"id": 7, "title": "Veri Analisti", "url": "/is/7"}, {"id": 8, "name": "Denetçi"}]'
        body = '{"data": {"jobs": ' + jobs + "}}"
        snapshot = page_watch.snapshot_from(body, PAGE, is_json=True)
        assert snapshot.kind == "json"
        assert {item.title for item in snapshot.items} == {"Veri Analisti", "Denetçi"}
        assert snapshot.items[0].url == "https://kariyer.ornekbanka.example/is/7"

    def test_broken_html_does_not_raise(self):
        snapshot = page_watch.snapshot_from('<a href="/ilan/1">Uzman<a href="/ilan/2">Yönetici</', PAGE)
        assert {item.title for item in snapshot.items} >= {"Uzman"}


class TestCheckedUrl:
    @pytest.mark.parametrize("url", ["", "ftp://ornek.example/x", "javascript:alert(1)", "kariyer"])
    def test_rejects_non_web_addresses(self, app, url):
        with pytest.raises(DomainError):
            page_watch.checked_url(url)

    def test_rejects_sites_that_forbid_automated_reading(self, app):
        with pytest.raises(DomainError) as error:
            page_watch.checked_url("https://www.linkedin.com/jobs/search/?keywords=x")
        assert error.value.code == "watch_blocked_site"

    def test_rejects_private_addresses(self, app):
        with pytest.raises(DomainError):
            page_watch.checked_url("http://127.0.0.1:8000/admin")

    @responses.activate
    def test_robots_disallow_stops_the_fetch(self, app):
        responses.get(ROBOTS, body="User-agent: *\nDisallow: /", status=200)
        with pytest.raises(DomainError) as error:
            page_watch.fetch_snapshot(PAGE)
        assert error.value.code == "watch_robots"
        assert len(responses.calls) == 1


class TestCheck:
    @responses.activate
    def test_first_check_records_a_baseline_without_notifying(self, app, user, fake_mail):
        factories.make_mail_account(user)
        watch = make_watch(user)
        serve(FIRST)
        result = watches.check_watch(user.id, watch.id)
        assert result.ok
        assert result.baseline is True
        assert result.new_items == []
        assert watch.baseline_at is not None
        assert watch.last_status == "ok"
        assert new_titles(watch) == []
        assert fake_mail.sent == []
        assert notification_count(user) == 0

    @responses.activate
    def test_later_check_reports_only_new_links_and_sends_email(self, app, user, fake_mail):
        account = factories.make_mail_account(user)
        watch = make_watch(user)
        serve(FIRST)
        watches.check_watch(user.id, watch.id)
        serve(SECOND)
        result = watches.check_watch(user.id, watch.id)
        assert sorted(item.title for item in result.new_items) == [
            "Siber Güvenlik Uzmanı",
            "Yazılım Geliştirici",
        ]
        assert result.emailed is True
        assert new_titles(watch) == ["Siber Güvenlik Uzmanı", "Yazılım Geliştirici"]
        assert len(fake_mail.sent) == 1
        mail = fake_mail.sent[0]
        assert mail.to_email == account.email
        assert "2 yeni ilan" in mail.subject
        assert "Siber Güvenlik Uzmanı" in mail.body_text
        assert "https://kariyer.ornekbanka.example/pozisyon/3" in mail.body_text
        assert "Kredi Analisti" not in mail.body_text
        note = db.session.query(Notification).filter_by(user_id=user.id).one()
        assert note.kind == "jobs.page_watch"

    @responses.activate
    def test_repeat_check_does_not_report_the_same_links_again(self, app, user, fake_mail):
        factories.make_mail_account(user)
        watch = make_watch(user)
        serve(FIRST)
        watches.check_watch(user.id, watch.id)
        serve(SECOND)
        watches.check_watch(user.id, watch.id)
        result = watches.check_watch(user.id, watch.id)
        assert result.new_items == []
        assert result.message == "Yeni ilan yok."
        assert len(fake_mail.sent) == 1

    @responses.activate
    def test_keywords_limit_what_is_reported(self, app, user, fake_mail):
        factories.make_mail_account(user)
        watch = make_watch(user, keywords="GÜVENLİK, veri")
        serve(FIRST)
        watches.check_watch(user.id, watch.id)
        serve(SECOND)
        result = watches.check_watch(user.id, watch.id)
        assert [item.title for item in result.new_items] == ["Siber Güvenlik Uzmanı"]
        assert "Yazılım Geliştirici" not in fake_mail.sent[0].body_text
        # Süzgece takılan bağlantı da "bilinen" olur; sonraki denetimde yeniden değerlendirilmez.
        assert watches.check_watch(user.id, watch.id).new_items == []

    @responses.activate
    def test_without_mail_account_only_the_in_app_notification_is_created(self, app, user, fake_mail):
        watch = make_watch(user)
        serve(FIRST)
        watches.check_watch(user.id, watch.id)
        serve(SECOND)
        result = watches.check_watch(user.id, watch.id)
        assert len(result.new_items) == 2
        assert result.emailed is False
        assert fake_mail.sent == []
        assert notification_count(user) == 1

    @responses.activate
    def test_email_can_be_turned_off(self, app, user, fake_mail):
        factories.make_mail_account(user)
        watch = make_watch(user, notify_email=False)
        serve(FIRST)
        watches.check_watch(user.id, watch.id)
        serve(SECOND)
        assert watches.check_watch(user.id, watch.id).emailed is False
        assert fake_mail.sent == []

    @responses.activate
    def test_mail_failure_does_not_lose_the_found_items(self, app, user, fake_mail):
        factories.make_mail_account(user)
        watch = make_watch(user)
        serve(FIRST)
        watches.check_watch(user.id, watch.id)
        fake_mail.send_errors.append(RuntimeError("smtp kapalı"))
        serve(SECOND)
        result = watches.check_watch(user.id, watch.id)
        assert result.emailed is False
        assert len(new_titles(watch)) == 2
        assert "e-posta gönderilemedi" in (watch.last_error or "")

    @responses.activate
    def test_unreadable_page_is_reported_and_not_treated_as_baseline(self, app, user):
        watch = make_watch(user)
        serve(SHELL)
        result = watches.check_watch(user.id, watch.id)
        assert result.ok is False
        assert watch.last_status == "unreadable"
        assert watch.baseline_at is None
        assert "JavaScript" in result.message

    @responses.activate
    def test_http_error_keeps_known_items_and_schedules_the_next_check(self, app, user, fake_mail):
        watch = make_watch(user)
        serve(FIRST)
        watches.check_watch(user.id, watch.id)
        serve("yok", status=503)
        result = watches.check_watch(user.id, watch.id)
        assert result.ok is False
        assert watch.last_status == "error"
        assert watch.next_check_at > utcnow()
        assert db.session.query(PageWatchItem).filter_by(watch_id=watch.id).count() > 0
        # Sayfa geri geldiğinde eski ilanlar yeni sayılmaz.
        serve(FIRST)
        assert watches.check_watch(user.id, watch.id).new_items == []

    @responses.activate
    def test_text_only_page_reports_a_change(self, app, user, fake_mail):
        factories.make_mail_account(user)
        watch = make_watch(user)
        serve("<p>" + "Şu an açık pozisyon bulunmuyor. " * 12 + "</p>")
        assert watches.check_watch(user.id, watch.id).baseline is True
        serve("<p>" + "Hazine biriminde analist aranıyor. " * 12 + "</p>")
        result = watches.check_watch(user.id, watch.id)
        assert result.changed is True
        assert "sayfa değişti" in fake_mail.sent[0].subject

    def test_subject_cannot_carry_line_breaks(self, app, user):
        watch = PageWatch(user_id=user.id, name="Banka\r\nBcc: x@example.com", url=PAGE, keywords="")
        subject, _body = watches.build_email(watch, [])
        assert "\n" not in subject
        assert "\r" not in subject


class TestEmbeddedData:
    """İlanlarını tarayıcıda çizen sayfalar: HTML'e gömülü veri ve pano önerisi."""

    @responses.activate
    def test_js_shell_with_embedded_postings_is_watched(self, app, user, fake_mail):
        factories.make_mail_account(user)
        watch = make_watch(user)
        serve(EMBEDDED_FIRST)
        first = watches.check_watch(user.id, watch.id)

        assert first.ok
        assert first.baseline
        assert "gömülü veriden okundu (3 ilan" in first.message
        assert watch.page_kind == "embedded"
        assert watch.item_count == 5  # 3 ilan + 2 menü bağlantısı
        assert notification_count(user) == 0

        serve(EMBEDDED_SECOND)
        second = watches.check_watch(user.id, watch.id)
        assert [item.title for item in second.new_items] == ["Siber Güvenlik Uzmanı"]
        assert second.new_items[0].url == "https://kariyer.ornekbanka.example/p/4"
        assert len(fake_mail.sent) == 1
        assert len(responses.calls) == 2  # robots.txt + sayfa: başka hiçbir adres çekilmez

    @responses.activate
    def test_postings_appearing_in_embedded_data_are_reported(self, app, user, fake_mail):
        # Bağlantılarla izlenen sayfada ilanlar gömülü veride belirirse gerçek yeni ilan olabilir: yutulmaz.
        factories.make_mail_account(user)
        watch = make_watch(user)
        serve(f"<html><body>{NAV}</body></html>")
        assert watches.check_watch(user.id, watch.id).baseline
        assert watch.page_kind == "links"

        serve(EMBEDDED_FIRST)
        result = watches.check_watch(user.id, watch.id)
        assert result.ok
        assert len(result.new_items) == 3
        assert watch.page_kind == "embedded"
        assert notification_count(user) == 1

        serve(EMBEDDED_SECOND)
        assert [item.title for item in watches.check_watch(user.id, watch.id).new_items] == [
            "Siber Güvenlik Uzmanı"
        ]
        assert notification_count(user) == 2

    @responses.activate
    def test_many_embedded_postings_appearing_at_once_are_summarised_not_listed(self, app, user, fake_mail):
        factories.make_mail_account(user)
        watch = make_watch(user)
        serve(f"<html><body>{NAV}</body></html>")
        watches.check_watch(user.id, watch.id)
        serve(app_shell(*[(f"/p/{n}", f"Uzman {n}") for n in range(40)]))
        result = watches.check_watch(user.id, watch.id)
        assert result.new_items == []
        assert result.changed is True
        assert "Tek tek listelenmedi" in result.message

    @responses.activate
    def test_link_already_known_is_not_reported_again_when_it_also_appears_in_the_data(self, app, user):
        links = '<ul><li><a href="/p/1">Kredi Analisti - İstanbul</a></li></ul>'
        watch = make_watch(user)
        serve(app_shell(("/p/1", "Kredi Analisti"), ("/p/2", "Şube"), ("/p/3", "Hazine"), links=links))
        watches.check_watch(user.id, watch.id)
        rows = db.session.query(PageWatchItem).filter_by(watch_id=watch.id).all()
        assert sorted(item.url.rsplit("/", 1)[-1] for item in rows) == ["", "1", "2", "3", "hakkimizda"]

    @responses.activate
    def test_unreadable_page_mentions_the_board_it_embeds(self, app, user):
        watch = make_watch(user)
        serve(f"<html><body><div id='grnhse_app'></div>{GREENHOUSE_EMBED}</body></html>")
        result = watches.check_watch(user.id, watch.id)

        assert result.ok is False
        assert watch.last_status == "unreadable"
        assert watch.baseline_at is None
        assert "JavaScript" in result.message
        assert "takip edilemez" in result.message
        assert "Greenhouse" in result.message
        assert "pano: ornekbanka" in result.message
        assert "Şirket panoları" in result.message
        assert watch.last_error == watches.UNREADABLE_MESSAGE
        assert watch.notice.startswith(watches.BOARD_HINT_PREFIX)
        assert len(responses.calls) == 2  # pano çekilmez

    @responses.activate
    def test_readable_page_keeps_the_board_hint_as_a_note_and_drops_it_when_gone(self, app, user):
        watch = make_watch(user)
        serve(
            app_shell(
                ("/p/1", "Kredi Analisti"), ("/p/2", "Şube"), ("/p/3", "Hazine"), extra=GREENHOUSE_EMBED
            )
        )
        result = watches.check_watch(user.id, watch.id)
        assert result.ok
        assert "Greenhouse" in result.message  # ekleme sonucunda hemen söylenir
        assert "Greenhouse" in watch.notice
        assert len(watch.notice) <= 300
        assert watch.last_error is None

        again = watches.check_watch(user.id, watch.id)
        assert again.message == "Yeni ilan yok."
        assert "Greenhouse" in watch.notice

        serve(EMBEDDED_FIRST)
        watches.check_watch(user.id, watch.id)
        assert watch.notice is None

    @responses.activate
    def test_hint_says_when_the_board_is_already_listed(self, app, user):
        factories.make_ats_board(ats_type="greenhouse", slug="OrnekBanka")
        watch = make_watch(user)
        serve(FIRST.replace("</body>", GREENHOUSE_EMBED + "</body>"))
        watches.check_watch(user.id, watch.id)
        assert "zaten var" in watch.notice
        assert watch.page_kind == "links"

    @responses.activate
    def test_recognised_but_unsupported_system_is_named_without_the_boards_page(self, app, user, monkeypatch):
        monkeypatch.setattr(
            page_watch.detect,
            "detect_in_text",
            lambda text: page_watch.detect.AtsMatch("bilinmeyen_ats", "ornek"),
        )
        watch = make_watch(user)
        serve(FIRST)
        watches.check_watch(user.id, watch.id)
        assert "Bilinmeyen Ats" in watch.notice
        assert "eklenemiyor" in watch.notice
        assert "Şirket panoları" not in watch.notice

    @responses.activate
    def test_hint_never_replaces_the_pages_own_notice(self, app, user):
        watch = make_watch(user)
        serve(FIRST.replace("</body>", GREENHOUSE_EMBED + "</body>"))
        watches.check_watch(user.id, watch.id)
        watch.notice = watches.UNSTABLE_NOTICE
        db.session.commit()
        watches.check_watch(user.id, watch.id)
        assert watch.notice == watches.UNSTABLE_NOTICE

    @responses.activate
    def test_hostile_embedded_data_is_recorded_as_a_normal_check(self, app, user):
        watch = make_watch(user)
        hostile = '<script type="application/json">' + "[" * 100_000 + "</script>"
        serve(FIRST.replace("</body>", hostile + "</body>"))
        result = watches.check_watch(user.id, watch.id)
        assert result.ok
        assert watch.page_kind == "links"
        assert watch.item_count == 4


class TestHostilePages:
    """Sayfa içeriği bizim denetimimizde değildir: bildirim seli ve bozuk içerik takibi bozmamalı."""

    @staticmethod
    def rotating(token: str, count: int = 30) -> str:
        return listing(*[(f"/pozisyon/{n}?sid={token}", f"Pozisyon {n}") for n in range(count)])

    @responses.activate
    @pytest.mark.parametrize("count", [5, 15, 30])
    def test_links_that_change_on_every_request_stop_notifying(self, app, user, fake_mail, count):
        factories.make_mail_account(user)
        watch = make_watch(user)
        serve(self.rotating("t0", count))
        watches.check_watch(user.id, watch.id)
        for number in range(1, 4):
            serve(self.rotating(f"t{number}", count))
            assert watches.check_watch(user.id, watch.id).ok
        sent_so_far = len(fake_mail.sent)
        assert sent_so_far <= 2
        assert watch.notice == watches.UNSTABLE_NOTICE
        assert watches.UNSTABLE_NOTICE in fake_mail.sent[-1].body_text
        for number in range(4, 12):
            serve(self.rotating(f"t{number}", count))
            result = watches.check_watch(user.id, watch.id)
            assert result.new_items == []
            assert result.emailed is False
        assert len(fake_mail.sent) == sent_so_far
        assert notification_count(user) == sent_so_far

    @responses.activate
    def test_rotating_links_next_to_many_stable_ones_stop_notifying(self, app, user, fake_mail):
        factories.make_mail_account(user)
        watch = make_watch(user)
        stable = [(f"/kurumsal/{n}", f"Kurumsal sayfa {n}") for n in range(60)]

        def page(token: str) -> str:
            return listing(*stable, *[(f"/pozisyon/{n}?sid={token}", f"Pozisyon {n}") for n in range(20)])

        for number in range(5):
            serve(page(f"t{number}"))
            watches.check_watch(user.id, watch.id)
        # İlk küme taban çizgisinin küçük bir parçası olduğu için saptama bir denetim gecikir:
        # iki liste + bir "duraklatıldı" özeti, sonra sessizlik.
        sent_so_far = len(fake_mail.sent)
        assert sent_so_far <= 3
        assert watch.notice == watches.UNSTABLE_NOTICE
        for number in range(5, 14):
            serve(page(f"t{number}"))
            watches.check_watch(user.id, watch.id)
        assert len(fake_mail.sent) == sent_so_far

    @responses.activate
    def test_reporting_resumes_when_links_become_stable_again(self, app, user, fake_mail):
        watch = make_watch(user)
        for number in range(5):
            serve(self.rotating(f"t{number}", 6))
            watches.check_watch(user.id, watch.id)
        assert watch.notice == watches.UNSTABLE_NOTICE
        steady = [(f"/pozisyon/{n}", f"Pozisyon {n}") for n in range(6)]
        serve(listing(*steady))
        watches.check_watch(user.id, watch.id)  # yeni düzen: adresler artık sabit
        serve(listing(*steady, ("/pozisyon/yeni", "Hazine Uzmanı")))
        watches.check_watch(user.id, watch.id)
        serve(listing(*steady, ("/pozisyon/yeni", "Hazine Uzmanı"), ("/pozisyon/yeni-2", "Risk Analisti")))
        result = watches.check_watch(user.id, watch.id)
        assert [item.title for item in result.new_items] == ["Risk Analisti"]
        assert watch.notice is None

    @responses.activate
    def test_a_posting_that_comes_and_goes_does_not_silence_the_watch(self, app, user):
        watch = make_watch(user)
        serve(FIRST)
        watches.check_watch(user.id, watch.id)
        serve(
            listing(
                ("/pozisyon/1", "Kredi Analisti"),
                ("/pozisyon/2", "Şube Yetkilisi"),
                ("/pozisyon/7", "Denetçi"),
            )
        )
        assert len(watches.check_watch(user.id, watch.id).new_items) == 1
        serve(
            listing(
                ("/pozisyon/1", "Kredi Analisti"), ("/pozisyon/2", "Şube Yetkilisi"), ("/pozisyon/8", "Uzman")
            )
        )
        assert len(watches.check_watch(user.id, watch.id).new_items) == 1
        assert watch.notice is None

    @responses.activate
    def test_postings_that_replace_each_other_keep_being_reported(self, app, user):
        """Tek açık pozisyonu olan sayfa: her yeni ilan öncekinin yerine gelir; adresler sabittir."""
        watch = make_watch(user)
        menu = [("/hakkimizda", "Hakkımızda"), ("/iletisim", "İletişim")]
        serve(listing(*menu, ("/pozisyon/0", "Pozisyon 0")))
        watches.check_watch(user.id, watch.id)
        for number in range(1, 6):
            page = listing(*menu, (f"/pozisyon/{number}", f"Pozisyon {number}"))
            serve(page)
            result = watches.check_watch(user.id, watch.id)
            assert [item.title for item in result.new_items] == [f"Pozisyon {number}"]
            for _ in range(2):  # ilan birkaç denetim boyunca sayfada kalır
                serve(page)
                watches.check_watch(user.id, watch.id)
        assert watch.notice is None

    @responses.activate
    def test_first_links_on_a_text_page_are_announced_even_after_a_recent_notification(
        self, app, user, fake_mail
    ):
        factories.make_mail_account(user)
        watch = make_watch(user)
        serve("<p>" + "Şu anda açık pozisyonumuz bulunmamaktadır. " * 10 + "</p>")
        watches.check_watch(user.id, watch.id)
        serve("<p>" + "Yeni pozisyonlar yakında yayımlanacak. " * 10 + "</p>")
        assert watches.check_watch(user.id, watch.id).changed is True
        serve(FIRST)
        result = watches.check_watch(user.id, watch.id)
        assert result.changed is True
        assert "ilk kez bağlantılar" in result.message
        assert len(fake_mail.sent) == 2

    @responses.activate
    def test_all_links_disappearing_says_so(self, app, user):
        watch = make_watch(user)
        serve(FIRST)
        watches.check_watch(user.id, watch.id)
        serve("<p>" + "Şu anda açık pozisyonumuz bulunmamaktadır. " * 10 + "</p>")
        result = watches.check_watch(user.id, watch.id)
        assert result.changed is True
        assert "tümü kalktı" in result.message

    @responses.activate
    def test_overlapping_check_is_not_recorded_as_an_error(self, app, user, monkeypatch):
        from sqlalchemy.exc import IntegrityError

        watch = make_watch(user)
        serve(FIRST)
        watches.check_watch(user.id, watch.id)

        def collide(*_args, **_kwargs):
            raise IntegrityError("INSERT", {}, Exception("UNIQUE constraint failed"))

        monkeypatch.setattr(watches, "_check", collide)
        result = watches.check_watch(user.id, watch.id)
        assert result.ok is True
        assert "başka bir denetimde" in result.message
        assert watch.last_status == "ok"
        assert watch.last_error is None

    def test_changing_the_url_forgets_the_last_notification_time(self, app, user):
        watch = make_watch(user)
        watch.last_found_at = utcnow()
        db.session.commit()
        watches.update_watch(
            user.id,
            watch.id,
            watches.WatchInput(name=watch.name, url="https://kariyer.ornek-banka.example/yeni"),
        )
        assert watch.last_found_at is None
        assert watch.baseline_at is None

    @responses.activate
    def test_many_links_changing_at_once_is_announced_not_swallowed(self, app, user, fake_mail):
        factories.make_mail_account(user)
        watch = make_watch(user)
        menu = [(f"/kurumsal/{n}", f"Kurumsal sayfa {n}") for n in range(20)]
        serve(listing(*menu, *[(f"/eski/{n}", f"Eski Pozisyon {n}") for n in range(30)]))
        watches.check_watch(user.id, watch.id)
        serve(listing(*menu, *[(f"/yeni/{n}", f"Yeni Pozisyon {n}") for n in range(30)]))
        result = watches.check_watch(user.id, watch.id)
        assert result.new_items == []
        assert result.changed is True
        assert len(fake_mail.sent) == 1
        assert "30 yeni bağlantı" in fake_mail.sent[0].body_text
        assert notification_count(user) == 1
        # Not, sonraki sorunsuz denetimde de durur.
        watches.check_watch(user.id, watch.id)
        assert "30 yeni bağlantı" in (watch.notice or "")
        assert watch.last_error is None

    @responses.activate
    def test_keyword_matches_are_listed_even_when_most_links_change(self, app, user, fake_mail):
        factories.make_mail_account(user)
        watch = make_watch(user, keywords="güvenlik")
        menu = [(f"/kurumsal/{n}", f"Kurumsal sayfa {n}") for n in range(20)]
        serve(listing(*menu, *[(f"/eski/{n}", f"Eski Pozisyon {n}") for n in range(30)]))
        watches.check_watch(user.id, watch.id)
        fresh = [(f"/yeni/{n}", f"Yeni Pozisyon {n}") for n in range(29)]
        serve(listing(*menu, *fresh, ("/yeni/guvenlik", "Siber Güvenlik Uzmanı")))
        result = watches.check_watch(user.id, watch.id)
        assert [item.title for item in result.new_items] == ["Siber Güvenlik Uzmanı"]
        assert "Siber Güvenlik Uzmanı" in fake_mail.sent[0].body_text

    @responses.activate
    def test_links_appearing_on_a_page_that_had_none_are_not_listed_one_by_one(self, app, user, fake_mail):
        factories.make_mail_account(user)
        watch = make_watch(user)
        serve("<p>" + "Sitemiz bakımda, lütfen daha sonra yeniden deneyin. " * 10 + "</p>")
        watches.check_watch(user.id, watch.id)
        serve(FIRST)
        result = watches.check_watch(user.id, watch.id)
        assert result.new_items == []
        assert result.changed is True
        assert "Ana sayfa" not in fake_mail.sent[0].body_text
        serve(SECOND)
        assert len(watches.check_watch(user.id, watch.id).new_items) == 2

    @responses.activate
    def test_a_few_new_links_on_a_large_page_are_still_reported(self, app, user, fake_mail):
        watch = make_watch(user)
        base = [(f"/pozisyon/{n}", f"Pozisyon {n}") for n in range(30)]
        serve(listing(*base))
        watches.check_watch(user.id, watch.id)
        serve(listing(*base, *[(f"/pozisyon/yeni-{n}", f"Yeni Pozisyon {n}") for n in range(5)]))
        assert len(watches.check_watch(user.id, watch.id).new_items) == 5

    @responses.activate
    def test_rows_do_not_grow_without_bound(self, app, user, monkeypatch):
        monkeypatch.setattr(watches, "MAX_ROWS_PER_WATCH", 70)
        watch = make_watch(user)
        for token in ("a", "b", "c", "d", "e"):
            serve(self.rotating(token))
            watches.check_watch(user.id, watch.id)
        assert db.session.query(PageWatchItem).filter_by(watch_id=watch.id).count() <= 70

    @responses.activate
    def test_same_link_listed_twice_is_stored_once(self, app, user):
        watch = make_watch(user)
        serve(listing(("/pozisyon/1", "Analist"), ("/pozisyon/1?utm_source=x", "Analist (yeni)")))
        assert watches.check_watch(user.id, watch.id).ok
        assert (
            db.session.query(PageWatchItem)
            .filter_by(watch_id=watch.id, url=PAGE.rsplit("/", 1)[0] + "/pozisyon/1")
            .count()
            == 1
        )

    @responses.activate
    def test_changing_text_page_notifies_at_most_once_a_day(self, app, user, fake_mail):
        factories.make_mail_account(user)
        watch = make_watch(user)
        for number in range(4):
            serve("<p>" + f"Sayaç {number}: şu an açık pozisyon bulunmuyor. " * 12 + "</p>")
            watches.check_watch(user.id, watch.id)
        assert len(fake_mail.sent) == 1
        assert notification_count(user) == 1

    @responses.activate
    def test_text_change_inside_the_quiet_day_is_reported_later_not_lost(self, app, user, fake_mail):
        factories.make_mail_account(user)
        watch = make_watch(user)
        for text in ("Açık pozisyon yok.", "Analist aranıyor.", "Analist ve denetçi aranıyor."):
            serve("<p>" + f"{text} " * 20 + "</p>")
            watches.check_watch(user.id, watch.id)
        assert len(fake_mail.sent) == 1
        # Bir gün geçti: sayfa aynı kalsa da bildirilmemiş değişiklik bu kez haber verilir.
        watch.last_found_at = utcnow() - timedelta(hours=25)
        db.session.commit()
        assert watches.check_watch(user.id, watch.id).changed is True
        assert len(fake_mail.sent) == 2
        assert watches.check_watch(user.id, watch.id).changed is False

    @responses.activate
    def test_json_with_a_broken_character_is_handled_and_rescheduled(self, app, user):
        watch = make_watch(user, interval_minutes=60)
        serve('[{"id": 1, "title": "Uzman \\ud83d"}]', content_type="application/json")
        assert watches.check_due() != []
        assert watch.last_checked_at is not None
        assert watch.next_check_at > utcnow() + timedelta(minutes=50)
        assert watches.check_due() == []

    def test_deeply_nested_json_does_not_raise(self):
        snapshot = page_watch.snapshot_from("[" * 200_000, PAGE, is_json=True)
        assert snapshot.items == []

    @responses.activate
    def test_unexpected_error_is_recorded_and_the_watch_is_rescheduled(self, app, user, monkeypatch):
        watch = make_watch(user, interval_minutes=60)

        def boom(*_args, **_kwargs):
            raise RuntimeError("beklenmeyen")

        monkeypatch.setattr(page_watch, "fetch_snapshot", boom)
        result = watches.check_watch(user.id, watch.id)
        assert result.ok is False
        assert watch.last_status == "error"
        assert "beklenmeyen bir hata" in (watch.last_error or "")
        assert watch.next_check_at > utcnow() + timedelta(minutes=50)
        assert watches.check_due() == []


class TestSchedule:
    @responses.activate
    def test_one_user_cannot_take_the_whole_run(self, app, user, other_user, monkeypatch):
        monkeypatch.setattr(watches, "MAX_CHECKS_PER_USER_PER_RUN", 2)
        for number in range(4):
            make_watch(user, url=f"{PAGE}?n={number}", name=f"Takip {number}")
        theirs = make_watch(other_user)
        responses.get(ROBOTS, status=404)
        responses.get(PAGE, body=FIRST)
        results = watches.check_due()
        assert len(results) == 3
        assert theirs.id in {result.watch_id for result in results}
        assert len(watches.check_due()) == 2

    def test_run_stops_when_its_time_budget_is_spent(self, app, user, monkeypatch):
        make_watch(user)
        monkeypatch.setattr(watches, "RUN_BUDGET_SECONDS", -1.0)
        assert watches.check_due() == []

    def test_shorter_interval_takes_effect_immediately(self, app, user):
        watch = make_watch(user, interval_minutes=1440)
        now = utcnow()
        watch.last_checked_at = now
        watch.next_check_at = now + timedelta(minutes=1440)
        db.session.commit()
        watches.update_watch(
            user.id, watch.id, watches.WatchInput(name="Örnek Banka", url=PAGE, interval_minutes=30)
        )
        assert watch.next_check_at <= now + timedelta(minutes=30)

    def test_longer_interval_does_not_bring_the_check_forward_or_push_it(self, app, user):
        watch = make_watch(user, interval_minutes=30)
        due = utcnow() + timedelta(minutes=10)
        watch.last_checked_at = utcnow() - timedelta(minutes=20)
        watch.next_check_at = due
        db.session.commit()
        watches.update_watch(
            user.id, watch.id, watches.WatchInput(name="Örnek Banka", url=PAGE, interval_minutes=1440)
        )
        assert watch.next_check_at == due

    @responses.activate
    def test_only_due_and_enabled_watches_are_checked(self, app, user, other_user):
        due = make_watch(user)
        later = make_watch(user, url=PAGE + "?sayfa=2", name="Sonra")
        paused = make_watch(other_user, name="Duraklatılmış")
        later.next_check_at = utcnow() + timedelta(hours=2)
        paused.enabled = False
        db.session.commit()
        serve(FIRST)
        results = watches.check_due()
        assert [result.watch_id for result in results] == [due.id]
        assert later.last_checked_at is None
        assert paused.last_checked_at is None

    @responses.activate
    def test_check_reschedules_by_the_chosen_interval(self, app, user):
        watch = make_watch(user, interval_minutes=180)
        serve(FIRST)
        tasks.check_page_watches()
        remaining = watch.next_check_at - utcnow()
        assert timedelta(minutes=170) < remaining <= timedelta(minutes=180)
        assert watches.check_due() == []

    @responses.activate
    def test_deactivated_users_are_skipped(self, app, user):
        make_watch(user)
        user.is_active = False
        db.session.commit()
        serve(FIRST)
        assert watches.check_due() == []


class TestRules:
    def test_same_page_cannot_be_added_twice(self, app, user):
        make_watch(user)
        with pytest.raises(DomainError) as error:
            make_watch(user, name="Yine")
        assert error.value.code == "watch_duplicate"

    def test_two_users_can_watch_the_same_page(self, app, user, other_user):
        make_watch(user)
        assert make_watch(other_user).user_id == other_user.id

    def test_unknown_interval_is_rejected(self, app, user):
        with pytest.raises(DomainError):
            make_watch(user, interval_minutes=7)

    def test_limit_per_user(self, app, user, monkeypatch):
        monkeypatch.setattr(watches, "MAX_WATCHES_PER_USER", 2)
        make_watch(user, url=PAGE + "?a=1")
        make_watch(user, url=PAGE + "?a=2")
        with pytest.raises(DomainError) as error:
            make_watch(user, url=PAGE + "?a=3")
        assert error.value.code == "watch_limit"

    @responses.activate
    def test_changing_the_address_resets_the_baseline(self, app, user):
        watch = make_watch(user)
        serve(FIRST)
        watches.check_watch(user.id, watch.id)
        data = watches.WatchInput(name="Örnek Banka", url=PAGE + "?birim=bt", interval_minutes=60)
        watches.update_watch(user.id, watch.id, data)
        assert watch.baseline_at is None
        assert db.session.query(PageWatchItem).filter_by(watch_id=watch.id).count() == 0

    @responses.activate
    def test_delete_removes_items(self, app, user):
        watch = make_watch(user)
        serve(FIRST)
        watches.check_watch(user.id, watch.id)
        watches.delete_watch(user.id, watch.id)
        assert db.session.query(PageWatch).count() == 0
        assert db.session.query(PageWatchItem).count() == 0


class TestRoutes:
    def test_pages_need_a_login(self, client):
        assert client.get("/jobs/watches").status_code in (302, 401)

    def test_empty_list_explains_the_feature(self, client, user, login):
        login(client, user)
        response = client.get("/jobs/watches")
        assert response.status_code == 200
        assert "Henüz takip edilen sayfa yok" in response.text
        assert "Posta hesabı ekleyin" in response.text

    @responses.activate
    def test_add_checks_the_page_immediately(self, client, user, login):
        login(client, user)
        serve(FIRST)
        response = client.post(
            "/jobs/watches",
            data={"name": "Örnek Banka", "url": PAGE, "interval_minutes": "360", "notify_email": "y"},
            follow_redirects=True,
        )
        assert response.status_code == 200
        watch = db.session.query(PageWatch).one()
        assert watch.user_id == user.id
        assert watch.interval_minutes == 360
        assert watch.baseline_at is not None
        assert "bağlantı bilinen sayıldı" in response.text

    @responses.activate
    def test_add_tells_when_the_page_cannot_be_read(self, client, user, login):
        login(client, user)
        serve(SHELL)
        response = client.post(
            "/jobs/watches",
            data={"name": "Tek sayfa uygulaması", "url": PAGE, "interval_minutes": "60"},
            follow_redirects=True,
        )
        assert "takip edilemez" in response.text

    @responses.activate
    def test_add_tells_which_board_an_unreadable_page_uses(self, client, user, login):
        login(client, user)
        serve(f"<html><body><div id='grnhse_app'></div>{GREENHOUSE_EMBED}</body></html>")
        response = client.post(
            "/jobs/watches",
            data={"name": "Gömülü pano", "url": PAGE, "interval_minutes": "60"},
            follow_redirects=True,
        )
        assert "takip edilemez" in response.text
        assert "Greenhouse üzerinden yayımlıyor gibi görünüyor (pano: ornekbanka)" in response.text
        assert 'href="/jobs/boards"' in response.text
        listing_page = client.get("/jobs/watches").text
        assert "Okunamıyor" in listing_page
        assert "Şirket panolarını aç" in listing_page

    @responses.activate
    def test_add_and_pages_show_that_embedded_data_is_read(self, client, user, login):
        login(client, user)
        serve(EMBEDDED_FIRST)
        response = client.post(
            "/jobs/watches",
            data={"name": "Tek sayfa uygulaması", "url": PAGE, "interval_minutes": "60"},
            follow_redirects=True,
        )
        assert "gömülü veriden okundu (3 ilan" in response.text
        assert "Sayfaya gömülü ilan verisi" in response.text
        assert "İlanlar sayfaya gömülü veriden okunuyor." in client.get("/jobs/watches").text

    def test_add_rejects_blocked_sites(self, client, user, login):
        login(client, user)
        response = client.post(
            "/jobs/watches",
            data={"name": "LinkedIn", "url": "https://www.linkedin.com/jobs/", "interval_minutes": "60"},
            follow_redirects=True,
        )
        assert "otomatik okumaya izin vermiyor" in response.text
        assert db.session.query(PageWatch).count() == 0

    @responses.activate
    def test_detail_lists_new_items_and_check_now_works(self, client, user, login):
        login(client, user)
        watch = make_watch(user)
        serve(FIRST)
        watches.check_watch(user.id, watch.id)
        serve(SECOND)
        response = client.post(f"/jobs/watches/{watch.id}/check", follow_redirects=True)
        assert "2 yeni ilan bulundu" in response.text
        assert "Siber Güvenlik Uzmanı" in response.text
        assert 'href="https://kariyer.ornekbanka.example/pozisyon/3"' in response.text
        assert "Örnek Banka" in client.get("/jobs/watches").text

    def test_settings_can_be_changed(self, client, user, login):
        login(client, user)
        watch = make_watch(user)
        response = client.post(
            f"/jobs/watches/{watch.id}",
            data={"name": "Yeni ad", "url": PAGE, "interval_minutes": "1440", "keywords": "analist; uzman"},
        )
        assert response.status_code == 302
        assert watch.name == "Yeni ad"
        assert watch.interval_minutes == 1440
        assert watch.keywords == "analist, uzman"
        assert watch.notify_email is False

    def test_toggle_and_delete(self, client, user, login):
        login(client, user)
        watch = make_watch(user)
        client.post(f"/jobs/watches/{watch.id}/toggle", data={"enabled": "0"})
        assert watch.enabled is False
        client.post(f"/jobs/watches/{watch.id}/toggle", data={"enabled": "1"})
        assert watch.enabled is True
        client.post(f"/jobs/watches/{watch.id}/delete")
        assert db.session.query(PageWatch).count() == 0

    def test_item_titles_from_the_page_are_escaped(self, client, user, login):
        login(client, user)
        watch = make_watch(user)
        watch.baseline_at = utcnow()
        db.session.add(
            PageWatchItem(
                user_id=user.id,
                watch_id=watch.id,
                key="k1",
                title="<img src=x onerror=alert(1)>",
                url="https://kariyer.ornekbanka.example/p/1",
                is_new=True,
            )
        )
        db.session.commit()
        response = client.get(f"/jobs/watches/{watch.id}")
        assert "<img src=x" not in response.text
        assert "&lt;img src=x" in response.text


class TestIsolation:
    def test_other_users_watch_is_not_visible_or_changeable(self, client, user, other_user, login):
        foreign = make_watch(other_user, name="Başkasının takibi")
        login(client, user)
        assert "Başkasının takibi" not in client.get("/jobs/watches").text
        assert client.get(f"/jobs/watches/{foreign.id}").status_code == 404
        for action in ("check", "toggle", "delete"):
            assert client.post(f"/jobs/watches/{foreign.id}/{action}").status_code == 404
        assert db.session.get(PageWatch, foreign.id) is not None
        assert foreign.enabled is True

    @responses.activate
    def test_notifications_go_only_to_the_owner(self, app, user, other_user, fake_mail):
        mine = factories.make_mail_account(user)
        factories.make_mail_account(other_user)
        watch = make_watch(user)
        serve(FIRST)
        watches.check_watch(user.id, watch.id)
        serve(SECOND)
        watches.check_watch(user.id, watch.id)
        assert [mail.to_email for mail in fake_mail.sent] == [mine.email]
        assert notification_count(other_user) == 0

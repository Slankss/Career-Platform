"""E-posta uyarıları servis katmanında: yeni gönderenler, okuma sınırı, kesilen iletiler ve özel görünürlük.

Posta kutusu sahtedir (`fake_mail`); ağ kullanılmaz. Örnek iletiler elle yazılmıştır.
"""

from __future__ import annotations

import quopri

import pytest
from sqlalchemy import select

from app.core.enums import Visibility
from app.extensions import db
from app.integrations import mail
from app.integrations.job_sources import email_alerts
from app.integrations.mail.imap import decode_body
from app.models.job import JobPosting
from app.modules.jobs import alerts, bridge, ingest, service
from app.modules.jobs.forms import AlertSettingsForm
from tests import factories
from tests.modules.jobs.conftest import make_normalized

GLASSDOOR_LINK = (
    "https://click.mail.glassdoor.com/track/click?upn=abc&amp;url=https%3A%2F%2Fwww.glassdoor.com"
    "%2Fjob-listing%2Fveri-analisti-JV_KO0%2C13.htm%3Fjl%3D1010116324041%26utm_source%3Djobalert"
)
GLASSDOOR_HTML = f"""<html><body><table>
<tr><td><a href="{GLASSDOOR_LINK}">Veri Analisti</a></td></tr>
<tr><td>Örnek Teknoloji · İstanbul (Hibrit)</td></tr>
<tr><td>₺60.000 - ₺80.000 aylık</td></tr>
<tr><td>Easy Apply</td></tr>
<tr><td><a href="https://www.glassdoor.com/profile/unsubscribe.htm?token=abc">Abonelikten çık</a></td></tr>
</table></body></html>"""


def _digest_mail(count: int) -> tuple[bytes, bytes]:
    """Çok kartlı, `multipart/alternative` bir uyarı iletisi: (üstbilgi, ham MIME gövde)."""
    link = "https://www.linkedin.com/comm/jobs/view/{}/?trackingId=t"
    cards = "".join(
        f'<tr><td style="{"x" * 9000}"><a href="{link.format(4_200_000_000 + i)}">Uzman {i}</a></td></tr>'
        f"<tr><td>Şirket {i} · Ankara, Türkiye</td></tr>"
        for i in range(count)
    )
    html = f"<html><body><table>{cards}</table><p><a href='https://www.linkedin.com/help'>Help</a></p></body></html>"
    plain = "Yeni ilanlar\n" + "".join(
        f"\nUzman {i}\nŞirket {i}\nAnkara, Türkiye\nView job: {link.format(4_200_000_000 + i)}\n"
        for i in range(count)
    )
    part = b"\r\nContent-Transfer-Encoding: quoted-printable\r\n\r\n"
    body = (
        b"--sinir\r\nContent-Type: text/plain; charset=utf-8"
        + part
        + quopri.encodestring(plain.encode())
        + b"\r\n--sinir\r\nContent-Type: text/html; charset=utf-8"
        + part
        + quopri.encodestring(html.encode())
        + b"\r\n--sinir--\r\n"
    )
    return b'Content-Type: multipart/alternative; boundary="sinir"\r\n', body


@pytest.fixture
def account(user):
    account = factories.make_mail_account(user)
    alerts.save_settings(user.id, enabled=True, mail_account_id=account.id, senders=[])
    return account


class TestNewSenders:
    def test_new_alert_sources_are_owner_only(self):
        assert frozenset(email_alerts.ALERT_SOURCES.values()) == ingest.OWNER_ONLY_SOURCES
        for source in (
            "glassdoor_alert",
            "yenibiris_alert",
            "eleman_alert",
            "youthall_alert",
            "toptalent_alert",
            "secretcv_alert",
            "isinolsun_alert",
        ):
            assert source in ingest.OWNER_ONLY_SOURCES

    def test_new_alert_sources_never_enter_the_shared_catalogue(self, app):
        jobs = [
            make_normalized(source, number, title=f"Uyarı ilanı {number}")
            for number, source in enumerate(sorted(email_alerts.ALERT_SOURCES.values()), start=1)
        ]
        stats = ingest.upsert_jobs(jobs)

        assert (stats.created, stats.skipped) == (0, len(jobs))
        assert db.session.scalars(select(JobPosting)).first() is None

    def test_every_alert_source_has_a_turkish_label(self, app):
        for source in email_alerts.ALERT_SOURCES.values():
            assert service.source_label(source) == "E-posta uyarısı"

    def test_glassdoor_alert_is_read_without_listing_the_sender(
        self, client, user, other_user, account, fake_mail, login
    ):
        fake_mail.add_reply("noreply@glassdoor.com", "Veri analisti ilanları", body_html=GLASSDOOR_HTML)
        fake_mail.add_reply("sahte@glassdoor.com.evil.example", "Sahte", body_html=GLASSDOOR_HTML)
        result = alerts.scan(user.id)

        assert (result.mails, result.alerts, result.created) == (1, 1, 1)
        job = db.session.scalar(select(JobPosting))
        assert (job.owner_user_id, job.source, job.visibility) == (
            user.id,
            "glassdoor_alert",
            Visibility.PRIVATE,
        )
        # İzleme bağlantısı değil, içinde yazan asıl ilan adresi kaydedilir.
        assert job.url == "https://www.glassdoor.com/job-listing/veri-analisti-JV_KO0,13.htm?jl=1010116324041"
        assert (job.company_name, job.city, job.workplace_type.value) == (
            "Örnek Teknoloji",
            "İstanbul",
            "hybrid",
        )
        assert (job.salary_min, job.salary_max, job.salary_currency) == (60_000, 80_000, "TRY")
        assert job.salary_period.value == "month"
        assert job.tags == [email_alerts.EASY_APPLY_TAG]
        assert job.is_snippet is True
        assert "₺60.000 - ₺80.000 aylık" in job.description_text
        login(client, other_user)
        assert client.get(f"/jobs/{job.id}").status_code == 404
        assert service.search_jobs(other_user.id, job.title, 10) == []
        login(client, user)
        page = client.get(f"/jobs/{job.id}")
        assert page.status_code == 200
        assert "E-posta uyarısı" in page.get_data(as_text=True)

    @pytest.mark.parametrize(
        ("sender", "link", "source"),
        [
            ("ilan@yenibiris.com", "https://www.yenibiris.com/is-ilani/ik-uzmani/1216143", "yenibiris_alert"),
            ("b@mail.eleman.net", "https://www.eleman.net/is-ilani/garson-i4822694", "eleman_alert"),
            ("info@youthall.com", "https://www.youthall.com/tr/OrnekBank/staj_39", "youthall_alert"),
            ("hello@toptalent.co", "https://toptalent.co/ornek-gida-staj-118312", "toptalent_alert"),
            ("ilan@secretcv.com", "https://www.secretcv.com/1888978", "secretcv_alert"),
            ("x@isinolsun.com", "https://www.isinolsun.com/is-ilani/garson-987654", "isinolsun_alert"),
        ],
    )
    def test_turkish_sites_are_recognised_senders(self, user, account, fake_mail, sender, link, source):
        fake_mail.add_reply(sender, "Yeni ilan", body_text=f"Garson\nÖrnek Kafe\nİzmir\n{link}\n")
        assert alerts.scan(user.id).created == 1
        job = db.session.scalar(select(JobPosting))
        assert (job.source, job.owner_user_id, job.url) == (source, user.id, link)


class TestFetchLimit:
    def test_mailbox_is_asked_for_every_known_domain_and_the_larger_body(self, user, account, monkeypatch):
        seen: dict = {}

        class Mailbox:
            def search(self, **kwargs):
                seen.update(kwargs)
                return []

            def close(self):
                seen["closed"] = True

        monkeypatch.setattr(bridge, "open_mailbox", lambda _account: Mailbox())
        alerts.scan(user.id)

        assert set(email_alerts.ALERT_DOMAINS) <= set(seen["from_domains"])
        assert {"glassdoor.com", "glassdoor.com.tr", "toptalent.co"} <= set(seen["from_domains"])
        assert seen["body_bytes"] == alerts.ALERT_FETCH_BYTES
        assert seen["closed"] is True
        assert mail.ALERT_BODY_BYTES < alerts.ALERT_FETCH_BYTES <= mail.MAX_BODY_BYTES

    def test_large_digest_cut_at_the_limit_loses_no_job(self):
        """Gerçek yol: ham MIME gövde okuma sınırında kesilir, çözülür, ayrıştırılır."""
        header, body = _digest_mail(60)
        assert len(body) > alerts.ALERT_FETCH_BYTES

        def html_only(limit: int) -> list:
            return email_alerts.parse_linkedin(html=decode_body(header, body[:limit])[1])

        old, new = html_only(mail.ALERT_BODY_BYTES), html_only(alerts.ALERT_FETCH_BYTES)
        # Eski sınırda HTML daha erken kesilir; yeni sınır daha çok kart okur ve yarım kart üretmez.
        assert 0 < len(old) < len(new) < 60
        assert all(job.company_name == f"Şirket {job.title.split()[-1]}" for job in new)
        # Düz metin parçası iletide önce geldiği için tamdır: HTML'in eksikleri oradan tamamlanır.
        text, html = decode_body(header, body[: alerts.ALERT_FETCH_BYTES])
        jobs = email_alerts.parse_alert(sender="jobalerts-noreply@linkedin.com", html=html, text=text)
        assert len(jobs) == len({job.source_job_id for job in jobs}) == 60
        assert all(job.company_name == f"Şirket {job.title.split()[-1]}" for job in jobs)

    def test_scan_of_a_cut_mail_stores_each_job_once(self, user, account, fake_mail):
        header, body = _digest_mail(60)
        text, html = decode_body(header, body[: alerts.ALERT_FETCH_BYTES])
        fake_mail.add_reply("jobalerts-noreply@linkedin.com", "Yeni ilanlar", body_text=text, body_html=html)

        assert alerts.scan(user.id).created == 60
        assert alerts.scan(user.id).created == 0
        stored = db.session.scalars(select(JobPosting)).all()
        assert len({job.source_job_id for job in stored}) == 60
        assert all(job.company_name for job in stored)


class TestCopy:
    def test_page_and_form_list_the_supported_senders(self, client, user, login):
        factories.make_mail_account(user)
        login(client, user)
        page = client.get("/jobs/alerts").get_data(as_text=True)
        help_text = AlertSettingsForm.senders.kwargs["description"]

        for name in email_alerts.ALERT_SITE_NAMES:
            assert name in page
            assert name in help_text
        assert len(email_alerts.ALERT_SITE_NAMES) == len(set(email_alerts.ALERT_DOMAINS.values()))
        assert "kısa özet" in page

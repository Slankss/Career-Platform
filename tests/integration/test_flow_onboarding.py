"""Akış 6: yepyeni bir kullanıcı davetle kaydolur; her NAV sayfası boş durumda açılır ve panodaki
başlangıç listesi adım adım ilerler.
"""

from __future__ import annotations

import re

from flask import url_for

from app.core import nav
from app.extensions import db
from app.models import Application, MailAccount, Resume
from app.models.user import User
from app.modules.dashboard import service as dashboard_service
from tests import factories

PASSWORD = "uzun-bir-parola-cumlesi-2026"
PROGRESS_RE = re.compile(r"4 adımdan (\d) tamamlandı")


def _register(client, admin) -> User:
    invite = factories.make_invite(admin, email="zeynep@example.com")
    page = client.get(f"/auth/register/{invite.token}")
    assert page.status_code == 200
    done = client.post(
        f"/auth/register/{invite.token}",
        data={
            "display_name": "Zeynep Kaya",
            "email": "zeynep@example.com",
            "password": PASSWORD,
            "password_confirm": PASSWORD,
        },
    )
    assert done.status_code == 302, done.get_data(as_text=True)[:800]
    return db.session.query(User).filter_by(email="zeynep@example.com").one()


def _nav_urls(app, *, is_admin: bool) -> dict[str, str]:
    """Etkinlik çubuğu girdileri, kenar çubuğu bağlantıları ve GET komutları -> adres."""
    urls: dict[str, str] = {}
    with app.test_request_context():
        for entry in nav.nav_entries(is_admin):
            urls[entry.endpoint] = url_for(entry.endpoint)
            for link in entry.links:
                if link.admin_only and not is_admin:
                    continue
                urls[f"{link.endpoint}{dict(link.kwargs) or ''}"] = url_for(link.endpoint, **link.kwargs)
        for command in nav.commands(is_admin) if hasattr(nav, "commands") else ():
            if command.endpoint and command.method == "GET":
                urls.setdefault(f"cmd:{command.id}", url_for(command.endpoint, **command.kwargs))
    return urls


def _progress(client) -> int | None:
    html = client.get("/").get_data(as_text=True)
    match = PROGRESS_RE.search(html)
    return int(match.group(1)) if match else None


def test_new_user_sees_every_nav_page_empty_and_checklist_progresses(app, client, admin_user, other_user):
    # Başka bir kullanıcının verisi var; yeni kullanıcı hiçbirini görmemeli.
    foreign_company = factories.make_company(other_user, "Yabancı Şirket A.Ş.")
    factories.make_application(other_user, "Yabancı Başvuru")
    factories.make_resume(other_user, name="Yabancı CV")

    user = _register(client, admin_user)
    assert (user.is_admin, user.is_active) == (False, True)

    # --- Pano: boş durum ve 0/4 --------------------------------------------------------------------
    home = client.get("/")
    assert home.status_code == 200
    home_html = home.get_data(as_text=True)
    assert "Başlangıç adımları" in home_html
    assert _progress(client) == 0
    assert "Yabancı" not in home_html
    with app.test_request_context():
        board = dashboard_service.onboarding(user.id)
    assert [step.key for step in board.steps] == ["profile", "cv", "mail", "application"]
    for step in board.steps:
        assert step.url, step.key
        assert f'href="{step.url}"' in home_html, step.key
        assert client.get(step.url).status_code == 200, step.key

    # --- Her NAV sayfası boş durumda açılır -----------------------------------------------------------
    urls = _nav_urls(app, is_admin=False)
    assert len(urls) >= 30
    failures = {}
    for name, url in urls.items():
        response = client.get(url)
        html = response.get_data(as_text=True)
        if response.status_code != 200 or "Yabancı" in html:
            failures[name] = (url, response.status_code)
    assert failures == {}
    # Yönetim sayfaları yeni kullanıcıya kapalıdır.
    assert client.get("/admin/").status_code in (403, 404)
    assert client.get(f"/companies/{foreign_company.id}").status_code == 404
    for name in ("pipeline", "jobs", "outreach", "interviews", "skill_gap", "activity", "today"):
        widget = client.get(f"/widgets/{name}")
        assert widget.status_code in (200, 404), name
    assert client.get("/system/search?q=yabancı").status_code == 200
    assert "Yabancı" not in client.get("/system/search?q=yabancı").get_data(as_text=True)
    assert client.get("/system/status").status_code == 200

    # --- 1. adım: kariyer profili (teknik olmayan bir meslek) ---------------------------------------------
    saved = client.post(
        "/settings/career-profile",
        data={
            "domains": ["healthcare"],
            "target_titles": "Yoğun Bakım Hemşiresi",
            "skills": "Hasta bakımı\nİlk yardım",
            "locations": "İzmir",
        },
    )
    assert saved.status_code == 302, saved.get_data(as_text=True)[:800]
    assert _progress(client) == 1
    assert client.get("/jobs/recommended").status_code == 200

    # --- 2. adım: CV ---------------------------------------------------------------------------------------
    assert (
        client.post(
            "/cv/new",
            data={"name": "Hemşirelik CV", "language": "tr", "template_key": "classic", "source_id": ""},
        ).status_code
        == 302
    )
    assert db.session.query(Resume).filter_by(user_id=user.id).count() == 1
    assert _progress(client) == 2

    # --- 3. adım: posta hesabı ---
    added = client.post(
        "/outreach/accounts/new",
        data={
            "label": "Kişisel",
            "email": "zeynep@example.com",
            "smtp_host": "smtp.example.com",
            "smtp_port": "587",
            "imap_host": "imap.example.com",
            "imap_port": "993",
            "password": "uygulama-parolasi",
            "daily_limit": "40",
        },
    )
    assert added.status_code == 302, added.get_data(as_text=True)[:800]
    account = db.session.query(MailAccount).filter_by(user_id=user.id).one()
    assert "uygulama-parolasi" not in (account.password_enc or "")
    assert _progress(client) == 3

    # --- 4. adım: ilk başvuru ---
    quick = client.post(
        "/applications/quick-add", data={"title": "Yoğun Bakım Hemşiresi", "company_name": "Ege Hastanesi"}
    )
    assert quick.status_code == 302
    assert db.session.query(Application).filter_by(user_id=user.id).count() == 1
    board = dashboard_service.onboarding(user.id)
    assert (board.done_count, board.complete, board.visible) == (4, True, False)
    home_html = client.get("/").get_data(as_text=True)
    assert "Başlangıç adımları" not in home_html
    assert "Yoğun Bakım Hemşiresi" in home_html or "Ege Hastanesi" in home_html

    # Veri eklendikten sonra da tüm NAV sayfaları açılır.
    failures = {name: url for name, url in urls.items() if client.get(url).status_code != 200}
    assert failures == {}
    # Diğer kullanıcının listesi değişmedi.
    assert db.session.query(Application).filter_by(user_id=other_user.id).count() == 1


def test_checklist_can_be_hidden_and_shown_again(client, user, login):
    login(client, user)
    assert _progress(client) == 0
    assert client.post("/onboarding/hide").status_code == 302
    html = client.get("/").get_data(as_text=True)
    assert PROGRESS_RE.search(html) is None
    assert "/onboarding/show" in html
    assert client.post("/onboarding/show").status_code == 302
    assert _progress(client) == 0


def test_admin_nav_pages_render_for_a_fresh_admin(app, client, admin_user, login):
    login(client, admin_user)
    urls = _nav_urls(app, is_admin=True)
    assert any(url.startswith("/admin") for url in urls.values())
    failures = {
        name: (url, code) for name, url in urls.items() if (code := client.get(url).status_code) != 200
    }
    assert failures == {}

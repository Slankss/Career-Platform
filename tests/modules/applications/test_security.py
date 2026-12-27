"""Başvurular ve hatırlatmalar için URL haritası üzerinden genel güvenlik denetimleri.

Uçlar tek tek sayılmaz, haritadan okunur: sonradan eklenen bir uç da kendiliğinden denetlenir.
"""

from __future__ import annotations

import pytest

from app.core.enums import ApplicationStage
from app.extensions import db
from app.models.application import Application, ApplicationEvent, ApplicationSnapshot, Interview
from app.models.reminder import Reminder
from app.modules.applications import listing, service
from app.web import is_public_endpoint
from tests import factories

BLUEPRINTS = ("applications.", "reminders.")
PUBLIC = {"reminders.feed"}


def _rules(app, method: str):
    return [
        rule
        for rule in app.url_map.iter_rules()
        if rule.endpoint.startswith(BLUEPRINTS) and method in rule.methods
    ]


def _path(rule, values: dict[str, object]) -> str:
    return rule.build({name: values[name] for name in rule.arguments}, append_unknown=False)[1]


@pytest.fixture
def records(user):
    """Her yol parametresini karşılayan, kullanıcıya ait kayıtlar."""
    application = service.create_application(user.id, title="Bordro uzmanı", stage=ApplicationStage.APPLIED)
    interview = factories.make_interview(application)
    reminder = factories.make_reminder(user, application_id=application.id)
    snapshot = db.session.query(ApplicationSnapshot).filter_by(application_id=application.id).one()
    listing.save_filter(user.id, "Bekleyenler", "stage=applied")
    return {
        "id": application.id,
        "interview_id": interview.id,
        "reminder_id": reminder.id,
        "snapshot_id": snapshot.id,
        "index": 0,
        "token": user.ics_token,
    }


def _state() -> tuple:
    db.session.expire_all()
    application = db.session.query(Application).one()
    reminder = db.session.query(Reminder).filter_by(auto=False).one()
    return (
        application.stage,
        application.archived_at,
        application.title,
        db.session.query(ApplicationEvent).count(),
        db.session.query(ApplicationSnapshot).count(),
        db.session.query(Interview).count(),
        db.session.query(Reminder).count(),
        reminder.done_at,
        reminder.due_at,
    )


def test_only_the_calendar_feed_is_public(app):
    endpoints = {rule.endpoint for rule in app.url_map.iter_rules() if rule.endpoint.startswith(BLUEPRINTS)}
    assert {endpoint for endpoint in endpoints if is_public_endpoint(endpoint)} == PUBLIC


def test_every_endpoint_requires_login(app, client, records):
    for method in ("GET", "POST"):
        for rule in _rules(app, method):
            if rule.endpoint in PUBLIC:
                continue
            response = client.open(_path(rule, records), method=method)
            assert response.status_code == 302, rule.endpoint
            assert response.headers["Location"].startswith("/auth/login"), rule.endpoint


def test_every_post_requires_csrf_token(app, user, login, records):
    before = _state()
    token_before = user.ics_token
    app.config["WTF_CSRF_ENABLED"] = True
    client = app.test_client()
    login(client, user)
    posts = _rules(app, "POST")
    assert len(posts) >= 20
    for rule in posts:
        path = _path(rule, records)
        assert client.post(path, data={"stage": "screening"}).status_code == 400, rule.endpoint
        assert client.post(path, json={"stage": "screening"}).status_code == 400, rule.endpoint
    assert _state() == before
    db.session.refresh(user)
    assert user.ics_token == token_before
    assert len(listing.saved_filters(user.id)) == 1


def test_get_never_changes_state(app, client, user, login, records):
    before = _state()
    login(client, user)
    for rule in _rules(app, "GET"):
        path = _path(rule, records)
        response = client.get(f"{path}?stage=screening&preset=1w&next=/")
        # Örnek arşiv kaydında PDF yok: o uç 404 verir.
        expected = 404 if rule.endpoint == "applications.snapshot_pdf" else 200
        assert response.status_code == expected, rule.endpoint
    assert _state() == before


def test_get_only_endpoints_reject_post_and_post_only_reject_get(app, client, user, login, records):
    login(client, user)
    for rule in app.url_map.iter_rules():
        if not rule.endpoint.startswith(BLUEPRINTS):
            continue
        path = _path(rule, records)
        if "POST" not in rule.methods:
            assert client.post(path).status_code == 405, rule.endpoint
        if "GET" not in rule.methods:
            assert client.get(path).status_code == 405, rule.endpoint


def test_every_id_route_is_404_for_another_user(app, client, other_user, login, records):
    """Yol parametresi alan her uç, kaydın sahibi olmayan kullanıcıya 404 verir ve hiçbir şeyi değiştirmez."""
    before = _state()
    login(client, other_user)
    checked = 0
    for rule in app.url_map.iter_rules():
        if not rule.endpoint.startswith(BLUEPRINTS) or not rule.arguments or rule.endpoint in PUBLIC:
            continue
        path = _path(rule, records)
        for method in sorted(rule.methods & {"GET", "POST"}):
            data = {"stage": "screening", "preset": "1w", "title": "Ele geçirildi", "text": "sızma"}
            response = client.open(path, method=method, data=data if method == "POST" else None)
            assert response.status_code == 404, f"{method} {rule.endpoint}"
            checked += 1
    assert checked >= 20
    assert _state() == before


def test_templates_have_no_inline_script_or_unsafe_filter():
    """CSP `script-src 'self'`: satır içi betik, `on...=` özniteliği ve `|safe` kullanılmaz."""
    import re
    from pathlib import Path

    root = Path(__file__).resolve().parents[3] / "app" / "modules"
    files = [*root.glob("applications/templates/**/*.html"), *root.glob("reminders/templates/**/*.html")]
    assert len(files) >= 15
    for file in files:
        text = file.read_text(encoding="utf-8")
        assert "|safe" not in text.replace(" ", ""), file.name
        assert not re.search(r"<script(?![^>]*\bsrc=)", text), file.name
        assert not re.search(r"\son[a-z]+\s*=", text), file.name
        assert "javascript:" not in text, file.name
    script = (root.parent / "static" / "js" / "modules" / "applications.js").read_text(encoding="utf-8")
    assert "innerHTML" not in script
    assert "eval(" not in script

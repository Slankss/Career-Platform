"""Güvenlik başlıkları, hata işleyiciler, Jinja süzgeçleri ve kabuk şablonu."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from pathlib import Path

import pytest
from flask import abort, render_template_string

from app.core.errors import DomainError, NotFoundError
from app.security.headers import CONTENT_SECURITY_POLICY
from app.web import format_number, format_percent, public, safe_next_url

APP_ROOT = Path(__file__).resolve().parents[2] / "app"


@pytest.fixture
def probe_app(app_factory):
    """Hata yollarını denemek için ek uçlar taşıyan uygulama."""
    app = app_factory()

    @app.get("/_probe/domain")
    @public
    def _domain():
        raise DomainError("Bu işlem şu anda yapılamıyor.", code="probe")

    @app.get("/_probe/missing")
    @public
    def _missing():
        raise NotFoundError("Kayıt bulunamadı.")

    @app.get("/_probe/boom")
    @public
    def _boom():
        raise RuntimeError("gizli-ayrinti-12345")

    @app.get("/_probe/forbidden")
    @public
    def _forbidden():
        abort(403)

    @app.post("/_probe/upload")
    @public
    def _upload():
        from flask import request

        return str(len(request.get_data()))

    return app


class TestSecurityHeaders:
    def test_csp_matches_contract(self, client):
        response = client.get("/auth/login")
        assert response.headers["Content-Security-Policy"] == CONTENT_SECURITY_POLICY
        assert CONTENT_SECURITY_POLICY == (
            "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
            "base-uri 'self'; form-action 'self'; frame-ancestors 'none'; object-src 'none'"
        )

    def test_hardening_headers(self, client):
        headers = client.get("/auth/login").headers
        assert headers["X-Frame-Options"] == "DENY"
        assert headers["X-Content-Type-Options"] == "nosniff"
        assert headers["Referrer-Policy"] == "same-origin"
        assert headers["Cache-Control"] == "no-store"
        assert "Strict-Transport-Security" not in headers

    def test_headers_also_on_errors_and_redirects(self, client):
        for path in ("/", "/yok"):
            assert client.get(path).headers["Content-Security-Policy"] == CONTENT_SECURITY_POLICY

    def test_hsts_when_cookies_are_secure(self, app_factory):
        app = app_factory(SESSION_COOKIE_SECURE=True)
        headers = app.test_client().get("/healthz", base_url="https://localhost").headers
        assert "max-age=" in headers["Strict-Transport-Security"]

    def test_static_files_are_cacheable(self, client):
        response = client.get("/static/css/app.css")
        assert response.status_code == 200
        assert response.headers.get("Cache-Control") != "no-store"

    def test_session_cookie_flags(self, client, user):
        from tests.factories import DEFAULT_PASSWORD

        response = client.post("/auth/login", data={"email": user.email, "password": DEFAULT_PASSWORD})
        cookie = next(
            value for key, value in response.headers if key == "Set-Cookie" and "kw_session" in value
        )
        assert "HttpOnly" in cookie
        assert "SameSite=Lax" in cookie


class TestTemplatesObeyCsp:
    """Satır içi betik ve on...= öznitelikleri CSP yüzünden yasaktır."""

    def _templates(self):
        return sorted(APP_ROOT.rglob("templates/**/*.html"))

    def test_templates_exist(self):
        names = {path.name for path in self._templates()}
        assert {
            "base.html",
            "app.html",
            "auth.html",
            "ui.html",
            "403.html",
            "404.html",
            "413.html",
            "500.html",
        } <= names

    def test_no_inline_script_or_event_attributes(self):
        inline_script = re.compile(r"<script(?![^>]*\bsrc=)[^>]*>", re.IGNORECASE)
        event_attribute = re.compile(r"\son[a-z]+\s*=", re.IGNORECASE)
        javascript_url = re.compile(r"javascript:", re.IGNORECASE)
        for path in self._templates():
            source = path.read_text(encoding="utf-8")
            assert not inline_script.search(source), path
            assert not event_attribute.search(source), path
            assert not javascript_url.search(source), path

    def test_no_safe_filter_in_foundation_templates(self):
        for path in self._templates():
            assert "|safe" not in path.read_text(encoding="utf-8").replace(" ", ""), path

    def test_javascript_does_not_use_inner_html(self):
        for path in sorted((APP_ROOT / "static" / "js").rglob("*.js")):
            source = path.read_text(encoding="utf-8")
            assert ".innerHTML" not in source.replace("innerHTML ile veri yazılmaz", ""), path
            assert "eval(" not in source, path

    def test_rendered_page_has_no_inline_script(self, client, user, login):
        login(client, user)
        html = client.get("/").get_data(as_text=True)
        # Yalnız depodan sunulan üç betik: Bootstrap paketi, htmx, uygulama modülü (CDN, satır içi betik yok).
        assert re.findall(r"<script[^>]*>", html) == [
            '<script src="/static/vendor/bootstrap/bootstrap.bundle.min.js" defer>',
            '<script src="/static/vendor/htmx/htmx.min.js" defer>',
            '<script type="module" src="/static/js/app.js">',
        ]
        assert not re.search(r"\son[a-z]+=", html)


class TestErrorHandlers:
    def test_404_page(self, client, user, login):
        login(client, user)
        response = client.get("/yok")
        assert response.status_code == 404
        html = response.get_data(as_text=True)
        assert "Sayfa bulunamadı" in html
        assert "<title>Sayfa bulunamadı" in html

    def test_404_for_anonymous_uses_plain_layout(self, client):
        html = client.get("/yok").get_data(as_text=True)
        assert "Sayfa bulunamadı" in html
        assert "activity-bar" not in html

    def test_403_page(self, probe_app):
        response = probe_app.test_client().get("/_probe/forbidden")
        assert response.status_code == 403
        assert "Erişim yok" in response.get_data(as_text=True)

    def test_domain_error_page_shows_message(self, probe_app):
        response = probe_app.test_client().get("/_probe/domain")
        assert response.status_code == 400
        assert "Bu işlem şu anda yapılamıyor." in response.get_data(as_text=True)

    def test_domain_error_as_json(self, probe_app):
        response = probe_app.test_client().get("/_probe/domain", headers={"Accept": "application/json"})
        assert response.status_code == 400
        assert response.get_json() == {"ok": False, "error": "Bu işlem şu anda yapılamıyor.", "code": "probe"}

    def test_domain_error_as_htmx_fragment(self, probe_app):
        response = probe_app.test_client().get("/_probe/domain", headers={"HX-Request": "true"})
        html = response.get_data(as_text=True)
        assert response.status_code == 400
        assert "<html" not in html
        assert 'role="alert"' in html
        assert "Bu işlem şu anda yapılamıyor." in html
        assert response.headers["HX-Retarget"] == "#toast-region"

    def test_not_found_error_uses_404(self, probe_app):
        response = probe_app.test_client().get("/_probe/missing")
        assert response.status_code == 404
        assert "Kayıt bulunamadı." in response.get_data(as_text=True)

    def test_500_hides_details(self, probe_app):
        response = probe_app.test_client().get("/_probe/boom")
        assert response.status_code == 500
        html = response.get_data(as_text=True)
        assert "Beklenmeyen hata" in html
        assert "gizli-ayrinti-12345" not in html
        assert "RuntimeError" not in html
        assert "Traceback" not in html

    def test_500_as_json_hides_details(self, probe_app):
        response = probe_app.test_client().get("/_probe/boom", headers={"Accept": "application/json"})
        assert response.status_code == 500
        assert "gizli" not in response.get_data(as_text=True)
        assert response.get_json()["ok"] is False

    def test_413_when_upload_is_too_large(self, app_factory):
        app = app_factory(MAX_CONTENT_LENGTH=1024)

        @app.post("/_probe/upload")
        @public
        def _upload():
            from flask import request

            return str(len(request.get_data()))

        client = app.test_client()
        assert client.post("/_probe/upload", data=b"x" * 100).status_code == 200
        response = client.post("/_probe/upload", data=b"x" * 5000)
        assert response.status_code == 413
        assert "Dosya çok büyük" in response.get_data(as_text=True)

    def test_405_page(self, client):
        response = client.get("/auth/logout")
        assert response.status_code == 405
        assert "İzin verilmeyen yöntem" in response.get_data(as_text=True)


class TestFilters:
    @pytest.mark.parametrize(
        ("value", "decimals", "expected"),
        [
            (1234567, 0, "1.234.567"),
            (1234.5, 1, "1.234,5"),
            (0, 0, "0"),
            (None, 0, "—"),
            ("12", 0, "12"),
            ("abc", 0, "abc"),
        ],
    )
    def test_number(self, value, decimals, expected):
        assert format_number(value, decimals) == expected

    @pytest.mark.parametrize(
        ("value", "total", "decimals", "expected"),
        [
            (0.42, None, 0, "%42"),
            (21, 50, 0, "%42"),
            (1, 3, 1, "%33,3"),
            (5, 0, 0, "—"),
            (None, None, 0, "—"),
        ],
    )
    def test_percent(self, value, total, decimals, expected):
        assert format_percent(value, total, decimals) == expected

    def test_dt_uses_user_timezone(self, app, client, user, login):
        moment = datetime(2026, 12, 24, 11, 30, tzinfo=UTC)

        @app.get("/_probe/dt")
        def _dt():
            return render_template_string(
                "{{ moment|dt }}|{{ moment|dt('date') }}|{{ none_value|dt }}", moment=moment, none_value=None
            )

        login(client, user)
        assert client.get("/_probe/dt").get_data(as_text=True) == "24.12.2026 14:30|24.12.2026|"
        user.timezone = "UTC"
        from app.extensions import db

        db.session.commit()
        assert client.get("/_probe/dt").get_data(as_text=True).startswith("24.12.2026 11:30")

    def test_reltime_and_status_meta_globals(self, app, frozen_time):
        with app.test_request_context():
            html = render_template_string(
                "{{ moment|reltime }}|{{ status_meta('application_stage', 'applied').label }}|{{ app_name }}",
                moment=datetime(2026, 1, 15, 8, 55, tzinfo=UTC),
            )
        assert html == "5 dakika önce|Başvuruldu|Kariyer Workbench"


class TestSafeNext:
    @pytest.mark.parametrize(
        ("target", "expected"),
        [
            ("/jobs/?q=a", "/jobs/?q=a"),
            (None, "/"),
            ("jobs", "/"),
            ("http://evil.example", "/"),
            ("//evil.example", "/"),
            ("/\\evil.example", "/"),
            ("/ok\r\nSet-Cookie: x=1", "/"),
        ],
    )
    def test_safe_next_url(self, app, target, expected):
        with app.test_request_context():
            assert safe_next_url(target) == expected


class TestShell:
    def test_navigation_groups_and_order(self, client, user, login):
        login(client, user)
        html = client.get("/").get_data(as_text=True)
        labels = re.findall(r'<span class="activity-label">([^<]+)</span>', html)
        assert labels == [
            "Pano",
            "İlanlar",
            "Şirketler",
            "Topluluk",
            "Başvurular",
            "CV",
            "Ön yazı",
            "Outreach",
            "Mülakat",
            "Hatırlatmalar",
            "Ayarlar",
        ]
        for group in ("Genel", "Keşif", "Başvuru", "İletişim ve hazırlık"):
            assert f'aria-label="{group}"' in html

    def test_admin_sees_management_entry(self, client, admin_user, login):
        login(client, admin_user)
        html = client.get("/").get_data(as_text=True)
        assert '<span class="activity-label">Yönetim</span>' in html

    def test_ats_has_no_activity_entry_but_marks_cv_active(self, client, user, login):
        login(client, user)
        html = client.get("/ats/").get_data(as_text=True)
        assert '<span class="activity-label">ATS denetimi</span>' not in html
        assert re.search(r'<a href="/cv/" aria-current="page"', html)
        assert '<a href="/ats/" aria-current="page">' in html

    def test_mobile_tabs(self, client, user, login):
        login(client, user)
        html = client.get("/").get_data(as_text=True)
        mobile = html.split('aria-label="Alt gezinme"', 1)[1]
        tabs = re.findall(r"<span>([^<]+)</span>", mobile.split("</nav>", 1)[0])
        assert tabs == ["Pano", "İlanlar", "Başvurular", "Outreach", "Daha fazla"]
        # Kalan bölümler "Daha fazla" alt sayfasındadır.
        sheet = mobile.split('id="more-sheet"', 1)[1].split("</dialog>", 1)[0]
        assert "Şirketler" in sheet
        assert "Çıkış yap" in sheet

    def test_page_has_unique_title_skip_link_and_live_region(self, client, user, login):
        login(client, user)
        html = client.get("/companies/").get_data(as_text=True)
        assert "<title>Şirketler · Kariyer Workbench</title>" in html
        assert 'href="#main"' in html
        assert 'id="toast-region"' in html
        assert 'aria-live="polite"' in html

    def test_flashed_messages_become_toasts_once(self, app, client, user, login):
        from flask import flash, redirect

        @app.post("/_probe/flash")
        def _flash():
            flash("Şirket eklendi.", "success")
            flash("<b>ham</b> ileti")
            return redirect("/companies/")

        login(client, user)
        html = client.post("/_probe/flash", follow_redirects=True).get_data(as_text=True)
        region = html.split('id="toast-region"', 1)[1]
        assert "Şirket eklendi." in region
        assert "toast-success" in region
        assert "toast-info" in region
        assert "&lt;b&gt;ham&lt;/b&gt; ileti" in region
        assert "Şirket eklendi." not in client.get("/companies/").get_data(as_text=True)

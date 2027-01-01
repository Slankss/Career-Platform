"""İnceleme bulgularının gerileme testleri: her sınıf düzeltilmiş bir hatayı korur."""

from __future__ import annotations

import _socket
import logging
import socket
import threading
import unicodedata
from collections.abc import Mapping
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import MappingProxyType

import flask_login
import pytest
import requests
import responses
from flask import render_template_string
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app.config import PROJECT_ROOT, Config
from app.core import files, http, skills, tasks, tenancy, text
from app.core.enums import TaskStatus
from app.core.errors import DomainError
from app.extensions import db
from app.integrations import job_sources
from app.integrations.job_sources import registry as job_registry
from app.integrations.llm import service as llm
from app.logging_config import LOG_FORMAT, RedactingFormatter, build_config, redact
from app.models import Company, JobPosting, TaskRun
from app.models.user import LoginAttempt
from app.modules.auth import service as auth_service
from app.security import ratelimit
from app.security.headers import CONTENT_SECURITY_POLICY
from tests import factories
from tests.conftest import PUBLIC_TEST_IP
from tests.factories import DEFAULT_PASSWORD

STATIC = Path(PROJECT_ROOT) / "app" / "static"
UI_IMPORT = '{% import "components/ui.html" as ui %}'


# --- core.http: DNS yeniden bağlama, süre sınırı, yönlendirme ----------------------------------


class _Http10Handler(BaseHTTPRequestHandler):
    """HTTP/1.0 ile yanıt verip bağlantıyı kapatan iç servis (eski denetimin kör kaldığı durum)."""

    protocol_version = "HTTP/1.0"

    def do_GET(self) -> None:
        self.server.seen.append(self.path)  # type: ignore[attr-defined]
        body = b"ic-servis-sirri"
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args: object) -> None:
        return None


@pytest.fixture
def internal_server(monkeypatch):
    """Yalnız loopback'te dinleyen iç servis; `rebind.example` bağlantı anında buraya çözülür."""
    server = HTTPServer(("127.0.0.1", 0), _Http10Handler)
    server.seen = []  # type: ignore[attr-defined]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = server.server_address[1]

    def _loopback_only(host, port_, *_args, **_kwargs):
        assert host in ("rebind.example", "127.0.0.1"), host
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", int(port_)))]

    def _connect(sock, address):
        assert address[0] == "127.0.0.1", address
        return _socket.socket.connect(sock, address)

    # Ağ engeli yalnız loopback için gevşetilir; dışarıya hiçbir bağlantı kurulamaz.
    monkeypatch.setattr(socket, "getaddrinfo", _loopback_only)
    monkeypatch.setattr(socket.socket, "connect", _connect)
    try:
        yield server, port
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


class _FakeSocket:
    def __init__(self, peer):
        self.peer = peer
        self.closed = False

    def getpeername(self):
        if isinstance(self.peer, Exception):
            raise self.peer
        return self.peer

    def close(self):
        self.closed = True


class TestHttpRebinding:
    def test_rebound_host_is_blocked_before_any_byte_is_sent(self, dns, internal_server):
        server, port = internal_server
        dns["rebind.example"] = [PUBLIC_TEST_IP]  # doğrulama anında genel adres
        with pytest.raises(http.BlockedUrlError):
            http.get(f"http://rebind.example:{port}/gizli", retries=0)
        assert server.seen == []

    def test_same_server_is_reachable_only_with_allow_private(self, internal_server):
        server, port = internal_server
        response = http.get(f"http://127.0.0.1:{port}/acik", allow_private=True, retries=0)
        assert response.status_code == 200
        assert response.content == b"ic-servis-sirri"
        assert server.seen == ["/acik"]

    @pytest.mark.parametrize(
        "peer", [("127.0.0.1", 80), ("10.0.0.5", 443), ("::1", 80, 0, 0), OSError("x"), ()]
    )
    def test_guard_fails_closed(self, peer):
        sock = _FakeSocket(peer)
        with pytest.raises(http.BlockedUrlError):
            http._guard_socket(sock)  # type: ignore[arg-type]
        assert sock.closed is True

    def test_guard_passes_public_peer(self):
        sock = _FakeSocket((PUBLIC_TEST_IP, 443))
        assert http._guard_socket(sock) is sock  # type: ignore[arg-type]
        assert sock.closed is False

    @pytest.mark.parametrize(
        "address",
        [
            "64:ff9b::7f00:1",
            "64:ff9b::a00:1",
            "::127.0.0.1",
            "::10.0.0.1",
            "2002:7f00:1::",
            "::ffff:192.168.1.1",
        ],
    )
    def test_ipv4_embedded_in_ipv6_is_checked(self, address):
        assert http._is_public_ip(address) is False

    def test_public_ipv4_embedded_in_nat64_stays_public(self):
        assert http._is_public_ip("64:ff9b::5db8:d822") is True
        assert http._is_public_ip("2606:4700:4700::1111") is True


class TestHttpDeadlineAndRedirects:
    def test_slow_drip_body_hits_overall_deadline(self):
        class Raw:
            def read1(self, amt=None, decode_content=None):
                return b"x"

        class Dripping:
            headers: Mapping[str, str] = MappingProxyType({})
            raw = Raw()

        with pytest.raises(http.HttpError, match="zaman sınırı"):
            http._read_limited(Dripping(), 10**9, deadline=0.0)  # type: ignore[arg-type]

    @responses.activate
    def test_expired_deadline_stops_before_request(self, monkeypatch):
        responses.get("https://example.com/a", body="ok")
        with pytest.raises(http.HttpError, match="zaman sınırı"):
            http.get("https://example.com/a", max_seconds=-1)
        assert len(responses.calls) == 0

    @responses.activate
    @pytest.mark.parametrize(
        "target", ["http://example.com/b", "https://example.com:8443/b", "https://baska.example/b"]
    )
    def test_credentials_dropped_when_origin_changes(self, target):
        responses.get("https://example.com/a", status=302, headers={"Location": target})
        responses.get(target, body="ok")
        http.get(
            "https://example.com/a", headers={"Authorization": "Bearer gizli-deger-123"}, auth=("u", "p")
        )
        assert "Authorization" not in responses.calls[1].request.headers

    @responses.activate
    def test_credentials_kept_on_same_origin_redirect(self):
        responses.get("https://example.com/a", status=302, headers={"Location": "/b"})
        responses.get("https://example.com/b", body="ok")
        http.get("https://example.com/a", headers={"Authorization": "Bearer gizli-deger-123"})
        assert responses.calls[1].request.headers["Authorization"] == "Bearer gizli-deger-123"

    @responses.activate
    def test_network_error_does_not_chain_the_url(self):
        url = "https://api.example.com/jobs?app_key=COKGIZLIANAHTAR"
        responses.get(url, body=requests.ConnectionError(f"bağlanılamadı: {url}"))
        with pytest.raises(http.HttpError) as caught:
            http.get(url, retries=0)
        assert caught.value.__cause__ is None
        assert caught.value.__suppress_context__ is True
        assert "COKGIZLIANAHTAR" not in str(caught.value)


# --- Günlük: hata izi maskeleme -----------------------------------------------------------------


class TestLogRedaction:
    def test_traceback_is_redacted(self):
        formatter = RedactingFormatter(LOG_FORMAT)
        try:
            raise RuntimeError("GET https://api.example.com/jobs?app_key=SUPERSECRETKEY123&q=x başarısız")
        except RuntimeError:
            record = logging.LogRecord(
                "app.test", logging.ERROR, __file__, 1, "Görev hata verdi", None, exc_info=True
            )
            record.exc_info = __import__("sys").exc_info()
        line = formatter.format(record)
        assert "Traceback" in line
        assert "SUPERSECRETKEY123" not in line
        assert "app_key=***" in line

    def test_default_formatter_is_the_redacting_one(self, app):
        config = build_config(app)
        assert config["formatters"]["default"]["()"] is RedactingFormatter
        assert all(handler["formatter"] == "default" for handler in config["handlers"].values())

    def test_counters_are_not_masked(self):
        assert redact("input_tokens=1532 output_tokens=88") == "input_tokens=1532 output_tokens=88"
        assert redact("token=abc123 api_key=xyz") == "token=*** api_key=***"
        assert redact('{"access_token": "abc"}') == '{"access_token": ***}'

    def test_file_handler_does_not_rotate_in_process(self, app_factory):
        application = app_factory(LOG_TO_FILE=True)
        handler = build_config(application)["handlers"]["file"]
        assert handler["class"] == "logging.handlers.WatchedFileHandler"


# --- Görevler -----------------------------------------------------------------------------------


def task_implicit_identity(ctx: tasks.TaskContext) -> None:
    db.session.scalars(tenancy.owned(Company)).all()


def task_explicit_identity(ctx: tasks.TaskContext) -> None:
    ctx.result["count"] = len(db.session.scalars(tenancy.owned(Company, ctx.user_id)).all())


class TestTaskIdentity:
    def test_task_cannot_use_the_request_user_in_immediate_mode(self, app, user):
        factories.make_company(user)
        with app.test_request_context("/"):
            flask_login.login_user(user)
            assert tenancy.current_user_id() == user.id
            run = tasks.start_task(user.id, "demo.implicit", "Örtük kimlik", task_implicit_identity)
            # Görev bittikten sonra isteğin kendi bağlamı etkilenmez.
            assert tenancy.current_user_id() == user.id
        assert run.status == TaskStatus.FAILED
        assert run.error == "Beklenmeyen hata: RuntimeError"

    def test_explicit_user_id_works(self, app, user):
        factories.make_company(user)
        with app.test_request_context("/"):
            flask_login.login_user(user)
            run = tasks.start_task(user.id, "demo.explicit", "Açık kimlik", task_explicit_identity)
        assert run.status == TaskStatus.DONE
        assert run.result == {"count": 1}

    def test_periodic_job_cannot_use_the_request_user(self, app, user, monkeypatch):
        from app.tasks import with_app_context

        seen = []

        def probe() -> None:
            try:
                tenancy.current_user_id()
            except RuntimeError as exc:
                seen.append(str(exc))

        with app.test_request_context("/"):
            flask_login.login_user(user)
            with_app_context(probe)()
        assert seen == ["Görev içinde user_id açıkça verilmelidir."]


class TestStaleRuns:
    def test_stale_failed_run_does_not_flip_back_to_done(self, user, frozen_time):
        run = factories.make_task_run(user, status="running")
        frozen_time.tick(7 * 3600)
        assert tasks.fail_stale_runs(max_age_hours=6) == 1
        tasks._finish(run.id, TaskStatus.DONE, result={"ok": True})
        db.session.refresh(run)
        assert run.status == TaskStatus.FAILED
        assert run.result != {"ok": True}

    def test_periodic_job_is_registered_and_runs(self, app, user, frozen_time):
        assert "system.fail_stale_task_runs" in [job.name for job in tasks.periodic_jobs()]
        run = factories.make_task_run(user, status="running")
        frozen_time.tick(7 * 3600)
        assert tasks.run_periodic_once(["system.fail_stale_task_runs"]) == {
            "system.fail_stale_task_runs": "ok"
        }
        db.session.refresh(run)
        assert run.status == TaskStatus.FAILED

    def test_worker_startup_fails_interrupted_runs_once(self, app, user, monkeypatch):
        import app.tasks as task_system

        running = factories.make_task_run(user, status="running")
        queued = factories.make_task_run(user, status="queued")
        done = factories.make_task_run(user, status="done")
        monkeypatch.setattr(task_system, "_startup_done", False)
        assert "recover_interrupted" in task_system.huey._startup

        task_system.huey._startup["recover_interrupted"]()
        for run in (running, queued, done):
            db.session.refresh(run)
        assert running.status == TaskStatus.FAILED
        assert "yarıda kaldı" in running.error
        assert queued.status == TaskStatus.QUEUED
        assert done.status == TaskStatus.DONE

        # İkinci işçi iş parçacığının çağrısı, o arada başlamış işi bozmaz.
        later = factories.make_task_run(user, status="running")
        task_system.huey._startup["recover_interrupted"]()
        db.session.refresh(later)
        assert later.status == TaskStatus.RUNNING

    def test_worker_startup_clears_leftover_periodic_locks(self, app, monkeypatch):
        import app.tasks as task_system

        name = "system.fail_stale_task_runs"
        task_system.huey.lock_task(tasks.periodic_lock_name(name)).acquire()
        assert tasks.run_periodic_once([name]) == {name: "skipped"}
        monkeypatch.setattr(task_system, "_startup_done", False)
        task_system.huey._startup["recover_interrupted"]()
        assert tasks.run_periodic_once([name]) == {name: "ok"}


class TestPeriodicOverlap:
    @pytest.fixture
    def registry(self, monkeypatch):
        jobs = dict(tasks._periodic_jobs)
        monkeypatch.setattr(tasks, "_periodic_jobs", jobs)
        return jobs

    def test_overlapping_run_is_skipped(self, app, registry):
        outcomes = []

        @tasks.periodic(minutes=5, name="demo.slow")
        def slow() -> None:
            # Önceki tur sürerken zamanlayıcının aynı işi yeniden tetiklemesi.
            outcomes.append(tasks.run_periodic_job(registry["demo.slow"]))

        assert tasks.run_periodic_job(registry["demo.slow"]) == "ok"
        assert outcomes == ["skipped"]
        # Kilit iş bitince bırakılır.
        assert tasks.run_periodic_job(registry["demo.slow"]) == "ok"
        assert outcomes == ["skipped", "skipped"]

    def test_lock_is_released_after_failure(self, app, registry):
        @tasks.periodic(minutes=5, name="demo.broken")
        def broken() -> None:
            raise RuntimeError("bozuk")

        assert tasks.run_periodic_job(registry["demo.broken"]) == "error: RuntimeError"
        assert tasks.run_periodic_job(registry["demo.broken"]) == "error: RuntimeError"

    @pytest.mark.parametrize("minutes", [7, 50, 100, 1000])
    def test_interval_must_divide_a_day(self, registry, minutes):
        with pytest.raises(ValueError, match="1440"):
            tasks.periodic(minutes=minutes)

    @pytest.mark.parametrize("minutes", [1, 5, 15, 30, 60, 720, 1440])
    def test_dividing_intervals_are_accepted(self, registry, minutes):
        tasks.periodic(minutes=minutes, name=f"demo.every{minutes}")(lambda: None)
        assert registry[f"demo.every{minutes}"].minutes == minutes


# --- Veri modeli: ilan anahtarı sahibe göre ------------------------------------------------------


class TestJobKeyIsScopedByOwner:
    KEY = MappingProxyType({"source": "paste", "source_job_id": "ayni-ilan-42"})

    def test_two_users_can_hold_the_same_private_posting(self, user, other_user):
        mine = factories.make_job(user, **self.KEY)
        theirs = factories.make_job(other_user, **self.KEY)
        shared = factories.make_job(None, **self.KEY)
        assert len({mine.id, theirs.id, shared.id}) == 3

    def test_same_owner_cannot_duplicate(self, user):
        factories.make_job(user, **self.KEY)
        with pytest.raises(IntegrityError):
            factories.make_job(user, **self.KEY)
        db.session.rollback()

    def test_shared_catalog_cannot_duplicate(self, app):
        factories.make_job(None, **self.KEY)
        with pytest.raises(IntegrityError):
            factories.make_job(None, **self.KEY)
        db.session.rollback()
        assert db.session.scalar(select(func.count()).select_from(JobPosting)) == 1


# --- Kimlik: kilit, çıkış, CSRF ------------------------------------------------------------------


def _login_from(client, ip, email, password):
    return client.post(
        "/auth/login", data={"email": email, "password": password}, environ_base={"REMOTE_ADDR": ip}
    )


class TestDistributedLockout:
    def _attack(self, email):
        for index in range(ratelimit.EMAIL_THRESHOLD):
            ratelimit.record(f"10.0.{index}.1", email, False)

    def test_owner_gets_in_with_correct_password_from_a_new_ip(self, client, user, frozen_time):
        self._attack(user.email)
        state = ratelimit.check("10.200.200.200", user.email)
        assert (state.allowed, state.soft) == (False, True)

        response = _login_from(client, "10.200.200.200", user.email, DEFAULT_PASSWORD)
        assert response.status_code == 302
        assert client.get("/").status_code == 200
        # Başarılı giriş e-posta sayacını sıfırlar.
        assert ratelimit.check("10.201.201.201", user.email).allowed

    def test_wrong_password_under_soft_lock_is_throttled_and_counted(self, client, user, frozen_time):
        self._attack(user.email)
        before = db.session.scalar(select(func.count()).select_from(LoginAttempt))
        response = _login_from(client, "10.200.200.200", user.email, "yanlis-parola-123")
        assert response.status_code == 429
        assert "Retry-After" in response.headers
        assert db.session.scalar(select(func.count()).select_from(LoginAttempt)) == before + 1

    def test_one_ip_still_hits_the_hard_pair_lock(self, app, user, frozen_time):
        self._attack(user.email)
        # Beşinci hatalı deneme hesabı kilitler; ondan öncekiler deneme sınırına takılır.
        for _ in range(ratelimit.PAIR_THRESHOLD - 1):
            with pytest.raises(auth_service.LoginThrottled):
                auth_service.authenticate(user.email, "yanlis-parola-123", "10.200.200.200")
        with pytest.raises(auth_service.AccountLocked):
            auth_service.authenticate(user.email, "yanlis-parola-123", "10.200.200.200")
        auth_service.unlock(user)
        db.session.commit()
        state = ratelimit.check("10.200.200.200", user.email)
        assert (state.allowed, state.soft) == (False, False)
        # Kesin kilitte doğru parola da kabul edilmez.
        with pytest.raises(auth_service.LoginThrottled):
            auth_service.authenticate(user.email, DEFAULT_PASSWORD, "10.200.200.200")


class TestLogoutRevokesSession:
    def test_copied_cookie_is_dead_after_logout(self, app, client, user):
        assert _login_from(client, "10.1.1.1", user.email, DEFAULT_PASSWORD).status_code == 302
        cookie = client.get_cookie("kw_session")
        assert cookie is not None

        thief = app.test_client()
        thief.set_cookie("kw_session", cookie.value)
        assert thief.get("/").status_code == 200

        assert client.post("/auth/logout").status_code == 302
        assert thief.get("/").status_code == 302


class TestCsrfWhenLoggedOut:
    @pytest.fixture
    def csrf_client(self, app_factory):
        application = app_factory(WTF_CSRF_ENABLED=True)
        factories.make_user(email="ayse@example.com")
        return application.test_client()

    def test_expired_session_post_redirects_to_login(self, csrf_client):
        response = csrf_client.post("/system/prefs", data={"theme": "light"})
        assert response.status_code == 302
        assert response.headers["Location"].startswith("/auth/login")

    def test_htmx_post_gets_login_redirect_header(self, csrf_client):
        response = csrf_client.post("/system/prefs", headers={"HX-Request": "true"})
        assert response.status_code == 401
        assert response.headers["HX-Redirect"] == "/auth/login"

    def test_public_form_still_gets_csrf_error(self, csrf_client):
        response = csrf_client.post("/auth/login", data={"email": "a@example.com", "password": "x"})
        assert response.status_code == 400
        assert "SESSION_COOKIE_SECURE" not in response.get_data(as_text=True)

    def test_secure_cookie_over_plain_http_explains_cause(self, app_factory):
        application = app_factory(WTF_CSRF_ENABLED=True, SESSION_COOKIE_SECURE=True)
        client = application.test_client()
        data = {"email": "a@example.com", "password": "x"}

        plain = client.post("/auth/login", data=data)
        assert plain.status_code == 400
        assert "SESSION_COOKIE_SECURE=0" in plain.get_data(as_text=True)

        encrypted = client.post("/auth/login", data=data, base_url="https://localhost")
        assert encrypted.status_code == 400
        assert "SESSION_COOKIE_SECURE" not in encrypted.get_data(as_text=True)


# --- Yapılandırma ve başlıklar -------------------------------------------------------------------


class TestProductionDefaults:
    SECRET = "x" * 40

    def _example_env(self) -> dict[str, str]:
        """`.env-example` dosyasını olduğu gibi kopyalayan birinin ortamı (yorum satırları hariç)."""
        env: dict[str, str] = {}
        for line in (Path(PROJECT_ROOT) / ".env-example").read_text(encoding="utf-8").splitlines():
            if line.strip() and not line.lstrip().startswith("#"):
                key, _, value = line.partition("=")
                env[key.strip()] = value.strip()
        return env

    def test_example_file_does_not_weaken_production(self, tmp_path):
        env = self._example_env()
        for key in ("SESSION_COOKIE_SECURE", "MAIL_BACKEND", "TASKS_IMMEDIATE"):
            assert key not in env
        # docker-compose bu üçünü ezer; gerisi örnek dosyadan gelir.
        env.update(APP_SECRET_KEY=self.SECRET, APP_ENV="production", DATA_DIR=str(tmp_path))
        config = Config(env=env)
        assert config.SESSION_COOKIE_SECURE is True
        assert config.MAIL_BACKEND == "smtp"
        assert config.TASKS_IMMEDIATE is False
        assert config.LOG_TO_FILE is False
        assert config.SEND_FILE_MAX_AGE_DEFAULT == 3600

    def test_development_defaults(self, tmp_path):
        config = Config(env={"APP_SECRET_KEY": "dev", "DATA_DIR": str(tmp_path)})
        assert config.LOG_TO_FILE is True
        assert config.SEND_FILE_MAX_AGE_DEFAULT == 0

    def test_weak_production_settings_are_logged(self, app_factory, caplog):
        with caplog.at_level(logging.WARNING, logger="app"):
            app_factory(APP_ENV="production")
        messages = " ".join(record.getMessage() for record in caplog.records)
        assert "SESSION_COOKIE_SECURE" in messages
        assert "MAIL_BACKEND=fake" in messages

    def test_compose_binds_loopback_and_bootstraps_schema(self):
        compose = (Path(PROJECT_ROOT) / "docker-compose.yml").read_text(encoding="utf-8")
        assert '"127.0.0.1:8000:8000"' in compose
        assert '"8000:8000"' not in compose.replace('"127.0.0.1:8000:8000"', "")
        assert "init-db" in compose
        assert "service_completed_successfully" in compose
        dockerfile = (Path(PROJECT_ROOT) / "Dockerfile").read_text(encoding="utf-8")
        assert "--access-logfile" not in dockerfile

    def test_csp_restricts_directives_without_fallback(self, client):
        policy = client.get("/auth/login").headers["Content-Security-Policy"]
        assert policy == CONTENT_SECURITY_POLICY
        for directive in (
            "base-uri 'self'",
            "form-action 'self'",
            "frame-ancestors 'none'",
            "object-src 'none'",
        ):
            assert directive in policy.split("; ")


# --- Beceriler ve metin --------------------------------------------------------------------------


class TestOrdinaryEnglishIsNotASkill:
    @pytest.mark.parametrize(
        "sentence",
        [
            "Rust prevention and corrosion control",
            "Flask handling and titration in the chemistry lab",
            "React to incidents quickly",
            "Workday starts at 09:00. Notion of teamwork. Slack in the schedule",
            "Blender operation in food production; Helm of the ship",
            "Prisma of light. Jest aside, Babel of voices. Polars and Vite. Zoom lens repair",
        ],
    )
    def test_no_tool_names_from_non_tech_text(self, sentence):
        tools = {
            "Rust", "React", "Vite", "Babel", "Flask", "Prisma", "Jest", "Polars", "Helm", "Blender",
            "Slack", "Zoom", "Workday", "Notion",
        }  # fmt: skip
        assert tools.isdisjoint(skills.skill_names(sentence))

    def test_tools_still_match_in_their_own_context(self):
        assert skills.skill_names("Python, Flask, React ve Rust") == ["Python", "Flask", "React", "Rust"]
        assert {"Helm", "Kubernetes"} <= set(skills.skill_names("Kubernetes ve Helm ile dağıtım"))
        assert {"Slack", "Zoom"} <= set(skills.skill_names("Microsoft Teams, Slack, Zoom"))
        assert skills.skill_names("Slack") == ["Slack"]
        assert skills.canonical("workday") == "Workday"


class TestDecomposedText:
    TEXT = "Bütçe yönetimi, İş geliştirme, Müşteri hizmetleri"

    def test_nfd_matches_like_nfc(self):
        decomposed = unicodedata.normalize("NFD", self.TEXT)
        assert decomposed != self.TEXT
        assert skills.skill_names(decomposed) == skills.skill_names(self.TEXT)
        assert len(skills.skill_names(self.TEXT)) == 3

    def test_nfd_hit_positions_cover_the_combining_marks(self):
        decomposed = unicodedata.normalize("NFD", "Deneyim: Müşteri hizmetleri")
        hit = skills.extract_skills(decomposed)[0]
        assert decomposed[hit.start : hit.end] == hit.matched
        assert unicodedata.normalize("NFC", hit.matched) == "Müşteri hizmetleri"

    def test_keywords_from_nfd_text_are_whole_words(self):
        decomposed = unicodedata.normalize("NFD", "Şantiye güvenliği. Şantiye güvenliği denetimi.")
        assert skills.extract_keywords(decomposed)[0] == "şantiye güvenliği"


class TestKeywordCasing:
    def test_english_words_keep_dotted_i(self):
        keywords = skills.extract_keywords(
            "Incident response and SIEM tuning. Incident response for identity management in Istanbul."
        )
        assert "incident response" in keywords
        assert "siem" in keywords
        assert "identity" in keywords
        assert not any("ı" in word for word in keywords)

    def test_turkish_words_use_turkish_lowercase(self):
        assert skills.extract_keywords("IŞIK ölçümü") == ["ışık", "ölçümü"]
        assert "istanbul" in skills.extract_keywords("İstanbul ofisi")


class TestMalformedDomains:
    @pytest.mark.parametrize(
        "value", ["a..b.com", "x" * 70 + ".com", "https://a..b.com/yol", "kisi@a..b.com"]
    )
    def test_helpers_return_empty_instead_of_raising(self, value):
        assert text.extract_domain(value) == ""
        assert text.registrable_domain(value) == ""
        assert text.derive_company_name(value) == ""

    def test_valid_domains_unchanged(self):
        assert text.extract_domain("https://www.acme.com.tr/kariyer") == "acme.com.tr"
        assert text.extract_domain("info@şirket.com.tr") == "şirket.com.tr"


# --- Entegrasyon yükleyicileri -------------------------------------------------------------------


class TestIntegrationLoading:
    def test_contract_files_exist(self):
        from app.integrations.job_sources import detect
        from app.integrations.llm import anthropic_provider, openai_compat

        assert detect.detect_ats("https://boards.greenhouse.io/acme") == detect.AtsMatch("greenhouse", "acme")
        llm.load_providers()
        for module in (anthropic_provider, openai_compat):
            assert module.PROVIDER_NAME in [spec.name for spec in llm.providers()]

    def test_fake_llm_is_refused_in_production(self, app_factory):
        application = app_factory(APP_ENV="production")
        owner = factories.make_user()
        factories.enable_fake_llm(owner)
        assert llm.is_enabled(owner.id) is False
        assert "fake" not in [spec.name for spec in llm.providers()]
        application.config["APP_ENV"] = "testing"
        assert llm.is_enabled(owner.id) is True

    def test_load_sources_registers_listed_modules(self, monkeypatch):
        import sys
        import types

        class Board:
            name, label, audience, mode = "demo_board", "Örnek pano", "general", "poll"

        module = types.ModuleType("app.integrations.job_sources.demo_board")
        module.PROVIDERS = (Board(),)  # type: ignore[attr-defined]
        monkeypatch.setitem(sys.modules, module.__name__, module)
        monkeypatch.setattr(job_sources, "SOURCE_MODULES", ("demo_board",))
        try:
            job_sources.load_sources()
            assert job_sources.get("demo_board") is module.PROVIDERS[0]
        finally:
            job_sources.unregister("demo_board")
        assert job_sources.get("demo_board") is None
        assert job_sources.unregister is job_registry.unregister


class TestFactories:
    def test_career_profile_factory_is_profession_neutral(self, user):
        from app.core.profile import get_career_profile

        factories.make_career_profile(user)
        stored = get_career_profile(user.id)
        assert stored.domains == ["finance"]
        assert stored.is_complete
        custom = factories.make_career_profile(user, domains=["cybersecurity"], skills=["SIEM"])
        assert custom.domains == ["cybersecurity"]

    def test_resume_data_is_not_shared_with_the_sample(self, user):
        resume = factories.make_resume(user)
        resume.data["work"][0]["position"] = "Değişti"
        assert factories.SAMPLE_RESUME_DATA["work"][0]["position"] != "Değişti"


# --- Arayüz: odak, dokunma hedefleri, anlambilim --------------------------------------------------


@pytest.fixture
def render(app):
    def _render(source: str, **context):
        with app.test_request_context("/"):
            return render_template_string(UI_IMPORT + source, **context)

    return _render


class TestTaskLogKeepsFocus:
    def test_every_focusable_control_has_a_stable_id(self, render, user):
        run = factories.make_task_run(user, status="running")
        html = render("{{ ui.task_log(run) }}", run=run)
        for suffix in ("pause", "errors", "copy", "cancel", "lines"):
            assert f'id="task-log-{run.id}-{suffix}"' in html
        assert 'hx-trigger="every 2s"' in html

    def test_ids_are_unique_per_run(self, render, user):
        first = factories.make_task_run(user, status="running")
        second = factories.make_task_run(user, status="done")
        html = render("{{ ui.task_log(a) }}{{ ui.task_log(b) }}", a=first, b=second)
        ids = __import__("re").findall(r'\sid="([^"]+)"', html)
        assert len(ids) == len(set(ids))


class TestComponentMarkup:
    def test_dialogs_do_not_add_landmarks(self, render, client):
        html = render(
            '{% call ui.modal("m", "Başlık", footer="alt") %}x{% endcall %}'
            '{% call ui.drawer("d", "Başlık", footer="alt") %}x{% endcall %}'
            '{% call ui.sheet("s", "Başlık") %}x{% endcall %}'
        )
        assert "<header" not in html
        assert "<footer" not in html
        assert html.count('<div class="dialog-header">') == 3
        assert html.count('<div class="dialog-footer">') == 2
        page = client.get("/auth/login").get_data(as_text=True)
        confirm = page[
            page.index('id="confirm-dialog"') : page.index("</dialog>", page.index('id="confirm-dialog"'))
        ]
        assert "<header" not in confirm
        assert "<footer" not in confirm

    def test_bar_number_sits_beside_the_bar(self, render):
        html = render(
            '{{ ui.bar_list([{"label": "İlan", "value": 18}], caption="Kanal") }}'
            '{{ ui.funnel([{"label": "Kayıt", "value": 40}, {"label": "Teklif", "value": 6}], caption="H") }}'
        )
        assert html.count('<div class="bar-cell">') == 3
        assert 'td class="bar-value">\n        <div class="bar-cell">' in html
        assert '<td class="funnel-bar"><div class="bar-cell">' in html

    def test_row_checkboxes_have_a_padded_hit_area(self, render):
        html = render(
            '{% call ui.data_table(["Ad"], selectable=True) %}'
            '<tr>{{ ui.row_select(3, "Acme") }}</tr>{% endcall %}'
        )
        assert html.count('<label class="select-hit"><input type="checkbox"') == 2
        assert 'aria-label="Seç: Acme"' in html

    def test_palette_combobox_starts_collapsed(self, client, user, login):
        login(client, user)
        page = client.get("/").get_data(as_text=True)
        assert 'role="combobox" aria-expanded="false"' in page


class TestStaticBehaviour:
    def test_action_toasts_do_not_expire(self):
        source = (STATIC / "js" / "core" / "toast.js").read_text(encoding="utf-8")
        assert 'if (!lifetime || item.querySelector(".toast-action")) return;' in source

    def test_palette_syncs_aria_expanded(self):
        source = (STATIC / "js" / "core" / "palette.js").read_text(encoding="utf-8")
        assert 'input.setAttribute("aria-expanded"' in source
        assert "currentGroup" in source

    def test_mobile_table_header_controls_are_not_clipped(self):
        css = (STATIC / "css" / "app.css").read_text(encoding="utf-8")
        assert ".table-cards thead:not(:has(.col-select, .th-sort)) {" in css
        assert ".table-cards thead:has(.col-select, .th-sort) {" in css
        # Denetimli başlık artık koşulsuz kırpılmıyor.
        assert "\n  .table-cards thead {\n    position: absolute;" not in css

    def test_small_links_get_a_tap_sized_hit_area_on_mobile(self):
        css = (STATIC / "css" / "app.css").read_text(encoding="utf-8")
        mobile = css[css.index("@media (max-width: 767.98px) {") :]
        for selector in ("a.chip::after", "a.skill-chip::after", ".toast-action::after", ".crumbs a::after"):
            assert selector in mobile
        assert "height: var(--tap);\n    translate: 0 -50%;" in mobile

    def test_row_controls_do_not_stretch_rows(self):
        css = (STATIC / "css" / "app.css").read_text(encoding="utf-8")
        assert ".data-table td.cell-actions,\n.data-table td.col-select {\n  padding-top: var(--sp-0);" in css
        assert "height: min(var(--control-h-sm), calc(var(--row-h) - var(--sp-4)));" in css

    def test_task_run_model_untouched(self, user):
        # `_finish` koruması bitmemiş kayıtları etkilemez.
        run = factories.make_task_run(user, status="running")
        tasks._finish(run.id, TaskStatus.DONE)
        assert db.session.get(TaskRun, run.id).status == TaskStatus.DONE


# --- Bütünleştirme incelemesi bulguları ---------------------------------------------------------


class TestUserIdIsNeverReused:
    """tenancy-4: silinen hesabın kimliği yeni kayda verilmez; eski klasör yeni kullanıcıya kalmaz."""

    def test_deleted_newest_user_id_is_not_given_to_the_next_user(self, app, user):
        newest = factories.make_user(email="silinecek@example.com")
        deleted_id = newest.id
        db.session.delete(newest)
        db.session.commit()
        created = auth_service.create_user("yeni@example.com", DEFAULT_PASSWORD)
        assert created.id > deleted_id

    def test_deleted_newest_task_run_id_is_not_reused(self, app, user):
        run = factories.make_task_run(user)
        deleted_id = run.id
        db.session.delete(run)
        db.session.commit()
        assert factories.make_task_run(user).id > deleted_id

    def test_new_user_does_not_inherit_a_leftover_directory(self, app, user):
        """Eski veritabanında (kimlik yeniden kullanılabilir) ya da silinemeyen klasörde koruma."""
        leftover = files.user_dir(user.id + 1) / "attachments"
        leftover.mkdir(parents=True)
        (leftover / "eski-kullanici-cv.pdf").write_bytes(b"%PDF-1.4 baskasinin dosyasi")
        created = auth_service.create_user("yeni@example.com", DEFAULT_PASSWORD)
        assert created.id == user.id + 1
        assert not files.user_dir(created.id).exists()
        assert not list(Path(app.config["USERS_DIR"]).rglob("eski-kullanici-cv.pdf"))

    def test_user_is_not_created_when_the_leftover_directory_cannot_be_removed(self, app, user, monkeypatch):
        leftover = files.user_dir(user.id + 1) / "attachments"
        leftover.mkdir(parents=True)
        (leftover / "eski-kullanici-cv.pdf").write_bytes(b"%PDF-1.4")

        def _fail(*_args, **_kwargs):
            raise OSError("salt okunur")

        monkeypatch.setattr(files.shutil, "rmtree", _fail)
        monkeypatch.setattr(Path, "rename", _fail)
        with pytest.raises(DomainError) as excinfo:
            auth_service.create_user("yeni@example.com", DEFAULT_PASSWORD)
        assert excinfo.value.code == "user_dir_unavailable"
        assert auth_service.get_user_by_email("yeni@example.com") is None

    def test_undeletable_user_directory_is_moved_away_from_the_id(self, app, user, monkeypatch):
        """Klasör silinemezse kimlikle erişilen yerden çıkarılır; aynı yolu sonra kimse göremez."""
        folder = files.user_dir(user.id) / "attachments"
        folder.mkdir(parents=True)
        (folder / "cv.pdf").write_bytes(b"%PDF-1.4")
        real_rmtree = files.shutil.rmtree
        calls = []

        def _fail_first(path, *args, **kwargs):
            calls.append(path)
            if len(calls) == 1:
                raise OSError("meşgul")
            return real_rmtree(path, *args, **kwargs)

        monkeypatch.setattr(files.shutil, "rmtree", _fail_first)
        files.delete_user_files(user.id)
        assert not files.user_dir(user.id).exists()
        assert len(calls) == 2
        assert Path(calls[1]).name.startswith(".silinen-")
        assert not list(Path(app.config["USERS_DIR"]).rglob("cv.pdf"))


class TestProxyAddress:
    """security-01: vekil arkasında herkes aynı IP görünürse 30 hatalı giriş herkesi kilitler."""

    def _attempt_ips(self) -> list[str]:
        return list(db.session.scalars(select(LoginAttempt.ip).order_by(LoginAttempt.id)))

    def _failed_login(self, client):
        return client.post(
            "/auth/login",
            data={"email": "yok@example.com", "password": "yanlis-parola-123"},
            headers={"X-Forwarded-For": "203.0.113.7"},
            environ_base={"REMOTE_ADDR": "172.18.0.1"},
        )

    def test_forwarded_address_is_recorded_when_proxy_fix_is_on(self, app_factory):
        app = app_factory(PROXY_FIX=1)
        assert self._failed_login(app.test_client()).status_code == 401
        assert self._attempt_ips() == ["203.0.113.7"]

    def test_forwarded_header_is_ignored_without_proxy_fix(self, app_factory):
        app = app_factory(PROXY_FIX=0)
        assert self._failed_login(app.test_client()).status_code == 401
        assert self._attempt_ips() == ["172.18.0.1"]

    def test_clients_behind_the_proxy_are_limited_separately(self, app_factory):
        """Bir istemcinin hatalı denemeleri, aynı vekilin arkasındaki başka istemciyi kilitlemez."""
        app = app_factory(PROXY_FIX=1)
        victim = factories.make_user(email="ayse@example.com")
        client = app.test_client()
        for _ in range(ratelimit.IP_THRESHOLD):
            self._failed_login(client)
        response = app.test_client().post(
            "/auth/login",
            data={"email": victim.email, "password": DEFAULT_PASSWORD},
            headers={"X-Forwarded-For": "198.51.100.20"},
            environ_base={"REMOTE_ADDR": "172.18.0.1"},
        )
        assert response.status_code == 302

    def test_production_without_proxy_fix_is_logged(self, app_factory, caplog):
        with caplog.at_level(logging.WARNING, logger="app"):
            app_factory(APP_ENV="production", PROXY_FIX=0)
        messages = " ".join(record.getMessage() for record in caplog.records)
        assert "PROXY_FIX=0" in messages

    def test_production_with_proxy_fix_is_not_logged(self, app_factory, caplog):
        with caplog.at_level(logging.WARNING, logger="app"):
            app_factory(APP_ENV="production", PROXY_FIX=1)
        assert "PROXY_FIX" not in " ".join(record.getMessage() for record in caplog.records)

    def test_development_without_proxy_fix_is_not_logged(self, app_factory, caplog):
        with caplog.at_level(logging.WARNING, logger="app"):
            app_factory(PROXY_FIX=0)
        assert "PROXY_FIX" not in " ".join(record.getMessage() for record in caplog.records)


class TestDeveloperPagesAreNotOfferedToEndUsers:
    """ux-styleguide-link-all-users: bileşen kılavuzu canlıda yalnız yöneticinin menüsünde."""

    LINK = 'href="/system/styleguide"'

    def _menu(self, app, account) -> str:
        client = app.test_client()
        with client.session_transaction() as session:
            session["_user_id"] = account.get_id()
            session["_fresh"] = True
        return client.get("/system/tasks").get_data(as_text=True)

    def test_regular_user_in_production_has_no_styleguide_link(self, app_factory):
        app = app_factory(APP_ENV="production")
        html = self._menu(app, factories.make_user())
        assert "Hesap menüsü" in html
        assert self.LINK not in html
        assert "Bileşen kılavuzu" not in html

    def test_admin_in_production_keeps_the_link(self, app_factory):
        app = app_factory(APP_ENV="production")
        assert self.LINK in self._menu(app, factories.make_user(is_admin=True))

    def test_everyone_sees_the_link_outside_production(self, app_factory):
        app = app_factory()
        assert self.LINK in self._menu(app, factories.make_user())

    def test_helper_follows_role_and_environment(self, app_factory):
        from app.web import developer_pages_visible

        app = app_factory(APP_ENV="production")
        member, admin = factories.make_user(), factories.make_user(is_admin=True)
        with app.test_request_context("/"):
            assert developer_pages_visible() is False
            flask_login.login_user(member)
            assert developer_pages_visible() is False
            flask_login.login_user(admin)
            assert developer_pages_visible() is True


class TestLoginPageExplainsPasswordReset:
    """ux-login-no-reset-hint: parolasını unutan kullanıcı ne yapacağını giriş sayfasından öğrenir."""

    HINT = "Parolanızı mı unuttunuz? Yöneticinizden parola sıfırlama bağlantısı isteyin."

    @pytest.mark.parametrize("mode", ["invite", "open", "closed"])
    def test_hint_is_shown_in_every_registration_mode(self, app_factory, mode):
        app = app_factory(REGISTRATION_MODE=mode)
        html = app.test_client().get("/auth/login").get_data(as_text=True)
        assert self.HINT in html

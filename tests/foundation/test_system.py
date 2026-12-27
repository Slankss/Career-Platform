"""Sistem modülü: sağlık, görev günlüğü, komut paleti araması, durum çubuğu, görünüm tercihleri."""

from __future__ import annotations

from app.core import nav, tasks
from app.core.enums import TaskStatus
from app.extensions import db
from app.modules.system import service
from tests import factories


def slow_body(ctx: tasks.TaskContext) -> None:
    ctx.log("Kaynak taranıyor")
    ctx.progress(2, 5)


class TestHealth:
    def test_ok(self, client):
        response = client.get("/healthz")
        assert response.status_code == 200
        assert response.get_json() == {"status": "ok"}

    def test_reports_database_failure_without_details(self, client, monkeypatch):
        monkeypatch.setattr(service, "database_ok", lambda: False)
        response = client.get("/healthz")
        assert response.status_code == 503
        assert response.get_json() == {"status": "error"}


class TestTaskPages:
    def test_list_shows_only_own_runs(self, client, user, other_user, login):
        factories.make_task_run(user, title="Benim işim")
        factories.make_task_run(other_user, title="Başkasının işi")
        login(client, user)
        html = client.get("/system/tasks").get_data(as_text=True)
        assert "Benim işim" in html
        assert "Başkasının işi" not in html

    def test_empty_list_has_empty_state(self, client, user, login):
        login(client, user)
        html = client.get("/system/tasks").get_data(as_text=True)
        assert "empty-state" in html

    def test_detail_renders_log_and_progress(self, client, user, login):
        run = tasks.start_task(user.id, "demo", "İlan taraması", slow_body)
        login(client, user)
        html = client.get(f"/system/tasks/{run.id}").get_data(as_text=True)
        assert "İlan taraması" in html
        assert "Kaynak taranıyor" in html
        assert 'role="log"' in html
        assert "Tamamlandı" in html
        assert "<progress" in html

    def test_other_users_run_is_404(self, client, user, other_user, login):
        run = factories.make_task_run(other_user)
        login(client, user)
        assert client.get(f"/system/tasks/{run.id}").status_code == 404
        assert client.get(f"/system/tasks/{run.id}/log").status_code == 404
        assert client.post(f"/system/tasks/{run.id}/cancel").status_code == 404
        db.session.refresh(run)
        assert run.cancel_requested is False

    def test_log_fragment_polls_only_while_active(self, client, user, login):
        active = factories.make_task_run(
            user,
            status="running",
            log=[{"t": "2026-01-15T09:00:00+00:00", "level": "warn", "msg": "Yavaş yanıt"}],
        )
        done = factories.make_task_run(user, status="done")
        login(client, user)
        active_html = client.get(f"/system/tasks/{active.id}/log").get_data(as_text=True)
        assert "<html" not in active_html
        assert f'hx-get="/system/tasks/{active.id}/log"' in active_html
        assert 'hx-trigger="every 2s"' in active_html
        assert "Yavaş yanıt" in active_html
        assert "İptal et" in active_html
        done_html = client.get(f"/system/tasks/{done.id}/log").get_data(as_text=True)
        assert "hx-trigger" not in done_html
        assert "İptal et" not in done_html

    def test_log_lines_are_escaped(self, client, user, login):
        run = factories.make_task_run(
            user, status="done", log=[{"t": "t", "level": "info", "msg": "<script>alert(1)</script>"}]
        )
        login(client, user)
        html = client.get(f"/system/tasks/{run.id}/log").get_data(as_text=True)
        assert "<script>alert(1)</script>" not in html
        assert "&lt;script&gt;" in html

    def test_cancel(self, client, user, login):
        queued = factories.make_task_run(user, status="queued")
        running = factories.make_task_run(user, status="running")
        login(client, user)
        assert client.post(f"/system/tasks/{queued.id}/cancel").status_code == 302
        response = client.post(f"/system/tasks/{running.id}/cancel", headers={"Accept": "application/json"})
        assert response.get_json() == {"ok": True, "status": "running", "cancel_requested": True}
        db.session.refresh(queued)
        assert queued.status == TaskStatus.CANCELLED
        assert client.get(f"/system/tasks/{queued.id}/cancel").status_code == 405


class TestSearch:
    def test_commands_match_turkish_insensitively(self, client, user, login):
        login(client, user)
        payload = client.get("/system/search?q=sirket").get_json()
        assert payload["mode"] == "all"
        labels = [command["label"] for command in payload["commands"]]
        assert any("Şirketler" in label for label in labels)
        first = payload["commands"][0]
        assert {"id", "label", "group", "url", "method"} <= set(first)

    def test_empty_query_lists_available_commands(self, client, user, login):
        login(client, user)
        payload = client.get("/system/search").get_json()
        assert payload["query"] == ""
        assert len(payload["commands"]) >= 5
        assert payload["results"] == []
        assert {">", "?"} <= set(payload["prefixes"])

    def test_commands_only_mode(self, client, user, login):
        login(client, user)
        payload = client.get("/system/search?q=>tema").get_json()
        assert payload["mode"] == "commands"
        assert payload["commands"]
        assert payload["results"] == []
        assert payload["commands"][0]["action"] == "theme:light"

    def test_admin_commands_hidden_from_regular_users(self, client, user, admin_user, login):
        login(client, user)
        regular = {command["id"] for command in client.get("/system/search?q=yonetim").get_json()["commands"]}
        assert not any(identifier.startswith("admin.") for identifier in regular)
        login(client, admin_user)
        admin = {command["id"] for command in client.get("/system/search?q=yonetim").get_json()["commands"]}
        assert any(identifier.startswith("admin.") for identifier in admin)

    def test_entity_providers_are_scoped_and_isolated(self, client, user, login):
        seen = []

        def company_search(user_id: int, query: str, limit: int):
            seen.append((user_id, query, limit))
            return [
                nav.SearchResult(label="Acme Lojistik", url="/companies/1", kind="Şirket", detail="İzmir")
            ]

        def broken_search(user_id: int, query: str, limit: int):
            raise RuntimeError("bozuk sağlayıcı")

        nav.register_search_provider("companies", company_search, label="Şirketler", prefix="@")
        nav.register_search_provider("broken", broken_search, label="Bozuk")
        login(client, user)

        payload = client.get("/system/search?q=acme").get_json()
        assert [result["label"] for result in payload["results"]] == ["Acme Lojistik"]
        assert payload["results"][0]["url"] == "/companies/1"
        assert seen[-1][0] == user.id
        assert seen[-1][1] == "acme"

        prefixed = client.get("/system/search?q=@acme").get_json()
        assert prefixed["mode"] == "@"
        assert prefixed["commands"] == []
        assert [result["label"] for result in prefixed["results"]] == ["Acme Lojistik"]
        assert "@" in prefixed["prefixes"]

    def test_query_length_is_bounded(self, client, user, login):
        login(client, user)
        payload = client.get("/system/search?q=" + "a" * 5000).get_json()
        assert len(payload["query"]) <= service.MAX_QUERY_LENGTH

    def test_parse_query(self):
        assert service.parse_query(None) == ("all", "")
        assert service.parse_query("  > tema ") == ("commands", "tema")
        assert service.parse_query("?") == ("help", "")
        assert service.parse_query("ilan") == ("all", "ilan")


class TestStatusBar:
    def test_idle_fragment(self, client, user, login):
        login(client, user)
        html = client.get("/system/status").get_data(as_text=True)
        assert "<html" not in html
        assert "Çalışan iş yok" in html

    def test_active_runs_and_provider_items(self, client, user, other_user, login):
        factories.make_task_run(
            user, status="running", title="Yanıt taraması", progress_current=3, progress_total=10
        )
        factories.make_task_run(other_user, status="running", title="Başkasının işi")

        def quota(user_id: int):
            return nav.StatusItem(key="quota", label="Günlük gönderim", value="12/40", tone="syn-green")

        def broken(user_id: int):
            raise RuntimeError("bozuk")

        nav.register_status_provider("quota", quota)
        nav.register_status_provider("broken", broken)
        login(client, user)
        html = client.get("/system/status").get_data(as_text=True)
        assert "Yanıt taraması" in html
        assert "%30" in html
        assert "Başkasının işi" not in html
        assert "Günlük gönderim" in html
        assert "12/40" in html


class TestViewPreferences:
    def test_theme_and_density_are_saved(self, client, user, login):
        login(client, user)
        response = client.post("/system/prefs", json={"key": "theme", "value": "light"})
        assert response.get_json() == {"ok": True, "key": "theme", "value": "light"}
        client.post("/system/prefs", data={"key": "density", "value": "compact"})
        db.session.refresh(user)
        assert (user.theme, user.density) == ("light", "compact")
        html = client.get("/").get_data(as_text=True)
        assert 'data-bs-theme="light"' in html
        assert 'data-density="compact"' in html

    def test_defaults_are_dark_and_comfortable(self, client, user, login):
        login(client, user)
        html = client.get("/").get_data(as_text=True)
        assert 'data-bs-theme="dark"' in html
        assert 'data-density="comfortable"' in html

    def test_invalid_values_are_rejected(self, client, user, login):
        login(client, user)
        bad_value = client.post("/system/prefs", json={"key": "theme", "value": "neon"})
        assert bad_value.status_code == 400
        assert bad_value.get_json()["ok"] is False
        bad_key = client.post("/system/prefs", json={"key": "is_admin", "value": "1"})
        assert bad_key.status_code == 400
        db.session.refresh(user)
        assert user.theme == "dark"
        assert user.is_admin is False

    def test_form_post_redirects_locally(self, client, user, login):
        login(client, user)
        response = client.post(
            "/system/prefs", data={"key": "theme", "value": "light", "next": "//evil.example"}
        )
        assert response.status_code == 302
        assert response.headers["Location"] == "/"

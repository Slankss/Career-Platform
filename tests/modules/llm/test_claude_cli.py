"""Sunucudaki Claude sağlayıcısı: araç hiç çalıştırılmaz; `_run` sahtesiyle değiştirilir."""

from __future__ import annotations

import json
import subprocess
from typing import Any

import pytest
from sqlalchemy import select

from app.config import CLAUDE_CLI_ENV_NAMES, Config
from app.core import credentials
from app.extensions import db
from app.integrations.llm import LLMError, claude_cli
from app.integrations.llm import service as llm
from app.integrations.llm.service import LLMDisabled
from app.models.system import LLMCall
from app.modules.settings import service as settings_service
from tests import factories

OK = {
    "type": "result",
    "subtype": "success",
    "is_error": False,
    "result": "  Merhaba dünya  ",
    "usage": {
        "input_tokens": 10,
        "cache_creation_input_tokens": 200,
        "cache_read_input_tokens": 3000,
        "output_tokens": 42,
    },
    "total_cost_usd": 0.0123456789,
    "modelUsage": {"claude-haiku-5-5": {}},
}


class FakeRun:
    def __init__(self, *outcomes: Any) -> None:
        self.outcomes = list(outcomes) or [(0, json.dumps(OK))]
        self.calls: list[dict[str, Any]] = []

    def __call__(self, command, prompt, env, timeout):
        self.calls.append({"command": command, "prompt": prompt, "env": env, "timeout": timeout})
        outcome = self.outcomes.pop(0) if len(self.outcomes) > 1 else self.outcomes[0]
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


@pytest.fixture
def app(app_factory):
    return app_factory(
        CLAUDE_CLI_ENABLED=True,
        CLAUDE_CLI_PATH="/opt/claude/bin/claude",
        CLAUDE_CLI_ENV={"PATH": "/usr/bin", "HOME": "/app/data", "CLAUDE_CODE_OAUTH_TOKEN": "gizli-belirtec"},
    )


@pytest.fixture
def run(monkeypatch):
    fake = FakeRun()
    monkeypatch.setattr(claude_cli, "_run", fake)
    return fake


@pytest.fixture
def allowed(user):
    user.ai_terminal_allowed = True
    db.session.commit()
    settings_service.save_llm_settings(user.id, provider="claude_cli")
    return user


class TestGate:
    def test_hidden_from_everyone_by_default(self, user):
        assert "claude_cli" not in [spec.name for spec in llm.providers()]
        assert "claude_cli" not in [spec.name for spec in llm.providers(user.id)]

    def test_visible_only_to_permitted_users(self, user, other_user):
        user.ai_terminal_allowed = True
        db.session.commit()
        assert "claude_cli" in [spec.name for spec in llm.providers(user.id)]
        assert "claude_cli" not in [spec.name for spec in llm.providers(other_user.id)]

    def test_permission_alone_is_not_enough_when_the_install_has_it_off(self, app_factory):
        app_factory()
        person = factories.make_user(ai_terminal_allowed=True)
        assert not claude_cli.allowed_for(person.id)
        assert "claude_cli" not in [spec.name for spec in llm.providers(person.id)]
        with pytest.raises(Exception, match="sağlayıcı"):
            settings_service.save_llm_settings(person.id, provider="claude_cli")

    def test_inactive_user_is_refused(self, user):
        user.ai_terminal_allowed = True
        user.is_active = False
        db.session.commit()
        assert not claude_cli.allowed_for(user.id)

    def test_unpermitted_user_cannot_save_the_provider(self, user):
        with pytest.raises(Exception, match="sağlayıcı"):
            settings_service.save_llm_settings(user.id, provider="claude_cli")
        assert credentials.get_credential(user.id, "llm") is None

    def test_unpermitted_user_cannot_use_a_hand_written_credential(self, user, run):
        credentials.set_credential(user.id, "llm", {"provider": "claude_cli", "api_key": ""})
        assert not llm.is_enabled(user.id)
        with pytest.raises(LLMDisabled):
            llm.generate_text(user.id, "deneme", "sistem", "istem")
        assert run.calls == []

    def test_revoking_permission_stops_use_at_once(self, allowed, run):
        assert llm.is_enabled(allowed.id)
        allowed.ai_terminal_allowed = False
        db.session.commit()
        assert not llm.is_enabled(allowed.id)
        with pytest.raises(LLMDisabled):
            llm.generate_text(allowed.id, "deneme", "sistem", "istem")
        assert run.calls == []
        state = settings_service.llm_settings(allowed.id)
        assert state.configured
        assert not state.usable
        assert not state.terminal_allowed

    def test_settings_page_offers_it_only_when_permitted(self, client, user, login):
        login(client, user)
        assert "Sunucudaki Claude" not in client.get("/settings/ai").get_data(as_text=True)
        user.ai_terminal_allowed = True
        db.session.commit()
        page = client.get("/settings/ai").get_data(as_text=True)
        assert 'value="claude_cli"' in page
        assert "Sunucudaki Claude size açık" in page

    def test_form_post_from_unpermitted_user_is_rejected(self, client, user, login):
        login(client, user)
        response = client.post("/settings/ai", data={"provider": "claude_cli", "model_fast": "haiku"})
        assert response.status_code >= 400
        assert credentials.get_credential(user.id, "llm") is None

    def test_no_api_key_is_needed_or_stored(self, allowed):
        stored = credentials.get_credential(allowed.id, "llm")
        assert stored["provider"] == "claude_cli"
        assert not stored.get("api_key")
        assert llm.is_enabled(allowed.id)


class TestCommand:
    def test_runs_locked_down(self, allowed, run):
        result = llm.generate_text(allowed.id, "deneme", "Sistem metni", "Kullanıcı istemi")
        assert result.text == "Merhaba dünya"
        call = run.calls[0]
        command = call["command"]
        assert command[0] == "/opt/claude/bin/claude"
        for flag in (
            "--print",
            "--output-format=json",
            "--tools=",
            "--strict-mcp-config",
            "--setting-sources=",
            "--no-session-persistence",
            "--disable-slash-commands",
            "--permission-mode=dontAsk",
            "--model=haiku",
            "--system-prompt=Sistem metni",
        ):
            assert flag in command, flag
        assert "--bare" not in command
        assert not any("dangerously" in part or "bypass" in part.lower() for part in command)
        # İstem komut satırında değil, standart girdidedir.
        assert call["prompt"] == "Kullanıcı istemi"
        assert not any("Kullanıcı istemi" in part for part in command)
        assert call["timeout"] == 180

    def test_smart_model_and_custom_model(self, allowed, run):
        llm.generate_text(allowed.id, "deneme", "s", "p", smart=True)
        assert "--model=sonnet" in run.calls[0]["command"]
        settings_service.save_llm_settings(allowed.id, provider="claude_cli", model_fast="claude-haiku-5-5")
        llm.generate_text(allowed.id, "deneme", "s", "p2")
        assert "--model=claude-haiku-5-5" in run.calls[1]["command"]

    @pytest.mark.parametrize(
        "model", ["--dangerously-skip-permissions", "-p", "haiku --tools=Bash", "a\nb", "", "x" * 101, "m;id"]
    )
    def test_model_cannot_smuggle_options(self, model):
        with pytest.raises(LLMError):
            claude_cli.build_command("claude", model, "s")

    def test_untrusted_text_stays_one_argument(self):
        hostile = '--tools=Bash\n--dangerously-skip-permissions "; rm -rf / #'
        command = claude_cli.build_command("claude", "haiku", hostile)
        assert command[-1] == f"--system-prompt={hostile}"
        assert command.count("--tools=") == 1
        assert len(command) == len(claude_cli._LOCKDOWN_ARGS) + 3

    def test_environment_is_an_allow_list(self, allowed, run):
        llm.generate_text(allowed.id, "deneme", "s", "p")
        env = run.calls[0]["env"]
        assert env["PATH"] == "/usr/bin"
        assert env["CLAUDE_CODE_OAUTH_TOKEN"] == "gizli-belirtec"
        assert env["DISABLE_AUTOUPDATER"] == "1"
        assert env["CLAUDE_CODE_DISABLE_CLAUDE_MDS"] == "1"
        assert int(env["CLAUDE_CODE_MAX_OUTPUT_TOKENS"]) >= 4096
        allowed_names = {*CLAUDE_CLI_ENV_NAMES, *claude_cli._FIXED_ENV, "CLAUDE_CODE_MAX_OUTPUT_TOKENS"}
        assert set(env) <= allowed_names

    def test_config_never_passes_api_keys_or_app_secrets(self, tmp_path):
        env = {
            "APP_ENV": "development",
            "APP_SECRET_KEY": "uygulama-gizli-anahtari-0123456789-abcdef",
            "DATA_DIR": str(tmp_path),
            "PATH": "/usr/bin",
            "HOME": "/ev",
            "ANTHROPIC_API_KEY": "sk-ant-sizmamali",
            "ANTHROPIC_AUTH_TOKEN": "sizmamali",
            "ANTHROPIC_BASE_URL": "https://kotu.example",
            "CLAUDE_CODE_USE_BEDROCK": "1",
            "AWS_SECRET_ACCESS_KEY": "sizmamali",
            "SMTP_PASSWORD": "sizmamali",
            "CLAUDE_CODE_OAUTH_TOKEN": "  belirtec  ",
            "CLAUDE_CONFIG_DIR": "/app/data/claude",
            "CLAUDE_CLI_ENABLED": "1",
            "CLAUDE_CLI_TIMEOUT": "600",
        }
        config = Config(env=env)
        assert config.CLAUDE_CLI_ENABLED is True
        assert config.CLAUDE_CLI_TIMEOUT == 600
        assert config.CLAUDE_CLI_ENV == {
            "PATH": "/usr/bin",
            "HOME": "/ev",
            "CLAUDE_CODE_OAUTH_TOKEN": "belirtec",
            "CLAUDE_CONFIG_DIR": "/app/data/claude",
        }
        assert "ANTHROPIC_API_KEY" not in CLAUDE_CLI_ENV_NAMES
        assert not any(name.startswith(("ANTHROPIC_", "AWS_")) for name in CLAUDE_CLI_ENV_NAMES)

    def test_off_by_default(self, tmp_path):
        config = Config(env={"APP_ENV": "development", "APP_SECRET_KEY": "x" * 40, "DATA_DIR": str(tmp_path)})
        assert config.CLAUDE_CLI_ENABLED is False
        assert config.CLAUDE_CLI_PATH == "claude"
        assert config.MFA_REQUIRED is True

    def test_nul_bytes_are_dropped_and_huge_system_moves_to_stdin(self, allowed, run):
        llm.generate_text(allowed.id, "deneme", "sis\x00tem", "is\x00tem")
        assert "--system-prompt=sistem" in run.calls[0]["command"]
        assert run.calls[0]["prompt"] == "istem"
        big = "ş" * 40_000
        llm.generate_text(allowed.id, "deneme", big, "soru")
        command = run.calls[1]["command"]
        assert all(len(part.encode()) < 100_000 for part in command)
        assert run.calls[1]["prompt"].startswith(big)
        assert run.calls[1]["prompt"].endswith("soru")

    def test_real_run_uses_an_empty_folder_and_no_shell(self, monkeypatch, tmp_path):
        seen: dict[str, Any] = {}

        def fake_run(command, **kwargs):
            import os

            seen.update(kwargs, command=command, listing=os.listdir(kwargs["cwd"]))
            return subprocess.CompletedProcess(command, 0, stdout="x" * 10, stderr="gizli")

        monkeypatch.setattr(claude_cli.subprocess, "run", fake_run)
        code, out = claude_cli._run(["claude", "--print"], "istem", {"PATH": "/usr/bin"}, 30)
        assert (code, out) == (0, "x" * 10)
        assert seen["listing"] == []
        assert seen["env"] == {"PATH": "/usr/bin"}
        assert seen["input"] == "istem"
        assert seen["timeout"] == 30
        assert not seen.get("shell")
        assert isinstance(seen["command"], list)


class TestResults:
    def test_usage_and_cost_are_recorded(self, allowed, run):
        result = llm.generate_text(allowed.id, "deneme", "s", "p")
        assert result.provider == "claude_cli"
        assert result.model == "claude-haiku-5-5"
        assert (result.usage.input_tokens, result.usage.output_tokens) == (3210, 42)
        assert result.usage.cost_usd == pytest.approx(0.012346)
        row = db.session.scalars(select(LLMCall).where(LLMCall.user_id == allowed.id)).one()
        assert row.provider == "claude_cli"
        assert llm.month_spend(allowed.id) == pytest.approx(0.012346)

    def test_budget_limits_the_shared_subscription(self, allowed, run):
        settings_service.save_llm_settings(allowed.id, provider="claude_cli", monthly_budget_usd=0.01)
        llm.generate_text(allowed.id, "deneme", "s", "ilk")
        with pytest.raises(LLMError):
            llm.generate_text(allowed.id, "deneme", "s", "ikinci")
        assert len(run.calls) == 1

    @pytest.mark.parametrize(
        ("outcome", "expected"),
        [
            (FileNotFoundError("claude"), "kurulu değil"),
            (PermissionError("claude"), "kurulu değil"),
            (OSError("exec format"), "kurulu değil"),
            (subprocess.TimeoutExpired("claude", 180), "zamanında yanıt vermedi"),
            ((1, "Invalid API key · Please run /login"), "oturumu açık değil"),
            ((1, ""), "yanıt üretemedi"),
            ((0, "[]"), "yanıt üretemedi"),
            ((0, json.dumps({**OK, "result": "   "})), "boş yanıt"),
            ((0, json.dumps({**OK, "result": None})), "boş yanıt"),
            ((1, json.dumps({**OK, "is_error": True, "result": "Not logged in"})), "oturumu açık değil"),
            (
                (1, json.dumps({**OK, "is_error": True, "result": "x", "api_error_status": 401})),
                "oturumu açık",
            ),
            ((1, json.dumps({**OK, "is_error": True, "result": "Usage limit reached"})), "sınırı doldu"),
            ((0, json.dumps({**OK, "is_error": True, "result": "bilinmeyen"})), "yanıt üretemedi"),
            ((3, json.dumps(OK)), "yanıt üretemedi"),
        ],
    )
    def test_failures_become_fixed_messages(self, allowed, monkeypatch, outcome, expected):
        monkeypatch.setattr(claude_cli, "_run", FakeRun(outcome))
        with pytest.raises(LLMError) as caught:
            llm.generate_text(allowed.id, "deneme", "s", "p")
        assert expected in str(caught.value)

    def test_tool_output_and_prompts_never_reach_logs_or_errors(self, allowed, monkeypatch, caplog):
        secret_out = "GIZLI-CIKTI sk-ant-oat01-abcdef /login"
        monkeypatch.setattr(claude_cli, "_run", FakeRun((1, secret_out)))
        with caplog.at_level("DEBUG"), pytest.raises(LLMError) as caught:
            llm.generate_text(allowed.id, "deneme", "GIZLI-SISTEM", "GIZLI-ISTEM")
        everything = caplog.text + str(caught.value)
        for leak in ("GIZLI-CIKTI", "sk-ant-oat01", "GIZLI-SISTEM", "GIZLI-ISTEM", "gizli-belirtec"):
            assert leak not in everything

    def test_bad_usage_numbers_do_not_break_the_call(self, allowed, monkeypatch):
        odd = {**OK, "usage": {"input_tokens": "çok", "output_tokens": -5}, "total_cost_usd": "bedava"}
        odd["modelUsage"] = []
        monkeypatch.setattr(claude_cli, "_run", FakeRun((0, json.dumps(odd))))
        result = llm.generate_text(allowed.id, "deneme", "s", "p")
        assert (result.usage.input_tokens, result.usage.output_tokens, result.usage.cost_usd) == (0, 0, 0.0)
        assert result.model == "haiku"

    def test_disabled_install_refuses_even_a_direct_call(self, app_factory, monkeypatch):
        app_factory()
        fake = FakeRun()
        monkeypatch.setattr(claude_cli, "_run", fake)
        with pytest.raises(LLMError):
            claude_cli.ClaudeCliProvider({}).generate(system="s", prompt="p", model="haiku")
        assert fake.calls == []


class TestDailyQuota:
    @pytest.fixture
    def app(self, app_factory):
        return app_factory(CLAUDE_CLI_ENABLED=True, CLAUDE_CLI_ENV={}, CLAUDE_CLI_DAILY_CALLS=3)

    def test_limit_is_set_by_the_install_not_the_user(self, allowed, run, frozen_time):
        settings_service.save_llm_settings(allowed.id, provider="claude_cli", monthly_budget_usd=100000)
        for index in range(3):
            llm.generate_text(allowed.id, "deneme", "s", f"istem {index}")
        with pytest.raises(LLMDisabled, match="günlük istek sınırınız"):
            llm.generate_text(allowed.id, "deneme", "s", "istem 4")
        assert len(run.calls) == 3
        # Önbellekten dönen yanıt sınırdan düşmez ve sınır doluyken de verilir.
        assert llm.generate_text(allowed.id, "deneme", "s", "istem 0").cached
        frozen_time.tick(24 * 3600 + 1)
        llm.generate_text(allowed.id, "deneme", "s", "istem 5")
        assert len(run.calls) == 4

    def test_failed_calls_count_too(self, allowed, monkeypatch, frozen_time):
        fake = FakeRun(subprocess.TimeoutExpired("claude", 180))
        monkeypatch.setattr(claude_cli, "_run", fake)
        for index in range(3):
            with pytest.raises(LLMError, match="zamanında"):
                llm.generate_text(allowed.id, "deneme", "s", f"istem {index}")
        with pytest.raises(LLMDisabled):
            llm.generate_text(allowed.id, "deneme", "s", "istem 4")
        assert len(fake.calls) == 3

    def test_quota_is_per_user_and_ignores_other_providers(self, allowed, other_user, run, frozen_time):
        other_user.ai_terminal_allowed = True
        db.session.commit()
        settings_service.save_llm_settings(other_user.id, provider="claude_cli")
        for index in range(3):
            llm.generate_text(allowed.id, "deneme", "s", f"istem {index}")
        llm.generate_text(other_user.id, "deneme", "s", "baska")
        factories.enable_fake_llm(allowed)
        llm.generate_text(allowed.id, "deneme", "s", "sahte saglayici")

    def test_user_is_told_it_is_the_daily_limit_not_the_budget(self, allowed, run, frozen_time):
        from app.core.errors import DomainError
        from app.integrations.llm.base import LLMQuotaExceeded
        from app.modules.settings import tasks as settings_tasks

        for index in range(3):
            llm.generate_text(allowed.id, "deneme", "s", f"istem {index}")
        with pytest.raises(LLMQuotaExceeded):
            llm.generate_text(allowed.id, "deneme", "s", "yeni")
        source = "".join(
            __import__("pathlib").Path(module.__file__).read_text(encoding="utf-8")
            for module in (settings_tasks,)
        )
        assert source.index("except LLMQuotaExceeded") < source.index("except LLMBudgetExceeded")
        assert issubclass(LLMQuotaExceeded, LLMDisabled)
        assert DomainError is not None

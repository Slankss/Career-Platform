"""Sunucuda oturumu açık Claude Code (abonelik) üzerinden metin üreten sağlayıcı.

API anahtarı yoktur: istekler, sunucuda `claude` komutuyla giriş yapmış hesabın aboneliğinden gider.
Bu yüzden sağlayıcı iki kapının ardındadır: yapılandırmada `CLAUDE_CLI_ENABLED` açık olmalı ve yönetici
kullanıcıya tek tek izin vermiş olmalıdır (`User.ai_terminal_allowed`).

Güvenlik: istem güvenilmeyen metin (ilan, CV, web sayfası) taşır. Araç bu yüzden hiçbir aletle
(dosya, kabuk, web, MCP) çalıştırılmaz, ayar ve bellek dosyalarını okumaz, boş bir geçici klasörde ve
yalnız izin verilen ortam değişkenleriyle başlatılır. Metne gizlenmiş bir talimat sunucuda hiçbir şey
yapamaz; en fazla üretilen metni etkiler.
"""

from __future__ import annotations

import json
import logging
import re
import subprocess
import tempfile
from datetime import timedelta
from typing import Any

from flask import current_app
from sqlalchemy import func, select

from app.core.enums import LLMCallStatus
from app.core.timeutil import utcnow
from app.extensions import db
from app.integrations.llm import service
from app.integrations.llm.base import LLMError, LLMQuotaExceeded, LLMText, LLMUsage
from app.models.system import LLMCall
from app.models.user import User

logger = logging.getLogger(__name__)

PROVIDER_NAME = "claude_cli"
PROVIDER_LABEL = "Sunucudaki Claude (yönetici aboneliği)"
DEFAULT_FAST_MODEL = "haiku"
DEFAULT_SMART_MODEL = "sonnet"
DEFAULT_SYSTEM = "Kısa ve doğru yanıt ver."
#: Model adı komut satırına gider; seçenek gibi yorumlanabilecek bir değer kabul edilmez.
_MODEL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:\[\]-]{0,99}")
_MAX_STDOUT_CHARS = 4_000_000
#: Linux'ta tek bir komut satırı bağımsız değişkeni 128 KB'ı aşamaz; daha uzun sistem istemi istemle
#: birlikte standart girdiden verilir.
_MAX_SYSTEM_ARG_BYTES = 60_000

#: Araçsız, ayarsız, oturum kaydı tutmayan tek seferlik çalıştırma.
_LOCKDOWN_ARGS = (
    "--print",
    "--output-format=json",
    "--tools=",
    "--strict-mcp-config",
    "--setting-sources=",
    "--no-session-persistence",
    "--disable-slash-commands",
    "--permission-mode=dontAsk",
)
_FIXED_ENV = {
    "DISABLE_AUTOUPDATER": "1",
    "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
    "CLAUDE_CODE_DISABLE_CLAUDE_MDS": "1",
}

_NOT_INSTALLED = "Claude Code bu sunucuda kurulu değil ya da çalıştırılamıyor. Yöneticiye bildirin."
_NOT_LOGGED_IN = (
    "Sunucudaki Claude oturumu açık değil ya da süresi dolmuş. Yöneticinin yeniden giriş yapması gerekir."
)
_LIMIT = "Sunucudaki Claude aboneliğinin kullanım sınırı doldu. Daha sonra yeniden deneyin."
_FAILED = "Sunucudaki Claude yanıt üretemedi."


def allowed_for(user_id: int | None) -> bool:
    """Bu kullanıcı sunucudaki Claude oturumunu kullanabilir mi? (Yapılandırma + yönetici izni.)"""
    if not current_app.config.get("CLAUDE_CLI_ENABLED") or user_id is None:
        return False
    user = db.session.get(User, user_id)
    return bool(user is not None and user.is_active and user.ai_terminal_allowed)


def check_quota(user_id: int) -> None:
    """Ortak aboneliği korur: kullanıcı başına son 24 saatteki istek sayısı yapılandırmayla sınırlıdır.

    Sınırı kullanıcı değil kurulum belirler (`CLAUDE_CLI_DAILY_CALLS`). Başarısız ve zaman aşımına
    uğrayan istekler de sayılır (abonelikten yine harcarlar); önbellekten dönenler sayılmaz.
    Yalnız bitmiş istekler sayıldığından, aynı anda süren istekler kadar aşım olabilir (yumuşak sınır).
    """
    limit = int(current_app.config.get("CLAUDE_CLI_DAILY_CALLS") or 0)
    if limit <= 0:
        return
    used = db.session.scalar(
        select(func.count())
        .select_from(LLMCall)
        .where(
            LLMCall.user_id == user_id,
            LLMCall.provider == PROVIDER_NAME,
            LLMCall.status != LLMCallStatus.CACHED,
            LLMCall.created_at >= utcnow() - timedelta(hours=24),
        )
    )
    if int(used or 0) >= limit:
        raise LLMQuotaExceeded("Sunucudaki Claude için günlük istek sınırınız doldu. Yarın yeniden deneyin.")


def build_command(binary: str, model: str, system: str) -> list[str]:
    if not _MODEL_RE.fullmatch(model or ""):
        raise LLMError("Model adı geçersiz. Yapay zekâ ayarlarında model adını düzeltin.")
    return [binary, *_LOCKDOWN_ARGS, f"--model={model}", f"--system-prompt={system or DEFAULT_SYSTEM}"]


def _run(command: list[str], prompt: str, env: dict[str, str], timeout: int) -> tuple[int, str]:
    """Aracı çalıştırır; (çıkış kodu, stdout) döner. Testler bu işlevin yerine sahtesini koyar."""
    with tempfile.TemporaryDirectory(prefix="claude-cli-") as workdir:
        done = subprocess.run(  # noqa: S603 - kabuk yok; komut sabit bayraklardan ve doğrulanmış modelden oluşur
            command,
            input=prompt,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            cwd=workdir,
            env=env,
            check=False,
        )
    return done.returncode, done.stdout[:_MAX_STDOUT_CHARS]


def _translate(message: str) -> LLMError:
    text = message.casefold()
    if any(
        mark in text for mark in ("not logged in", "login expired", "/login", "authenticat", "oauth", "401")
    ):
        return LLMError(_NOT_LOGGED_IN)
    if any(mark in text for mark in ("limit", "429", "overloaded", "quota")):
        return LLMError(_LIMIT)
    return LLMError(_FAILED)


def _usage(payload: dict[str, Any]) -> LLMUsage:
    usage = payload.get("usage") if isinstance(payload.get("usage"), dict) else {}

    def count(key: str) -> int:
        value = usage.get(key)
        return int(value) if isinstance(value, int | float) and value > 0 else 0

    cost = payload.get("total_cost_usd")
    return LLMUsage(
        input_tokens=count("input_tokens")
        + count("cache_creation_input_tokens")
        + count("cache_read_input_tokens"),
        output_tokens=count("output_tokens"),
        # Abonelikte ayrıca ücret kesilmez; bu, aracın API fiyatlarıyla verdiği tahmindir. Ortak
        # aboneliği koruyan sınır `check_quota`'dır; aylık bütçe kullanıcının kendi koyduğu ek sınırdır.
        cost_usd=round(float(cost), 6) if isinstance(cost, int | float) and cost > 0 else 0.0,
    )


class ClaudeCliProvider:
    name = PROVIDER_NAME

    def __init__(self, credential: dict[str, Any]) -> None:
        self._credential = credential

    def generate(
        self,
        *,
        system: str,
        prompt: str,
        model: str,
        max_tokens: int = 2000,
        json_schema: dict[str, Any] | None = None,
    ) -> LLMText:
        # `json_schema` araca verilmez: şema `service.generate_structured` tarafından sistem istemine
        # zaten yazılır ve çıktı orada doğrulanır.
        config = current_app.config
        if not config.get("CLAUDE_CLI_ENABLED"):
            raise LLMError("Sunucudaki Claude bu kurulumda kapalı.")
        # NUL baytı komut satırında taşınamaz; istemde de anlamı yoktur.
        system = (system or "").replace("\x00", "")
        prompt = (prompt or "").replace("\x00", "")
        if len(system.encode("utf-8")) > _MAX_SYSTEM_ARG_BYTES:
            prompt = f"{system}\n\n{prompt}"
            system = ""
        command = build_command(str(config["CLAUDE_CLI_PATH"]), model, system)
        env = {
            **config["CLAUDE_CLI_ENV"],
            **_FIXED_ENV,
            "CLAUDE_CODE_MAX_OUTPUT_TOKENS": str(max(int(max_tokens) * 2, 4096)),
        }
        try:
            code, stdout = _run(command, prompt, env, int(config["CLAUDE_CLI_TIMEOUT"]))
        except (FileNotFoundError, PermissionError):
            raise LLMError(_NOT_INSTALLED) from None
        except subprocess.TimeoutExpired:
            raise LLMError("Sunucudaki Claude zamanında yanıt vermedi.") from None
        except OSError as exc:
            logger.warning("Claude Code çalıştırılamadı: %s", type(exc).__name__)
            raise LLMError(_NOT_INSTALLED) from None

        try:
            payload = json.loads(stdout)
        except ValueError:
            payload = None
        if not isinstance(payload, dict):
            logger.warning("Claude Code beklenmeyen çıktı verdi (çıkış kodu %s).", code)
            raise _translate(stdout[:2000]) from None
        result = payload.get("result")
        text = result.strip() if isinstance(result, str) else ""
        if payload.get("is_error") or code != 0:
            logger.warning("Claude Code hata döndü (çıkış kodu %s, tür %s).", code, payload.get("subtype"))
            raise _translate(f"{text} {payload.get('api_error_status') or ''}")
        if not text:
            raise LLMError("Sunucudaki Claude boş yanıt döndü.")
        models = payload.get("modelUsage")
        used = next(iter(models), model) if isinstance(models, dict) and models else model
        return LLMText(text=text, provider=PROVIDER_NAME, model=str(used)[:100], usage=_usage(payload))


def register() -> None:
    """Sağlayıcıyı kaydeder (`service.load_providers()` çağırır; yinelenebilir)."""
    service.register_provider(
        PROVIDER_NAME,
        ClaudeCliProvider,
        default_fast=DEFAULT_FAST_MODEL,
        default_smart=DEFAULT_SMART_MODEL,
        needs_key=False,
        label=PROVIDER_LABEL,
        gate=allowed_for,
        quota=check_quota,
    )

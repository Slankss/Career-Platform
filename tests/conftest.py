"""Ortak test fikstürleri (docs/ARCHITECTURE.md bölüm 12).

Her test kendi geçici `DATA_DIR` klasörünü ve boş veritabanını alır. Gerçek ağ, gerçek SMTP/IMAP ve
gerçek `data/` klasörü kullanılmaz: soket bağlantıları engellenir, DNS sahtedir.
"""

from __future__ import annotations

import shutil
import socket
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from flask import Flask, g
from flask.testing import FlaskClient

from app import create_app
from app.config import TestConfig
from app.core import nav, timeutil
from app.extensions import db
from app.integrations.llm.fake import FakeLLMState
from app.integrations.mail.base import FakeMailState
from app.models.user import User
from tests import factories

#: Sahte DNS: bilinmeyen her ad bu genel adrese çözülür.
PUBLIC_TEST_IP = "93.184.216.34"
FROZEN_NOW = datetime(2026, 1, 15, 9, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _no_real_network(monkeypatch: pytest.MonkeyPatch) -> dict[str, list[str]]:
    """Gerçek ağ bağlantısını engeller ve `core.http` için sahte DNS kurar.

    Dönen sözlüğe `{"ic.ornek": ["10.0.0.5"]}` gibi eşleme eklenerek özel adres senaryoları denenir
    (bkz. `dns` fikstürü). HTTP yanıtları `responses` kitaplığıyla sahte verilir.
    """

    def _blocked(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("Testlerde gerçek ağ bağlantısı kurulamaz; yanıtı sahte verin (responses).")

    monkeypatch.setattr(socket.socket, "connect", _blocked)
    monkeypatch.setattr(socket.socket, "connect_ex", _blocked)
    monkeypatch.setattr(socket, "create_connection", _blocked)
    monkeypatch.setattr(socket, "getaddrinfo", _blocked)

    table: dict[str, list[str]] = {}

    def _resolve(host: str, _port: int) -> list[str]:
        if host in table:
            return table[host]
        try:
            socket.inet_pton(socket.AF_INET, host)
        except OSError:
            pass
        else:
            return [host]
        if ":" in host:
            return [host]
        return [PUBLIC_TEST_IP]

    monkeypatch.setattr("app.core.http.resolve_host", _resolve)
    monkeypatch.setattr("app.core.http._sleep", lambda _seconds: None)
    return table


@pytest.fixture
def dns(_no_real_network: dict[str, list[str]]) -> dict[str, list[str]]:
    """Sahte DNS tablosu: `dns["ic.ornek"] = ["10.0.0.5"]`."""
    return _no_real_network


@pytest.fixture(scope="session")
def _schema_template(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Şemayı oturumda bir kez kurar; testler bu boş veritabanı dosyasını kopyalar (hız için)."""
    data_dir = tmp_path_factory.mktemp("schema-template")
    application = create_app(TestConfig(data_dir))
    with application.app_context():
        db.create_all()
        db.session.remove()
        db.engine.dispose()
    return data_dir / "app.db"


def _reset_registries() -> None:
    # Modüller kayıtlarını create_app içinde yeniden yapar; testin eklediği kayıtlar sonrakine sızmasın.
    from app.modules.community import registry as community_registry

    nav.reset()
    community_registry.reset()


def _clear_request_globals() -> None:
    for key in list(g):
        g.pop(key, None)


def build_app(data_dir: Path, template: Path | None = None, **overrides: object) -> Flask:
    """Verilen klasörde test uygulaması kurar (`overrides`: ör. `REGISTRATION_MODE="open"`)."""
    data_dir.mkdir(parents=True, exist_ok=True)
    if template is not None:
        shutil.copyfile(template, data_dir / "app.db")
    _reset_registries()
    application = create_app(TestConfig(data_dir, **overrides))
    # Testte uygulama bağlamı açık kaldığı için `g` istekler arasında paylaşılır (Flask-Login kullanıcıyı
    # orada saklar). Canlıda her isteğin kendi bağlamı vardır; aynı davranış için `g` her istekte boşaltılır.
    application.before_request_funcs.setdefault(None, []).insert(0, _clear_request_globals)
    return application


@pytest.fixture
def app_factory(tmp_path: Path, _schema_template: Path) -> Iterator[Callable[..., Flask]]:
    """Farklı ayarla uygulama kurmak için: `app_factory(REGISTRATION_MODE="open")`.

    Dönen uygulamanın bağlamı test bitene kadar açık kalır.
    """
    contexts = []
    counter = 0

    def _make(**overrides: object) -> Flask:
        nonlocal counter
        counter += 1
        application = build_app(tmp_path / f"data-{counter}", _schema_template, **overrides)
        context = application.app_context()
        context.push()
        contexts.append((application, context))
        return application

    yield _make

    for _application, context in reversed(contexts):
        db.session.remove()
        db.engine.dispose()
        context.pop()
    timeutil.unfreeze()


@pytest.fixture
def app(app_factory: Callable[..., Flask]) -> Flask:
    """Geçici `DATA_DIR`, `TASKS_IMMEDIATE=1`, `MAIL_BACKEND=fake` ile uygulama; bağlamı açıktır."""
    return app_factory()


@pytest.fixture
def client(app: Flask) -> FlaskClient:
    return app.test_client()


@pytest.fixture
def user(app: Flask) -> User:
    return factories.make_user(email="ayse@example.com", display_name="Ayşe Yılmaz")


@pytest.fixture
def other_user(app: Flask) -> User:
    return factories.make_user(email="mehmet@example.com", display_name="Mehmet Öztürk")


@pytest.fixture
def admin_user(app: Flask) -> User:
    return factories.make_user(email="yonetici@example.com", display_name="Yönetici", is_admin=True)


@pytest.fixture
def login() -> Callable[[FlaskClient, User], FlaskClient]:
    """`login(client, user)`: istemciyi kullanıcı olarak oturum açmış duruma getirir (parola doğrulamadan)."""

    def _login(client: FlaskClient, user: User) -> FlaskClient:
        with client.session_transaction() as session:
            session.clear()
            session["_user_id"] = user.get_id()
            session["_fresh"] = True
        return client

    return _login


@pytest.fixture
def fake_mail(app: Flask) -> FakeMailState:
    """Sahte posta durumu: `fake_mail.sent` gönderilenler, `fake_mail.add_reply(...)` gelen kutusu."""
    from app.integrations.mail.base import fake_state

    state = fake_state()
    state.clear()
    return state


@pytest.fixture
def fake_llm(app: Flask, user: User) -> FakeLLMState:
    """`user` için sahte LLM'i açar ve durumunu döner: `fake_llm.queue("yanıt")`, `fake_llm.calls`.

    Başka kullanıcı için: `factories.enable_fake_llm(other_user)`.
    """
    from app.integrations.llm.service import fake_state

    state = fake_state()
    state.clear()
    factories.enable_fake_llm(user)
    return state


@dataclass
class FrozenTime:
    now: datetime

    def move_to(self, moment: datetime) -> datetime:
        self.now = timeutil.ensure_utc(moment)
        timeutil.freeze(self.now)
        return self.now

    def tick(self, delta: timedelta | float = 1.0) -> datetime:
        """Zamanı ileri alır (`timedelta` ya da saniye)."""
        step = delta if isinstance(delta, timedelta) else timedelta(seconds=delta)
        return self.move_to(self.now + step)


@pytest.fixture
def frozen_time() -> Iterator[FrozenTime]:
    """`core.timeutil.utcnow()` değerini 2026-01-15 09:00 UTC'de dondurur; `tick` / `move_to` ile ilerler."""
    clock = FrozenTime(FROZEN_NOW)
    timeutil.freeze(FROZEN_NOW)
    try:
        yield clock
    finally:
        timeutil.unfreeze()

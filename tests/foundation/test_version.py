"""Sürüm numarası: biçimi, dosyalar arası tutarlılığı ve sitede görünmesi."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

from app.version import __version__

ROOT = Path(__file__).resolve().parents[2]


def test_version_is_semantic():
    assert re.fullmatch(r"\d+\.\d+\.\d+", __version__)


def test_pyproject_matches():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert project["version"] == __version__


def test_changelog_starts_with_the_current_version():
    headings = re.findall(r"^## (\d+\.\d+\.\d+)", (ROOT / "CHANGELOG.md").read_text(encoding="utf-8"), re.M)
    assert headings[0] == __version__
    assert headings == sorted(headings, key=lambda v: tuple(map(int, v.split("."))), reverse=True)


def test_login_page_shows_the_version(client):
    assert f"v{__version__}" in client.get("/auth/login").get_data(as_text=True)


def test_signed_in_pages_show_the_version(client, user, login):
    login(client, user)
    assert f"v{__version__}" in client.get("/", follow_redirects=True).get_data(as_text=True)

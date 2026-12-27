"""Sözleşme sabitleri: kimlik bilgisi adları, paket verisi, belgelenen tablolar."""

from __future__ import annotations

import tomllib
from pathlib import Path

from app.core import credentials
from app.extensions import db
from app.integrations import job_sources

ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "app"


class TestCredentialNames:
    def test_contract_names(self):
        assert credentials.USER_SERVICES == ("llm", "zeruh")
        assert "jobs.recruitee" in credentials.SYSTEM_SETTING_KEYS
        assert len(set(credentials.SYSTEM_SETTING_KEYS)) == len(credentials.SYSTEM_SETTING_KEYS)
        assert all(key.startswith("jobs.") for key in credentials.SYSTEM_SETTING_KEYS)

    def test_every_provider_setting_is_a_contract_name(self, app):
        job_sources.load_sources()
        used = {
            provider.credential_service
            for provider in job_sources.list_providers()
            if getattr(provider, "credential_service", None)
        }
        assert used <= set(credentials.SYSTEM_SETTING_KEYS)

    def test_names_are_documented(self):
        text = (ROOT / "docs" / "ARCHITECTURE.md").read_text(encoding="utf-8")
        for key in credentials.SYSTEM_SETTING_KEYS:
            assert f"`{key}`" in text


class TestPackageData:
    def test_every_data_file_is_covered_by_package_data(self):
        """Python dışı her dosya `pyproject.toml` paket verisi kalıplarından birine uymalı."""
        config = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        patterns = config["tool"]["setuptools"]["package-data"]["app"]
        covered: set[Path] = set()
        for pattern in patterns:
            covered.update(path for path in APP.glob(pattern) if path.is_file())
        data_files = {
            path
            for path in APP.rglob("*")
            if path.is_file()
            and path.suffix not in {".py", ".pyc"}
            and "__pycache__" not in path.parts
            and path.name != ".DS_Store"
        }
        missing = sorted(str(path.relative_to(APP)) for path in data_files - covered)
        assert missing == []


class TestDocumentedTables:
    def test_architecture_names_every_table_model(self, app):
        text = (ROOT / "docs" / "ARCHITECTURE.md").read_text(encoding="utf-8")
        names = {mapper.class_.__name__ for mapper in db.Model.registry.mappers}
        assert {name for name in names if f"`{name}`" not in text} == set()

    def test_event_kind_for_debrief_is_documented(self):
        from app.modules.interviews import day

        text = (ROOT / "docs" / "ARCHITECTURE.md").read_text(encoding="utf-8")
        assert f"`{day.DEBRIEF_EVENT}`" in text

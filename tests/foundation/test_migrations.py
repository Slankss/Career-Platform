"""Başlangıç göçü: `flask db upgrade` ile kurulan şema, modellerden `db.create_all()` ile kurulanla aynıdır.

Göç dosyası elle de düzenlendiği için (FTS5 dizini, `sqlite_autoincrement`) modellerle arasındaki her fark
burada yakalanır: tablo, sütun, dizin, benzersizlik kısıtı ve `ON DELETE` kuralıyla yabancı anahtar.
"""

from __future__ import annotations

import importlib.util
import re
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from flask import Flask
from sqlalchemy import inspect, text

from app import create_app
from app.cli import schema_differences, schema_state
from app.config import PROJECT_ROOT, TestConfig
from app.extensions import db
from app.modules.jobs import search
from tests.conftest import _reset_registries

MIGRATION_FILE = Path(PROJECT_ROOT) / "migrations" / "versions" / "0001_baslangic.py"
#: En son göç; `flask db upgrade` veritabanını bu sürüme getirir.
HEAD_REVISION = "0003_mfa_kilit_ai_izni"
FTS_TRIGGERS = {"job_postings_fts_ai", "job_postings_fts_ad", "job_postings_fts_au"}


def _fts5_available() -> bool:
    connection = sqlite3.connect(":memory:")
    try:
        connection.execute("CREATE VIRTUAL TABLE t USING fts5(x)")
    except sqlite3.DatabaseError:
        return False
    finally:
        connection.close()
    return True


def _new_app(data_dir: Path) -> Flask:
    _reset_registries()
    return create_app(TestConfig(data_dir))


def _close(application: Flask) -> None:
    with application.app_context():
        db.session.remove()
        db.engine.dispose()


def _describe_schema() -> dict[str, dict[str, Any]]:
    """Etkin uygulamanın veritabanı şeması, karşılaştırılabilir düz yapılar olarak."""
    inspector = inspect(db.engine)
    schema: dict[str, dict[str, Any]] = {}
    for table in inspector.get_table_names():
        if table == "alembic_version" or table.startswith(search.FTS_TABLE):
            continue
        columns = {
            column["name"]: (
                str(column["type"]),
                bool(column["nullable"]),
                None if column["default"] is None else str(column["default"]),
                int(column.get("primary_key") or 0),
            )
            for column in inspector.get_columns(table)
        }
        indexes = {
            index["name"]: (tuple(index["column_names"]), bool(index["unique"]))
            for index in inspector.get_indexes(table)
        }
        uniques = sorted(
            (constraint["name"], tuple(constraint["column_names"]))
            for constraint in inspector.get_unique_constraints(table)
        )
        checks = sorted(
            (constraint["name"], re.sub(r"\s+", " ", constraint["sqltext"]))
            for constraint in inspector.get_check_constraints(table)
        )
        foreign_keys = {
            foreign_key["name"]: (
                tuple(foreign_key["constrained_columns"]),
                foreign_key["referred_table"],
                tuple(foreign_key["referred_columns"]),
                (foreign_key.get("options") or {}).get("ondelete"),
            )
            for foreign_key in inspector.get_foreign_keys(table)
        }
        schema[table] = {
            "columns": columns,
            "primary_key": tuple(inspector.get_pk_constraint(table)["constrained_columns"]),
            "indexes": indexes,
            "uniques": uniques,
            "checks": checks,
            "foreign_keys": foreign_keys,
            "autoincrement": "AUTOINCREMENT"
            in db.session.scalar(
                text("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = :name"), {"name": table}
            ).upper(),
        }
    return schema


def _triggers() -> dict[str, str]:
    rows = db.session.execute(text("SELECT name, sql FROM sqlite_master WHERE type = 'trigger'")).all()
    return {name: re.sub(r"\s+", " ", sql).strip() for name, sql in rows}


def _load_migration() -> Any:
    spec = importlib.util.spec_from_file_location("baslangic_gocu", MIGRATION_FILE)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def migrated_app(tmp_path: Path) -> Any:
    application = _new_app(tmp_path / "goc")
    result = application.test_cli_runner().invoke(args=["db", "upgrade"])
    assert result.exit_code == 0, result.output
    yield application
    _close(application)


@pytest.fixture
def created_schema(tmp_path: Path) -> dict[str, dict[str, Any]]:
    application = _new_app(tmp_path / "model")
    with application.app_context():
        db.create_all()
        schema = _describe_schema()
    _close(application)
    return schema


class TestInitialMigration:
    def test_upgrade_builds_the_same_schema_as_the_models(self, migrated_app, created_schema):
        with migrated_app.app_context():
            migrated = _describe_schema()
        assert sorted(migrated) == sorted(created_schema)
        for table, expected in created_schema.items():
            for part in expected:
                assert migrated[table][part] == expected[part], f"{table}.{part}"

    def test_constraint_names_are_unique_inside_a_table(self, created_schema):
        # Aynı adı taşıyan iki kısıt ileride `batch_alter_table` ile ayrı ayrı değiştirilemez.
        for table, parts in created_schema.items():
            names = [name for name, _columns in parts["uniques"]] + [name for name, _sql in parts["checks"]]
            assert len(names) == len(set(names)), table
            assert all(names), table

    def test_every_model_table_is_covered(self, migrated_app):
        with migrated_app.app_context():
            tables = set(inspect(db.engine).get_table_names())
            assert set(db.metadata.tables) <= tables
            assert len(db.metadata.tables) > 30

    def test_foreign_keys_to_users_keep_their_delete_rule(self, created_schema):
        rules = {
            (table, name): foreign_key[3]
            for table, parts in created_schema.items()
            for name, foreign_key in parts["foreign_keys"].items()
            if foreign_key[1] == "users"
        }
        assert rules
        # Karşılaştırma anlamlı olsun: modellerde gerçekten ON DELETE kuralı var ve okunabiliyor.
        assert "CASCADE" in set(rules.values())

    def test_users_and_task_runs_never_reuse_an_id(self, migrated_app):
        with migrated_app.app_context():
            schema = _describe_schema()
        assert schema["users"]["autoincrement"] is True
        assert schema["task_runs"]["autoincrement"] is True

    def test_db_check_reports_no_pending_changes(self, migrated_app):
        result = migrated_app.test_cli_runner().invoke(args=["db", "check"])
        assert result.exit_code == 0, result.output
        with migrated_app.app_context():
            assert schema_differences() == []
            assert schema_state() == "versioned"

    def test_upgrade_is_idempotent(self, migrated_app):
        result = migrated_app.test_cli_runner().invoke(args=["db", "upgrade"])
        assert result.exit_code == 0, result.output
        with migrated_app.app_context():
            assert db.session.scalar(text("SELECT version_num FROM alembic_version")) == HEAD_REVISION

    def test_revisions_form_a_single_chain(self):
        versions = sorted(path.name for path in MIGRATION_FILE.parent.glob("*.py"))
        assert versions == ["0001_baslangic.py", "0002_sayfa_takibi.py", f"{HEAD_REVISION}.py"]
        migration = _load_migration()
        assert migration.down_revision is None

    def test_existing_database_gets_the_new_tables_on_upgrade(self, tmp_path):
        # Önceki sürümle kurulmuş veritabanı (alan kurulumları) yeni tabloları yükseltmeyle alır.
        application = _new_app(tmp_path / "eski")
        runner = application.test_cli_runner()
        assert runner.invoke(args=["db", "upgrade", "0001_baslangic"]).exit_code == 0
        with application.app_context():
            assert "page_watches" not in inspect(db.engine).get_table_names()
        result = runner.invoke(args=["db", "upgrade"])
        assert result.exit_code == 0, result.output
        with application.app_context():
            assert {"page_watches", "page_watch_items"} <= set(inspect(db.engine).get_table_names())
            assert db.session.scalar(text("SELECT version_num FROM alembic_version")) == HEAD_REVISION
        _close(application)

    def test_downgrade_removes_everything(self, migrated_app):
        result = migrated_app.test_cli_runner().invoke(args=["db", "downgrade", "base"])
        assert result.exit_code == 0, result.output
        with migrated_app.app_context():
            names = db.session.scalars(
                text("SELECT name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'")
            ).all()
        assert set(names) <= {"alembic_version"}


class TestSearchIndexInMigration:
    def test_migration_statements_match_the_lazy_fallback(self):
        migration = _load_migration()
        assert tuple(migration.FTS_DDL) == tuple(search._FTS_DDL)

    @pytest.mark.skipif(not _fts5_available(), reason="SQLite FTS5 olmadan derlenmiş")
    def test_upgrade_creates_the_index_and_triggers(self, migrated_app):
        with migrated_app.app_context():
            assert db.session.scalar(
                text("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = :name"),
                {"name": search.FTS_TABLE},
            )
            triggers = _triggers()
        assert set(triggers) == FTS_TRIGGERS

    @pytest.mark.skipif(not _fts5_available(), reason="SQLite FTS5 olmadan derlenmiş")
    def test_triggers_equal_those_of_the_lazy_path(self, migrated_app, tmp_path):
        with migrated_app.app_context():
            migrated = _triggers()
        _close(migrated_app)
        lazy_app = _new_app(tmp_path / "tembel")
        with lazy_app.app_context():
            db.create_all()
            assert search.fts_ready() is True
            lazy = _triggers()
        _close(lazy_app)
        assert migrated == lazy

    @pytest.mark.skipif(not _fts5_available(), reason="SQLite FTS5 olmadan derlenmiş")
    def test_rows_written_after_upgrade_are_searchable(self, migrated_app):
        from tests import factories

        with migrated_app.app_context():
            job = factories.make_job(description_text="Depo sayımı ve sevkiyat planlaması yapılır.")
            db.session.commit()
            assert search.fts_ready() is True
            hits = db.session.scalars(
                text(f"SELECT rowid FROM {search.FTS_TABLE} WHERE {search.FTS_TABLE} MATCH :q"),  # noqa: S608
                {"q": "sevkiyat"},
            ).all()
            assert hits == [job.id]


class TestInitDbCommand:
    def test_init_db_runs_the_migration(self, tmp_path):
        application = _new_app(tmp_path / "bos")
        result = application.test_cli_runner().invoke(args=["init-db"])
        assert result.exit_code == 0, result.output
        with application.app_context():
            assert schema_state() == "versioned"
            assert schema_differences() == []
        _close(application)

    def test_database_built_by_create_all_is_stamped_not_rebuilt(self, tmp_path):
        application = _new_app(tmp_path / "eski")
        with application.app_context():
            db.create_all()
            assert schema_state() == "unversioned"
        result = application.test_cli_runner().invoke(args=["init-db"])
        assert result.exit_code == 0, result.output
        assert "işaretlendi" in result.output
        with application.app_context():
            assert schema_state() == "versioned"
        _close(application)

    def test_unversioned_database_with_another_schema_is_left_alone(self, tmp_path):
        application = _new_app(tmp_path / "farkli")
        with application.app_context():
            db.create_all()
            db.session.execute(text("ALTER TABLE users ADD COLUMN eski_sutun VARCHAR(10)"))
            db.session.commit()
        result = application.test_cli_runner().invoke(args=["init-db"])
        assert result.exit_code != 0
        assert "Hiçbir şey değiştirilmedi" in result.output
        with application.app_context():
            assert schema_state() == "unversioned"
        _close(application)


class TestDeployFiles:
    def test_image_contains_the_migrations(self):
        dockerfile = (Path(PROJECT_ROOT) / "Dockerfile").read_text(encoding="utf-8")
        assert re.search(r"^COPY .*\bmigrations\b", dockerfile, flags=re.MULTILINE)
        ignored = (Path(PROJECT_ROOT) / ".dockerignore").read_text(encoding="utf-8").split()
        assert "migrations" not in ignored
        assert "migrations/" not in ignored

    def test_image_has_fonts_for_the_sans_document_option(self):
        dockerfile = (Path(PROJECT_ROOT) / "Dockerfile").read_text(encoding="utf-8")
        assert "fonts-inter" in dockerfile
        assert "fonts-liberation" in dockerfile

    def test_compose_assumes_a_reverse_proxy_unless_env_says_otherwise(self):
        compose = (Path(PROJECT_ROOT) / "docker-compose.yml").read_text(encoding="utf-8")
        assert 'PROXY_FIX: "${PROXY_FIX:-1}"' in compose
        example = (Path(PROJECT_ROOT) / ".env-example").read_text(encoding="utf-8").splitlines()
        assert "PROXY_FIX=1" in example

    def test_migrations_directory_is_found_from_any_working_directory(self, app):
        assert Path(app.extensions["migrate"].directory) == Path(PROJECT_ROOT) / "migrations"

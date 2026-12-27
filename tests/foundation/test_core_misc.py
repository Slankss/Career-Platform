"""Olaylar, gezinme kaydı, sayfalama, yapılandırma, form tabanı, denetim kaydı ve log maskeleme."""

from __future__ import annotations

import logging
from types import MappingProxyType

import pytest
from sqlalchemy import func, select

from app.config import Config, ConfigError, TestConfig
from app.core import audit, events, nav
from app.core.enums import STATUS_META, ApplicationStage, status_choices, status_meta
from app.core.errors import DomainError, NotFoundError, PermissionDeniedError
from app.core.pagination import Page, page_args, paginate
from app.extensions import db
from app.logging_config import redact
from app.models import AuditLog, Company
from tests import factories


class TestEvents:
    @pytest.fixture(autouse=True)
    def _isolate_receivers(self):
        """Sinyaller süreç genelidir; testin bağladığı aboneler sonrakine sızmasın."""
        before = {name: dict(signal.receivers) for name, signal in events.SIGNALS.items()}
        yield
        for name, signal in events.SIGNALS.items():
            signal.receivers.clear()
            signal.receivers.update(before[name])

    def test_subscriber_receives_payload(self, app):
        seen = []

        def on_created(sender, **payload):
            seen.append(payload)

        # Modüller de bu sinyale abonedir (ör. hatırlatmalar); sayı onların üstüne bir artar.
        already = len(events.application_created.receivers)
        events.subscribe(events.application_created, on_created)
        called = events.emit(events.application_created, user_id=1, application_id=7)
        assert called == already + 1
        assert seen == [{"user_id": 1, "application_id": 7}]

    def test_failing_subscriber_does_not_break_emitter_or_others(self, app, user, caplog):
        seen = []

        def broken(sender, **payload):
            db.session.add(Company(user_id=user.id, name="Yarım", name_norm="yarim"))
            db.session.flush()
            raise RuntimeError("abone bozuk")

        def healthy(sender, **payload):
            seen.append(payload["job_id"])

        events.subscribe(events.job_saved, broken)
        events.subscribe(events.job_saved, healthy)
        with caplog.at_level(logging.ERROR, logger="app.core.events"):
            called = events.emit(events.job_saved, user_id=user.id, job_id=3)
        assert called == 2
        assert seen == [3]
        assert "Olay abonesi hata verdi" in caplog.text
        # Bozuk abonenin yarım bıraktığı yazma geri alınmış, oturum kullanılabilir durumda.
        assert db.session.scalar(select(func.count()).select_from(Company)) == 0
        factories.make_company(user, "Sonraki kayıt")
        assert db.session.scalar(select(func.count()).select_from(Company)) == 1

    def test_same_receiver_is_connected_once(self, app):
        seen = []

        def receiver(sender, **payload):
            seen.append(1)

        events.subscribe(events.job_saved, receiver)
        events.subscribe(events.job_saved, receiver)
        events.emit(events.job_saved, user_id=1, job_id=1)
        assert seen == [1]

    def test_emit_without_subscribers(self, app):
        assert events.emit(events.resume_version_created, user_id=1, resume_version_id=1) == 0

    def test_missing_payload_keys_are_logged(self, app, caplog):
        with caplog.at_level(logging.WARNING, logger="app.core.events"):
            events.emit(events.application_stage_changed, user_id=1, application_id=2)
        assert "eksik alanlarla" in caplog.text

    def test_contract_signals_exist(self):
        assert set(events.SIGNALS) == {
            "outreach_message_sent",
            "outreach_reply_received",
            "application_created",
            "application_stage_changed",
            "job_saved",
            "interview_scheduled",
            "resume_version_created",
        }
        assert events.PAYLOADS["application_stage_changed"] == (
            "user_id",
            "application_id",
            "old",
            "new",
            "source",
        )


class TestNavRegistry:
    def test_entries_are_grouped_and_ordered(self, app):
        groups = nav.nav_groups(is_admin=False)
        assert [label for _key, label, _entries in groups] == [
            "Genel",
            "Keşif",
            "Başvuru",
            "İletişim ve hazırlık",
            "Hesap",
        ]
        keys = [entry.key for _key, _label, entries in groups for entry in entries]
        assert keys == [
            "dashboard",
            "jobs",
            "companies",
            "community",
            "applications",
            "cv",
            "cover_letters",
            "outreach",
            "interviews",
            "reminders",
            "settings",
        ]

    def test_admin_only_entries(self, app):
        assert "admin" not in [entry.key for entry in nav.nav_entries(is_admin=False)]
        assert "admin" in [entry.key for entry in nav.nav_entries(is_admin=True)]

    def test_child_module_resolves_to_parent(self, app):
        assert nav.get_nav("ats").in_activity_bar is False
        assert nav.active_entry("ats").key == "cv"
        assert nav.active_entry("cv").key == "cv"
        assert nav.active_entry("yok") is None
        assert [link.endpoint for link in nav.sidebar_links("ats")] == [
            link.endpoint for link in nav.sidebar_links("cv")
        ]

    def test_mobile_tabs(self, app):
        assert [entry.key for entry in nav.mobile_tabs()] == ["dashboard", "jobs", "applications", "outreach"]
        assert "settings" in [entry.key for entry in nav.mobile_more()]

    def test_unknown_group_is_rejected(self):
        with pytest.raises(ValueError):
            nav.NavEntry(key="x", label="X", icon="circle", endpoint="x.index", group="olmayan")

    def test_register_command_and_filter_by_role(self, app):
        nav.register_command(
            nav.Command(id="test.gizli", label="Gizli komut", endpoint="admin.index", admin_only=True)
        )
        assert "test.gizli" not in [command.id for command in nav.commands(is_admin=False)]
        assert "test.gizli" in [command.id for command in nav.commands(is_admin=True)]

    def test_registry_is_rebuilt_per_app(self, app):
        assert nav.get_nav("dashboard") is not None
        assert "test.gizli" not in [command.id for command in nav.commands(is_admin=True)]

    def test_labels_do_not_assume_a_profession(self, app):
        """Gezinme ve komut etiketleri yalnız yazılımcılara hitap etmez."""
        labels = [entry.label for entry in nav.nav_entries(is_admin=True)]
        labels += [command.label for command in nav.commands(is_admin=True)]
        labels += [link.label for entry in nav.nav_entries(is_admin=True) for link in entry.links]
        joined = " ".join(labels).lower()
        for word in ("yazılımcı", "developer", "geliştirici", "tech stack", "github"):
            assert word not in joined


class TestStatusMeta:
    def test_every_enum_value_has_turkish_meta(self):
        assert len(STATUS_META) > 80
        for (kind, value), meta in STATUS_META.items():
            assert meta.label, (kind, value)
            assert meta.color.startswith("syn-"), (kind, value)
            assert meta.icon, (kind, value)

    @pytest.mark.parametrize(
        ("kind", "enum_name"),
        [
            ("application_stage", "ApplicationStage"),
            ("task", "TaskStatus"),
            ("campaign", "CampaignStatus"),
            ("verify", "VerifyStatus"),
            ("workplace", "WorkplaceType"),
            ("visibility", "Visibility"),
            ("seniority", "Seniority"),
            ("employment_type", "EmploymentType"),
            ("question_category", "QuestionCategory"),
            ("interview_kind", "InterviewKind"),
        ],
    )
    def test_enums_are_fully_covered(self, kind, enum_name):
        from app.core import enums

        values = {member.value for member in getattr(enums, enum_name)}
        covered = {value for (meta_kind, value) in STATUS_META if meta_kind == kind}
        assert values <= covered, values - covered

    def test_application_stages_are_complete(self):
        assert status_meta("application_stage", ApplicationStage.APPLIED).label == "Başvuruldu"
        assert status_meta("application_stage", "offer").label == "Teklif"

    def test_unknown_values_fall_back(self):
        meta = status_meta("application_stage", "uydurma")
        assert meta.label == "uydurma"
        assert status_meta("olmayan_tur", None).label == "—"

    def test_choices_for_select_fields(self):
        choices = status_choices("application_stage")
        assert choices[0] == ("saved", "Kaydedildi")
        assert len(choices) == len(ApplicationStage)

    def test_question_category_label_is_profession_neutral(self):
        assert status_meta("question_category", "technical").label == "Alan bilgisi"


class TestPagination:
    def _seed(self, user, count):
        for index in range(count):
            factories.make_company(user, f"Şirket {index:03d}")

    def test_basic_paging(self, app, user):
        self._seed(user, 23)
        stmt = select(Company).where(Company.user_id == user.id).order_by(Company.name)
        page = paginate(stmt, page=2, per_page=10)
        assert isinstance(page, Page)
        assert (page.total, page.pages, page.page, len(page.items)) == (23, 3, 2, 10)
        assert page.items[0].name == "Şirket 010"
        assert (page.has_prev, page.has_next, page.prev_num, page.next_num) == (True, True, 1, 3)
        assert (page.first, page.last) == (11, 20)
        assert len(page) == 10
        assert [item.name for item in page][:1] == ["Şirket 010"]

    def test_page_beyond_the_end_returns_last_page(self, app, user):
        self._seed(user, 5)
        page = paginate(select(Company).order_by(Company.id), page=99, per_page=2)
        assert page.page == 3
        assert len(page.items) == 1
        assert page.has_next is False

    def test_empty_result(self, app):
        page = paginate(select(Company), page=1, per_page=10)
        assert (page.total, page.pages, page.items) == (0, 1, [])
        assert not page
        assert (page.first, page.last) == (0, 0)

    def test_request_arguments_are_sanitised(self, app, user):
        self._seed(user, 3)
        with app.test_request_context("/?page=abc&per_page=100000&q=acme&tag=a&tag=b"):
            assert page_args() == (1, 100)
            page = paginate(select(Company).order_by(Company.id))
            assert page.page == 1
            # Varsayılandan farklı sayfa boyu bağlantılarda korunur; `page` korunmaz.
            assert page.args == {"q": "acme", "tag": ["a", "b"], "per_page": 100}
        with app.test_request_context("/?page=-3&per_page=0"):
            assert page_args(default_per_page=25) == (1, 25)

    def test_iter_pages_has_gaps(self):
        page = Page(items=[], page=10, per_page=10, total=500)
        numbers = list(page.iter_pages())
        assert numbers[0] == 1
        assert numbers[-1] == 50
        assert None in numbers
        assert {8, 9, 10, 11, 12} <= set(numbers)

    def test_multi_column_rows(self, app, user):
        self._seed(user, 2)
        page = paginate(
            select(Company.id, Company.name).order_by(Company.id), page=1, per_page=10, scalars=False
        )
        assert page.items[0].name == "Şirket 000"

    def test_pagination_macro_keeps_filters(self, app, client, user, login):
        from flask import render_template_string

        self._seed(user, 30)

        @app.get("/_probe/list")
        def _list():
            page = paginate(select(Company).order_by(Company.id), default_per_page=10)
            return render_template_string(
                '{% import "components/ui.html" as ui %}{{ ui.pagination(page) }}', page=page
            )

        login(client, user)
        html = client.get("/_probe/list?q=acme&page=2").get_data(as_text=True)
        assert 'aria-label="Sayfalar"' in html
        assert "q=acme" in html
        assert "page=3" in html
        assert 'aria-current="page"' in html


class TestConfig_:
    BASE = MappingProxyType({"APP_SECRET_KEY": "x" * 40, "DATA_DIR": "/tmp/kw-config-test"})

    def test_secret_is_required(self):
        with pytest.raises(ConfigError):
            Config(env={})
        with pytest.raises(ConfigError):
            Config(env={"APP_SECRET_KEY": "   "})

    def test_production_needs_a_long_secret(self):
        with pytest.raises(ConfigError):
            Config(env={"APP_ENV": "production", "APP_SECRET_KEY": "kisa"})
        assert Config(env={**self.BASE, "APP_ENV": "production"}).SESSION_COOKIE_SECURE is True

    def test_development_defaults_are_safe(self):
        config = Config(env=self.BASE)
        assert config.APP_ENV == "development"
        assert config.MAIL_BACKEND == "fake"
        assert config.TASKS_IMMEDIATE is True
        assert config.REGISTRATION_MODE == "invite"
        assert config.DEBUG is False
        assert config.WTF_CSRF_ENABLED is True

    def test_real_mail_only_in_production(self):
        """Geliştirme ortamında `MAIL_BACKEND=smtp` istense bile gerçek gönderim açılmaz."""
        dev = Config(env={**self.BASE, "MAIL_BACKEND": "smtp"})
        assert (dev.MAIL_BACKEND, dev.MAIL_BACKEND_REQUESTED) == ("fake", "smtp")
        prod = Config(env={**self.BASE, "APP_ENV": "production"})
        assert prod.MAIL_BACKEND == "smtp"
        assert prod.TASKS_IMMEDIATE is False
        prod_fake = Config(env={**self.BASE, "APP_ENV": "production", "MAIL_BACKEND": "fake"})
        assert prod_fake.MAIL_BACKEND == "fake"

    @pytest.mark.parametrize(
        "env",
        [
            {"APP_ENV": "staging"},
            {"MAIL_BACKEND": "sendgrid"},
            {"REGISTRATION_MODE": "herkes"},
            {"TASKS_IMMEDIATE": "belki"},
            {"SESSION_DAYS": "sonsuz"},
            {"MAX_UPLOAD_MB": "0"},
            {"PROXY_FIX": "99"},
        ],
    )
    def test_invalid_values_stop_startup(self, env):
        with pytest.raises(ConfigError):
            Config(env={**self.BASE, **env})

    def test_paths_derive_from_data_dir(self, tmp_path):
        config = TestConfig(tmp_path)
        assert f"sqlite:///{tmp_path.resolve() / 'app.db'}" == config.SQLALCHEMY_DATABASE_URI
        assert tmp_path.resolve() / "huey.db" == config.HUEY_DB_PATH
        assert tmp_path.resolve() / "users" == config.USERS_DIR
        assert config.TESTING is True
        assert config.MAIL_BACKEND == "fake"

    def test_create_app_rejects_plain_mappings(self):
        from app import create_app

        with pytest.raises(TypeError):
            create_app({"TESTING": True})  # type: ignore[arg-type]

    def test_error_messages_do_not_echo_values(self):
        with pytest.raises(ConfigError) as info:
            Config(env={**self.BASE, "SESSION_DAYS": "gizli-deger"})
        assert "gizli-deger" not in str(info.value)


class TestErrors:
    def test_domain_error_defaults(self):
        error = DomainError("Olmadı.")
        assert (error.message, error.code, error.status_code) == ("Olmadı.", None, 400)
        assert str(error) == "Olmadı."

    def test_subclasses_carry_status(self):
        assert NotFoundError("yok").status_code == 404
        assert PermissionDeniedError("yasak").status_code == 403
        assert DomainError("x", code="ozel", status_code=409).status_code == 409


class TestAudit:
    def test_record_is_part_of_callers_transaction(self, app, user):
        audit.record(
            "test.eylem", user_id=user.id, target_type="company", target_id=5, data={"alan": "değer"}
        )
        db.session.rollback()
        assert db.session.scalar(select(func.count()).select_from(AuditLog)) == 0
        audit.record(
            "test.eylem", user_id=user.id, target_type="company", target_id=5, ip="203.0.113.9", commit=True
        )
        row = db.session.scalars(select(AuditLog)).one()
        assert (row.action, row.user_id, row.target_type, row.target_id, row.ip) == (
            "test.eylem",
            user.id,
            "company",
            5,
            "203.0.113.9",
        )


class TestLogRedaction:
    @pytest.mark.parametrize(
        "line",
        [
            "smtp password=cok-gizli-parola-123 host=mail.example.com",
            'payload {"api_key": "sk-abcdef0123456789"}',
            "Authorization: Bearer abcdef0123456789abcdef",
            "token=abcdef0123456789",
            "değer v1:gAAAAABmZ3Rlc3RfdG9rZW5fZm9yX3JlZGFjdGlvbl90ZXN0cw==",
        ],
    )
    def test_secrets_are_masked(self, line):
        cleaned = redact(line)
        for secret in ("cok-gizli-parola-123", "sk-abcdef0123456789", "abcdef0123456789abcdef", "gAAAAAB"):
            assert secret not in cleaned
        assert "***" in cleaned

    def test_ordinary_lines_are_untouched(self):
        line = "Görev tamamlandı: 12 ilan işlendi (kaynak=greenhouse)"
        assert redact(line) == line

"""Ayarlar servisleri: özel terimler, bildirim tercihi, yapay zekâ ayarı, dışa aktarım, hesap silme."""

from __future__ import annotations

import io
import json
import zipfile

import pytest
from sqlalchemy import func, select

from app.core import credentials, files, prefs, skills
from app.core.errors import DomainError
from app.extensions import db
from app.models import Company, TaskRun, User
from app.models.system import LLMCall, Notification
from app.models.user import Preference
from app.modules.settings import data, service
from tests import factories
from tests.factories import DEFAULT_PASSWORD

API_KEY = "sk-deneme-anahtar-1234567890-ZYXW"
MAIL_PASSWORD = "posta-hesabi-gizli-parolasi-555"


def read_export(user_id: int) -> tuple[zipfile.ZipFile, dict[str, int]]:
    content, stats = data.build_export(user_id)
    return zipfile.ZipFile(io.BytesIO(content)), stats


class TestCustomSkills:
    def test_save_update_and_sort(self, user):
        service.save_custom_skill(user.id, "Zimmet takibi", "zimmet, demirbaş takibi", "finance")
        service.save_custom_skill(user.id, "  Ameliyathane   hazırlığı ")
        service.save_custom_skill(
            user.id, "zimmet takibi", ["zimmet", "zimmet", "Zimmet Takibi"], "uydurma-alan"
        )
        items = service.custom_skills(user.id)
        assert [item.name for item in items] == ["Ameliyathane hazırlığı", "zimmet takibi"]
        assert items[1].aliases == ["zimmet"]
        assert items[1].domain is None

    def test_dictionary_terms_are_refused(self, user):
        known = skills.search_skills("muhasebe", limit=1)[0]
        name = known if isinstance(known, str) else getattr(known, "name", str(known))
        with pytest.raises(DomainError) as info:
            service.save_custom_skill(user.id, name)
        assert info.value.code == "skill_known"

    def test_short_and_missing(self, user):
        with pytest.raises(DomainError):
            service.save_custom_skill(user.id, " a ")
        assert service.delete_custom_skill(user.id, "yok böyle bir terim") is False

    def test_reads_legacy_plain_strings(self, user):
        prefs.set_pref(user.id, skills.CUSTOM_PREFERENCE_KEY, ["Eski terim", 42, {"name": ""}])
        assert [item.name for item in service.custom_skills(user.id)] == ["Eski terim"]

    def test_suggestions_include_own_terms_only(self, user, other_user):
        service.save_custom_skill(user.id, "Mizanpaj ustalığı")
        mine = [item.name for item in service.suggest_skills(user.id, "mizanp")]
        theirs = [item.name for item in service.suggest_skills(other_user.id, "mizanp")]
        assert "Mizanpaj ustalığı" in mine
        assert "Mizanpaj ustalığı" not in theirs
        assert service.suggest_skills(user.id, "") == []


class TestNotificationPreference:
    def test_wants_notification(self, user):
        service.set_enabled_notification_groups(user.id, ["applications", "reminders", "outreach"])
        assert not service.wants_notification(user.id, "jobs.saved_search")
        assert service.wants_notification(user.id, "reminders.due")
        assert service.wants_notification(user.id, "bilinmeyen.tur")
        assert service.wants_notification(user.id, "info")

    def test_unknown_groups_are_ignored(self, user):
        muted = service.set_enabled_notification_groups(user.id, ["applications", "uydurma"])
        assert muted == {"jobs", "outreach", "reminders"}

    def test_preference_drops_only_muted_kinds_of_that_user(self, user, other_user):
        """Tercih, bildirimi yazan tek yerde (`core.notify`) uygulanır: kapatılan küme yazılmaz."""
        from app.core.notify import notify

        service.set_enabled_notification_groups(user.id, ["applications"])
        assert notify(user.id, "jobs.saved_search", "düşer") is None
        assert notify(user.id, "applications.reply", "kalır") is not None
        assert notify(other_user.id, "jobs.saved_search", "başkasında kalır") is not None
        db.session.commit()
        titles = set(db.session.scalars(select(Notification.title)))
        assert titles == {"kalır", "başkasında kalır"}

    def test_preference_is_not_enforced_by_a_session_hook(self, app):
        """Eski `before_flush` dinleyicisi kaldırıldı: oturuma gizli bir süzgeç bağlı değildir, tek yol
        çekirdek yardımcıdır (uygulamada `Notification(...)` yazan başka yer yoktur)."""
        import re
        from pathlib import Path

        assert not hasattr(service, "drop_muted_notifications")
        root = Path(app.root_path)
        writers = sorted(
            str(path.relative_to(root))
            for path in root.rglob("*.py")
            if re.search(r"(?<![A-Za-z_])Notification\(\s*\S", path.read_text(encoding="utf-8"))
            and not path.read_text(encoding="utf-8").count("class Notification(")
        )
        assert writers == ["core/notify.py"]


class TestLLM:
    def test_defaults_and_mask(self, user):
        assert service.llm_settings(user.id).configured is False
        service.save_llm_settings(user.id, provider="anthropic", api_key=f"  {API_KEY} ")
        view = service.llm_settings(user.id)
        assert view.configured
        assert view.provider == "anthropic"
        assert view.model_fast
        assert view.model_smart
        assert API_KEY not in view.key_mask
        assert view.key_mask.endswith(API_KEY[-4:])
        assert view.monthly_budget_usd is None

    def test_key_is_not_kept_across_providers(self, user):
        service.save_llm_settings(user.id, provider="anthropic", api_key=API_KEY)
        with pytest.raises(DomainError) as info:
            service.save_llm_settings(user.id, provider="openai_compat", api_key="")
        assert info.value.code == "llm_key_missing"

    def test_validation(self, user, dns):
        dns["ic.ornek"] = ["10.0.0.5"]
        with pytest.raises(DomainError) as info:
            service.save_llm_settings(user.id, provider="uydurma", api_key=API_KEY)
        assert info.value.code == "llm_provider"
        with pytest.raises(DomainError) as info:
            service.save_llm_settings(user.id, provider="anthropic", api_key=API_KEY, monthly_budget_usd=-1)
        assert info.value.code == "llm_budget"
        with pytest.raises(DomainError) as info:
            service.save_llm_settings(
                user.id, provider="openai_compat", api_key=API_KEY, base_url="https://ic.ornek/v1"
            )
        assert info.value.code == "llm_base_url"

    def test_compatible_provider_requires_both_model_names(self, user, dns):
        """Uyumlu sağlayıcının önerilen modeli yoktur: boş model adıyla kayıt, ilk istekte bozulurdu."""
        base = {"provider": "openai_compat", "api_key": API_KEY, "base_url": "https://llm.example.com/v1"}
        with pytest.raises(DomainError) as info:
            service.save_llm_settings(user.id, **base)
        assert info.value.code == "llm_model_fast"
        with pytest.raises(DomainError) as info:
            service.save_llm_settings(user.id, **base, model_fast="hizli-model")
        assert info.value.code == "llm_model_smart"
        with pytest.raises(DomainError) as info:
            service.save_llm_settings(user.id, **base, model_fast="   ", model_smart="guclu-model")
        assert info.value.code == "llm_model_fast"
        assert credentials.get_credential(user.id, "llm") is None
        service.save_llm_settings(user.id, **base, model_fast="hizli-model", model_smart="guclu-model")
        stored = credentials.get_credential(user.id, "llm")
        assert (stored["model_fast"], stored["model_smart"]) == ("hizli-model", "guclu-model")

    def test_provider_with_defaults_does_not_need_model_names(self, user):
        service.save_llm_settings(user.id, provider="anthropic", api_key=API_KEY)
        stored = credentials.get_credential(user.id, "llm")
        assert stored["model_fast"]
        assert stored["model_smart"]

    def test_base_url_must_be_https(self, user, dns):
        """API anahtarı bu adrese gider; şifresiz adres kabul edilmez (sağlayıcı da http'yi reddeder)."""
        with pytest.raises(DomainError) as info:
            service.save_llm_settings(
                user.id,
                provider="openai_compat",
                api_key=API_KEY,
                base_url="http://llm.example.com/v1",
                model_fast="hizli-model",
                model_smart="guclu-model",
            )
        assert info.value.code == "llm_base_url"
        assert credentials.get_credential(user.id, "llm") is None

    def test_audit_never_contains_key(self, user):
        from app.models import AuditLog

        service.save_llm_settings(user.id, provider="anthropic", api_key=API_KEY)
        rows = db.session.scalars(select(AuditLog).where(AuditLog.action == "settings.llm_saved")).all()
        assert rows
        assert all(API_KEY not in json.dumps(row.data) for row in rows)

    def test_usage_this_month_is_per_user(self, user, other_user, frozen_time):
        factories.enable_fake_llm(user, monthly_budget_usd=5)
        db.session.add_all(
            [
                LLMCall(
                    user_id=user.id,
                    feature="cover_letter",
                    provider="fake",
                    model="m",
                    input_tokens=100,
                    output_tokens=40,
                    cost_usd=0.25,
                ),
                LLMCall(
                    user_id=user.id,
                    feature="cover_letter",
                    provider="fake",
                    model="m",
                    input_tokens=10,
                    output_tokens=5,
                    cost_usd=0.05,
                ),
                LLMCall(user_id=user.id, feature="interview", provider="fake", model="m", cost_usd=0.10),
                LLMCall(user_id=other_user.id, feature="gizli", provider="fake", model="m", cost_usd=9.0),
            ]
        )
        db.session.commit()
        usage = service.llm_usage(user.id)
        assert usage.calls == 3
        assert usage.spend_usd == pytest.approx(0.40)
        assert usage.budget_usd == 5
        assert usage.input_tokens == 110
        assert usage.output_tokens == 45
        features = {name: (count, pytest.approx(cost)) for name, count, cost in usage.by_feature}
        assert features == {"cover_letter": (2, pytest.approx(0.30)), "interview": (1, pytest.approx(0.10))}
        assert all(call.user_id == user.id for call in usage.recent)


class TestAccount:
    def test_change_password_rules(self, user):
        with pytest.raises(DomainError) as info:
            service.change_password(user.id, DEFAULT_PASSWORD, DEFAULT_PASSWORD)
        assert info.value.code == "password_same"
        with pytest.raises(DomainError) as info:
            service.change_password(user.id, "yanlis", "yepyeni-uzun-bir-parola-77")
        assert info.value.code == "password_wrong"

    def test_change_email_same_address_is_noop(self, user):
        assert service.change_email(user.id, "AYSE@example.com", DEFAULT_PASSWORD).email == "ayse@example.com"

    def test_change_email_moves_login_attempts_to_the_new_address(self, app, user, other_user):
        from app.models.user import LoginAttempt

        client = app.test_client()
        client.post("/auth/login", data={"email": user.email, "password": "yanlis"})
        client.post("/auth/login", data={"email": other_user.email, "password": "yanlis"})
        assert len(service.recent_sign_ins(user.id)) == 1
        service.change_email(user.id, "ayse.yeni@example.com", DEFAULT_PASSWORD)
        emails = sorted(db.session.scalars(select(LoginAttempt.email)))
        assert emails == ["ayse.yeni@example.com", other_user.email]
        assert len(service.recent_sign_ins(user.id)) == 1

    def test_update_profile_validates(self, user):
        with pytest.raises(DomainError):
            service.update_profile(user.id, display_name="A", timezone="Yok/Boyle", language="tr")
        with pytest.raises(DomainError):
            service.update_profile(user.id, display_name="A", timezone="UTC", language="xx")


class TestExport:
    def test_contains_own_rows_only(self, user, other_user):
        factories.make_company(user, "Benim Şirketim")
        factories.make_company(other_user, "Başkasının Şirketi")
        factories.make_application(user, "Benim başvurum")
        factories.make_career_profile(user, target_titles=["Muhasebe uzmanı"])
        archive, stats = read_export(user.id)
        names = archive.namelist()
        assert "BENİOKU.txt" in names
        account = json.loads(archive.read("hesap.json"))
        assert account["email"] == user.email
        companies = json.loads(archive.read("veri/companies.json"))
        assert [row["name"] for row in companies] == ["Benim Şirketim"]
        everything = "".join(archive.read(name).decode("utf-8", "replace") for name in names)
        assert "Başkasının Şirketi" not in everything
        assert other_user.email not in everything
        assert "Muhasebe uzmanı" in everything
        assert stats["rows"] >= 3
        assert stats["tables"] >= 3

    def test_secrets_are_left_out(self, user):
        service.save_llm_settings(user.id, provider="anthropic", api_key=API_KEY)
        factories.make_mail_account(user, password=MAIL_PASSWORD)
        archive, _stats = read_export(user.id)
        everything = "".join(archive.read(name).decode("utf-8", "replace") for name in archive.namelist())
        assert API_KEY not in everything
        assert MAIL_PASSWORD not in everything
        assert user.password_hash not in everything
        assert user.session_nonce not in everything
        for name in archive.namelist():
            if name.startswith("veri/"):
                for row in json.loads(archive.read(name)):
                    assert not [key for key in row if key.endswith("_enc") or key == "password_hash"], name

    def test_includes_files_but_not_old_exports(self, user):
        stored = files.save_bytes(user.id, "attachments", b"%PDF-1.4 deneme", "ozgecmis.pdf")
        files.save_bytes(user.id, data.EXPORT_AREA, b"PK\x05\x06" + b"\x00" * 18, "eski.zip")
        archive, stats = read_export(user.id)
        assert f"dosyalar/attachments/{stored.stored_name}" in archive.namelist()
        assert not [name for name in archive.namelist() if name.startswith("dosyalar/exports/")]
        assert stats["files"] == 1

    def test_new_export_replaces_previous_file(self, client, user, login):
        login(client, user)
        client.post("/settings/data/export")
        first = db.session.scalars(select(TaskRun).where(TaskRun.kind == data.EXPORT_KIND)).one()
        first_path = data.export_file(user.id, first.id)[0]
        client.post("/settings/data/export")
        runs = data.export_runs(user.id)
        assert len(runs) == 2
        assert not first_path.exists()
        assert data.export_file(user.id, runs[0].id)[0].exists()
        with pytest.raises(DomainError):
            data.export_file(user.id, first.id)

    def test_has_active_export(self, user, other_user):
        factories.make_task_run(other_user, kind=data.EXPORT_KIND, status="running")
        assert not data.has_active_export(user.id)
        factories.make_task_run(user, kind=data.EXPORT_KIND, status="queued")
        assert data.has_active_export(user.id)


class TestDeleteAccount:
    def test_removes_rows_files_and_credentials(self, app, user, other_user):
        user_id, email = user.id, user.email
        company_id = factories.make_company(user, "Silinecek").id
        factories.make_application(user, "Silinecek başvuru")
        factories.make_notification(user)
        service.save_llm_settings(user_id, provider="anthropic", api_key=API_KEY)
        prefs.set_pref(user_id, "deneme", 1)
        files.save_bytes(user_id, "attachments", b"%PDF-1.4 deneme", "dosya.pdf")
        kept_id = factories.make_company(other_user, "Kalacak").id
        other_id = other_user.id
        app.test_client().post("/auth/login", data={"email": email, "password": "yanlis"})
        directory = files.user_dir(user_id)
        assert directory.exists()
        summary = data.deletion_summary(user_id)
        assert summary["rows"] >= 4
        assert summary["files"] == 1

        data.delete_account(user_id, DEFAULT_PASSWORD, "  AYSE@example.com ")

        assert db.session.get(User, user_id) is None
        assert db.session.get(Company, company_id) is None
        assert db.session.get(Company, kept_id) is not None
        assert (
            db.session.scalar(
                select(func.count()).select_from(Preference).where(Preference.user_id == user_id)
            )
            == 0
        )
        assert db.session.scalar(select(func.count()).select_from(Notification)) == 0
        assert credentials.get_credential(user_id, "llm") is None
        assert service.recent_sign_ins(other_id) == []
        assert not directory.exists()
        for table, condition in data.export_tables(user_id):
            assert not db.session.scalar(select(func.count()).select_from(table).where(condition)), table.name

    def test_copies_made_by_others_survive(self, user, other_user):
        source = factories.publish(factories.make_company(user, "Yayınlanan"))
        source_id = source.id
        copy_id = factories.make_company(
            other_user, "Yayınlanan", origin_id=source.id, origin_user_id=user.id
        ).id
        data.delete_account(user.id, DEFAULT_PASSWORD, user.email)
        db.session.expire_all()
        assert db.session.get(Company, source_id) is None
        assert db.session.get(Company, copy_id) is not None

    def test_invites_forget_the_address(self, user, other_user, admin_user):
        """Kullanılmış davetin satırı kalır, adresi silinir; kullanılmamış adresli davet açık davete dönmez.

        Regresyon (flows-01): hesap silinince adres `invites.email` sütununda kalıyordu.
        """
        from app.core.timeutil import utcnow
        from app.models.user import Invite

        # Kullanıcı kaydolduktan sonra e-postasını değiştirmiş olabilir: davet eski adresi taşır.
        used = factories.make_invite(
            admin_user, email="ayse.eski@example.com", used_by_id=user.id, used_at=utcnow()
        ).id
        pending = factories.make_invite(admin_user, email=user.email).id
        foreign = factories.make_invite(
            admin_user, email=other_user.email, used_by_id=other_user.id, used_at=utcnow()
        ).id
        open_invite = factories.make_invite(admin_user).id
        data.delete_account(user.id, DEFAULT_PASSWORD, user.email)
        db.session.expire_all()
        kept = db.session.get(Invite, used)
        assert (kept.email, kept.used_by_id, kept.is_used) == (None, None, True)
        assert db.session.get(Invite, pending) is None
        assert db.session.get(Invite, foreign).email == other_user.email
        assert db.session.get(Invite, open_invite).is_usable()

    def test_wrong_password_or_confirmation(self, user):
        with pytest.raises(DomainError) as info:
            data.delete_account(user.id, "yanlis", user.email)
        assert info.value.code == "password_wrong"
        with pytest.raises(DomainError) as info:
            data.delete_account(user.id, DEFAULT_PASSWORD, "SİL")
        assert info.value.code == "confirmation_mismatch"
        assert db.session.get(User, user.id) is not None

    def test_last_active_admin_cannot_delete_self(self, admin_user, user):
        with pytest.raises(DomainError) as info:
            data.delete_account(admin_user.id, DEFAULT_PASSWORD, admin_user.email)
        assert info.value.code == "last_admin"
        factories.make_user(is_admin=True)
        data.delete_account(admin_user.id, DEFAULT_PASSWORD, admin_user.email)
        assert db.session.scalar(select(func.count()).select_from(User).where(User.is_admin)) == 1

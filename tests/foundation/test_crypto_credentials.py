"""Şifreleme (`security.crypto`), kimlik bilgileri (`core.credentials`) ve tercihler (`core.prefs`)."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.core import credentials, prefs
from app.extensions import db
from app.models import Credential, MailAccount, SystemSetting
from app.security import crypto
from tests import factories

SECRET = "bir-test-anahtari-0123456789-abcdefghij"


class TestCrypto:
    def test_round_trip_text(self):
        token = crypto.encrypt_text("gizli değer: çğıöşü", "deneme", secret=SECRET)
        assert token.startswith("v1:")
        assert "gizli" not in token
        assert crypto.decrypt_text(token, "deneme", secret=SECRET) == "gizli değer: çğıöşü"

    def test_round_trip_json(self):
        payload = {"api_key": "sk-123", "nested": {"liste": [1, 2, 3]}, "türkçe": "İstanbul"}
        token = crypto.encrypt_json(payload, "deneme", secret=SECRET)
        assert crypto.decrypt_json(token, "deneme", secret=SECRET) == payload

    def test_encryption_is_randomised(self):
        first = crypto.encrypt_text("aynı", "deneme", secret=SECRET)
        second = crypto.encrypt_text("aynı", "deneme", secret=SECRET)
        assert first != second

    def test_wrong_purpose_fails(self):
        token = crypto.encrypt_text("gizli", "posta", secret=SECRET)
        with pytest.raises(crypto.CryptoError):
            crypto.decrypt_text(token, "llm", secret=SECRET)

    def test_wrong_secret_fails(self):
        token = crypto.encrypt_text("gizli", "deneme", secret=SECRET)
        with pytest.raises(crypto.CryptoError):
            crypto.decrypt_text(token, "deneme", secret=SECRET + "x")

    @pytest.mark.parametrize(
        "value", ["duz-metin-parola", "", "v1:", "v1:bozuk-veri", "v2:gAAAAAB", None, 42]
    )
    def test_undecryptable_values_raise_instead_of_falling_back(self, value):
        """Çözülemeyen değer asla düz metin gibi geri verilmez."""
        with pytest.raises(crypto.CryptoError):
            crypto.decrypt_text(value, "deneme", secret=SECRET)

    def test_tampered_token_fails(self):
        token = crypto.encrypt_text("gizli", "deneme", secret=SECRET)
        tampered = token[:-4] + ("AAAA" if not token.endswith("AAAA") else "BBBB")
        with pytest.raises(crypto.CryptoError):
            crypto.decrypt_text(tampered, "deneme", secret=SECRET)

    def test_non_json_payload_fails_cleanly(self):
        token = crypto.encrypt_text("json değil", "deneme", secret=SECRET)
        with pytest.raises(crypto.CryptoError):
            crypto.decrypt_json(token, "deneme", secret=SECRET)
        with pytest.raises(crypto.CryptoError):
            crypto.encrypt_json({"x": object()}, "deneme", secret=SECRET)

    def test_non_string_plaintext_is_rejected(self):
        with pytest.raises(crypto.CryptoError):
            crypto.encrypt_text(b"bayt", "deneme", secret=SECRET)  # type: ignore[arg-type]

    def test_secret_comes_from_app_config(self, app):
        token = crypto.encrypt_text("gizli", "deneme")
        assert crypto.decrypt_text(token, "deneme") == "gizli"
        with pytest.raises(crypto.CryptoError):
            crypto.decrypt_text(token, "deneme", secret=SECRET)

    def test_derive_key_is_stable_and_purpose_bound(self):
        assert crypto.derive_key("a", SECRET) == crypto.derive_key("a", SECRET)
        assert crypto.derive_key("a", SECRET) != crypto.derive_key("b", SECRET)
        assert len(crypto.derive_key("a", SECRET)) == 32

    def test_mask_secret(self):
        assert crypto.mask_secret("sk-abcdef123456") == "••••••••3456"
        assert crypto.mask_secret("kisa") == "••••••••"
        assert crypto.mask_secret(None) == ""
        assert "abcdef" not in crypto.mask_secret("sk-abcdef123456")


class TestCredentials:
    def test_missing_credential_is_none(self, user):
        assert credentials.get_credential(user.id, "llm") is None
        assert credentials.has_credential(user.id, "llm") is False

    def test_round_trip_and_storage_is_encrypted(self, user):
        credentials.set_credential(user.id, "llm", {"provider": "fake", "api_key": "sk-cok-gizli-anahtar"})
        assert credentials.get_credential(user.id, "llm") == {
            "provider": "fake",
            "api_key": "sk-cok-gizli-anahtar",
        }
        assert credentials.has_credential(user.id, "llm") is True
        stored = db.session.scalar(select(Credential.payload_enc).where(Credential.user_id == user.id))
        assert stored.startswith("v1:")
        assert "sk-cok-gizli-anahtar" not in stored

    def test_update_overwrites(self, user):
        credentials.set_credential(user.id, "zeruh", {"api_key": "bir"})
        credentials.set_credential(user.id, "zeruh", {"api_key": "iki"})
        assert credentials.get_credential(user.id, "zeruh") == {"api_key": "iki"}
        assert len(db.session.scalars(select(Credential)).all()) == 1

    def test_credentials_are_per_user(self, user, other_user):
        credentials.set_credential(user.id, "llm", {"api_key": "benim"})
        assert credentials.get_credential(other_user.id, "llm") is None

    def test_ciphertext_cannot_be_moved_between_services(self, user):
        credentials.set_credential(user.id, "llm", {"api_key": "x"})
        row = db.session.scalars(select(Credential)).one()
        row.service = "zeruh"
        db.session.commit()
        with pytest.raises(credentials.CredentialError):
            credentials.get_credential(user.id, "zeruh")

    def test_corrupt_value_raises_domain_error_not_plaintext(self, user):
        db.session.add(Credential(user_id=user.id, service="llm", payload_enc="duz-metin-anahtar"))
        db.session.commit()
        with pytest.raises(credentials.CredentialError) as info:
            credentials.get_credential(user.id, "llm")
        assert "duz-metin-anahtar" not in info.value.message

    def test_delete(self, user):
        credentials.set_credential(user.id, "llm", {"api_key": "x"})
        assert credentials.delete_credential(user.id, "llm") is True
        assert credentials.delete_credential(user.id, "llm") is False
        assert credentials.get_credential(user.id, "llm") is None

    def test_payload_must_be_dict(self, user):
        with pytest.raises(TypeError):
            credentials.set_credential(user.id, "llm", ["liste"])  # type: ignore[arg-type]

    def test_system_settings(self, app):
        assert credentials.get_system_setting("jobs.adzuna") is None
        credentials.set_system_setting("jobs.adzuna", {"app_id": "kimlik", "app_key": "gizli-anahtar"})
        assert credentials.get_system_setting("jobs.adzuna") == {
            "app_id": "kimlik",
            "app_key": "gizli-anahtar",
        }
        stored = db.session.get(SystemSetting, "jobs.adzuna").value_enc
        assert "gizli-anahtar" not in stored
        assert credentials.delete_system_setting("jobs.adzuna") is True
        assert credentials.get_system_setting("jobs.adzuna") is None

    def test_system_setting_is_bound_to_its_key(self, app):
        credentials.set_system_setting("jobs.adzuna", {"k": "v"})
        value = db.session.get(SystemSetting, "jobs.adzuna").value_enc
        db.session.add(SystemSetting(key="jobs.jooble", value_enc=value))
        db.session.commit()
        with pytest.raises(credentials.CredentialError):
            credentials.get_system_setting("jobs.jooble")


class TestMailAccountPassword:
    def test_password_is_encrypted_and_recoverable(self, user):
        account = factories.make_mail_account(user, password="uygulama-parolasi-xyz")
        assert account.has_password
        assert account.password_enc.startswith("v1:")
        assert "uygulama-parolasi-xyz" not in account.password_enc
        assert account.get_password() == "uygulama-parolasi-xyz"

    def test_undecryptable_password_raises(self, user):
        """Eski uygulamadaki hata: çözülemeyen değer parola diye SMTP'ye gönderiliyordu."""
        account = factories.make_mail_account(user)
        account.password_enc = "eski-duz-metin-parola"
        db.session.commit()
        with pytest.raises(crypto.CryptoError):
            db.session.get(MailAccount, account.id).get_password()

    def test_password_not_in_repr(self, user):
        account = factories.make_mail_account(user, password="uygulama-parolasi-xyz")
        assert "uygulama-parolasi-xyz" not in repr(account)
        assert account.password_enc not in repr(account)


class TestPreferences:
    def test_default_when_missing(self, user):
        assert prefs.get_pref(user.id, "yok") is None
        assert prefs.get_pref(user.id, "yok", {"a": 1}) == {"a": 1}

    def test_round_trip_json_values(self, user, other_user):
        prefs.set_pref(
            user.id, "custom_skills", ["Zettelkasten", {"name": "Lojistik 4.0", "aliases": ["L4"]}]
        )
        prefs.set_pref(user.id, "sayac", 3)
        assert prefs.get_pref(user.id, "custom_skills")[0] == "Zettelkasten"
        assert prefs.get_pref(user.id, "sayac") == 3
        assert prefs.get_pref(other_user.id, "sayac") is None

    def test_overwrite_and_delete(self, user):
        prefs.set_pref(user.id, "anahtar", "bir")
        prefs.set_pref(user.id, "anahtar", "iki")
        assert prefs.get_pref(user.id, "anahtar") == "iki"
        assert prefs.delete_pref(user.id, "anahtar") is True
        assert prefs.delete_pref(user.id, "anahtar") is False
        assert prefs.get_pref(user.id, "anahtar", "varsayılan") == "varsayılan"

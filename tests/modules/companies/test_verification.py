"""Adres doğrulama: Zeruh istemcisi, hedef seçimi, sonuçların yazılması ve görev."""

from __future__ import annotations

import pytest
import responses

from app.core import credentials, http
from app.core.enums import TaskStatus, VerifyStatus
from app.core.errors import DomainError
from app.core.tasks import start_task
from app.extensions import db
from app.integrations.verification import zeruh
from app.modules.companies import tasks, verification
from tests import factories


class Recorder:
    """`TaskContext` yerine geçen sade raporlayıcı."""

    def __init__(self) -> None:
        self.lines: list[tuple[str, str]] = []
        self.steps: list[tuple[int, int | None]] = []
        self.cancel_after: int | None = None

    def log(self, message: str, level: str = "info") -> None:
        self.lines.append((level, message))

    def progress(self, current: int, total: int | None = None) -> None:
        self.steps.append((current, total))

    def check_cancelled(self) -> None:
        if self.cancel_after is not None and len(self.steps) >= self.cancel_after:
            raise RuntimeError("iptal")


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    waits: list[float] = []
    monkeypatch.setattr(verification, "pause", waits.append)
    return waits


@pytest.fixture
def fake_zeruh(monkeypatch):
    """`verify_email` yerine adres -> sonuç (ya da istisna) tablosu."""
    answers: dict[str, object] = {}
    calls: list[tuple[str, str]] = []

    def verify_email(api_key: str, email: str, *, timeout: float = 10.0) -> zeruh.VerifyResult:
        calls.append((api_key, email))
        answer = answers.get(email, VerifyStatus.VALID)
        if isinstance(answer, list):
            answer = answer.pop(0) if len(answer) > 1 else answer[0]
        if isinstance(answer, Exception):
            raise answer
        return zeruh.VerifyResult(email=email, status=answer)

    monkeypatch.setattr(zeruh, "verify_email", verify_email)
    return answers, calls


@pytest.fixture
def keyed_user(user):
    credentials.set_credential(user.id, "zeruh", {"api_key": "test-anahtari-123"})
    return user


class TestZeruhClient:
    @responses.activate
    def test_statuses_are_mapped(self, dns):
        for raw, expected in [
            ("deliverable", VerifyStatus.VALID),
            ("undeliverable", VerifyStatus.INVALID),
            ("risky", VerifyStatus.RISKY),
            ("unknown", VerifyStatus.UNKNOWN),
            ("yeni-bir-durum", VerifyStatus.UNKNOWN),
        ]:
            responses.get(zeruh.API_URL, json={"success": True, "result": {"status": raw, "reason": "x"}})
            result = zeruh.verify_email("anahtar-123", "ik@ornek-kurum.com")
            assert result.status is expected
            assert result.email == "ik@ornek-kurum.com"
        request = responses.calls[0].request
        assert request.params == {"api_key": "anahtar-123", "email_address": "ik@ornek-kurum.com"}

    @responses.activate
    @pytest.mark.parametrize(
        ("status", "error"),
        [
            (401, zeruh.ZeruhAuthError),
            (403, zeruh.ZeruhAuthError),
            (402, zeruh.ZeruhQuotaError),
            (500, zeruh.ZeruhError),
        ],
    )
    def test_http_errors(self, dns, status, error):
        responses.get(zeruh.API_URL, json={"success": False}, status=status)
        with pytest.raises(error) as raised:
            zeruh.verify_email("anahtar-123", "ik@ornek-kurum.com")
        assert "anahtar-123" not in str(raised.value)

    @responses.activate
    def test_rate_limit_and_malformed_bodies(self, dns):
        responses.get(zeruh.API_URL, json={}, status=429)
        responses.get(zeruh.API_URL, json={}, status=429)
        with pytest.raises(zeruh.ZeruhRateLimitError):
            zeruh.verify_email("anahtar-123", "ik@ornek-kurum.com")
        for body in ({"success": False, "message": "x"}, {"success": True}, ["liste"]):
            responses.get(zeruh.API_URL, json=body)
            with pytest.raises(zeruh.ZeruhError):
                zeruh.verify_email("anahtar-123", "ik@ornek-kurum.com")

    def test_missing_key_never_calls_the_service(self):
        with pytest.raises(zeruh.ZeruhAuthError):
            zeruh.verify_email("", "ik@ornek-kurum.com")

    def test_client_errors_are_http_errors(self):
        assert issubclass(zeruh.ZeruhError, http.HttpError)


class TestApiKey:
    def test_key_roundtrip(self, user, other_user):
        assert verification.has_api_key(user.id) is False
        verification.set_api_key(user.id, "  anahtar-12345  ")
        assert verification.has_api_key(user.id) is True
        assert credentials.get_credential(user.id, "zeruh") == {"api_key": "anahtar-12345"}
        assert verification.has_api_key(other_user.id) is False
        verification.delete_api_key(user.id)
        assert verification.has_api_key(user.id) is False

    @pytest.mark.parametrize("bad", ["", "kısa", "boşluk içeren anahtar", "x" * 201])
    def test_invalid_key(self, user, bad):
        with pytest.raises(DomainError):
            verification.set_api_key(user.id, bad)


class TestTargets:
    def test_unchecked_only_by_default(self, user, other_user, frozen_time):
        company = factories.make_company(user)
        other_company = factories.make_company(user)
        fresh = factories.make_contact(company)
        checked = factories.make_contact(
            company, verify_status=VerifyStatus.VALID, verify_checked_at=frozen_time.now
        )
        elsewhere = factories.make_contact(other_company)
        foreign = factories.make_contact(factories.make_company(other_user))
        assert verification.target_ids(user.id) == [fresh.id, elsewhere.id]
        assert verification.target_ids(user.id, recheck=True) == [fresh.id, checked.id, elsewhere.id]
        assert verification.target_ids(user.id, company_ids=[company.id]) == [fresh.id]
        assert verification.target_ids(user.id, contact_ids=[checked.id, foreign.id], recheck=True) == [
            checked.id
        ]
        assert verification.target_ids(user.id, company_ids=[foreign.company_id]) == []


class TestVerifyContacts:
    def test_results_are_stored_on_contacts(self, keyed_user, fake_zeruh, frozen_time, no_waiting):
        answers, calls = fake_zeruh
        company = factories.make_company(keyed_user)
        good = factories.make_contact(company, "iyi@ornek-kurum.com")
        bad = factories.make_contact(company, "yok@ornek-kurum.com")
        risky = factories.make_contact(company, "belki@ornek-kurum.com")
        answers.update({bad.email: VerifyStatus.INVALID, risky.email: VerifyStatus.RISKY})
        recorder = Recorder()
        summary = verification.verify_contacts(keyed_user.id, [good.id, bad.id, risky.id], recorder)
        assert summary.as_dict() == {
            "checked": 3,
            "valid": 1,
            "risky": 1,
            "invalid": 1,
            "unknown": 0,
            "errors": 0,
        }
        assert [c.verify_status for c in (good, bad, risky)] == [
            VerifyStatus.VALID,
            VerifyStatus.INVALID,
            VerifyStatus.RISKY,
        ]
        assert good.verify_checked_at == frozen_time.now
        assert calls == [("test-anahtari-123", c.email) for c in (good, bad, risky)]
        assert recorder.steps == [(1, 3), (2, 3), (3, 3)]
        assert ("warn", "yok@ornek-kurum.com: geçersiz.") in recorder.lines
        assert no_waiting == [0.2, 0.2], "istekler hız sınırının altında aralıklanır"

    def test_needs_an_api_key(self, user, fake_zeruh):
        contact = factories.make_contact(factories.make_company(user))
        with pytest.raises(DomainError) as error:
            verification.verify_contacts(user.id, [contact.id], Recorder())
        assert error.value.code == "verify_no_key"
        assert fake_zeruh[1] == []

    def test_foreign_and_deleted_ids_are_skipped(self, keyed_user, other_user, fake_zeruh):
        foreign = factories.make_contact(factories.make_company(other_user))
        summary = verification.verify_contacts(keyed_user.id, [foreign.id, 99999], Recorder())
        assert summary.checked == 0
        assert fake_zeruh[1] == []
        assert foreign.verify_status is VerifyStatus.UNKNOWN

    def test_single_network_error_does_not_stop_the_run(self, keyed_user, fake_zeruh):
        answers, _ = fake_zeruh
        company = factories.make_company(keyed_user)
        first = factories.make_contact(company, "bir@ornek-kurum.com")
        second = factories.make_contact(company, "iki@ornek-kurum.com")
        answers[first.email] = http.HttpError("ağ hatası")
        summary = verification.verify_contacts(keyed_user.id, [first.id, second.id], Recorder())
        assert (summary.checked, summary.errors) == (1, 1)
        assert first.verify_checked_at is None, "denetlenemeyen adres sonraki işte yeniden alınır"
        assert second.verify_status is VerifyStatus.VALID

    def test_repeated_errors_stop_and_keep_earlier_results(self, keyed_user, fake_zeruh, monkeypatch):
        monkeypatch.setattr(verification, "MAX_CONSECUTIVE_ERRORS", 2)
        answers, calls = fake_zeruh
        company = factories.make_company(keyed_user)
        contacts = [factories.make_contact(company, f"k{i}@ornek-kurum.com") for i in range(4)]
        for contact in contacts[1:]:
            answers[contact.email] = http.HttpError("ağ hatası")
        with pytest.raises(DomainError) as error:
            verification.verify_contacts(keyed_user.id, [c.id for c in contacts], Recorder())
        assert error.value.code == "verify_unreachable"
        assert len(calls) == 3
        db.session.refresh(contacts[0])
        assert contacts[0].verify_status is VerifyStatus.VALID

    @pytest.mark.parametrize(
        ("exc", "code"),
        [(zeruh.ZeruhAuthError("x"), "verify_auth"), (zeruh.ZeruhQuotaError("x"), "verify_quota")],
    )
    def test_auth_and_quota_stop_immediately(self, keyed_user, fake_zeruh, exc, code):
        answers, calls = fake_zeruh
        company = factories.make_company(keyed_user)
        first = factories.make_contact(company, "bir@ornek-kurum.com")
        second = factories.make_contact(company, "iki@ornek-kurum.com")
        third = factories.make_contact(company, "uc@ornek-kurum.com")
        answers[second.email] = exc
        with pytest.raises(DomainError) as error:
            verification.verify_contacts(keyed_user.id, [first.id, second.id, third.id], Recorder())
        assert error.value.code == code
        assert len(calls) == 2
        db.session.refresh(first)
        assert first.verify_status is VerifyStatus.VALID

    def test_rate_limit_is_retried_with_backoff(self, keyed_user, fake_zeruh, no_waiting):
        answers, calls = fake_zeruh
        contact = factories.make_contact(factories.make_company(keyed_user), "bir@ornek-kurum.com")
        answers[contact.email] = [
            zeruh.ZeruhRateLimitError("x"),
            zeruh.ZeruhRateLimitError("x"),
            VerifyStatus.VALID,
        ]
        summary = verification.verify_contacts(keyed_user.id, [contact.id], Recorder())
        assert summary.valid == 1
        assert len(calls) == 3
        assert no_waiting == [5.0, 10.0]

    def test_persistent_rate_limit_counts_as_error(self, keyed_user, fake_zeruh):
        answers, calls = fake_zeruh
        contact = factories.make_contact(factories.make_company(keyed_user), "bir@ornek-kurum.com")
        answers[contact.email] = [zeruh.ZeruhRateLimitError("x")]
        summary = verification.verify_contacts(keyed_user.id, [contact.id], Recorder())
        assert (summary.checked, summary.errors) == (0, 1)
        assert len(calls) == verification.RATE_LIMIT_RETRIES + 1


class TestVerifyTask:
    def test_task_verifies_and_is_resumable(self, keyed_user, fake_zeruh):
        answers, calls = fake_zeruh
        company = factories.make_company(keyed_user)
        first = factories.make_contact(company, "bir@ornek-kurum.com")
        second = factories.make_contact(company, "iki@ornek-kurum.com")
        answers[second.email] = zeruh.ZeruhQuotaError("x")

        run = start_task(keyed_user.id, "companies.verify", "Adres doğrulama", tasks.verify_contacts)
        assert run.status == TaskStatus.FAILED
        assert "kredisi tükendi" in run.log[-1]["msg"]
        db.session.refresh(first)
        assert first.verify_status is VerifyStatus.VALID

        answers[second.email] = VerifyStatus.INVALID
        calls.clear()
        again = start_task(keyed_user.id, "companies.verify", "Adres doğrulama", tasks.verify_contacts)
        assert again.status == TaskStatus.DONE
        assert [email for _, email in calls] == [second.email], "kaldığı yerden sürer"
        assert again.result == {"checked": 1, "valid": 0, "risky": 0, "invalid": 1, "unknown": 0, "errors": 0}
        assert (again.progress_current, again.progress_total) == (1, 1)

    def test_task_scope_and_recheck(self, keyed_user, fake_zeruh, frozen_time):
        _, calls = fake_zeruh
        company = factories.make_company(keyed_user)
        other = factories.make_company(keyed_user)
        done = factories.make_contact(company, "bir@ornek-kurum.com", verify_checked_at=frozen_time.now)
        factories.make_contact(other, "iki@baska-kurum.com")
        run = start_task(
            keyed_user.id, "companies.verify", "Adres doğrulama", tasks.verify_contacts,
            company_ids=[company.id], recheck=True,
        )  # fmt: skip
        assert run.status == TaskStatus.DONE
        assert [email for _, email in calls] == [done.email]

    def test_task_with_nothing_to_do(self, keyed_user, fake_zeruh):
        run = start_task(keyed_user.id, "companies.verify", "Adres doğrulama", tasks.verify_contacts)
        assert run.status == TaskStatus.DONE
        assert run.log[-1]["msg"] == "Denetlenecek adres yok."
        assert fake_zeruh[1] == []

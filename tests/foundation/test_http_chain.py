"""`core.http`: sunucunun göndermediği ara sertifikanın tamamlanması güveni genişletmemeli.

Sertifikalar test içinde üretilir; TLS el sıkışması bellekte yapılır (ağ yok).
"""

from __future__ import annotations

import ssl
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import requests
import responses
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import AuthorityInformationAccessOID, ExtendedKeyUsageOID, NameOID
from cryptography.x509.verification import Store, VerificationError

from app.core import http

HOST = "kariyer.ornekbanka.example"
AIA_URL = "http://sertifika.ornek-ca.example/ara.crt"
PAGE = f"https://{HOST}/ilanlar"
ISSUER_ERROR = "certificate verify failed: unable to get local issuer certificate"


@dataclass
class Issued:
    certificate: x509.Certificate
    key: ec.EllipticCurvePrivateKey

    @property
    def der(self) -> bytes:
        return self.certificate.public_bytes(serialization.Encoding.DER)

    @property
    def pem(self) -> bytes:
        return self.certificate.public_bytes(serialization.Encoding.PEM)


def _name(common_name: str) -> x509.Name:
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common_name)])


def issue(
    common_name: str,
    parent: Issued | None = None,
    *,
    ca: bool = True,
    aia: str | None = None,
    issuer_name: str | None = None,
) -> Issued:
    """`issuer_name` verilirse sertifika kendi anahtarıyla imzalanır ama veren adı o olur (sahte kök)."""
    key = ec.generate_private_key(ec.SECP256R1())
    signer = parent.key if parent else key
    issuer = parent.certificate.subject if parent else _name(issuer_name or common_name)
    issuer_public = parent.key.public_key() if parent else key.public_key()
    now = datetime.now(UTC)
    builder = (
        x509.CertificateBuilder()
        .subject_name(_name(common_name))
        .issuer_name(issuer)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=30))
        .add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(issuer_public), critical=False)
        .add_extension(
            x509.KeyUsage(
                digital_signature=not ca,
                key_cert_sign=ca,
                crl_sign=ca,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
    )
    if not ca:
        builder = builder.add_extension(
            x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False
        )
    if not ca and common_name.isascii():
        builder = builder.add_extension(
            x509.SubjectAlternativeName([x509.DNSName(common_name)]), critical=False
        )
    if aia:
        access = x509.AccessDescription(
            AuthorityInformationAccessOID.CA_ISSUERS, x509.UniformResourceIdentifier(aia)
        )
        builder = builder.add_extension(x509.AuthorityInformationAccess([access]), critical=False)
    return Issued(builder.sign(signer, hashes.SHA256()), key)


@pytest.fixture(scope="module")
def chain() -> dict[str, Issued]:
    root = issue("Sınama Kök CA")
    intermediate = issue("Sınama Ara CA", root)
    leaf = issue(HOST, intermediate, ca=False, aia=AIA_URL)
    return {"root": root, "intermediate": intermediate, "leaf": leaf}


def server_context(tmp_path: Path, leaf: Issued) -> ssl.SSLContext:
    """Yalnız kendi sertifikasını gönderen (ara sertifikayı göndermeyen) sunucu."""
    cert_file = tmp_path / "sunucu.pem"
    key_file = tmp_path / "sunucu.key"
    cert_file.write_bytes(leaf.pem)
    key_file.write_bytes(
        leaf.key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        )
    )
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert_file, key_file)
    return context


def handshake(client: ssl.SSLContext, server: ssl.SSLContext) -> None:
    client_in, client_out, server_in, server_out = (ssl.MemoryBIO() for _ in range(4))
    client_side = client.wrap_bio(client_in, client_out, server_hostname=HOST)
    server_side = server.wrap_bio(server_in, server_out, server_side=True)
    for _ in range(12):
        finished = 0
        for side in (client_side, server_side):
            try:
                side.do_handshake()
                finished += 1
            except ssl.SSLWantReadError:
                pass
        server_in.write(client_out.read())
        client_in.write(server_out.read())
        if finished == 2:
            return
    raise AssertionError("El sıkışması tamamlanmadı.")


class TestChainContext:
    def test_missing_intermediate_fails_without_help(self, tmp_path, chain):
        client = http.chain_context(())
        client.load_verify_locations(cadata=chain["root"].der)
        with pytest.raises(ssl.SSLCertVerificationError, match="local issuer certificate"):
            handshake(client, server_context(tmp_path, chain["leaf"]))

    def test_fetched_intermediate_completes_a_chain_to_a_trusted_root(self, tmp_path, chain):
        client = http.chain_context((chain["intermediate"].der,))
        client.load_verify_locations(cadata=chain["root"].der)
        handshake(client, server_context(tmp_path, chain["leaf"]))

    def test_fetched_intermediate_is_not_a_trust_anchor(self, tmp_path, chain):
        # Kök güvenilir değilken ara sertifika tek başına bağlantıyı geçerli kılmamalı: saldırgan kendi
        # "ara" sertifikasını indirtebilir.
        client = http.chain_context((chain["intermediate"].der,))
        with pytest.raises(ssl.SSLCertVerificationError):
            handshake(client, server_context(tmp_path, chain["leaf"]))

    def test_hostname_is_still_checked(self, tmp_path, chain):
        other = issue("baska.example", chain["intermediate"], ca=False)
        client = http.chain_context((chain["intermediate"].der,))
        client.load_verify_locations(cadata=chain["root"].der)
        with pytest.raises(ssl.SSLCertVerificationError, match=r"[Hh]ostname"):
            handshake(client, server_context(tmp_path, other))


class TestFetchIssuer:
    @responses.activate
    def test_downloads_the_issuing_certificate(self, chain):
        responses.get(AIA_URL, body=chain["intermediate"].der)
        found = http._fetch_issuer(chain["leaf"].certificate)
        assert found is not None
        assert found.subject == chain["intermediate"].certificate.subject

    @responses.activate
    def test_accepts_pem(self, chain):
        responses.get(AIA_URL, body=chain["intermediate"].pem)
        assert http._fetch_issuer(chain["leaf"].certificate) is not None

    @responses.activate
    def test_rejects_a_self_signed_certificate(self, chain):
        # Kendinden imzalı sertifika depoya girerse güven kökü olur; asla kabul edilmez.
        direct = issue(HOST, chain["root"], ca=False, aia=AIA_URL)
        responses.get(AIA_URL, body=chain["root"].der)
        assert http._fetch_issuer(direct.certificate) is None

    @responses.activate
    def test_rejects_an_unrelated_certificate(self, chain):
        stranger = issue("Başka Ara CA", chain["root"])
        responses.get(AIA_URL, body=stranger.der)
        assert http._fetch_issuer(chain["leaf"].certificate) is None

    @responses.activate
    def test_rejects_a_non_ca_certificate_and_garbage(self, chain):
        impostor = issue("Sınama Ara CA", chain["root"], ca=False)
        responses.get(AIA_URL, body=impostor.der)
        assert http._fetch_issuer(chain["leaf"].certificate) is None
        responses.replace(responses.GET, AIA_URL, body=b"sertifika degil")
        assert http._fetch_issuer(chain["leaf"].certificate) is None

    def test_private_download_address_is_not_fetched(self, chain):
        internal = issue(HOST, chain["intermediate"], ca=False, aia="http://169.254.169.254/ara.crt")
        assert http._fetch_issuer(internal.certificate) is None

    def test_certificate_without_the_extension_gives_nothing(self, chain):
        assert http._fetch_issuer(chain["intermediate"].certificate) is None


class TestVerifiedIntermediates:
    """İndirilen sertifikalar ancak güvenilen bir köke uzanan zincirin parçasıysa kullanılır."""

    def test_returns_the_intermediate_of_a_valid_chain(self, chain):
        found = http._verified_intermediates(
            HOST,
            chain["leaf"].certificate,
            [chain["intermediate"].certificate],
            Store([chain["root"].certificate]),
        )
        assert found == (chain["intermediate"].der,)

    def test_rejects_a_chain_that_does_not_reach_a_trusted_root(self, chain):
        other_root = issue("Başka Kök CA")
        with pytest.raises(VerificationError):
            http._verified_intermediates(
                HOST,
                chain["leaf"].certificate,
                [chain["intermediate"].certificate],
                Store([other_root.certificate]),
            )

    def test_rejects_a_certificate_for_another_host(self, chain):
        with pytest.raises(VerificationError):
            http._verified_intermediates(
                "baska.example",
                chain["leaf"].certificate,
                [chain["intermediate"].certificate],
                Store([chain["root"].certificate]),
            )

    @pytest.mark.parametrize("issuer_name", ["evil ca", "Evil  CA", " Evil CA "])
    def test_disguised_self_signed_ca_never_reaches_the_trust_store(self, tmp_path, chain, issuer_name):
        # Veren adı sahibinden yalnız harf büyüklüğü/boşlukla ayrılan sertifika OpenSSL için kendinden
        # imzalıdır; depoya girerse kök olur ve saldırganın sunucusu geçerli sayılır.
        evil = issue("Evil CA", issuer_name=issuer_name)
        leaf = issue(HOST, evil, ca=False, aia=AIA_URL)
        assert http._self_issued(evil.certificate) is True
        with pytest.raises(VerificationError):
            http._verified_intermediates(
                HOST, leaf.certificate, [evil.certificate], Store([chain["root"].certificate])
            )
        # Açığın kendisi: bu sertifika depoya girseydi el sıkışması başarılı olurdu.
        handshake(http.chain_context((evil.der,)), server_context(tmp_path, leaf))

    def test_default_store_is_the_bundle_requests_uses(self):
        assert http._trusted_roots() is http._trusted_roots()


class TestMissingIntermediates:
    @pytest.fixture(autouse=True)
    def _clean(self, monkeypatch, chain):
        http._aia_cache.clear()
        monkeypatch.setattr(http, "_trusted_roots", lambda: Store([chain["root"].certificate]))
        yield
        http._aia_cache.clear()

    @responses.activate
    def test_completes_and_caches_a_valid_chain(self, chain, monkeypatch):
        monkeypatch.setattr(http, "_peer_certificate", lambda *_args: chain["leaf"].der)
        responses.get(AIA_URL, body=chain["intermediate"].der)
        assert http._missing_intermediates(HOST, 443) == (chain["intermediate"].der,)
        assert http._missing_intermediates(HOST, 443) == (chain["intermediate"].der,)
        assert len(responses.calls) == 1

    @responses.activate
    @pytest.mark.parametrize("issuer_name", ["evil ca", "Evil  CA"])
    def test_attacker_supplied_root_is_dropped(self, monkeypatch, issuer_name):
        evil = issue("Evil CA", issuer_name=issuer_name)
        leaf = issue(HOST, evil, ca=False, aia=AIA_URL)
        monkeypatch.setattr(http, "_peer_certificate", lambda *_args: leaf.der)
        responses.get(AIA_URL, body=evil.der)
        assert http._missing_intermediates(HOST, 443) == ()

    @responses.activate
    def test_untrusted_but_well_formed_chain_is_dropped(self, monkeypatch):
        root = issue("Saldırgan Kök")
        middle = issue("Saldırgan Ara", root)
        leaf = issue(HOST, middle, ca=False, aia=AIA_URL)
        monkeypatch.setattr(http, "_peer_certificate", lambda *_args: leaf.der)
        responses.get(AIA_URL, body=middle.der)
        assert http._missing_intermediates(HOST, 443) == ()

    @responses.activate
    def test_transient_download_failure_is_retried_soon(self, chain, monkeypatch):
        monkeypatch.setattr(http, "_peer_certificate", lambda *_args: chain["leaf"].der)
        responses.get(AIA_URL, status=503)
        assert http._missing_intermediates(HOST, 443) == ()
        expires, cached = http._aia_cache[(HOST, 443)]
        assert cached == ()
        assert expires - http.time.monotonic() <= http._AIA_MISS_SECONDS
        # Kısa süre dolunca yeniden denenir ve bu kez bulunur.
        http._aia_cache[(HOST, 443)] = (http.time.monotonic() - 1, ())
        responses.replace(responses.GET, AIA_URL, body=chain["intermediate"].der)
        assert http._missing_intermediates(HOST, 443) == (chain["intermediate"].der,)

    def test_no_time_left_means_no_lookup(self, monkeypatch):
        def never(*_args):
            raise AssertionError("Süre dolmuşken sunucuya bağlanılmamalı.")

        monkeypatch.setattr(http, "_peer_certificate", never)
        assert http._missing_intermediates(HOST, 443, http.time.monotonic() - 1) == ()
        assert http._aia_cache == {}

    @responses.activate
    def test_download_gets_only_the_remaining_time(self, chain, monkeypatch):
        seen: list[float] = []
        real_fetch = http.fetch

        def spy(url, **kwargs):
            seen.append(kwargs["max_seconds"])
            return real_fetch(url, **kwargs)

        monkeypatch.setattr(http, "fetch", spy)
        monkeypatch.setattr(http, "_peer_certificate", lambda *_args: chain["leaf"].der)
        responses.get(AIA_URL, body=chain["intermediate"].der)
        http._missing_intermediates(HOST, 443, http.time.monotonic() + 3)
        assert seen
        assert all(0 < value <= 3 for value in seen)


class TestFetchRetry:
    @pytest.fixture(autouse=True)
    def _clean(self, monkeypatch):
        http._aia_cache.clear()
        monkeypatch.setattr(http, "_sleep", lambda _seconds: None)
        yield
        http._aia_cache.clear()

    @responses.activate
    def test_retries_once_with_the_completed_chain(self, chain, monkeypatch):
        calls: list[tuple[str, int]] = []

        def intermediates(host: str, port: int, _deadline: float) -> tuple[bytes, ...]:
            calls.append((host, port))
            return (chain["intermediate"].der,)

        monkeypatch.setattr(http, "_missing_intermediates", intermediates)
        responses.get(PAGE, body=requests.exceptions.SSLError(ISSUER_ERROR))
        responses.get(PAGE, body="tamam")
        response = http.get(PAGE, retries=0)
        assert response.status_code == 200
        assert response.text == "tamam"
        assert calls == [(HOST, 443)]

    @responses.activate
    def test_gives_up_when_the_chain_cannot_be_completed(self, monkeypatch):
        monkeypatch.setattr(http, "_missing_intermediates", lambda *_args: ())
        responses.get(PAGE, body=requests.exceptions.SSLError(ISSUER_ERROR))
        with pytest.raises(http.HttpError):
            http.get(PAGE, retries=0)

    @responses.activate
    def test_other_tls_errors_are_not_worked_around(self, monkeypatch):
        def never(*_args: object) -> tuple[bytes, ...]:
            raise AssertionError("Başka TLS hatasında ara sertifika aranmamalı.")

        monkeypatch.setattr(http, "_missing_intermediates", never)
        for message in ("certificate has expired", "self-signed certificate", "Hostname mismatch"):
            responses.get(PAGE, body=requests.exceptions.SSLError(f"certificate verify failed: {message}"))
            with pytest.raises(http.HttpError):
                http.get(PAGE, retries=0)

    @responses.activate
    def test_persisting_error_does_not_loop(self, chain, monkeypatch):
        monkeypatch.setattr(http, "_missing_intermediates", lambda *_args: (chain["intermediate"].der,))
        responses.get(PAGE, body=requests.exceptions.SSLError(ISSUER_ERROR))
        with pytest.raises(http.HttpError):
            http.get(PAGE, retries=0)
        assert len(responses.calls) == 2

    def test_lookup_failure_returns_nothing(self):
        # Testlerde gerçek bağlantı engellidir; arama hata fırlatmadan boş dönmelidir.
        assert http._missing_intermediates(HOST, 443) == ()

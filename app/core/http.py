"""Dış HTTP istekleri için tek kapı (SSRF korumalı `requests` sarmalayıcısı).

Yalnız http/https; hedef ad çözülür ve özel/loopback/link-local/metadata adresleri engellenir;
her yönlendirme yeniden denetlenir; yanıt boyutu ve süre sınırlıdır; User-Agent kişisel bilgi içermez.
"""

from __future__ import annotations

import contextlib
import functools
import ipaddress
import json as jsonlib
import logging
import random
import socket
import ssl
import threading
import time
import warnings
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit

import requests
import urllib3.exceptions
from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.serialization import pkcs7
from cryptography.x509.oid import AuthorityInformationAccessOID
from cryptography.x509.verification import PolicyBuilder, Store
from flask import current_app, has_app_context
from requests.adapters import HTTPAdapter
from requests.certs import where as certificate_bundle
from urllib3.connection import HTTPConnection, HTTPSConnection
from urllib3.connectionpool import HTTPConnectionPool, HTTPSConnectionPool
from urllib3.util.ssl_ import create_urllib3_context

from app.config import DEFAULT_USER_AGENT

logger = logging.getLogger(__name__)

DEFAULT_TIMEOUT: tuple[float, float] = (5.0, 20.0)
DEFAULT_MAX_BYTES = 5 * 1024 * 1024
DEFAULT_MAX_REDIRECTS = 5
_READ_CHUNK = 64 * 1024
DEFAULT_MAX_SECONDS = 60.0
_BLOCKED_MESSAGE = "Bu adrese istek yapılamaz (özel ya da yerel ağ)."
MAX_RETRY_AFTER = 10.0
_RETRY_STATUSES = frozenset({429, 502, 503, 504})
_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
_IDEMPOTENT = frozenset({"GET", "HEAD"})
_SENSITIVE_HEADERS = ("authorization", "cookie", "proxy-authorization", "x-api-key")


class HttpError(Exception):
    """Dış istek başarısız (ağ hatası, zaman aşımı, geçersiz yanıt)."""


class BlockedUrlError(HttpError):
    """Adres güvenlik kuralına takıldı (şema, özel ağ, çözülemeyen ad)."""


class ResponseTooLargeError(HttpError):
    """Yanıt izin verilen boyutu aştı."""


class HttpStatusError(HttpError):
    """`raise_for_status()` ile yükseltilen 4xx/5xx yanıtı."""

    def __init__(self, response: HttpResponse):
        super().__init__(f"HTTP {response.status_code}")
        self.response = response


@dataclass(slots=True)
class HttpResponse:
    status_code: int
    url: str
    headers: Mapping[str, str]
    content: bytes
    encoding: str | None = None
    history: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return 200 <= self.status_code < 400

    @property
    def text(self) -> str:
        return self.content.decode(self.encoding or "utf-8", errors="replace")

    def json(self) -> Any:
        try:
            return jsonlib.loads(self.content)
        except ValueError as exc:
            raise HttpError("Yanıt geçerli JSON değil.") from exc

    def raise_for_status(self) -> HttpResponse:
        if self.status_code >= 400:
            raise HttpStatusError(self)
        return self


def resolve_host(host: str, port: int) -> list[str]:
    """Ana makine adını IP adreslerine çözer. Testlerde bu işlev sahtesiyle değiştirilir."""
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError) as exc:
        raise BlockedUrlError("Adres çözülemedi.") from exc
    return list(dict.fromkeys(info[4][0] for info in infos))


def _is_public_ip(value: str) -> bool:
    try:
        ip = ipaddress.ip_address(value.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address):
        embedded = _embedded_ipv4(ip)
        if embedded is not None:
            ip = embedded
    return bool(ip.is_global) and not ip.is_multicast


_NAT64 = ipaddress.ip_network("64:ff9b::/96")


def _embedded_ipv4(ip: ipaddress.IPv6Address) -> ipaddress.IPv4Address | None:
    """IPv6 içine gömülü IPv4 adresi (eşlenmiş, NAT64, IPv4-uyumlu, 6to4); yoksa None.

    Bu biçimler ağ geçidinde IPv4'e çevrilir; gömülü adres özel ağdaysa dış adres sayılmamalıdır.
    """
    if ip.ipv4_mapped is not None:
        return ip.ipv4_mapped
    if ip.sixtofour is not None:
        return ip.sixtofour
    number = int(ip)
    if ip in _NAT64 or (number >> 32 == 0 and number > 1):
        return ipaddress.IPv4Address(number & 0xFFFFFFFF)
    return None


def validate_url(url: str, *, allow_private: bool = False) -> str:
    """Adresi denetler ve normalleştirilmiş halini döner; uygun değilse `BlockedUrlError`."""
    if not isinstance(url, str) or len(url) > 4000:
        raise BlockedUrlError("Adres geçersiz.")
    parts = urlsplit(url.strip())
    if parts.scheme.lower() not in ("http", "https"):
        raise BlockedUrlError("Yalnızca http ve https adreslerine istek yapılabilir.")
    host = parts.hostname
    if not host:
        raise BlockedUrlError("Adres geçersiz.")
    if parts.username or parts.password:
        raise BlockedUrlError("Kullanıcı bilgisi içeren adreslere istek yapılamaz.")
    try:
        port = parts.port or (443 if parts.scheme.lower() == "https" else 80)
    except ValueError as exc:
        raise BlockedUrlError("Adres geçersiz.") from exc
    if not allow_private:
        addresses = resolve_host(host, port)
        if not addresses or not all(_is_public_ip(address) for address in addresses):
            raise BlockedUrlError(_BLOCKED_MESSAGE)
    return parts.geturl()


def is_public_url(url: str) -> bool:
    """Adres dış isteğe uygun mu? (Form doğrulamasında kullanılır.)"""
    try:
        validate_url(url)
    except BlockedUrlError:
        return False
    return True


def user_agent() -> str:
    if has_app_context():
        return str(current_app.config.get("HTTP_USER_AGENT") or DEFAULT_USER_AGENT)
    return DEFAULT_USER_AGENT


def _sleep(seconds: float) -> None:
    time.sleep(seconds)


def _retry_delay(attempt: int, retry_after: str | None) -> float | None:
    """Sonraki denemeden önce beklenecek süre; sunucu çok uzun bekletiyorsa None (vazgeç)."""
    if retry_after:
        try:
            wait = float(retry_after)
        except ValueError:
            wait = None
        if wait is not None:
            return wait if 0 <= wait <= MAX_RETRY_AFTER else None
    return min(MAX_RETRY_AFTER, 0.5 * (2**attempt) + random.uniform(0, 0.25))


def _guard_socket(sock: socket.socket) -> socket.socket:
    """Bağlanılan gerçek adresi, tek bayt gönderilmeden önce denetler (DNS yeniden bağlama).

    Doğrulama ile bağlantı arasında ad başka bir adrese çözülebilir. Adres okunamıyorsa da engellenir.
    """
    try:
        peer = str(sock.getpeername()[0])
    except (OSError, IndexError, TypeError):
        peer = ""
    if not _is_public_ip(peer):
        sock.close()
        raise BlockedUrlError(_BLOCKED_MESSAGE)
    return sock


class _GuardedHTTPConnection(HTTPConnection):
    def _new_conn(self) -> socket.socket:
        return _guard_socket(super()._new_conn())


class _GuardedHTTPSConnection(HTTPSConnection):
    def _new_conn(self) -> socket.socket:
        return _guard_socket(super()._new_conn())


class _GuardedHTTPPool(HTTPConnectionPool):
    ConnectionCls = _GuardedHTTPConnection


class _GuardedHTTPSPool(HTTPSConnectionPool):
    ConnectionCls = _GuardedHTTPSConnection


class _GuardedAdapter(HTTPAdapter):
    """Her yeni soketin karşı ucunu denetleyen bağlantı sınıflarını kullanan `requests` bağdaştırıcısı.

    `extra_cas` verilirse (sunucunun göndermediği ara sertifikalar, bkz. `_missing_intermediates`) TLS
    bağlamına zincir kurmak için eklenir.
    """

    def __init__(self, *, extra_cas: tuple[bytes, ...] = ()) -> None:
        self._extra_cas = extra_cas
        super().__init__()

    def init_poolmanager(self, *args: Any, **kwargs: Any) -> None:
        if self._extra_cas:
            kwargs["ssl_context"] = chain_context(self._extra_cas)
        super().init_poolmanager(*args, **kwargs)
        self.poolmanager.pool_classes_by_scheme = {"http": _GuardedHTTPPool, "https": _GuardedHTTPSPool}


# --- Eksik ara sertifika (AIA) ----------------------------------------------------------------------
#
# Bazı sunucular yalnız kendi sertifikasını gönderir, ara sertifikayı göndermez. Tarayıcılar eksik
# halkayı sertifikadaki "CA Issuers" adresinden indirip tamamlar; Python tamamlamaz ve bağlantı
# "unable to get local issuer certificate" ile düşer. Aynısı burada yapılır. Güven azalmaz: indirilen
# sertifika yalnız zincir kurmaya yarar, zincir yine sistemin güvendiği bir kökte bitmek zorundadır
# (indirilenler önce `_verified_intermediates` ile bağımsız doğrulanır; `chain_context` kısmi zinciri
# kapatır).

_AIA_MAX_DEPTH = 3
_AIA_MAX_BYTES = 64 * 1024
_AIA_TIMEOUT: tuple[float, float] = (3.0, 5.0)
#: Bir aramanın (sertifikayı okuma + indirmeler) toplam süresi; çağıranın süre sınırını da aşamaz.
_AIA_BUDGET_SECONDS = 10.0
_AIA_MIN_SECONDS = 1.0
_AIA_CACHE_SECONDS = 24 * 3600.0
#: Tamamlanamayan arama kısa süre anımsanır: geçici bir indirme hatası makineyi bir gün kilitlemesin.
_AIA_MISS_SECONDS = 300.0
_AIA_CACHE_SIZE = 128
#: (ana makine, kapı) -> (geçerlilik sonu, doğrulanmış ara sertifikalar)
_aia_cache: dict[tuple[str, int], tuple[float, tuple[bytes, ...]]] = {}


def chain_context(extra_cas: tuple[bytes, ...]) -> ssl.SSLContext:
    """Verilen ara sertifikaları (DER) zincir kurmak için tanıyan, güveni genişletmeyen TLS bağlamı.

    Yalnız `_verified_intermediates` içinden geçmiş sertifikalarla çağrılmalıdır: OpenSSL, depodaki
    kendinden imzalı her sertifikayı güven kökü sayar.
    """
    context = create_urllib3_context()
    # Kısmi zincir açıkken depodaki her sertifika güven kökü sayılır; indirilen ara sertifika kök olmamalı.
    context.verify_flags &= ~ssl.VERIFY_X509_PARTIAL_CHAIN
    for der in extra_cas:
        context.load_verify_locations(cadata=der)
    return context


def _missing_issuer(exc: BaseException) -> bool:
    return isinstance(exc, requests.exceptions.SSLError) and "local issuer certificate" in str(exc)


@functools.lru_cache(maxsize=1)
def _trusted_roots() -> Store:
    """`requests`in bağlantıda kullandığı kök sertifika demeti (certifi)."""
    marker = b"-----END CERTIFICATE-----"
    roots: list[x509.Certificate] = []
    with warnings.catch_warnings():
        # Demetteki eski bir kök yüzünden kitaplığın verdiği uyarı/hata tüm demeti kullanılmaz kılmasın.
        warnings.simplefilter("ignore")
        for block in Path(certificate_bundle()).read_bytes().split(marker):
            if b"-----BEGIN CERTIFICATE-----" not in block:
                continue
            try:
                roots.append(x509.load_pem_x509_certificate(block + marker))
            except ValueError:
                continue
    return Store(roots)


def _canonical(name: x509.Name) -> str:
    """Adın OpenSSL'in karşılaştırdığına yakın biçimi: harf büyüklüğü ve boşluk farkı silinir."""
    parts = [
        f"{attribute.oid.dotted_string}={' '.join(str(attribute.value).casefold().split())}"
        for attribute in name
    ]
    return ",".join(parts)


def _self_issued(certificate: x509.Certificate) -> bool:
    """Veren ile sahip aynı mı? OpenSSL gibi harf büyüklüğü ve boşluk farkı gözetilmez."""
    return certificate.subject == certificate.issuer or _canonical(certificate.subject) == _canonical(
        certificate.issuer
    )


def _verified_intermediates(
    host: str, leaf: x509.Certificate, candidates: list[x509.Certificate], store: Store | None = None
) -> tuple[bytes, ...]:
    """İndirilen sertifikalardan, `leaf`ı güvenilen bir köke bağlayan zincirde gerçekten yer alanlar.

    İndirilen içerik saldırganın denetiminde olabilir; bu yüzden zincir burada bağımsız doğrulanır
    (imzalar, süreler, ad, kök). Güvenilen bir kökte bitmeyen zincirden hiçbir sertifika kullanılmaz;
    böylece depoya giren her sertifika, zaten güvenilen bir kökün imzaladığı bir ara sertifikadır.
    Doğrulanamazsa `VerificationError`/`ValueError` fırlatır.
    """
    try:
        subject: x509.GeneralName = x509.IPAddress(ipaddress.ip_address(host))
    except ValueError:
        subject = x509.DNSName(host.encode("idna").decode("ascii"))
    verifier = PolicyBuilder().store(store or _trusted_roots()).build_server_verifier(subject)
    chain = verifier.verify(leaf, candidates)
    middle = chain[1:-1]
    if any(_self_issued(certificate) for certificate in middle):
        raise ValueError("Zincirde kendinden imzalı ara sertifika var.")
    return tuple(certificate.public_bytes(serialization.Encoding.DER) for certificate in middle)


def _peer_certificate(host: str, port: int, timeout: float = _AIA_TIMEOUT[0]) -> bytes | None:
    """Sunucunun kendi sertifikası (DER). Doğrulama yapılmaz, veri gönderilmez; yalnız sertifika okunur."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    sock = _guard_socket(socket.create_connection((host, port), timeout=timeout))
    with context.wrap_socket(sock, server_hostname=host) as tls:
        return tls.getpeercert(binary_form=True)


def _load_certificates(data: bytes) -> list[x509.Certificate]:
    loaders = (
        lambda: [x509.load_der_x509_certificate(data)],
        lambda: x509.load_pem_x509_certificates(data),
        lambda: pkcs7.load_der_pkcs7_certificates(data),
        lambda: pkcs7.load_pem_pkcs7_certificates(data),
    )
    for load in loaders:
        try:
            return list(load())
        except (ValueError, TypeError):
            continue
    return []


def _issuer_urls(certificate: x509.Certificate) -> list[str]:
    try:
        access = certificate.extensions.get_extension_for_class(x509.AuthorityInformationAccess).value
    except x509.ExtensionNotFound:
        return []
    return [
        str(entry.access_location.value)
        for entry in access
        if entry.access_method == AuthorityInformationAccessOID.CA_ISSUERS
        and isinstance(entry.access_location, x509.UniformResourceIdentifier)
        and str(entry.access_location.value).lower().startswith(("http://", "https://"))
    ]


def _is_ca(certificate: x509.Certificate) -> bool:
    try:
        return bool(certificate.extensions.get_extension_for_class(x509.BasicConstraints).value.ca)
    except x509.ExtensionNotFound:
        return False


def _issued_by(child: x509.Certificate, candidate: x509.Certificate) -> bool:
    try:
        child.verify_directly_issued_by(candidate)
    except Exception:
        return False
    return True


def _fetch_issuer(child: x509.Certificate, deadline: float = float("inf")) -> x509.Certificate | None:
    """`child`ı imzalayan ara sertifika adayı; kök (kendinden imzalı) ya da ilgisiz sertifika alınmaz.

    Buradaki eleme yalnız ön süzgeçtir; güven kararı `_verified_intermediates` içindedir.
    """
    for url in _issuer_urls(child)[:2]:
        remaining = deadline - time.monotonic()
        if remaining < _AIA_MIN_SECONDS:
            return None
        try:
            response = fetch(
                url,
                timeout=(min(_AIA_TIMEOUT[0], remaining), min(_AIA_TIMEOUT[1], remaining)),
                max_bytes=_AIA_MAX_BYTES,
                max_redirects=2,
                retries=0,
                max_seconds=remaining,
                complete_chain=False,
            )
        except (HttpError, BlockedUrlError):
            continue
        if response.status_code != 200:
            continue
        for candidate in _load_certificates(response.content):
            if (
                candidate.subject == child.issuer
                and not _self_issued(candidate)
                and _is_ca(candidate)
                and _issued_by(child, candidate)
            ):
                return candidate
    return None


def _remember(key: tuple[str, int], chain: tuple[bytes, ...]) -> tuple[bytes, ...]:
    if len(_aia_cache) >= _AIA_CACHE_SIZE:
        _aia_cache.clear()
    _aia_cache[key] = (time.monotonic() + (_AIA_CACHE_SECONDS if chain else _AIA_MISS_SECONDS), chain)
    return chain


def _missing_intermediates(host: str, port: int, deadline: float = float("inf")) -> tuple[bytes, ...]:
    """Sunucunun göndermediği, doğrulanmış ara sertifikalar (DER); bulunamazsa boş. Hata fırlatmaz.

    Toplam süre `_AIA_BUDGET_SECONDS` ve çağıranın `deadline`ı ile sınırlıdır.
    """
    key = (host.lower(), port)
    cached = _aia_cache.get(key)
    if cached is not None and time.monotonic() < cached[0]:
        return cached[1]
    deadline = min(deadline, time.monotonic() + _AIA_BUDGET_SECONDS)
    if deadline - time.monotonic() < _AIA_MIN_SECONDS:
        return ()
    try:
        der = _peer_certificate(host, port, min(_AIA_TIMEOUT[0], deadline - time.monotonic()))
        if not der:
            return _remember(key, ())
        leaf = x509.load_der_x509_certificate(der)
        candidates: list[x509.Certificate] = []
        current: x509.Certificate | None = leaf
        while current is not None and len(candidates) < _AIA_MAX_DEPTH:
            current = _fetch_issuer(current, deadline)
            if current is not None:
                candidates.append(current)
        chain = _verified_intermediates(host, leaf, candidates) if candidates else ()
    except Exception as exc:
        logger.debug("Ara sertifika zinciri tamamlanamadı (%s): %s", host, type(exc).__name__)
        return _remember(key, ())
    if chain:
        logger.info("Sunucu ara sertifikayı göndermiyor, zincir tamamlandı: %s", host)
    return _remember(key, chain)


def _expired(deadline: float) -> bool:
    return time.monotonic() > deadline


def _origin(url: str) -> tuple[str, str | None, int | None]:
    parts = urlsplit(url)
    scheme = parts.scheme.lower()
    return scheme, parts.hostname, parts.port or (443 if scheme == "https" else 80)


def _read_limited(response: requests.Response, max_bytes: int, deadline: float = float("inf")) -> bytes:
    declared = response.headers.get("Content-Length")
    if declared and declared.isdigit() and int(declared) > max_bytes:
        raise ResponseTooLargeError("Yanıt izin verilen boyuttan büyük.")
    chunks: list[bytes] = []
    size = 0
    watchdog = _ReadWatchdog(response, deadline)
    try:
        return _read_body(response, max_bytes, deadline, chunks, size)
    finally:
        if watchdog.stop():
            raise HttpError("İstek zaman sınırını aştı.")


def _response_socket(response: requests.Response) -> Any:
    """Yanıtın okunduğu soket; bulunamazsa None (sahte yanıtlar)."""
    sock = getattr(getattr(response.raw, "connection", None), "sock", None)
    if sock is not None:
        return sock
    # "Connection: close" yanıtında bağlantı nesnesi soketi bırakır; okuma dosya nesnesi üzerinden sürer.
    reader = getattr(getattr(response.raw, "_fp", None), "fp", None)
    return getattr(getattr(reader, "raw", None), "_sock", None)


class _ReadWatchdog:
    """Süre dolunca bağlantıyı kapatır.

    Okuma döngüsündeki süre denetimi yalnız veri döndükçe çalışır; çıktı üretmeyen bayt akışı (boş
    sıkıştırma blokları, bayt bayt gönderilen parça başlığı) kitaplığın içinde bekletir ve denetime hiç
    dönülmez. Sahte yanıtlarda (testler) soket yoktur; o zaman hiçbir şey yapmaz.
    """

    def __init__(self, response: requests.Response, deadline: float) -> None:
        self.fired = False
        self._done = False
        self._timer: threading.Timer | None = None
        sock = _response_socket(response)
        remaining = deadline - time.monotonic()
        if sock is None or remaining == float("inf"):
            return
        self._sock = sock
        self._timer = threading.Timer(max(0.0, remaining), self._close)
        self._timer.daemon = True
        self._timer.start()

    def _close(self) -> None:
        if self._done:
            return
        self.fired = True
        with contextlib.suppress(OSError):
            self._sock.shutdown(socket.SHUT_RDWR)

    def stop(self) -> bool:
        """Zamanlayıcıyı durdurur; bağlantıyı kapatmak zorunda kaldıysa True."""
        self._done = True
        if self._timer is not None:
            self._timer.cancel()
        return self.fired


def _read_body(
    response: requests.Response, max_bytes: int, deadline: float, chunks: list[bytes], size: int
) -> bytes:
    while True:
        # `read1` soketten gelen kadarını döndürür. Belirli bir boyut dolana dek bekleyen okuma, baytları
        # tek tek ama soket zaman aşımından sık gönderen sunucuda süre denetimine hiç dönmezdi.
        try:
            chunk = response.raw.read1(_READ_CHUNK, decode_content=True)
        except (urllib3.exceptions.HTTPError, OSError) as exc:
            raise HttpError(f"Yanıt okunamadı: {type(exc).__name__}") from None
        if not chunk:
            break
        size += len(chunk)
        if size > max_bytes:
            raise ResponseTooLargeError("Yanıt izin verilen boyuttan büyük.")
        if _expired(deadline):
            raise HttpError("İstek zaman sınırını aştı.")
        chunks.append(chunk)
    return b"".join(chunks)


def fetch(
    url: str,
    *,
    method: str = "GET",
    params: Mapping[str, Any] | None = None,
    headers: Mapping[str, str] | None = None,
    json: Any = None,
    data: Any = None,
    auth: tuple[str, str] | None = None,
    timeout: float | tuple[float, float] = DEFAULT_TIMEOUT,
    max_bytes: int = DEFAULT_MAX_BYTES,
    max_redirects: int = DEFAULT_MAX_REDIRECTS,
    retries: int = 2,
    allow_private: bool = False,
    max_seconds: float = DEFAULT_MAX_SECONDS,
    complete_chain: bool = True,
) -> HttpResponse:
    """Güvenli HTTP isteği.

    - Sunucu ara sertifikayı göndermiyorsa eksik halka sertifikadaki adresten indirilip bir kez daha
      denenir (`complete_chain`); zincir yine güvenilen bir kökte bitmek zorundadır.

    - 429/502/503/504 ve bağlantı hatalarında GET/HEAD için `retries` kez, artan beklemeyle
      (varsa `Retry-After`'a uyarak) yeniden dener.
    - Yönlendirmeleri kendisi izler; her adımda adres yeniden denetlenir; şema, ana makine ya da
      kapı değişirse kimlik başlıkları düşürülür.
    - Bağlanılan gerçek adres istek gönderilmeden önce yeniden denetlenir (DNS yeniden bağlama).
    - Yeniden denemeler ve yönlendirmeler dahil toplam süre `max_seconds` ile sınırlıdır.
    - Ağ hatasında `HttpError`, engellenen adreste `BlockedUrlError` fırlatır; 4xx/5xx yanıt döner
      (`raise_for_status()` çağrılabilir).
    """
    method = method.upper()
    request_headers = {"User-Agent": user_agent(), "Accept": "*/*"}
    request_headers.update(headers or {})
    current_url = validate_url(url, allow_private=allow_private)
    history: list[str] = []
    body_json, body_data, query, credentials = json, data, params, auth
    deadline = time.monotonic() + max(0.0, float(max_seconds))
    chased: set[tuple[str, str | None, int | None]] = set()
    extra_cas: tuple[bytes, ...] = ()

    with requests.Session() as session:
        session.trust_env = False  # ortamdaki vekil/.netrc ayarları isteği başka yere taşımasın
        if not allow_private:
            session.mount("http://", _GuardedAdapter())
            session.mount("https://", _GuardedAdapter())
        redirects = 0
        attempt = 0
        while True:
            if _expired(deadline):
                raise HttpError("İstek zaman sınırını aştı.")
            try:
                response = session.request(
                    method,
                    current_url,
                    params=query,
                    headers=request_headers,
                    json=body_json,
                    data=body_data,
                    auth=credentials,
                    timeout=timeout,
                    allow_redirects=False,
                    stream=True,
                )
            except requests.RequestException as exc:
                origin = _origin(current_url)
                if complete_chain and not allow_private and origin not in chased and _missing_issuer(exc):
                    chased.add(origin)
                    extra_cas += _missing_intermediates(str(origin[1]), int(origin[2] or 443), deadline)
                    if extra_cas:
                        session.mount("https://", _GuardedAdapter(extra_cas=extra_cas))
                        continue
                if method in _IDEMPOTENT and attempt < retries:
                    _sleep(_retry_delay(attempt, None) or 0)
                    attempt += 1
                    continue
                # Zincirlenen istisna tam adresi (sorgu dizesindeki API anahtarıyla) taşır; loga girmesin.
                raise HttpError(f"İstek başarısız: {type(exc).__name__}") from None

            try:
                if response.status_code in _REDIRECT_STATUSES and response.headers.get("Location"):
                    redirects += 1
                    if redirects > max_redirects:
                        raise HttpError("Çok fazla yönlendirme.")
                    next_url = validate_url(
                        urljoin(current_url, response.headers["Location"]), allow_private=allow_private
                    )
                    if _origin(next_url) != _origin(current_url):
                        credentials = None
                        request_headers = {
                            k: v for k, v in request_headers.items() if k.lower() not in _SENSITIVE_HEADERS
                        }
                    if response.status_code in (301, 302, 303) and method not in _IDEMPOTENT:
                        method, body_json, body_data = "GET", None, None
                    history.append(current_url)
                    current_url, query = next_url, None
                    attempt = 0
                    continue

                if response.status_code in _RETRY_STATUSES and method in _IDEMPOTENT and attempt < retries:
                    delay = _retry_delay(attempt, response.headers.get("Retry-After"))
                    if delay is not None:
                        _sleep(delay)
                        attempt += 1
                        continue

                content = b"" if method == "HEAD" else _read_limited(response, max_bytes, deadline)
                return HttpResponse(
                    status_code=response.status_code,
                    url=current_url,
                    headers=dict(response.headers),
                    content=content,
                    encoding=response.encoding,
                    history=history,
                )
            except requests.RequestException as exc:
                raise HttpError(f"Yanıt okunamadı: {type(exc).__name__}") from None
            finally:
                response.close()


def get(url: str, **kwargs: Any) -> HttpResponse:
    return fetch(url, method="GET", **kwargs)


def post(url: str, **kwargs: Any) -> HttpResponse:
    return fetch(url, method="POST", **kwargs)


def get_json(url: str, **kwargs: Any) -> Any:
    """GET + durum denetimi + JSON; hata durumunda `HttpError`."""
    return get(url, **kwargs).raise_for_status().json()

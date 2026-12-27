"""Dış HTTP istekleri için tek kapı (SSRF korumalı `requests` sarmalayıcısı).

Yalnız http/https; hedef ad çözülür ve özel/loopback/link-local/metadata adresleri engellenir;
her yönlendirme yeniden denetlenir; yanıt boyutu ve süre sınırlıdır; User-Agent kişisel bilgi içermez.
"""

from __future__ import annotations

import ipaddress
import json as jsonlib
import logging
import random
import socket
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urljoin, urlsplit

import requests
from flask import current_app, has_app_context
from requests.adapters import HTTPAdapter
from urllib3.connection import HTTPConnection, HTTPSConnection
from urllib3.connectionpool import HTTPConnectionPool, HTTPSConnectionPool

from app.config import DEFAULT_USER_AGENT

logger = logging.getLogger(__name__)

DEFAULT_TIMEOUT: tuple[float, float] = (5.0, 20.0)
DEFAULT_MAX_BYTES = 5 * 1024 * 1024
DEFAULT_MAX_REDIRECTS = 5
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
    """Her yeni soketin karşı ucunu denetleyen bağlantı sınıflarını kullanan `requests` bağdaştırıcısı."""

    def init_poolmanager(self, *args: Any, **kwargs: Any) -> None:
        super().init_poolmanager(*args, **kwargs)
        self.poolmanager.pool_classes_by_scheme = {"http": _GuardedHTTPPool, "https": _GuardedHTTPSPool}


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
    for chunk in response.iter_content(chunk_size=64 * 1024):
        size += len(chunk)
        if size > max_bytes:
            raise ResponseTooLargeError("Yanıt izin verilen boyuttan büyük.")
        # Soket zaman aşımı her okuma içindir; damla damla yanıt veren sunucu işçiyi saatlerce tutmasın.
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
) -> HttpResponse:
    """Güvenli HTTP isteği.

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

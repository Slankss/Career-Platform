"""Dış istek kapısı (`core.http`): SSRF koruması, yönlendirme, boyut sınırı, yeniden deneme."""

from __future__ import annotations

import threading
import time
from types import SimpleNamespace

import pytest
import requests
import responses

from app.core import http


class TestValidateUrl:
    @pytest.mark.parametrize(
        "url",
        [
            "http://127.0.0.1/",
            "http://127.0.0.1:8000/admin",
            "http://localhost/",
            "http://10.0.0.5/",
            "http://172.16.3.4/",
            "http://192.168.1.1/",
            "http://169.254.169.254/latest/meta-data/",
            "http://0.0.0.0/",
            "http://[::1]/",
            "http://[fe80::1]/",
            "http://[fd00::1]/",
            "http://[::ffff:10.0.0.1]/",
            "http://100.64.0.1/",
            "http://224.0.0.1/",
        ],
    )
    def test_private_and_local_addresses_are_blocked(self, dns, url):
        dns["localhost"] = ["127.0.0.1"]
        with pytest.raises(http.BlockedUrlError):
            http.validate_url(url)
        assert http.is_public_url(url) is False

    @pytest.mark.parametrize(
        "url",
        [
            "file:///etc/passwd",
            "ftp://example.com/x",
            "gopher://example.com",
            "javascript:alert(1)",
            "//example.com",
            "",
            "http://",
        ],
    )
    def test_only_http_and_https(self, url):
        with pytest.raises(http.BlockedUrlError):
            http.validate_url(url)

    def test_credentials_in_url_are_rejected(self):
        with pytest.raises(http.BlockedUrlError):
            http.validate_url("https://kullanici:parola@example.com/")

    def test_hostname_resolving_to_private_ip_is_blocked(self, dns):
        dns["ic.sirket.example"] = ["10.1.2.3"]
        with pytest.raises(http.BlockedUrlError):
            http.validate_url("https://ic.sirket.example/api")

    def test_any_private_address_among_many_blocks(self, dns):
        dns["karisik.example"] = ["93.184.216.34", "127.0.0.1"]
        with pytest.raises(http.BlockedUrlError):
            http.validate_url("https://karisik.example/")

    def test_unresolvable_host_is_blocked(self, dns):
        dns["yok.example"] = []
        with pytest.raises(http.BlockedUrlError):
            http.validate_url("https://yok.example/")

    def test_public_url_passes(self):
        assert (
            http.validate_url("https://example.com/ilanlar?q=güvenlik")
            == "https://example.com/ilanlar?q=güvenlik"
        )
        assert http.is_public_url("https://example.com/") is True

    def test_allow_private_is_explicit(self):
        assert http.validate_url("http://127.0.0.1:9000/", allow_private=True) == "http://127.0.0.1:9000/"


class TestFetch:
    @responses.activate
    def test_get_returns_response_and_sends_neutral_user_agent(self, app):
        responses.get("https://api.example.com/jobs", json={"jobs": [1, 2]}, status=200)
        response = http.get("https://api.example.com/jobs", params={"q": "muhasebe"})
        assert response.ok
        assert response.status_code == 200
        assert response.json() == {"jobs": [1, 2]}
        sent = responses.calls[0].request
        assert sent.headers["User-Agent"] == app.config["HTTP_USER_AGENT"]
        assert "@" not in sent.headers["User-Agent"]
        assert "q=muhasebe" in sent.url

    @responses.activate
    def test_blocked_url_makes_no_request(self, dns):
        dns["ic.example"] = ["192.168.0.10"]
        with pytest.raises(http.BlockedUrlError):
            http.get("http://ic.example/")
        assert len(responses.calls) == 0

    @responses.activate
    def test_redirect_to_private_address_is_blocked(self, dns):
        dns["ic.example"] = ["10.0.0.7"]
        responses.get("https://example.com/a", status=302, headers={"Location": "http://ic.example/gizli"})
        responses.get("http://ic.example/gizli", body="sır")
        with pytest.raises(http.BlockedUrlError):
            http.get("https://example.com/a")
        assert [call.request.url for call in responses.calls] == ["https://example.com/a"]

    @responses.activate
    def test_redirect_to_literal_loopback_is_blocked(self):
        responses.get("https://example.com/a", status=301, headers={"Location": "http://127.0.0.1:8000/"})
        with pytest.raises(http.BlockedUrlError):
            http.get("https://example.com/a")

    @responses.activate
    def test_redirect_to_other_scheme_is_blocked(self):
        responses.get("https://example.com/a", status=302, headers={"Location": "file:///etc/passwd"})
        with pytest.raises(http.BlockedUrlError):
            http.get("https://example.com/a")

    @responses.activate
    def test_public_redirects_are_followed_and_recorded(self):
        responses.get("https://example.com/a", status=302, headers={"Location": "/b"})
        responses.get("https://example.com/b", status=301, headers={"Location": "https://www.example.org/c"})
        responses.get("https://www.example.org/c", body="tamam")
        response = http.get("https://example.com/a")
        assert response.text == "tamam"
        assert response.url == "https://www.example.org/c"
        assert response.history == ["https://example.com/a", "https://example.com/b"]

    @responses.activate
    def test_credentials_are_dropped_on_cross_host_redirect(self):
        responses.get(
            "https://example.com/a", status=302, headers={"Location": "https://baska.example.org/b"}
        )
        responses.get("https://baska.example.org/b", body="ok")
        http.get(
            "https://example.com/a", headers={"Authorization": "Bearer gizli-belirtec", "X-Api-Key": "gizli"}
        )
        first, second = (call.request for call in responses.calls)
        assert first.headers["Authorization"] == "Bearer gizli-belirtec"
        assert "Authorization" not in second.headers
        assert "X-Api-Key" not in second.headers

    @responses.activate
    def test_redirect_loop_is_cut(self):
        responses.get("https://example.com/a", status=302, headers={"Location": "/a"})
        with pytest.raises(http.HttpError):
            http.get("https://example.com/a", max_redirects=3)
        assert len(responses.calls) == 4

    @responses.activate
    def test_response_size_limit(self):
        responses.get("https://example.com/buyuk", body=b"x" * 5000)
        with pytest.raises(http.ResponseTooLargeError):
            http.get("https://example.com/buyuk", max_bytes=1000)
        assert len(http.get("https://example.com/buyuk", max_bytes=10_000).content) == 5000

    @responses.activate
    def test_declared_length_is_checked_first(self):
        responses.get("https://example.com/buyuk", body=b"kisa", headers={"Content-Length": "999999999"})
        with pytest.raises(http.ResponseTooLargeError):
            http.get("https://example.com/buyuk", max_bytes=1000)

    @responses.activate
    def test_retries_on_temporary_status(self):
        responses.get("https://example.com/x", status=503)
        responses.get("https://example.com/x", status=429, headers={"Retry-After": "1"})
        responses.get("https://example.com/x", json={"ok": True})
        assert http.get_json("https://example.com/x") == {"ok": True}
        assert len(responses.calls) == 3

    @responses.activate
    def test_gives_up_after_retries(self):
        responses.get("https://example.com/x", status=503)
        response = http.get("https://example.com/x", retries=2)
        assert response.status_code == 503
        assert len(responses.calls) == 3
        with pytest.raises(http.HttpStatusError) as info:
            response.raise_for_status()
        assert info.value.response.status_code == 503

    @responses.activate
    def test_long_retry_after_is_not_waited(self):
        responses.get("https://example.com/x", status=429, headers={"Retry-After": "3600"})
        assert http.get("https://example.com/x").status_code == 429
        assert len(responses.calls) == 1

    @responses.activate
    def test_post_is_not_retried(self):
        responses.post("https://example.com/x", status=503)
        assert http.post("https://example.com/x", json={"a": 1}).status_code == 503
        assert len(responses.calls) == 1

    @responses.activate
    def test_network_error_becomes_http_error_without_details(self):
        responses.get("https://example.com/x", body=requests.ConnectionError("gizli iç ayrıntı"))
        with pytest.raises(http.HttpError) as info:
            http.get("https://example.com/x?token=cok-gizli", retries=1)
        assert "gizli" not in str(info.value)
        assert len(responses.calls) == 2

    @responses.activate
    def test_client_errors_are_returned_not_raised(self):
        responses.get("https://example.com/yok", status=404, body="bulunamadı")
        response = http.get("https://example.com/yok")
        assert response.status_code == 404
        assert not response.ok
        with pytest.raises(http.HttpError):
            http.get_json("https://example.com/yok")

    @responses.activate
    def test_invalid_json_is_http_error(self):
        responses.get("https://example.com/x", body="<html>")
        with pytest.raises(http.HttpError):
            http.get_json("https://example.com/x")

    def test_real_network_is_unreachable_in_tests(self):
        """Sahte yanıt verilmeyen istek gerçek ağa çıkamaz; hata yüksek sesle görünür."""
        with pytest.raises(RuntimeError, match="gerçek ağ"):
            http.get("https://example.com/", retries=0)

    def test_dns_lookups_are_blocked_too(self):
        import socket

        with pytest.raises(RuntimeError, match="gerçek ağ"):
            socket.getaddrinfo("example.com", 443)


class TestSlowBody:
    """Gövdeyi damla damla gönderen sunucu toplam süre sınırını aşamamalı."""

    class _Raw:
        def __init__(self, pieces: list[bytes], clock: list[float], step: float) -> None:
            self.pieces = list(pieces)
            self.clock = clock
            self.step = step
            self.sizes: list[int] = []

        def read1(self, amt: int | None = None, decode_content: bool | None = None) -> bytes:
            self.sizes.append(int(amt or 0))
            self.clock[0] += self.step
            return self.pieces.pop(0) if self.pieces else b""

    class _Response:
        def __init__(self, raw: object) -> None:
            self.raw = raw
            self.headers: dict[str, str] = {}

    def test_deadline_is_checked_after_every_partial_read(self, monkeypatch):
        clock = [100.0]
        monkeypatch.setattr(http.time, "monotonic", lambda: clock[0])
        raw = self._Raw([b"x"] * 1000, clock, step=0.5)
        with pytest.raises(http.HttpError, match="zaman sınırını"):
            http._read_limited(self._Response(raw), max_bytes=10_000, deadline=103.0)
        assert len(raw.sizes) <= 8

    def test_reads_everything_when_in_time_and_stops_at_the_size_limit(self):
        clock = [0.0]
        raw = self._Raw([b"ab", b"cd", b"e"], clock, step=0.0)
        assert http._read_limited(self._Response(raw), max_bytes=10) == b"abcde"
        raw = self._Raw([b"abcd", b"efgh"], clock, step=0.0)
        with pytest.raises(http.ResponseTooLargeError):
            http._read_limited(self._Response(raw), max_bytes=6)

    def test_read_errors_become_http_errors(self):
        import urllib3.exceptions

        class Broken:
            def read1(self, *_args: object, **_kwargs: object) -> bytes:
                raise urllib3.exceptions.ProtocolError("bağlantı koptu")

        with pytest.raises(http.HttpError):
            http._read_limited(self._Response(Broken()), max_bytes=10)

    @responses.activate
    def test_compressed_and_plain_bodies_are_still_read_whole(self):
        import gzip

        responses.get("https://ornek.example/duz", body="merhaba " * 5000)
        assert http.get("https://ornek.example/duz").text == "merhaba " * 5000
        packed = gzip.compress(("ilan " * 5000).encode())
        responses.get("https://ornek.example/gz", body=packed, headers={"Content-Encoding": "gzip"})
        assert http.get("https://ornek.example/gz").text == "ilan " * 5000


class TestReadWatchdog:
    """Çıktı üretmeyen bayt akışı kitaplığın içinde bekletir; süre dolunca bağlantı kapatılmalı."""

    class _Sock:
        def __init__(self) -> None:
            self.closed = threading.Event()

        def shutdown(self, _how: int) -> None:
            self.closed.set()

    class _Raw:
        def __init__(self, sock: object) -> None:
            self.connection = SimpleNamespace(sock=sock)
            self._sock = sock

        def read1(self, amt: int | None = None, decode_content: bool | None = None) -> bytes:
            # Gerçek soketteki gibi: bağlantı kapatılana dek dönmez.
            assert self._sock.closed.wait(5), "bağlantı süre dolunca kapatılmadı"
            raise OSError("bağlantı kapatıldı")

    def test_stalled_read_is_cut_at_the_deadline(self):
        sock = self._Sock()
        response = SimpleNamespace(raw=self._Raw(sock), headers={})
        started = time.monotonic()
        with pytest.raises(http.HttpError, match="zaman sınırını"):
            http._read_limited(response, max_bytes=1000, deadline=started + 0.2)
        assert time.monotonic() - started < 3

    def test_finished_read_leaves_the_connection_alone(self):
        sock = self._Sock()
        raw = TestSlowBody._Raw([b"tamam"], [0.0], step=0.0)
        raw.connection = SimpleNamespace(sock=sock)
        response = SimpleNamespace(raw=raw, headers={})
        assert http._read_limited(response, max_bytes=1000, deadline=time.monotonic() + 0.2) == b"tamam"
        time.sleep(0.4)
        assert not sock.closed.is_set()

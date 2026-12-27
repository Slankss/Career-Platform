"""Güvenlik yanıt başlıkları (CSP sözleşmedeki haliyle)."""

from __future__ import annotations

from flask import Flask, Response, request

#: Satır içi <script> ve on...= öznitelikleri bu politika yüzünden çalışmaz; bilerek.
#: Son dört yönerge `default-src`'ye düşmez; yazılmazsa HTML enjeksiyonu başka siteye form gönderebilir.
CONTENT_SECURITY_POLICY = (
    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
    "base-uri 'self'; form-action 'self'; frame-ancestors 'none'; object-src 'none'"
)


def init_app(app: Flask) -> None:
    secure = bool(app.config.get("SESSION_COOKIE_SECURE"))

    @app.after_request
    def _security_headers(response: Response) -> Response:
        headers = response.headers
        headers["Content-Security-Policy"] = CONTENT_SECURITY_POLICY
        headers["X-Frame-Options"] = "DENY"
        headers["X-Content-Type-Options"] = "nosniff"
        headers["Referrer-Policy"] = "same-origin"
        headers["Cross-Origin-Opener-Policy"] = "same-origin"
        headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=(), payment=()"
        if secure:
            headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
        # Kişiye özel sayfalar ara belleklerde ve paylaşılan tarayıcılarda kalmasın.
        if request.endpoint != "static" and "Cache-Control" not in headers:
            headers["Cache-Control"] = "no-store"
        return response

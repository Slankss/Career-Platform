"""Alan (iş kuralı) hataları."""

from __future__ import annotations


class DomainError(Exception):
    """Kullanıcıya gösterilebilir Türkçe iletisi olan iş kuralı hatası.

    Servisler arayüz üretmez; kural ihlalinde bunu fırlatır, rota ya da genel
    hata işleyici iletiyi kullanıcıya taşır.
    """

    status_code = 400

    def __init__(self, message_tr: str, *, code: str | None = None, status_code: int | None = None):
        super().__init__(message_tr)
        self.message = message_tr
        self.code = code
        if status_code is not None:
            self.status_code = status_code

    def __str__(self) -> str:
        return self.message


class NotFoundError(DomainError):
    """Kayıt yok ya da kullanıcıya ait değil."""

    status_code = 404


class PermissionDeniedError(DomainError):
    """Kullanıcının bu işlem için yetkisi yok."""

    status_code = 403

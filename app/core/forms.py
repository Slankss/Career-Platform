"""Form tabanı: Türkçe doğrulama iletileri, boşluk kırpma ve ortak doğrulayıcılar."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from flask_wtf import FlaskForm
from wtforms import Field, Form
from wtforms.validators import ValidationError

from app.core.text import is_valid_email, normalize_ws
from app.core.timeutil import SANE_MAX_DAY, SANE_MIN_DAY


def strip(value: Any) -> Any:
    """`filters=[strip]`: metnin başındaki ve sonundaki boşluğu atar."""
    return value.strip() if isinstance(value, str) else value


def collapse_ws(value: Any) -> Any:
    """`filters=[collapse_ws]`: ardışık boşlukları teke indirir (tek satırlık alanlar için)."""
    return normalize_ws(value) if isinstance(value, str) else value


def none_if_empty(value: Any) -> Any:
    """`filters=[none_if_empty]`: boş metni None yapar (boş bırakılabilen sütunlar için)."""
    if isinstance(value, str) and not value.strip():
        return None
    return value


class EmailAddress:
    """E-posta sözdizimi denetimi (`core.text.is_valid_email`; DNS sorgusu yapılmaz)."""

    def __init__(self, message: str = "Geçerli bir e-posta adresi girin."):
        self.message = message

    def __call__(self, form: Form, field: Field) -> None:
        if field.data and not is_valid_email(field.data):
            raise ValidationError(self.message)


class SaneDate:
    """Tarih / tarih-saat alanı makul aralıkta olmalı (`timeutil.SANE_MIN_DAY`..`SANE_MAX_DAY`).

    Tarayıcının tarih alanı 0001 ve 9999 yıllarını kabul eder; bu değerler saat dilimi çevriminde
    taşar ve veritabanında anlamsız kayıt bırakır. Boş değer geçerlidir (zorunluluk için ayrıca
    `InputRequired` kullanın): `DateField("Tarih", validators=[Optional(), SaneDate()])`.
    `min_day` / `max_day` ile aralık daraltılabilir.
    """

    def __init__(
        self, message: str | None = None, *, min_day: date | None = None, max_day: date | None = None
    ):
        self.min_day = min_day or SANE_MIN_DAY
        self.max_day = max_day or SANE_MAX_DAY
        self.message = (
            message or f"Tarih {self.min_day.year} ile {self.max_day.year} yılları arasında olmalı."
        )

    def __call__(self, form: Form, field: Field) -> None:
        value = field.data
        if value is None or value == "":
            return
        day = value.date() if isinstance(value, datetime) else value
        if not isinstance(day, date) or not self.min_day <= day <= self.max_day:
            raise ValidationError(self.message)


class BaseForm(FlaskForm):
    """Tüm formların tabanı. CSRF Flask-WTF'ten gelir; doğrulama iletileri Türkçedir."""

    class Meta(FlaskForm.Meta):
        locales = ("tr",)

    def first_error(self) -> str | None:
        """İlk doğrulama iletisi (bildirim için)."""
        for messages in self.errors.values():
            if messages:
                first = messages[0]
                return first if isinstance(first, str) else str(first)
        return None

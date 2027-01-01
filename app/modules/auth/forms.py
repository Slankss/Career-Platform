"""Giriş ve kayıt formları."""

from __future__ import annotations

from wtforms import HiddenField, PasswordField, StringField
from wtforms.validators import DataRequired, EqualTo, Length

from app.core.forms import BaseForm, EmailAddress, collapse_ws, strip
from app.models.user import PASSWORD_MAX_LENGTH, PASSWORD_MIN_LENGTH


class LoginForm(BaseForm):
    email = StringField(
        "E-posta",
        validators=[DataRequired(), Length(max=254), EmailAddress()],
        filters=[strip],
        render_kw={"autocomplete": "username", "inputmode": "email", "autocapitalize": "none"},
    )
    password = PasswordField(
        "Parola",
        validators=[DataRequired(), Length(max=PASSWORD_MAX_LENGTH)],
        render_kw={"autocomplete": "current-password"},
    )
    next = HiddenField()


class MfaCodeForm(BaseForm):
    code = StringField(
        "Doğrulama kodu",
        validators=[DataRequired(), Length(max=40)],
        filters=[strip],
        render_kw={"autocomplete": "one-time-code", "autocapitalize": "none", "spellcheck": "false"},
    )


class ResetPasswordForm(BaseForm):
    password = PasswordField(
        "Yeni parola",
        validators=[
            DataRequired(),
            Length(
                min=PASSWORD_MIN_LENGTH,
                max=PASSWORD_MAX_LENGTH,
                message=f"Parola en az {PASSWORD_MIN_LENGTH} karakter olmalı.",
            ),
        ],
        description=f"En az {PASSWORD_MIN_LENGTH} karakter. Uzun bir parola cümlesi en güvenlisidir.",
        render_kw={"autocomplete": "new-password"},
    )
    password_confirm = PasswordField(
        "Yeni parola (yeniden)",
        validators=[DataRequired(), EqualTo("password", message="Parolalar aynı değil.")],
        render_kw={"autocomplete": "new-password"},
    )


class RegisterForm(BaseForm):
    display_name = StringField(
        "Ad soyad",
        validators=[DataRequired(), Length(max=120)],
        filters=[collapse_ws],
        render_kw={"autocomplete": "name"},
    )
    email = StringField(
        "E-posta",
        validators=[DataRequired(), Length(max=254), EmailAddress()],
        filters=[strip],
        render_kw={"autocomplete": "username", "inputmode": "email", "autocapitalize": "none"},
    )
    password = PasswordField(
        "Parola",
        validators=[
            DataRequired(),
            Length(
                min=PASSWORD_MIN_LENGTH,
                max=PASSWORD_MAX_LENGTH,
                message=f"Parola en az {PASSWORD_MIN_LENGTH} karakter olmalı.",
            ),
        ],
        description=f"En az {PASSWORD_MIN_LENGTH} karakter. Uzun bir parola cümlesi en güvenlisidir.",
        render_kw={"autocomplete": "new-password"},
    )
    password_confirm = PasswordField(
        "Parola (yeniden)",
        validators=[DataRequired(), EqualTo("password", message="Parolalar aynı değil.")],
        render_kw={"autocomplete": "new-password"},
    )

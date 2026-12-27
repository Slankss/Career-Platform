"""Outreach formları."""

from __future__ import annotations

from typing import Any

from wtforms import (
    BooleanField,
    DateTimeLocalField,
    IntegerField,
    PasswordField,
    SelectField,
    StringField,
    TextAreaField,
)
from wtforms.validators import DataRequired, InputRequired, Length, NumberRange, Optional

from app.core.enums import Language
from app.core.forms import BaseForm, EmailAddress, SaneDate, collapse_ws, strip
from app.modules.outreach import campaigns, service

LANGUAGE_CHOICES = [(Language.TR.value, "Türkçe"), (Language.EN.value, "İngilizce")]


def optional_int(value: Any) -> int | None:
    """Select alanı için: boş seçenek None, diğerleri tam sayı."""
    if value in (None, "", "None"):
        return None
    return int(value)


class AccountForm(BaseForm):
    label = StringField(
        "Hesap adı",
        validators=[Optional(), Length(max=100)],
        filters=[collapse_ws],
        description="Listelerde görünen kısa ad (ör. Kişisel).",
    )
    email = StringField(
        "E-posta adresi", validators=[DataRequired(), EmailAddress(), Length(max=254)], filters=[strip]
    )
    smtp_host = StringField(
        "Giden posta sunucusu",
        validators=[DataRequired(), Length(max=255)],
        filters=[strip],
        description="E-postaların gönderildiği sunucu (SMTP).",
    )
    smtp_port = IntegerField(
        "Giden posta kapısı",
        validators=[InputRequired(), NumberRange(min=1, max=65535)],
        default=465,
        description="Çoğu sağlayıcıda 465 ya da 587.",
    )
    imap_host = StringField(
        "Gelen posta sunucusu",
        validators=[Optional(), Length(max=255)],
        filters=[strip],
        description="Yanıtların okunduğu sunucu (IMAP). Boş bırakırsanız yanıt takibi yapılmaz.",
    )
    imap_port = IntegerField(
        "Gelen posta kapısı", validators=[InputRequired(), NumberRange(min=1, max=65535)], default=993
    )
    password = PasswordField(
        "Parola",
        validators=[Optional(), Length(max=500)],
        description="Şifreli saklanır ve bir daha gösterilmez.",
    )
    daily_limit = IntegerField(
        "Günlük gönderim limiti",
        validators=[InputRequired(), NumberRange(min=1, max=service.MAX_DAILY_LIMIT)],
        default=50,
        description="Bu hesaptan bir takvim gününde en çok kaç e-posta gönderilsin.",
    )

    def to_input(self) -> service.AccountInput:
        return service.AccountInput(
            label=self.label.data or "",
            email=self.email.data or "",
            smtp_host=self.smtp_host.data or "",
            smtp_port=self.smtp_port.data or 0,
            imap_host=self.imap_host.data or None,
            imap_port=self.imap_port.data or 0,
            daily_limit=self.daily_limit.data or 0,
            password=self.password.data or None,
        )


class NewAccountForm(AccountForm):
    """Yeni hesapta parola zorunludur (düzenlemede boş bırakmak "kayıtlı parolayı koru" demektir)."""

    password = PasswordField(
        "Parola",
        validators=[DataRequired(message="Parola boş olamaz."), Length(max=500)],
        description="Şifreli saklanır ve bir daha gösterilmez.",
    )


class TemplateForm(BaseForm):
    name = StringField("Şablon adı", validators=[DataRequired(), Length(max=120)], filters=[collapse_ws])
    subject = StringField(
        "Konu",
        validators=[DataRequired(), Length(max=300)],
        filters=[collapse_ws],
        description="Değişken kullanabilirsiniz: {{sirket}} için başvuru",
    )
    body = TextAreaField("İleti metni", validators=[DataRequired(), Length(max=20000)])
    language = SelectField("Dil", choices=LANGUAGE_CHOICES, default=Language.TR.value)
    is_default = BooleanField(
        "Varsayılan şablon", description="Kampanyada ya da etikette şablon seçilmemişse bu kullanılır."
    )


class CampaignForm(BaseForm):
    name = StringField("Kampanya adı", validators=[DataRequired(), Length(max=200)], filters=[collapse_ws])
    mail_account_id = SelectField("Posta hesabı", coerce=optional_int, validators=[InputRequired()])
    template_id = SelectField(
        "Şablon",
        coerce=optional_int,
        validators=[Optional()],
        description="Etiketine şablon bağlı şirketlerde etiketin şablonu kullanılır.",
    )
    interval_minutes = IntegerField(
        "Turlar arası süre (dakika)",
        validators=[InputRequired(), NumberRange(min=1, max=campaigns.MAX_INTERVAL_MINUTES)],
        default=5,
    )
    batch_size = IntegerField(
        "Bir turda gönderilecek ileti",
        validators=[InputRequired(), NumberRange(min=1, max=campaigns.MAX_BATCH_SIZE)],
        default=3,
    )
    start_at = DateTimeLocalField(
        "Başlangıç zamanı",
        format=["%Y-%m-%dT%H:%M", "%Y-%m-%dT%H:%M:%S"],
        validators=[Optional(), SaneDate()],
        description="Boş bırakırsanız kampanya “Başlat” dediğinizde başlar. Saat, kendi saat diliminizdedir.",
    )


class SuppressionForm(BaseForm):
    target = StringField(
        "Adres ya da alan adı",
        validators=[DataRequired(), Length(max=254)],
        filters=[strip],
        description="Tek adres için kisi@ornek.com, bütün kurum için ornek.com yazın.",
    )
    reason = StringField("Neden", validators=[Optional(), Length(max=200)], filters=[collapse_ws])

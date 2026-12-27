"""Ön yazı formları."""

from __future__ import annotations

from wtforms import HiddenField, RadioField, SelectField, StringField, TextAreaField
from wtforms.validators import DataRequired, Length, Optional

from app.core.enums import Language
from app.core.forms import BaseForm, collapse_ws
from app.modules.cover_letters import service
from app.modules.cover_letters.generator import LENGTH_LABELS, TONE_LABELS, Tone
from app.modules.cover_letters.generator import Length as LetterLength

LANGUAGE_CHOICES = [(Language.TR.value, "Türkçe"), (Language.EN.value, "İngilizce")]
TONE_CHOICES = [(tone.value, TONE_LABELS[tone]) for tone in Tone]
LENGTH_CHOICES = [(length.value, LENGTH_LABELS[length]) for length in LetterLength]
MODE_CHOICES = [
    (service.MODE_DRAFT, "CV'mden taslak oluştur"),
    (service.MODE_TEMPLATE, "Şablonumdan başla"),
    (service.MODE_BLANK, "Boş sayfayla başla"),
]


def optional_id(value: object) -> int | None:
    """Formdan ya da adresten gelen kimlik; kimlik gibi görünmeyen değer None.

    Veritabanına sığmayacak kadar büyük sayı burada elenmez: var olmayan her kimlik gibi
    `core.tenancy` içinde 404'e dönüşür.
    """
    text = str(value or "").strip()
    return int(text) if text.isascii() and text.isdigit() and int(text) > 0 else None


def unix_newlines(value: str | None) -> str | None:
    """Tarayıcı satır sonunu `\\r\\n` gönderir; uzunluk sınırı kaydedilen metne göre işlesin."""
    return value.replace("\r\n", "\n").replace("\r", "\n") if isinstance(value, str) else value


class StyleMixin:
    language = SelectField("Dil", choices=LANGUAGE_CHOICES, default=Language.TR.value)
    tone = SelectField("Ton", choices=TONE_CHOICES, default=Tone.FORMAL.value)
    length = SelectField(
        "Uzunluk",
        choices=LENGTH_CHOICES,
        default=LetterLength.MEDIUM.value,
        description="Taslak oluşturulurken ve yapay zekâ ile yazarken kullanılır.",
    )


class NewLetterForm(StyleMixin, BaseForm):
    title = StringField(
        "Başlık",
        validators=[Optional(), Length(max=service.MAX_TITLE)],
        filters=[collapse_ws],
        description=(
            "Boş bırakırsanız pozisyon ve şirket adından oluşturulur. "
            "Yayınlamadığınız sürece yalnız siz görürsünüz."
        ),
    )
    mode = RadioField("Nasıl başlamak istersiniz?", choices=MODE_CHOICES, default=service.MODE_DRAFT)
    template_id = SelectField("Şablon", coerce=optional_id, validators=[Optional()], validate_choice=False)
    job_id = HiddenField(filters=[optional_id])
    application_id = HiddenField(filters=[optional_id])
    company_id = HiddenField(filters=[optional_id])


class LetterForm(StyleMixin, BaseForm):
    title = StringField(
        "Başlık", validators=[DataRequired(), Length(max=service.MAX_TITLE)], filters=[collapse_ws]
    )
    body = TextAreaField(
        "Metin", validators=[Optional(), Length(max=service.MAX_BODY)], filters=[unix_newlines]
    )


class AttachForm(BaseForm):
    application_id = SelectField(
        "Başvuru", coerce=optional_id, validators=[DataRequired()], validate_choice=False
    )

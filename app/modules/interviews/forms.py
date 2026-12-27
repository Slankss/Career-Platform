"""Mülakat formları."""

from __future__ import annotations

from wtforms import (
    BooleanField,
    HiddenField,
    RadioField,
    SelectField,
    SelectMultipleField,
    StringField,
    TextAreaField,
)
from wtforms.validators import DataRequired, Length, Optional

from app.core.enums import status_choices
from app.core.forms import BaseForm, collapse_ws, strip

LANGUAGE_CHOICES = [("tr", "Türkçe"), ("en", "İngilizce")]
SIZE_CHOICES = [("short", "Kısa (16 soru)"), ("medium", "Orta (24 soru)"), ("long", "Uzun (34 soru)")]


def optional_id(value: object) -> int | None:
    text = str(value or "").strip()
    return int(text) if text.isdigit() and int(text) > 0 else None


class SetForm(BaseForm):
    title = StringField("Set adı", validators=[DataRequired(), Length(max=200)], filters=[collapse_ws])
    description = TextAreaField(
        "Açıklama",
        validators=[Optional(), Length(max=10000)],
        filters=[strip],
        description="Kendinize not. Seti yayınlarsanız herkes görür; kişisel bilgi yazmayın.",
    )
    language = SelectField(
        "Soruların dili",
        choices=LANGUAGE_CHOICES,
        default="tr",
        description="Görüşme İngilizce olacaksa İngilizce seçin; karşılığı olmayan sorular Türkçe kalır.",
    )


class NewSetForm(SetForm):
    application_id = HiddenField(filters=[optional_id])
    job_id = HiddenField(filters=[optional_id])
    company_id = HiddenField(filters=[optional_id])
    fill = RadioField(
        "Sorular",
        choices=[("bank", "Soru bankasından doldur"), ("empty", "Boş başla, soruları kendim eklerim")],
        default="bank",
    )
    domains = SelectMultipleField(
        "Alan",
        validators=[Optional()],
        description="Alan bilgisi soruları bu alanlardan seçilir. Birden çok alan seçebilirsiniz.",
    )
    size = SelectField("Uzunluk", choices=SIZE_CHOICES, default="medium")


class QuestionForm(BaseForm):
    text = TextAreaField("Soru", validators=[DataRequired(), Length(max=1000)], filters=[strip])
    category = SelectField("Tür", choices=[], default="technical")
    topic = StringField(
        "Konu",
        validators=[Optional(), Length(max=120)],
        filters=[collapse_ws],
        description="İsteğe bağlı; ör. yetkinlik ya da konu başlığı.",
    )
    hint = TextAreaField(
        "Yanıt iskeleti",
        validators=[Optional(), Length(max=10000)],
        filters=[strip],
        description="Yanıtta değinilecek başlıklar. Set yayınlanırsa sorularla birlikte paylaşılır.",
    )
    answer_notes = TextAreaField(
        "Kendi yanıt notlarım",
        validators=[Optional(), Length(max=10000)],
        filters=[strip],
        description="Yalnız siz görürsünüz; yayınlanan sette ve kopyalarda yer almaz.",
    )
    story_id = SelectField("Bağlı STAR hikâyesi", coerce=optional_id, validators=[Optional()])

    def __init__(self, *args: object, **kwargs: object) -> None:
        super().__init__(*args, **kwargs)
        self.category.choices = status_choices("question_category")


class StoryForm(BaseForm):
    title = StringField("Başlık", validators=[DataRequired(), Length(max=200)], filters=[collapse_ws])
    tags = StringField(
        "Yetkinlikler",
        validators=[Optional(), Length(max=600)],
        filters=[strip],
        description="Virgülle ayırın. Bu hikâye hangi yetkinlikleri gösteriyor?",
    )
    situation = TextAreaField("Durum", validators=[Optional(), Length(max=5000)], filters=[strip])
    task = TextAreaField("Görev", validators=[Optional(), Length(max=5000)], filters=[strip])
    action = TextAreaField("Eylem", validators=[Optional(), Length(max=5000)], filters=[strip])
    result = TextAreaField("Sonuç", validators=[Optional(), Length(max=5000)], filters=[strip])


class DebriefForm(BaseForm):
    feeling = RadioField(
        "Genel izlenim",
        choices=[("good", "İyi geçti"), ("mixed", "Karışık"), ("bad", "Kötü geçti")],
        validators=[Optional()],
    )
    asked_questions = TextAreaField(
        "Sorulan sorular",
        validators=[Optional(), Length(max=20000)],
        filters=[strip],
        description="Her satıra bir soru yazın.",
    )
    went_well = TextAreaField("İyi gidenler", validators=[Optional(), Length(max=3000)], filters=[strip])
    to_improve = TextAreaField(
        "Geliştirilecekler", validators=[Optional(), Length(max=3000)], filters=[strip]
    )
    next_steps = TextAreaField("Sonraki adım", validators=[Optional(), Length(max=3000)], filters=[strip])
    add_to_set = BooleanField("Sorulan soruları başvurunun soru setine ekle", default=True)

"""CV formları. Bölüm düzenleyicisinin alanları dinamiktir ve `sections.py` tanımlarından çizilir."""

from __future__ import annotations

from flask_wtf.file import FileField, FileRequired
from wtforms import HiddenField, SelectField, StringField
from wtforms.validators import DataRequired, Length, Optional

from app.core.forms import BaseForm, collapse_ws
from app.modules.cv import pdf, sections

LANGUAGE_CHOICES = list(sections.LANGUAGES.items())
TEMPLATE_CHOICES = [(spec.key, spec.label) for spec in pdf.TEMPLATES.values()]
ACCENT_CHOICES = [(key, label) for key, (label, _hex) in pdf.ACCENTS.items()]
FONT_CHOICES = [(spec.key, spec.label) for spec in pdf.FONTS.values()]

_LANGUAGE_HELP = "Bölüm başlıkları ve tarih biçimi bu dile göre yazılır; içeriği siz yazarsınız."


class ResumeForm(BaseForm):
    name = StringField(
        "CV adı",
        validators=[DataRequired(), Length(max=120)],
        filters=[collapse_ws],
        description="Yalnız siz görürsünüz. Örnek: «Genel CV», «İngilizce CV».",
    )
    language = SelectField("CV dili", choices=LANGUAGE_CHOICES, default="tr", description=_LANGUAGE_HELP)
    template_key = SelectField("Şablon", choices=TEMPLATE_CHOICES, default=pdf.DEFAULT_TEMPLATE)
    source_id = SelectField(
        "Başlangıç",
        choices=[("", "Boş CV")],
        default="",
        validators=[Optional()],
        description="Var olan bir CV'nin içeriğiyle başlayabilirsiniz.",
    )


class SettingsForm(BaseForm):
    name = StringField("CV adı", validators=[DataRequired(), Length(max=120)], filters=[collapse_ws])
    language = SelectField("CV dili", choices=LANGUAGE_CHOICES, description=_LANGUAGE_HELP)
    template_key = SelectField("Şablon", choices=TEMPLATE_CHOICES)
    accent = SelectField("Vurgu rengi", choices=ACCENT_CHOICES, default=pdf.DEFAULT_ACCENT)
    font = SelectField("Yazı tipi", choices=FONT_CHOICES, default=pdf.DEFAULT_FONT)


class VersionForm(BaseForm):
    label = StringField(
        "Sürüm etiketi",
        validators=[Optional(), Length(max=120)],
        filters=[collapse_ws],
        description="Boş bırakırsanız sıra numarası verilir (v1, v2 ...).",
    )


class TailorForm(BaseForm):
    name = StringField("Kopyanın adı", validators=[Optional(), Length(max=120)], filters=[collapse_ws])
    #: İlan sayfasından gelindiğinde ilan bu alanla taşınır.
    job_id = HiddenField()
    #: Seçenekler rotada doldurulur; görünürlük gönderimde `get_visible_or_404` ile denetlenir.
    job_choice = SelectField(
        "Kayıtlı ilan",
        choices=[("", "İlanı elle yazacağım")],
        default="",
        validators=[Optional()],
        validate_choice=False,
        description="Kaydettiğiniz bir ilanı seçerseniz kopya o ilana bağlanır.",
    )
    job_title = StringField("İlan başlığı", validators=[Optional(), Length(max=300)], filters=[collapse_ws])
    company = StringField("Kurum", validators=[Optional(), Length(max=200)], filters=[collapse_ws])


class UploadForm(BaseForm):
    file = FileField(
        "CV dosyası",
        validators=[FileRequired("Bir dosya seçin.")],
        description="PDF, DOCX ya da TXT; en fazla 5 MB.",
    )


class ImportForm(BaseForm):
    name = StringField("CV adı", validators=[DataRequired(), Length(max=120)], filters=[collapse_ws])
    language = SelectField("CV dili", choices=LANGUAGE_CHOICES, description=_LANGUAGE_HELP)
    template_key = SelectField("Şablon", choices=TEMPLATE_CHOICES, default=pdf.DEFAULT_TEMPLATE)

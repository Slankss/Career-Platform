"""Şirketler formları."""

from __future__ import annotations

from flask_wtf.file import FileAllowed, FileField, FileRequired
from wtforms import BooleanField, PasswordField, SelectField, SelectMultipleField, StringField, TextAreaField
from wtforms.validators import DataRequired, Length, Optional

from app.core.forms import BaseForm, EmailAddress, collapse_ws, none_if_empty, strip
from app.modules.companies import service


def _optional_int(value: object) -> int | None:
    return int(value) if value not in (None, "", "None") else None


class CompanyForm(BaseForm):
    name = StringField(
        "Şirket adı",
        validators=[Optional(), Length(max=200)],
        filters=[collapse_ws],
        description="Boş bırakırsanız ad web sitesinden türetilir.",
    )
    website = StringField(
        "Web sitesi",
        validators=[Optional(), Length(max=500)],
        filters=[strip],
        description="Örnek: ornekkurum.com.tr",
    )
    careers_url = StringField("Kariyer sayfası", validators=[Optional(), Length(max=500)], filters=[strip])
    city = StringField("Şehir", validators=[Optional(), Length(max=100)], filters=[collapse_ws])
    description = TextAreaField(
        "Açıklama",
        validators=[Optional(), Length(max=5000)],
        filters=[strip],
        description="Kurumun ne yaptığı. Şirketi yayınlarsanız diğer kullanıcılar da görür.",
    )
    tech_stack = StringField(
        "Araçlar ve teknolojiler",
        validators=[Optional(), Length(max=1000)],
        filters=[strip],
        description="Kurumda kullanılan araç, yöntem ve sistemler; virgülle ayırın.",
    )
    notes = TextAreaField(
        "Notlarım",
        validators=[Optional(), Length(max=5000)],
        filters=[strip],
        description="Yalnız siz görürsünüz; şirket yayınlansa da paylaşılmaz.",
    )
    priority = SelectField("Öncelik", coerce=int, choices=list(service.PRIORITY_LABELS.items()), default=0)
    is_enabled = BooleanField(
        "Gönderime açık",
        default=True,
        description="Kapalıyken bu şirketin hiçbir adresine toplu e-posta gönderilmez.",
    )
    tag_ids = SelectMultipleField("Etiketler", coerce=int, validators=[Optional()])

    def to_input(self) -> service.CompanyInput:
        return service.CompanyInput(
            name=self.name.data or "",
            website=self.website.data,
            careers_url=self.careers_url.data,
            city=self.city.data,
            description=self.description.data or "",
            tech_stack=service.parse_list(self.tech_stack.data),
            notes=self.notes.data or "",
            priority=self.priority.data or 0,
            is_enabled=bool(self.is_enabled.data),
            tag_ids=list(self.tag_ids.data or []),
        )


class ContactForm(BaseForm):
    email = StringField(
        "E-posta", validators=[DataRequired(), Length(max=254), EmailAddress()], filters=[strip]
    )
    name = StringField("Ad soyad", validators=[Optional(), Length(max=200)], filters=[collapse_ws])
    role = StringField(
        "Görev",
        validators=[Optional(), Length(max=120)],
        filters=[collapse_ws],
        description="Örnek: insan kaynakları, işe alım sorumlusu, genel başvuru adresi.",
    )
    is_enabled = BooleanField("Gönderime açık", default=True)


class NoteForm(BaseForm):
    title = StringField("Başlık", validators=[DataRequired(), Length(max=200)], filters=[collapse_ws])
    body = TextAreaField("Not", validators=[Optional(), Length(max=20000)], filters=[strip])
    source_url = StringField(
        "Kaynak bağlantısı",
        validators=[Optional(), Length(max=500)],
        filters=[strip, none_if_empty],
        description="Bilgiyi nereden aldığınız (haber, kurum sayfası, ilan).",
    )


class TagForm(BaseForm):
    name = StringField("Etiket adı", validators=[DataRequired(), Length(max=60)], filters=[collapse_ws])
    color = SelectField("Renk", choices=list(service.TAG_COLORS.items()), default="syn-gray")
    template_id = SelectField(
        "E-posta şablonu",
        coerce=_optional_int,
        validators=[Optional()],
        description="Bu etiketi taşıyan şirketlere toplu e-postada bu şablon önerilir.",
    )


class PrefixForm(BaseForm):
    prefixes = TextAreaField(
        "Adres önekleri",
        validators=[Optional(), Length(max=600)],
        filters=[strip],
        description="Her satıra bir önek yazın (@ işaretinden önceki bölüm). En fazla 12 önek.",
    )


class ImportUploadForm(BaseForm):
    file = FileField(
        "Dosya",
        validators=[
            FileRequired("Bir dosya seçin."),
            FileAllowed(["xlsx", "csv"], "Yalnız .xlsx ve .csv dosyaları içe aktarılabilir."),
        ],
        description="Excel (.xlsx) ya da CSV. En fazla 10.000 satır okunur.",
    )


class ApiKeyForm(BaseForm):
    api_key = PasswordField("API anahtarı", validators=[DataRequired(), Length(min=8, max=200)])

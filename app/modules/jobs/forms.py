"""İlanlar formları."""

from __future__ import annotations

from wtforms import BooleanField, SelectField, SelectMultipleField, StringField, TextAreaField
from wtforms.validators import DataRequired, Length, Optional

from app.core.enums import status_choices
from app.core.forms import BaseForm, collapse_ws, strip
from app.modules.jobs import service, watches

_URL_ATTRS_HELP = "Tam adres: https:// ile başlar."


def _optional_int(value: object) -> int | None:
    try:
        return int(value) if value not in (None, "", "None") else None  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


def _choices(kind: str, empty: str) -> list[tuple[str, str]]:
    return [("", empty), *status_choices(kind)]


class JobTextForm(BaseForm):
    """Yapıştırılan ilan metni; boş bırakılan alanlar metinden kestirilir."""

    text = TextAreaField(
        "İlan metni",
        validators=[DataRequired(), Length(max=60000)],
        filters=[strip],
        description="İlanın tamamını kopyalayıp yapıştırın. Unvan, kurum ve beceriler metinden çıkarılır.",
    )
    title = StringField(
        "Unvan",
        validators=[Optional(), Length(max=300)],
        filters=[collapse_ws],
        description="Boş bırakırsanız metnin ilk satırından alınır.",
    )
    company = StringField("Kurum", validators=[Optional(), Length(max=200)], filters=[collapse_ws])
    location = StringField("Konum", validators=[Optional(), Length(max=300)], filters=[collapse_ws])
    url = StringField(
        "İlan adresi", validators=[Optional(), Length(max=1000)], filters=[strip], description=_URL_ATTRS_HELP
    )


class JobUrlForm(BaseForm):
    url = StringField(
        "İlan adresi",
        validators=[DataRequired(), Length(max=1000)],
        filters=[strip],
        description="İlanın kendi sayfasının adresi. Sayfa bir kez okunur.",
    )


class JobEditForm(BaseForm):
    title = StringField("Unvan", validators=[DataRequired(), Length(max=300)], filters=[collapse_ws])
    company_name = StringField("Kurum", validators=[Optional(), Length(max=200)], filters=[collapse_ws])
    location = StringField("Konum", validators=[Optional(), Length(max=300)], filters=[collapse_ws])
    url = StringField(
        "İlan adresi", validators=[Optional(), Length(max=1000)], filters=[strip], description=_URL_ATTRS_HELP
    )
    workplace_type = SelectField("Çalışma biçimi", validators=[Optional()], choices=[])
    employment_type = SelectField("Çalışma türü", validators=[Optional()], choices=[])
    seniority = SelectField("Kıdem", validators=[Optional()], choices=[])
    description = TextAreaField(
        "İlan metni",
        validators=[Optional(), Length(max=60000)],
        filters=[strip],
        description="Beceriler bu metinden yeniden çıkarılır.",
    )

    def __init__(self, *args: object, **kwargs: object) -> None:
        super().__init__(*args, **kwargs)
        self.workplace_type.choices = status_choices("workplace")
        self.employment_type.choices = _choices("employment_type", "Belirtilmemiş")
        self.seniority.choices = _choices("seniority", "Belirtilmemiş")

    def to_input(self) -> service.JobInput:
        return service.JobInput(
            title=self.title.data or "",
            company_name=self.company_name.data or "",
            location=self.location.data or "",
            url=self.url.data or None,
            workplace_type=self.workplace_type.data or None,
            employment_type=self.employment_type.data or None,
            seniority=self.seniority.data or None,
            description=self.description.data or "",
        )


class NoteForm(BaseForm):
    note = TextAreaField(
        "Notum",
        validators=[Optional(), Length(max=service.MAX_NOTE_CHARS)],
        filters=[strip],
        description="Yalnız siz görürsünüz.",
    )


class SavedSearchForm(BaseForm):
    name = StringField(
        "Arama adı", validators=[DataRequired(), Length(max=service.MAX_SEARCH_NAME)], filters=[collapse_ws]
    )
    query = StringField(
        "Sorgu",
        validators=[Optional(), Length(max=300)],
        filters=[collapse_ws],
        description="Liste sayfasındaki arama kutusuyla aynı yazım.",
    )
    notify = BooleanField(
        "Yeni ilan çıkınca bildir",
        description="Bu aramaya uyan yeni ilan görüldüğünde bildirim alırsınız (saatte bir denetlenir).",
    )


class LiveSearchForm(BaseForm):
    keywords = StringField(
        "Unvan ya da anahtar sözcük",
        validators=[DataRequired(), Length(max=120)],
        filters=[collapse_ws],
    )
    location = StringField("Konum", validators=[Optional(), Length(max=120)], filters=[collapse_ws])
    country = StringField(
        "Ülke kodu",
        validators=[Optional(), Length(min=2, max=2)],
        filters=[strip],
        description="İki harf: TR, DE, GB ...",
    )
    remote_only = BooleanField("Yalnız uzaktan çalışma")
    sources = SelectMultipleField("Kaynaklar", validators=[Optional()], choices=[])


class BoardForm(BaseForm):
    target = StringField(
        "Kariyer sayfası adresi ya da pano adı",
        validators=[DataRequired(), Length(max=500)],
        filters=[strip],
        description="Kurumun açık pozisyonlarını listelediği sayfanın adresini yapıştırın.",
    )
    ats_type = SelectField(
        "Başvuru sistemi",
        validators=[Optional()],
        choices=[],
        description="Adres yerine yalnız pano adını yazdıysanız sistemi seçin.",
    )
    company_name = StringField("Kurum adı", validators=[Optional(), Length(max=200)], filters=[collapse_ws])


class WatchForm(BaseForm):
    name = StringField(
        "Ad",
        validators=[DataRequired(), Length(max=120)],
        filters=[collapse_ws],
        description="Listede ve bildirimlerde görünür. Örnek: İş Bankası kariyer.",
    )
    url = StringField(
        "Sayfa adresi",
        validators=[DataRequired(), Length(max=1000)],
        filters=[strip],
        description="Kurumun açık pozisyonları listelediği sayfanın tam adresi.",
    )
    interval_minutes = SelectField(
        "Denetim aralığı",
        coerce=int,
        choices=list(watches.INTERVALS),
        default=watches.DEFAULT_INTERVAL,
    )
    keywords = StringField(
        "Yalnız şu sözcükleri içeren ilanlar",
        validators=[Optional(), Length(max=300)],
        filters=[strip],
        description="İsteğe bağlı; virgülle ayırın (güvenlik, yazılım). Boşsa her yeni ilan bildirilir.",
    )
    notify_email = BooleanField(
        "Yeni ilanı e-postayla da bildir",
        default=True,
        description="Kayıtlı posta hesabınızdan yine kendi adresinize gönderilir.",
    )

    def to_input(self) -> watches.WatchInput:
        return watches.WatchInput(
            name=self.name.data or "",
            url=self.url.data or "",
            interval_minutes=int(self.interval_minutes.data or watches.DEFAULT_INTERVAL),
            keywords=self.keywords.data or "",
            notify_email=bool(self.notify_email.data),
        )


class AlertSettingsForm(BaseForm):
    enabled = BooleanField(
        "E-posta uyarılarını oku",
        description="Açıkken seçtiğiniz posta kutusu saatte bir, yalnız okunarak taranır.",
    )
    mail_account_id = SelectField("Posta hesabı", coerce=_optional_int, validators=[Optional()], choices=[])
    senders = TextAreaField(
        "Ek gönderen adresleri",
        validators=[Optional(), Length(max=2000)],
        filters=[strip],
        description="LinkedIn, Indeed, kariyer.net, Glassdoor, Yenibiris, Eleman.net, Youthall, Toptalent, "
        "Secretcv ve İşin Olsun uyarıları kendiliğinden tanınır. Başka bir siteden uyarı alıyorsanız "
        "gönderen adresini her satıra bir tane yazın.",
    )

    def sender_list(self) -> list[str]:
        return [line for line in (self.senders.data or "").replace(",", "\n").splitlines() if line.strip()]

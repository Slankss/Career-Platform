"""Başvurular formları."""

from __future__ import annotations

from wtforms import (
    BooleanField,
    DateField,
    DateTimeLocalField,
    HiddenField,
    IntegerField,
    SelectField,
    StringField,
    TextAreaField,
)
from wtforms.validators import URL, DataRequired, InputRequired, Length, NumberRange, Optional

from app.core.enums import (
    ApplicationChannel,
    ApplicationStage,
    InterviewKind,
    InterviewOutcome,
    status_choices,
)
from app.core.forms import BaseForm, SaneDate, collapse_ws, none_if_empty, strip

_URL_MESSAGE = "http:// ya da https:// ile başlayan bir bağlantı girin."


def _optional_id(value: object) -> int | None:
    text = str(value or "").strip()
    return int(text) if text.isdigit() else None


class ApplicationForm(BaseForm):
    title = StringField(
        "Unvan",
        validators=[DataRequired(), Length(max=300)],
        filters=[collapse_ws],
        description="Başvurduğunuz pozisyonun adı.",
    )
    company_name = StringField(
        "Şirket ya da kurum",
        validators=[Optional(), Length(max=200)],
        filters=[collapse_ws],
        description="Kayıtlı bir şirketle aynı adı yazarsanız başvuru o şirkete bağlanır.",
    )
    channel = SelectField("Kanal", choices=status_choices("channel"), default=ApplicationChannel.OTHER.value)
    stage = SelectField(
        "Aşama", choices=status_choices("application_stage"), default=ApplicationStage.SAVED.value
    )
    applied_on = DateField(
        "Başvuru tarihi",
        validators=[Optional(), SaneDate()],
        description="Boş bırakırsanız başvuru anı kullanılır.",
    )
    source_url = StringField(
        "İlan ya da kaynak bağlantısı",
        validators=[Optional(), Length(max=1000), URL(require_tld=False, message=_URL_MESSAGE)],
        filters=[strip, none_if_empty],
    )
    location = StringField("Konum", validators=[Optional(), Length(max=200)], filters=[collapse_ws])
    salary_note = StringField(
        "Ücret notu",
        validators=[Optional(), Length(max=200)],
        filters=[collapse_ws],
        description="Konuşulan ya da beklediğiniz ücret; yalnız siz görürsünüz.",
    )
    referrer = StringField(
        "Tavsiye eden kişi", validators=[Optional(), Length(max=200)], filters=[collapse_ws]
    )
    next_action = StringField(
        "Sonraki adım",
        validators=[Optional(), Length(max=300)],
        filters=[collapse_ws],
        description="Sıradaki iş: ör. «Referans mektubunu gönder».",
    )
    next_action_on = DateField("Sonraki adım tarihi", validators=[Optional(), SaneDate()])
    resume_version_id = SelectField("Gönderilen CV sürümü", coerce=_optional_id, validators=[Optional()])
    cover_letter_id = SelectField("Ön yazı", coerce=_optional_id, validators=[Optional()])
    notes = TextAreaField("Notlar", validators=[Optional(), Length(max=20000)], filters=[strip])
    job_id = HiddenField()


class QuickAddForm(BaseForm):
    title = StringField("Unvan", validators=[DataRequired(), Length(max=300)], filters=[collapse_ws])
    company_name = StringField(
        "Şirket ya da kurum", validators=[Optional(), Length(max=200)], filters=[collapse_ws]
    )


class NoteForm(BaseForm):
    text = TextAreaField("Not", validators=[DataRequired(), Length(max=5000)], filters=[strip])


class InterviewForm(BaseForm):
    scheduled_at = DateTimeLocalField(
        "Tarih ve saat",
        format="%Y-%m-%dT%H:%M",
        validators=[InputRequired(), SaneDate()],
        description="Kendi saat diliminize göre yazın.",
    )
    duration_minutes = IntegerField(
        "Süre (dakika)", default=60, validators=[InputRequired(), NumberRange(min=5, max=1440)]
    )
    kind = SelectField("Tür", choices=status_choices("interview_kind"), default=InterviewKind.VIDEO.value)
    location = StringField(
        "Adres ya da görüşme bağlantısı", validators=[Optional(), Length(max=300)], filters=[collapse_ws]
    )
    outcome = SelectField(
        "Sonuç", choices=status_choices("interview_outcome"), default=InterviewOutcome.PENDING.value
    )
    notes = TextAreaField("Notlar", validators=[Optional(), Length(max=20000)], filters=[strip])
    move_stage = BooleanField("Başvuruyu «Mülakat» aşamasına taşı", default=True)


class RulesForm(BaseForm):
    follow_up_enabled = BooleanField("Başvurudan sonra takip hatırlatması oluştur")
    follow_up_days = IntegerField(
        "Takip hatırlatması (gün)",
        validators=[InputRequired(), NumberRange(min=1, max=365)],
        description="Başvurudan kaç gün sonra hatırlatılsın?",
    )
    no_response_days = IntegerField(
        "Yanıtsız sayılma süresi (gün)",
        validators=[InputRequired(), NumberRange(min=1, max=365)],
        description="Bu kadar gün yanıt gelmeyen başvuru için öneri gösterilir.",
    )
    no_response_auto = BooleanField(
        "Süre dolunca başvuruyu kendiliğinden «Yanıt yok» yap",
        description="Kapalıyken yalnız bildirim alırsınız; kararı siz verirsiniz.",
    )
    reply_moves_to_screening = BooleanField(
        "E-postama yanıt gelince başvuruyu «Ön görüşme» aşamasına taşı",
        description="Kapalıyken yanıt zaman çizelgesine yazılır ve taşımanız önerilir.",
    )


class SaveFilterForm(BaseForm):
    name = StringField("Süzgeç adı", validators=[DataRequired(), Length(max=60)], filters=[collapse_ws])
    query = HiddenField()

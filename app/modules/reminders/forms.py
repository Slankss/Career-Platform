"""Hatırlatmalar formları."""

from __future__ import annotations

from wtforms import DateTimeLocalField, SelectField, StringField, TextAreaField
from wtforms.validators import DataRequired, InputRequired, Length, Optional

from app.core.forms import BaseForm, SaneDate, collapse_ws, strip


def _optional_id(value: object) -> int | None:
    text = str(value or "").strip()
    return int(text) if text.isdigit() else None


class ReminderForm(BaseForm):
    title = StringField(
        "Ne hatırlatılsın?",
        validators=[DataRequired(), Length(max=300)],
        filters=[collapse_ws],
    )
    due_at = DateTimeLocalField(
        "Tarih ve saat",
        format="%Y-%m-%dT%H:%M",
        validators=[InputRequired(), SaneDate()],
        description="Kendi saat diliminize göre yazın.",
    )
    application_id = SelectField("İlgili başvuru", coerce=_optional_id, validators=[Optional()])
    company_name = StringField(
        "İlgili şirket ya da kurum",
        validators=[Optional(), Length(max=200)],
        filters=[collapse_ws],
        description="Kayıtlı bir şirketin adını yazın ya da boş bırakın.",
    )
    note = TextAreaField("Not", validators=[Optional(), Length(max=5000)], filters=[strip])

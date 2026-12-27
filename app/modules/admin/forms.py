"""Yönetim formları."""

from __future__ import annotations

from wtforms import IntegerField, StringField
from wtforms.validators import DataRequired, Length, NumberRange, Optional

from app.core.forms import BaseForm, EmailAddress, none_if_empty, strip
from app.modules.auth.service import INVITE_DEFAULT_DAYS, INVITE_MAX_DAYS


class InviteForm(BaseForm):
    email = StringField(
        "E-posta",
        validators=[Optional(), EmailAddress(), Length(max=254)],
        filters=[strip, none_if_empty],
        description="İsteğe bağlı. Doldurursanız davet yalnız bu adresle kullanılabilir.",
    )
    days = IntegerField(
        "Geçerlilik (gün)",
        default=INVITE_DEFAULT_DAYS,
        validators=[
            DataRequired(),
            NumberRange(
                min=1, max=INVITE_MAX_DAYS, message=f"1 ile {INVITE_MAX_DAYS} arasında bir sayı girin."
            ),
        ],
        description=f"Davet bu süre sonunda kendiliğinden geçersiz olur (en çok {INVITE_MAX_DAYS} gün).",
    )

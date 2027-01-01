"""Ayarlar formları."""

from __future__ import annotations

import zoneinfo
from functools import lru_cache
from typing import Any

from flask_login import current_user
from wtforms import (
    FloatField,
    IntegerField,
    PasswordField,
    SelectField,
    SelectMultipleField,
    StringField,
    TextAreaField,
)
from wtforms.validators import DataRequired, EqualTo, Length, NumberRange, Optional

from app.core import skills
from app.core.enums import WorkplaceType, status_choices
from app.core.forms import BaseForm, EmailAddress, collapse_ws, strip
from app.integrations.llm import service as llm
from app.models.user import PASSWORD_MAX_LENGTH, PASSWORD_MIN_LENGTH
from app.modules.settings.service import SALARY_CURRENCIES

_HIDDEN_ZONE_PREFIXES = ("Etc/", "posix/", "right/", "SystemV/")
LANGUAGE_CHOICES = [("tr", "Türkçe"), ("en", "İngilizce")]


@lru_cache(maxsize=1)
def timezone_choices() -> list[tuple[str, str]]:
    names = sorted(
        name
        for name in zoneinfo.available_timezones()
        if "/" in name and not name.startswith(_HIDDEN_ZONE_PREFIXES)
    )
    return [("UTC", "UTC"), *((name, name.replace("_", " ")) for name in names)]


class ProfileForm(BaseForm):
    display_name = StringField(
        "Görünen ad",
        validators=[DataRequired(), Length(max=120)],
        filters=[collapse_ws],
        description="Yayınladığınız kayıtların yanında bu ad görünür.",
        render_kw={"autocomplete": "name"},
    )
    timezone = SelectField(
        "Saat dilimi", validators=[DataRequired()], description="Tarih ve saatler bu dilimde gösterilir."
    )
    language = SelectField(
        "Belge dili",
        choices=LANGUAGE_CHOICES,
        validators=[DataRequired()],
        description="Yeni CV ve ön yazıların varsayılan dili. Her belgede ayrıca değiştirebilirsiniz.",
    )

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.timezone.choices = timezone_choices()


class EmailForm(BaseForm):
    new_email = StringField(
        "Yeni e-posta",
        validators=[DataRequired(), Length(max=254), EmailAddress()],
        filters=[strip],
        render_kw={"autocomplete": "email", "inputmode": "email", "autocapitalize": "none"},
    )
    password = PasswordField(
        "Geçerli parola",
        validators=[DataRequired(), Length(max=PASSWORD_MAX_LENGTH)],
        description="Değişikliği sizin yaptığınızı doğrulamak için.",
        render_kw={"autocomplete": "current-password"},
    )


class PasswordForm(BaseForm):
    current_password = PasswordField(
        "Geçerli parola",
        validators=[DataRequired(), Length(max=PASSWORD_MAX_LENGTH)],
        render_kw={"autocomplete": "current-password"},
    )
    new_password = PasswordField(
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
    confirm = PasswordField(
        "Yeni parola (yeniden)",
        validators=[DataRequired(), EqualTo("new_password", message="Parolalar aynı değil.")],
        render_kw={"autocomplete": "new-password"},
    )


class MfaConfirmForm(BaseForm):
    """İki adımlı doğrulama işlemlerinde kimliği parolayla yeniden doğrular."""

    mfa_password = PasswordField(
        "Geçerli parola",
        validators=[DataRequired(), Length(max=PASSWORD_MAX_LENGTH)],
        render_kw={"autocomplete": "current-password"},
    )


class CareerProfileForm(BaseForm):
    domains = SelectMultipleField("Alanlar", validators=[Optional()])
    target_titles = TextAreaField(
        "Hedef unvanlar",
        validators=[Optional(), Length(max=4000)],
        description="Aradığınız görevler; her satıra bir tane. Örnek: Yoğun bakım hemşiresi, "
        "Muhasebe uzmanı, Güvenlik analisti, Ürün yöneticisi.",
    )
    seniority = SelectField("Kıdem", validators=[Optional()])
    skills = TextAreaField(
        "Beceriler",
        validators=[Optional(), Length(max=8000)],
        description="Bildiğiniz araçlar, yöntemler, belgeler ve sertifikalar; virgülle ya da satır satır. "
        "Listede olmayanı da yazabilirsiniz.",
    )
    locations = TextAreaField(
        "Şehir ya da bölgeler",
        validators=[Optional(), Length(max=2000)],
        description="Çalışmak istediğiniz yerler; virgülle ya da satır satır. Örnek: İzmir, Ankara.",
    )
    countries = StringField(
        "Ülkeler",
        validators=[Optional(), Length(max=200)],
        description="İki harfli ülke kodları, virgülle. Örnek: TR, DE, NL.",
    )
    workplace_types = SelectMultipleField("Çalışma biçimi", validators=[Optional()])
    employment_types = SelectMultipleField("Çalışma türü", validators=[Optional()])
    languages = StringField(
        "Konuştuğunuz diller",
        validators=[Optional(), Length(max=500)],
        description="Virgülle. Örnek: Türkçe, İngilizce.",
    )
    salary_min = IntegerField(
        "En düşük ücret beklentisi",
        validators=[Optional(), NumberRange(min=0, max=100_000_000, message="Geçerli bir tutar girin.")],
        description="Aylık net tutar. Boş bırakabilirsiniz; ilanlar bu yüzden elenmez.",
    )
    salary_currency = SelectField("Para birimi", validators=[Optional()])
    exclude_keywords = TextAreaField(
        "Dışlanacak sözcükler",
        validators=[Optional(), Length(max=2000)],
        description="Başlığında ya da metninde bu sözcükler geçen ilanlar önerilmez; "
        "virgülle ya da satır satır.",
    )

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.domains.choices = list(skills.DOMAINS.items())
        self.seniority.choices = [("", "Belirtmek istemiyorum"), *status_choices("seniority")]
        self.workplace_types.choices = [
            choice for choice in status_choices("workplace") if choice[0] != WorkplaceType.UNKNOWN.value
        ]
        self.employment_types.choices = status_choices("employment_type")
        self.salary_currency.choices = [("", "Seçilmedi"), *((code, code) for code in SALARY_CURRENCIES)]

    def profile_data(self) -> dict[str, Any]:
        """`CareerProfile` alanlarına karşılık gelen sözlük (liste alanları metinden ayrıştırılır)."""
        return {
            "domains": self.domains.data or [],
            "target_titles": self.target_titles.data or "",
            "seniority": self.seniority.data or None,
            "skills": self.skills.data or "",
            "locations": self.locations.data or "",
            "countries": self.countries.data or "",
            "workplace_types": self.workplace_types.data or [],
            "employment_types": self.employment_types.data or [],
            "languages": self.languages.data or "",
            "salary_min": self.salary_min.data,
            "salary_currency": self.salary_currency.data or None,
            "exclude_keywords": self.exclude_keywords.data or "",
        }


class CustomSkillForm(BaseForm):
    name = StringField(
        "Terim",
        validators=[DataRequired(), Length(min=2, max=120)],
        filters=[collapse_ws],
        description="İlanlarda ve CV'nizde aranacak ad. Örnek: Mizan, Triyaj, Vardiya planlama, Nessus.",
    )
    aliases = StringField(
        "Eş anlamlılar",
        validators=[Optional(), Length(max=1000)],
        description="Aynı anlama gelen başka yazılışlar, virgülle. İsteğe bağlı.",
    )
    domain = SelectField(
        "Alan", validators=[Optional()], description="İsteğe bağlı; yalnız gruplama içindir."
    )

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.domain.choices = [("", "Alan seçilmedi"), *skills.DOMAINS.items()]


class LLMForm(BaseForm):
    provider = SelectField("Sağlayıcı", validators=[DataRequired()])
    api_key = PasswordField(
        "API anahtarı",
        validators=[Optional(), Length(max=500)],
        description="Şifreli saklanır ve bir daha gösterilmez. Değiştirmeyecekseniz boş bırakın.",
        render_kw={"autocomplete": "new-password"},
    )
    base_url = StringField(
        "Uç adresi",
        validators=[Optional(), Length(max=500)],
        filters=[strip],
        description="Yalnız uyumlu başka bir hizmet kullanıyorsanız; https:// ile başlamalıdır. "
        "Boşsa sağlayıcının kendi adresi kullanılır.",
        render_kw={"inputmode": "url", "autocapitalize": "none"},
    )
    model_fast = StringField(
        "Hızlı model",
        validators=[Optional(), Length(max=100)],
        filters=[collapse_ws],
        description="Kısa ve sık işler için. Boşsa sağlayıcının önerdiği model kullanılır; "
        "uyumlu başka bir hizmette model adını sizin yazmanız gerekir.",
    )
    model_smart = StringField(
        "Güçlü model",
        validators=[Optional(), Length(max=100)],
        filters=[collapse_ws],
        description="Ön yazı ve ayrıntılı inceleme gibi uzun işler için. "
        "Uyumlu başka bir hizmette bu alan da zorunludur.",
    )
    monthly_budget_usd = FloatField(
        "Aylık bütçe (USD)",
        validators=[
            Optional(),
            NumberRange(min=0, max=100_000, message="Sıfır ya da daha büyük bir tutar girin."),
        ],
        description="Bu tutar dolunca o ay başka istek gönderilmez. Boşsa sınır yoktur.",
    )

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        user_id = current_user.id if current_user.is_authenticated else None
        self.provider.choices = [(spec.name, spec.label) for spec in llm.providers(user_id)]


class ZeruhForm(BaseForm):
    api_key = PasswordField(
        "Zeruh API anahtarı",
        validators=[DataRequired(), Length(max=500)],
        description="Şifreli saklanır ve bir daha gösterilmez.",
        render_kw={"autocomplete": "new-password"},
    )


class DeleteAccountForm(BaseForm):
    password = PasswordField(
        "Parola",
        validators=[DataRequired(), Length(max=PASSWORD_MAX_LENGTH)],
        render_kw={"autocomplete": "current-password"},
    )
    confirmation = StringField(
        "E-posta adresiniz",
        validators=[DataRequired(), Length(max=254)],
        filters=[strip],
        description="Onaylamak için hesabınızın e-posta adresini yazın.",
        render_kw={"autocomplete": "off", "autocapitalize": "none"},
    )

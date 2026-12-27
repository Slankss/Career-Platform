"""ATS denetimi formları."""

from __future__ import annotations

from wtforms import HiddenField, SelectField, TextAreaField
from wtforms.validators import DataRequired, Length, Optional

from app.core.forms import BaseForm
from app.modules.ats.service import MAX_JOB_TEXT

PASTE_CHOICE = ("", "İlan metnini aşağıya yapıştıracağım")


class CheckForm(BaseForm):
    source = SelectField(
        "Denetlenecek CV",
        choices=[],
        validators=[DataRequired(message="Denetlenecek CV'yi seçin.")],
        description="Düzenleyicideki bir CV, oluşturduğunuz bir sürüm ya da yüklediğiniz dosya.",
    )
    #: İlan sayfasından gelindiğinde ilan bu alanla taşınır; kullanıcıya seçim gösterilmez.
    job_id = HiddenField()
    job_choice = SelectField(
        "Kayıtlı ilan",
        choices=[PASTE_CHOICE],
        default="",
        validators=[Optional()],
        validate_choice=False,
        description="Kaydettiğiniz ilanlardan birini seçin ya da metni yapıştırın.",
    )
    job_text = TextAreaField(
        "İlan metni",
        validators=[Optional(), Length(max=MAX_JOB_TEXT)],
        description=(
            "İlanın tamamını yapıştırın; «aranan nitelikler» ve «tercih sebebi» başlıkları ayrımı sağlar."
        ),
        render_kw={"rows": 12},
    )

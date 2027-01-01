"""Ayarlar uçları. Her bölüm kendi adresinde durur; iş kuralı `service.py` ve `data.py` içindedir."""

from __future__ import annotations

from flask import flash, redirect, render_template, request, send_file, session, url_for
from flask_login import current_user, login_user, logout_user
from werkzeug.routing import BuildError
from werkzeug.wrappers import Response

from app.core import skills as core_skills
from app.core.errors import DomainError
from app.core.forms import BaseForm
from app.core.pagination import page_args
from app.core.tasks import start_task
from app.core.tenancy import owned
from app.extensions import db
from app.models.system import TaskRun
from app.modules.settings import bp, data, service, tasks
from app.modules.settings.forms import (
    CareerProfileForm,
    CustomSkillForm,
    DeleteAccountForm,
    EmailForm,
    LLMForm,
    MfaConfirmForm,
    PasswordForm,
    ProfileForm,
    ZeruhForm,
)
from app.modules.system import service as system_service
from app.web import endpoint_exists

Page = Response | tuple[str, int] | tuple[str, int, dict[str, str]] | str
SKILLS_PER_PAGE = 50

#: Tercihi başka modülde duran ayarlar: (uç adı, etiket, açıklama, ikon). Uç yoksa satır gizlenir.
MODULE_SETTINGS: tuple[tuple[str, str, str, str], ...] = (
    (
        "outreach.accounts",
        "Posta hesapları",
        "Gönderim yaptığınız e-posta hesapları ve günlük sınırları.",
        "mail",
    ),
    ("jobs.sources", "İlan kaynakları", "İlanların çekildiği kaynakları açıp kapatın.", "rss"),
    (
        "jobs.alerts_index",
        "E-posta ilan uyarıları",
        "Gelen kutunuzdaki ilan uyarılarını içe aktarın.",
        "mail-search",
    ),
    ("applications.settings", "Başvuru kuralları", "Takip süreleri ve otomatik adımlar.", "kanban"),
    ("reminders.calendar", "Takvim bağlantısı", "Hatırlatmaları takvim uygulamanıza bağlayın.", "calendar"),
)


def _status(form_submitted: bool) -> int:
    return 400 if form_submitted else 200


def _reject(form: BaseForm, error: DomainError, fields: dict[str, str], default: str) -> int:
    """İş kuralı hatasını ilgili alanın altına yazar ve yanıt durumunu döner.

    Genel hata sayfasına düşmek yerine form, girilenlerle birlikte yerinde kalır.
    """
    db.session.rollback()
    field = form[fields.get(error.code or "", default)]
    field.errors = [*field.errors, error.message]
    return error.status_code


_PASSWORD_ERRORS = ("password_wrong", "password_throttled")


def _keep_session(user: object) -> None:
    """Oturum damgası değişti; geçerli tarayıcı açık kalsın diye oturum yeni damgayla yeniden kurulur."""
    login_user(user)  # type: ignore[arg-type]
    session.permanent = True


def _latest_run(kind: str) -> TaskRun | None:
    """Sayfada gösterilecek iş: `?run=` ile verilen (sahibi denetlenir), yoksa bu türün sonuncusu."""
    stmt = owned(TaskRun, current_user.id).where(TaskRun.kind == kind).order_by(TaskRun.id.desc())
    run_id = request.args.get("run", type=int)
    if run_id:
        return db.session.scalars(stmt.where(TaskRun.id == run_id)).first()
    return db.session.scalars(stmt.limit(1)).first()


# --- Profil -----------------------------------------------------------------------------------------


def _profile_page(
    profile_form: ProfileForm | None = None, email_form: EmailForm | None = None, status: int | None = None
) -> Page:
    submitted = profile_form is not None or email_form is not None
    if profile_form is None:
        profile_form = ProfileForm(
            formdata=None,
            display_name=current_user.display_name,
            timezone=current_user.timezone,
            language=service.document_language(current_user.id),
        )
    if email_form is None:
        email_form = EmailForm(formdata=None)
    return render_template(
        "settings/index.html",
        profile_form=profile_form,
        email_form=email_form,
        document_language=service.document_language(current_user.id),
    ), status or _status(submitted)


@bp.route("/", methods=["GET", "POST"])
def index() -> Page:
    if request.method == "GET":
        return _profile_page()
    form = ProfileForm()
    if not form.validate():
        return _profile_page(profile_form=form)
    try:
        service.update_profile(
            current_user.id,
            display_name=form.display_name.data,
            timezone=form.timezone.data,
            language=form.language.data,
        )
    except DomainError as error:
        status = _reject(form, error, {"language_invalid": "language"}, "timezone")
        return _profile_page(profile_form=form, status=status)
    flash("Profil kaydedildi.", "success")
    return redirect(url_for("settings.index"))


@bp.post("/email")
def email() -> Page:
    form = EmailForm()
    if not form.validate():
        return _profile_page(email_form=form)
    try:
        service.change_email(current_user.id, form.new_email.data, form.password.data, request.remote_addr)
    except DomainError as error:
        status = _reject(form, error, dict.fromkeys(_PASSWORD_ERRORS, "password"), "new_email")
        return _profile_page(email_form=form, status=status)
    flash("E-posta adresiniz değişti. Bundan sonra bu adresle giriş yaparsınız.", "success")
    return redirect(url_for("settings.index"))


# --- Kariyer profili --------------------------------------------------------------------------------


def _career_form_from_profile() -> CareerProfileForm:
    profile = service.career_profile(current_user.id)
    return CareerProfileForm(
        formdata=None,
        domains=profile.domains,
        target_titles="\n".join(profile.target_titles),
        seniority=profile.seniority or "",
        skills=", ".join(profile.skills),
        locations=", ".join(profile.locations),
        countries=", ".join(profile.countries),
        workplace_types=profile.workplace_types,
        employment_types=profile.employment_types,
        languages=", ".join(profile.languages),
        salary_min=profile.salary_min,
        salary_currency=profile.salary_currency or "",
        exclude_keywords=", ".join(profile.exclude_keywords),
    )


@bp.route("/career-profile", methods=["GET", "POST"])
def career_profile() -> Page:
    form = CareerProfileForm() if request.method == "POST" else _career_form_from_profile()
    if request.method == "POST" and form.validate():
        profile = service.save_career_profile(current_user.id, form.profile_data())
        if profile.is_complete:
            flash("Kariyer profili kaydedildi.", "success")
        else:
            flash("Kaydedildi. Öneriler için en az bir hedef unvan ya da alan ve bir beceri ekleyin.", "info")
        return redirect(url_for("settings.career_profile"))
    return render_template(
        "settings/career_profile.html", form=form, profile=service.career_profile(current_user.id)
    ), _status(request.method == "POST")


@bp.get("/career-profile/skill-suggest")
def skill_suggest() -> str:
    """Beceri alanının altındaki öneri çipleri (HTMX parçası)."""
    query = request.args.get("skill_q", "")
    return render_template(
        "settings/_skill_suggestions.html",
        query=query.strip(),
        suggestions=service.suggest_skills(current_user.id, query),
    )


# --- Özel beceri terimleri --------------------------------------------------------------------------


@bp.route("/skills", methods=["GET", "POST"])
def skills() -> Page:
    form = CustomSkillForm()
    status = _status(form.is_submitted())
    if form.validate_on_submit():
        try:
            item = service.save_custom_skill(
                current_user.id, form.name.data, form.aliases.data, form.domain.data or None
            )
        except DomainError as error:
            status = _reject(form, error, {}, "name")
        else:
            flash(f"“{item.name}” terimi kaydedildi.", "success")
            return redirect(url_for("settings.skills"))
    query = request.args.get("q", "")
    page_number, per_page = page_args(default_per_page=SKILLS_PER_PAGE)
    page = service.custom_skill_page(current_user.id, query, page=page_number, per_page=per_page)
    return render_template(
        "settings/skills.html", form=form, page=page, q=page.args.get("q", ""), domains=core_skills.DOMAINS
    ), status


@bp.post("/skills/delete")
def skill_delete() -> Response:
    name = request.form.get("name", "")
    removed = service.delete_custom_skill(current_user.id, name)
    flash("Terim silindi." if removed else "Terim bulunamadı.", "success" if removed else "warning")
    return redirect(url_for("settings.skills"))


# --- Görünüm ve bildirimler -------------------------------------------------------------------------


@bp.get("/appearance")
def appearance() -> str:
    return render_template(
        "settings/appearance.html", shortcuts=system_service.shortcuts_state(current_user.id)
    )


@bp.route("/notifications", methods=["GET", "POST"])
def notifications() -> Page:
    if request.method == "POST":
        service.set_enabled_notification_groups(current_user.id, request.form.getlist("enabled"))
        flash("Bildirim tercihleri kaydedildi.", "success")
        return redirect(url_for("settings.notifications"))
    return render_template(
        "settings/notifications.html",
        groups=service.NOTIFICATION_GROUPS,
        muted=service.muted_notification_groups(current_user.id),
    )


# --- Yapay zekâ -------------------------------------------------------------------------------------


_LLM_ERROR_FIELDS = {
    "llm_key_missing": "api_key",
    "llm_key_required": "api_key",
    "llm_base_url": "base_url",
    "llm_model_fast": "model_fast",
    "llm_model_smart": "model_smart",
    "llm_budget": "monthly_budget_usd",
}


def _llm_form(settings: service.LLMSettings) -> LLMForm:
    if request.method == "POST":
        return LLMForm()
    return LLMForm(
        formdata=None,
        provider=settings.provider or None,
        base_url=settings.base_url,
        model_fast=settings.model_fast,
        model_smart=settings.model_smart,
        monthly_budget_usd=settings.monthly_budget_usd,
    )


@bp.route("/ai", methods=["GET", "POST"])
def ai() -> Page:
    settings = service.llm_settings(current_user.id)
    form = _llm_form(settings)
    status = _status(request.method == "POST")
    if request.method == "POST" and form.validate():
        try:
            service.save_llm_settings(
                current_user.id,
                provider=form.provider.data,
                api_key=form.api_key.data or "",
                base_url=form.base_url.data or "",
                model_fast=form.model_fast.data or "",
                model_smart=form.model_smart.data or "",
                monthly_budget_usd=form.monthly_budget_usd.data,
            )
        except DomainError as error:
            status = _reject(form, error, _LLM_ERROR_FIELDS, "provider")
        else:
            flash("Yapay zekâ ayarları kaydedildi. “Bağlantıyı sına” ile deneyebilirsiniz.", "success")
            return redirect(url_for("settings.ai"))
    return render_template(
        "settings/ai.html",
        form=form,
        settings=settings,
        usage=service.llm_usage(current_user.id),
        run=_latest_run(tasks.LLM_TEST_KIND),
    ), status


@bp.post("/ai/delete")
def ai_delete() -> Response:
    removed = service.delete_llm_settings(current_user.id)
    flash(
        "Yapay zekâ ayarları silindi. Tüm özellikler yapay zekâ olmadan çalışmayı sürdürür."
        if removed
        else "Kayıtlı ayar yoktu.",
        "success" if removed else "info",
    )
    return redirect(url_for("settings.ai"))


@bp.post("/ai/test")
def ai_test() -> Response:
    run = start_task(
        current_user.id, tasks.LLM_TEST_KIND, "Yapay zekâ bağlantı sınaması", tasks.llm_test_task
    )
    return redirect(url_for("settings.ai", run=run.id, _anchor="baglanti-sinamasi"))


# --- Entegrasyonlar ---------------------------------------------------------------------------------


def _module_links() -> list[tuple[str, str, str, str]]:
    """(adres, etiket, açıklama, ikon). Ucu olmayan ya da parametre isteyen bağlantı atlanır."""
    links = []
    for endpoint, label, description, icon in MODULE_SETTINGS:
        if not endpoint_exists(endpoint):
            continue
        try:
            links.append((url_for(endpoint), label, description, icon))
        except BuildError:
            continue
    return links


def _integrations_page(form: ZeruhForm | None = None, status: int | None = None) -> Page:
    links = _module_links()
    return render_template(
        "settings/integrations.html",
        form=form or ZeruhForm(formdata=None),
        zeruh=service.zeruh_key(current_user.id),
        links=links,
    ), status or _status(form is not None)


@bp.get("/integrations")
def integrations() -> Page:
    return _integrations_page()


@bp.post("/integrations/zeruh")
def zeruh() -> Page:
    form = ZeruhForm()
    if not form.validate():
        return _integrations_page(form)
    try:
        service.save_zeruh_key(current_user.id, form.api_key.data)
    except DomainError as error:
        return _integrations_page(form, _reject(form, error, {}, "api_key"))
    flash("Zeruh anahtarı kaydedildi.", "success")
    return redirect(url_for("settings.integrations"))


@bp.post("/integrations/zeruh/delete")
def zeruh_delete() -> Response:
    removed = service.delete_zeruh_key(current_user.id)
    flash(
        "Zeruh anahtarı silindi." if removed else "Kayıtlı anahtar yoktu.", "success" if removed else "info"
    )
    return redirect(url_for("settings.integrations"))


@bp.get("/mail-accounts")
def mail_accounts() -> Response:
    """Posta hesapları Outreach modülündedir; eski ve modüller arası bağlantılar oraya yönlenir."""
    return redirect(url_for("outreach.accounts"))


# --- Güvenlik ---------------------------------------------------------------------------------------


@bp.route("/security", methods=["GET", "POST"])
def security() -> Page:
    form = PasswordForm()
    status = _status(form.is_submitted())
    if form.validate_on_submit():
        try:
            user = service.change_password(
                current_user.id, form.current_password.data, form.new_password.data, request.remote_addr
            )
        except DomainError as error:
            fields = dict.fromkeys(_PASSWORD_ERRORS, "current_password")
            status = _reject(form, error, fields, "new_password")
        else:
            _keep_session(user)
            flash("Parolanız değişti. Diğer cihazlardaki oturumlarınız kapatıldı.", "success")
            return redirect(url_for("settings.security"))
    return _security_page(form, MfaConfirmForm(formdata=None)), status


def _security_page(form: BaseForm, mfa_form: BaseForm) -> str:
    return render_template(
        "settings/security.html",
        form=form,
        mfa_form=mfa_form,
        mfa=service.mfa_status(current_user.id),
        sign_ins=service.recent_sign_ins(current_user.id),
    )


@bp.post("/security/mfa/codes")
def mfa_codes() -> Page:
    """Kurtarma kodlarını yeniler ve yalnız bu yanıtta gösterir."""
    mfa_form = MfaConfirmForm()
    if not mfa_form.validate_on_submit():
        return _security_page(PasswordForm(formdata=None), mfa_form), 400
    try:
        codes = service.renew_recovery_codes(current_user.id, mfa_form.mfa_password.data, request.remote_addr)
    except DomainError as error:
        status = _reject(mfa_form, error, {}, "mfa_password")
        return _security_page(PasswordForm(formdata=None), mfa_form), status
    return render_template("settings/mfa_codes.html", codes=codes), 200, {"Cache-Control": "no-store"}


@bp.post("/security/mfa/reset")
def mfa_reset() -> Page:
    """Doğrulama kurulumunu siler; kullanıcı çıkış yapar ve sonraki girişte yeniden kurar."""
    mfa_form = MfaConfirmForm()
    if not mfa_form.validate_on_submit():
        return _security_page(PasswordForm(formdata=None), mfa_form), 400
    try:
        service.reset_own_mfa(current_user.id, mfa_form.mfa_password.data, request.remote_addr)
    except DomainError as error:
        status = _reject(mfa_form, error, {}, "mfa_password")
        return _security_page(PasswordForm(formdata=None), mfa_form), status
    logout_user()
    session.clear()
    flash("İki adımlı doğrulama kurulumunuz silindi. Giriş yapıp yeniden kurun.", "success")
    return redirect(url_for("auth.login"))


@bp.post("/security/sessions")
def sessions() -> Response:
    user = service.end_all_sessions(current_user.id)
    _keep_session(user)
    flash("Bu tarayıcı dışındaki tüm oturumlarınız kapatıldı.", "success")
    return redirect(url_for("settings.security"))


# --- Verilerim --------------------------------------------------------------------------------------


def _data_page(form: DeleteAccountForm | None = None, status: int | None = None) -> Page:
    return render_template(
        "settings/data.html",
        form=form or DeleteAccountForm(formdata=None),
        runs=data.export_runs(current_user.id),
        summary=data.deletion_summary(current_user.id),
    ), status or _status(form is not None)


@bp.get("/data", endpoint="data")
def data_index() -> Page:
    return _data_page()


@bp.post("/data/export")
def export() -> Response:
    if data.has_active_export(current_user.id):
        flash("Bir dışa aktarım zaten sürüyor.", "info")
        return redirect(url_for("settings.data"))
    start_task(current_user.id, data.EXPORT_KIND, "Verilerimi dışa aktar", tasks.export_task)
    return redirect(url_for("settings.data", _anchor="disa-aktarimlar"))


@bp.get("/data/exports/<int:run_id>")
def export_download(run_id: int) -> Response:
    path, filename = data.export_file(current_user.id, run_id)
    return send_file(path, as_attachment=True, download_name=filename, mimetype="application/zip", max_age=0)


@bp.post("/data/exports/<int:run_id>/delete")
def export_delete(run_id: int) -> Response:
    data.delete_export(current_user.id, run_id)
    flash("Dışa aktarım dosyası silindi.", "success")
    return redirect(url_for("settings.data"))


@bp.post("/data/delete-account")
def delete_account() -> Page:
    form = DeleteAccountForm()
    if not form.validate():
        return _data_page(form)
    try:
        data.delete_account(current_user.id, form.password.data, form.confirmation.data, request.remote_addr)
    except DomainError as error:
        status = _reject(form, error, dict.fromkeys(_PASSWORD_ERRORS, "password"), "confirmation")
        return _data_page(form, status)
    logout_user()
    session.clear()
    flash("Hesabınız ve tüm verileriniz silindi.", "success")
    return redirect(url_for("auth.login"))

"""Ön yazı uçları. İş kuralları `service` içindedir; burada yalnız istek okunur ve yanıt kurulur."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from flask import Response, flash, jsonify, redirect, render_template, request, url_for
from flask.typing import ResponseReturnValue
from flask_login import current_user
from werkzeug.wrappers import Response as BaseResponse

from app.core.errors import DomainError
from app.core.pagination import paginate
from app.core.tasks import start_task
from app.core.tenancy import is_owner, owned, to_id
from app.core.text import tr_lower
from app.core.timeutil import format_dt, utcnow
from app.extensions import db
from app.models.cover_letter import CoverLetter
from app.models.system import TaskRun
from app.modules.cover_letters import bp, exports, service, tasks
from app.modules.cover_letters.assist import ACTION_LABELS, EDIT_ACTIONS, Action
from app.modules.cover_letters.forms import AttachForm, LetterForm, NewLetterForm, optional_id
from app.modules.cover_letters.generator import LENGTH_LABELS, TONE_LABELS, parse_length, parse_tone

LANGUAGE_LABELS = {"tr": "Türkçe", "en": "İngilizce"}


def _detail(letter_id: int, **values: Any) -> BaseResponse:
    return redirect(url_for("cover_letters.detail", id=letter_id, **values))


def _query_id(name: str) -> int | None:
    return optional_id(request.args.get(name))


def _task_run(letter_id: int) -> TaskRun | None:
    """`?run=<id>`: kullanıcının bu ön yazı için başlattığı görev (günlüğünü sayfada göstermek için)."""
    # `to_id`: veritabanına sığmayan kimlik sorguya hiç girmez (sürücü hatası 500 olmasın).
    run_id = to_id(request.args.get("run"))
    if run_id is None:
        return None
    run = db.session.scalar(
        owned(TaskRun, current_user.id).where(TaskRun.id == run_id, TaskRun.kind == tasks.TASK_KIND)
    )
    # Görev hangi ön yazıya ait olduğunu çalışmaya başlayınca yazar; kuyruktaki görevde henüz boştur.
    belongs = run is not None and (run.result or {}).get("letter_id") in (None, letter_id)
    return run if belongs else None


def _style_labels(letter: CoverLetter) -> dict[str, str]:
    return {
        "language": LANGUAGE_LABELS.get(str(letter.language), "Türkçe"),
        "tone": TONE_LABELS[parse_tone(letter.tone)],
        "length": LENGTH_LABELS[parse_length(letter.length)],
    }


def _application_label(application: Any) -> str:
    if application.company_label:
        return f"{application.title} · {application.company_label}"
    return str(application.title)


# --- Listeler ---------------------------------------------------------------------------------------


def _list_page(*, templates: bool) -> str:
    q = request.args.get("q", "").strip()
    language = request.args.get("language", "")
    page = paginate(service.list_query(current_user.id, q, templates=templates, language=language))
    return render_template(
        "cover_letters/templates.html" if templates else "cover_letters/index.html",
        page=page,
        q=q,
        language=language if language in LANGUAGE_LABELS else "",
        counts=service.counts(current_user.id),
        linked=service.application_counts(current_user.id, [letter.id for letter in page]),
        language_labels=LANGUAGE_LABELS,
        tone_labels=TONE_LABELS,
        parse_tone=parse_tone,
    )


@bp.get("/")
def index() -> str:
    return _list_page(templates=False)


@bp.get("/templates")
def templates() -> str:
    return _list_page(templates=True)


@bp.post("/templates/new")
def template_new() -> BaseResponse:
    template = service.create_template(current_user.id)
    flash("Şablon oluşturuldu. Metni kendinize göre düzenleyin.", "success")
    return _detail(template.id)


# --- Yeni ön yazı -----------------------------------------------------------------------------------


def _new_form() -> NewLetterForm:
    form = NewLetterForm()
    choices = [("", "Şablon seçin")]
    choices += [(str(item.id), item.title) for item in service.template_choices(current_user.id)]
    form.template_id.choices = choices
    if request.method == "GET":
        form.language.data = service.default_language(current_user.id).value
        for name in ("job_id", "application_id", "company_id"):
            getattr(form, name).data = _query_id(name)
        template_id = _query_id("template_id")
        if template_id is not None:
            form.template_id.data = template_id
            form.mode.data = service.MODE_TEMPLATE
    return form


def _start_assist(letter_id: int, action: Action) -> BaseResponse:
    """LLM görevi başlatır; öneri hazır olunca ayrıntı sayfasında kullanıcının onayına sunulur."""
    service.ensure_can_assist(current_user.id, letter_id, action)
    run = start_task(
        current_user.id,
        tasks.TASK_KIND,
        f"Ön yazı: {tr_lower(ACTION_LABELS[action])}",
        tasks.assist_letter,
        letter_id=letter_id,
        action=action.value,
    )
    return _detail(letter_id, run=run.id, _anchor="letter-proposal")


@bp.route("/new", methods=["GET", "POST"])
def new() -> str | BaseResponse:
    form = _new_form()
    user_id = current_user.id
    links = service.resolve_links(user_id, form.job_id.data, form.application_id.data, form.company_id.data)
    if form.validate_on_submit():
        try:
            letter = service.create_letter(
                user_id,
                title=form.title.data,
                job_id=form.job_id.data,
                application_id=form.application_id.data,
                company_id=form.company_id.data,
                language=form.language.data,
                tone=form.tone.data,
                length=form.length.data,
                mode=form.mode.data,
                template_id=form.template_id.data,
            )
            if request.form.get("assist") == "1":
                return _start_assist(letter.id, Action.GENERATE)
            attached = " Başvurunuza eklendi." if service.is_attached(user_id, letter) else ""
            flash(f"Ön yazı oluşturuldu.{attached} Göndermeden önce metni okuyup düzenleyin.", "success")
            return _detail(letter.id)
        except DomainError as error:
            db.session.rollback()
            flash(error.message, "danger")
    has_templates = len(form.template_id.choices) > 1
    if not has_templates:
        # Şablonu olmayan kullanıcıya seçilemeyecek bir başlangıç seçeneği gösterilmez (doğrulamadan sonra).
        form.mode.choices = [choice for choice in form.mode.choices if choice[0] != service.MODE_TEMPLATE]
    return render_template(
        "cover_letters/new.html",
        form=form,
        links=links,
        matched=service.matched_skills(user_id, links) if links.job is not None else [],
        has_resume=service.has_resume(user_id),
        has_templates=has_templates,
        llm_enabled=service.llm_enabled(user_id),
    )


# --- Ayrıntı ve düzenleme ---------------------------------------------------------------------------


def _editor_form(letter: CoverLetter) -> LetterForm:
    form = LetterForm(obj=letter)
    if request.method == "GET":
        form.language.data = str(letter.language)
        form.tone.data = parse_tone(letter.tone).value
        form.length.data = parse_length(letter.length).value
    return form


def _attach_form(letter: CoverLetter) -> AttachForm:
    form = AttachForm(formdata=None)
    choices = [("", "Başvuru seçin")]
    for application in service.application_choices(current_user.id, letter.application_id):
        choices.append((str(application.id), _application_label(application)))
    form.application_id.choices = choices
    form.application_id.data = letter.application_id
    return form


def _render_editor(letter: CoverLetter, form: LetterForm) -> str:
    user_id = current_user.id
    return render_template(
        "cover_letters/detail.html",
        letter=letter,
        form=form,
        attach_form=_attach_form(letter),
        links=service.letter_links(user_id, letter),
        review=service.review(user_id, letter),
        run=_task_run(letter.id),
        proposal_claims=service.proposal_claims(letter),
        versions=service.versions(letter),
        personal=service.personal_details(user_id, letter),
        delete_counts=service.delete_counts(user_id, letter.id),
        llm_enabled=service.llm_enabled(user_id),
        variables=service.VARIABLES,
        formats=exports.FORMATS,
        actions=Action,
        action_labels=ACTION_LABELS,
        edit_actions=[action for action in Action if action in EDIT_ACTIONS],
    )


@bp.get("/<int:id>")
def detail(id: int) -> str:
    letter = service.get_visible_letter(current_user.id, id)
    if not is_owner(letter):
        return render_template("cover_letters/public.html", letter=letter, style=_style_labels(letter))
    return _render_editor(letter, _editor_form(letter))


def _save_then(letter_id: int, then: Callable[[LetterForm], BaseResponse]) -> ResponseReturnValue:
    """Düzenleyici formunu kaydeder ve `then` ile sürer.

    Kayıt başarısızsa yönlendirme yapılmaz: sayfa gönderilen metinle yeniden çizilir, yazılan kaybolmaz.
    Kayıttan sonraki iş kuralı hatası bildirim olarak gösterilir (metin artık kayıtlıdır).
    """
    letter = service.get_letter(current_user.id, letter_id)
    form = LetterForm()
    error = None if form.validate_on_submit() else (form.first_error() or "Form doğrulanamadı.")
    if error is None:
        try:
            service.update_letter(
                current_user.id,
                letter_id,
                title=form.title.data,
                body=form.body.data,
                language=form.language.data,
                tone=form.tone.data,
                length=form.length.data,
            )
        except DomainError as failure:
            db.session.rollback()
            error = failure.message
    if error is not None:
        flash(f"Kaydedilmedi: {error}", "danger")
        return _render_editor(letter, form), 400
    try:
        return then(form)
    except DomainError as failure:
        db.session.rollback()
        flash(failure.message, "danger")
        return _detail(letter_id)


@bp.post("/<int:id>")
def save(id: int) -> ResponseReturnValue:
    def done(_form: LetterForm) -> BaseResponse:
        flash("Kaydedildi.", "success")
        return _detail(id)

    return _save_then(id, done)


@bp.post("/<int:id>/autosave")
def autosave(id: int) -> Response:
    """Düzenleyicinin arka planda kaydı (JSON). Hatalar genel işleyiciyle `{ok: false, error}` döner."""
    service.get_letter(current_user.id, id)
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        raise DomainError("Kaydedilecek metin okunamadı.", code="cover_letter_payload")
    letter = service.update_letter(
        current_user.id, id, title=payload.get("title"), body=payload.get("body"), autosave=True
    )
    stats = service.text_stats(letter.body)
    saved_at = format_dt(utcnow(), getattr(current_user, "timezone", None), "time")
    return jsonify({"ok": True, "saved_at": saved_at, "title": letter.title, **stats})


@bp.get("/<int:id>/coverage")
def coverage(id: int) -> str:
    letter = service.get_letter(current_user.id, id)
    return render_template(
        "cover_letters/_coverage.html", letter=letter, review=service.review(current_user.id, letter)
    )


@bp.get("/<int:id>/proposal")
def proposal(id: int) -> str:
    letter = service.get_letter(current_user.id, id)
    return render_template(
        "cover_letters/_proposal.html",
        letter=letter,
        run=_task_run(letter.id),
        proposal_claims=service.proposal_claims(letter),
        action_labels=ACTION_LABELS,
    )


def _guarded(letter_id: int, work: Any, success: str | None = None, **redirect_values: Any) -> BaseResponse:
    """Servis çağrısını çalıştırır; iş kuralı hatasını bildirim olarak gösterip ayrıntı sayfasına döner."""
    service.get_letter(current_user.id, letter_id)
    try:
        result = work()
    except DomainError as error:
        db.session.rollback()
        flash(error.message, "danger")
        return _detail(letter_id)
    if isinstance(result, BaseResponse):
        return result
    if success:
        flash(success, "success")
    return _detail(letter_id, **redirect_values)


@bp.post("/<int:id>/assist")
def assist(id: int) -> ResponseReturnValue:
    """Düzenleyicideki metni kaydeder, sonra LLM görevi başlatır (öneri onay bekler, metne yazılmaz)."""
    return _save_then(id, lambda _form: _start_assist(id, service.parse_action(request.form.get("action"))))


@bp.post("/<int:id>/proposal/apply")
def proposal_apply(id: int) -> BaseResponse:
    return _guarded(
        id,
        lambda: service.apply_proposal(current_user.id, id),
        "Öneri ön yazıya uygulandı. Önceki metin sürüm geçmişinde.",
    )


@bp.post("/<int:id>/proposal/discard")
def proposal_discard(id: int) -> BaseResponse:
    return _guarded(id, lambda: service.discard_proposal(current_user.id, id), "Öneri silindi.")


@bp.post("/<int:id>/regenerate")
def regenerate(id: int) -> ResponseReturnValue:
    def work(form: LetterForm) -> BaseResponse:
        service.regenerate_draft(
            current_user.id, id, language=form.language.data, tone=form.tone.data, length=form.length.data
        )
        flash("Taslak yeniden oluşturuldu. Önceki metin sürüm geçmişinde.", "success")
        return _detail(id)

    return _save_then(id, work)


@bp.post("/<int:id>/restore")
def restore(id: int) -> BaseResponse:
    index = request.form.get("version", type=int)
    return _guarded(
        id,
        lambda: service.restore_version(current_user.id, id, -1 if index is None else index),
        "Seçilen sürüme dönüldü. Az önceki metin sürüm geçmişine eklendi.",
    )


@bp.post("/<int:id>/duplicate")
def duplicate(id: int) -> BaseResponse:
    copy = service.duplicate_letter(current_user.id, id)
    flash("Kopya oluşturuldu.", "success")
    return _detail(copy.id)


@bp.post("/<int:id>/save-as-template")
def save_as_template(id: int) -> BaseResponse:
    template = service.save_as_template(current_user.id, id)
    flash(
        "Şablon oluşturuldu. Şirket ve pozisyon adları değişkene çevrildi; metni gözden geçirin.", "success"
    )
    return _detail(template.id)


@bp.post("/<int:id>/delete")
def delete(id: int) -> BaseResponse:
    letter = service.get_letter(current_user.id, id)
    target = "cover_letters.templates" if letter.is_template else "cover_letters.index"
    service.delete_letter(current_user.id, id)
    flash("Şablon silindi." if letter.is_template else "Ön yazı silindi.", "success")
    return redirect(url_for(target))


@bp.post("/<int:id>/redact")
def redact(id: int) -> BaseResponse:
    result = service.redact_letter(current_user.id, id)
    if result.total:
        flash(f"Temizlendi: {result.summary()}. Yayınlamadan önce metni bir kez de siz okuyun.", "success")
    else:
        flash("Temizlenecek kişisel bilgi bulunamadı. Yine de metni yayınlamadan önce okuyun.", "info")
    return _detail(id, _anchor="letter-publish")


@bp.post("/<int:id>/attach")
def attach(id: int) -> BaseResponse:
    application_id = optional_id(request.form.get("application_id"))

    def work() -> None:
        if application_id is None:
            raise DomainError("Ön yazının ekleneceği başvuruyu seçin.", code="application_missing")
        service.attach_to_application(current_user.id, id, application_id)

    return _guarded(id, work, "Ön yazı başvuruya eklendi.")


@bp.get("/<int:id>/export/<fmt>")
def export(id: int, fmt: str) -> Response:
    content, filename, content_type = service.export_letter(current_user.id, id, fmt)
    response = Response(content, content_type=content_type)
    response.headers["Content-Disposition"] = f'attachment; filename="{filename}"'
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response

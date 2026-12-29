"""CV uçları: liste, bölüm bölüm düzenleyici, önizleme ve dışa aktarım, sürümler, dosya içe aktarımı."""

from __future__ import annotations

import json
from typing import Any

from flask import Response, abort, flash, redirect, render_template, request, send_file, url_for
from flask_login import current_user
from werkzeug.wrappers import Response as BaseResponse

from app.core import files
from app.core.errors import DomainError
from app.core.pagination import paginate
from app.core.tasks import start_task
from app.core.tenancy import get_visible_or_404, owned, to_id
from app.extensions import db
from app.integrations.llm import service as llm
from app.models.cv import Resume, ResumeUpload, ResumeVersion
from app.models.job import JobPosting
from app.models.system import TaskRun
from app.modules.cv import bp, editor, imports, pdf, sections, service, tasks
from app.modules.cv.forms import ImportForm, ResumeForm, SettingsForm, TailorForm, UploadForm, VersionForm
from app.web import endpoint_exists, is_htmx

EXPORT_FORMATS = ("docx", "txt", "json")
_DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


#: Düzenleyici formunun `goto` değeri: kaydet ve Önizle sekmesine geç (bölüm anahtarı değildir).
PREVIEW_GOTO = "preview"


def _edit_url(resume_id: int, section: str | None = None, anchor: str | None = None) -> str:
    return url_for("cv.edit", id=resume_id, section=section, _anchor=anchor)


def _fail(exc: DomainError, target: str) -> BaseResponse:
    flash(exc.message, "danger")
    return redirect(target)


def _run(run_id: object) -> TaskRun | None:
    """Sayfada günlüğü gösterilecek görev; yalnız kullanıcının kendi görevi.

    Geçersiz ya da veritabanına sığmayan kimlik sorguya girmez (`core.tenancy.to_id`).
    """
    task_id = to_id(run_id)
    if task_id is None:
        return None
    return db.session.scalars(owned(TaskRun).where(TaskRun.id == task_id)).first()


def _attachment(data: bytes, filename: str, mime: str) -> Response:
    response = Response(data, mimetype=mime)
    response.headers.set("Content-Disposition", "attachment", filename=filename)
    response.headers["Cache-Control"] = "private, no-store"
    return response


def _safe_job_url(job_id: int | None) -> str | None:
    if not job_id or not endpoint_exists("jobs.detail"):
        return None
    try:
        return url_for("jobs.detail", id=job_id)
    except Exception:
        return None


# --- Liste ve oluşturma ---------------------------------------------------------------------------


@bp.get("/")
def index() -> str:
    q = request.args.get("q", "").strip()
    page = paginate(service.list_query(current_user.id, q), default_per_page=25)
    parents = {resume.id: resume for resume in service.all_resumes(current_user.id)}
    return render_template(
        "cv/index.html",
        page=page,
        q=q,
        parents=parents,
        delete_counts={resume.id: service.delete_counts(current_user.id, resume) for resume in page.items},
        templates=pdf.TEMPLATES,
        languages=sections.LANGUAGES,
    )


@bp.route("/new", methods=["GET", "POST"])
def new() -> BaseResponse | tuple[str, int] | str:
    form = ResumeForm()
    existing = service.all_resumes(current_user.id)
    form.source_id.choices = [("", "Boş CV"), *((str(r.id), f"Kopya: {r.name}") for r in existing)]
    if request.method == "GET":
        # Yeni CV, Ayarlar'da seçilen belge diliyle başlar; kullanıcı formda değiştirebilir.
        form.language.data = service.default_language(current_user.id)
    elif not service.id_in_range(request.form.get("source_id")):
        abort(404)
    if form.validate_on_submit():
        source = (
            service.get_resume(current_user.id, int(form.source_id.data)) if form.source_id.data else None
        )
        resume = service.create_resume(
            current_user.id,
            name=form.name.data,
            language=form.language.data,
            template_key=form.template_key.data,
            data=service.data_of(source) if source is not None else None,
        )
        flash(
            "CV oluşturuldu. Bölümleri sırayla doldurun; yazdıklarınız kendiliğinden kaydedilir.", "success"
        )
        return redirect(_edit_url(resume.id))
    status = 400 if form.is_submitted() else 200
    return render_template("cv/new.html", form=form, templates=pdf.TEMPLATES), status


# --- Düzenleyici ----------------------------------------------------------------------------------


def _editor_context(resume: Resume, key: str) -> dict[str, Any]:
    model = service.model_of(resume)
    panel = editor.panel_for(model, key)
    if panel is None:
        abort(404)
    return {
        "resume": resume,
        "panel": panel,
        "nav_items": editor.nav_items(resume, model),
        "hints": service.hints_for(resume),
        "parent": service.get_resume(current_user.id, resume.parent_id) if resume.parent_id else None,
        "target": model.meta.target,
        "target_url": _safe_job_url(model.meta.target.jobId if model.meta.target else None),
        "delete_counts": service.delete_counts(current_user.id, resume),
        "language_label": sections.LANGUAGES[sections.normalize_language(resume.language)],
        "template": pdf.template_for(resume.template_key),
        "basics_fields": sections.BASICS_FIELDS,
        "location_fields": sections.LOCATION_FIELDS,
        "profile_fields": sections.PROFILE_FIELDS,
    }


@bp.get("/<int:id>/edit")
def edit(id: int) -> str:
    resume = service.get_resume(current_user.id, id)
    key = request.args.get("section") or sections.BASICS_KEY
    return render_template("cv/edit.html", **_editor_context(resume, key))


def _status_fragment(resume: Resume, problem: str | None) -> str:
    return render_template(
        "cv/_autosave.html", resume=resume, problem=problem, hints=service.hints_for(resume)
    )


@bp.post("/<int:id>/section/<string:key>")
def save_section(id: int, key: str) -> BaseResponse | str | tuple[str, int]:
    """Bölümü kaydeder.

    HTMX isteği otomatik kayıttır; düz gönderim kayıt ekler, siler ya da bölüm değiştirir.
    """
    op = request.form.get("op") or None
    try:
        resume, problem = service.update_section(current_user.id, id, key, request.form, op)
    except DomainError as exc:
        if is_htmx():
            return _status_fragment(service.get_resume(current_user.id, id), exc.message), exc.status_code
        return _fail(exc, _edit_url(id, key))
    if is_htmx():
        return _status_fragment(resume, problem)
    if problem:
        flash(f"{problem} Geçersiz değer kaydedilmedi.", "warning")
    elif not op and not request.form.get("goto"):
        flash("Kaydedildi.", "success")
    if request.form.get("goto") == PREVIEW_GOTO:
        return redirect(url_for("cv.preview", id=resume.id))
    anchor = None
    if op == "add":
        panel = editor.panel_for(service.model_of(resume), key)
        count = len(panel.profiles if key == sections.BASICS_KEY else panel.items) if panel else 0
        anchor = f"item-{count - 1}" if count else None
    return redirect(_edit_url(resume.id, request.form.get("goto") or key, anchor))


@bp.post("/<int:id>/sections")
def sections_op(id: int) -> BaseResponse | Response:
    """Bölüm sırası ve görünürlüğü: `op` = move | toggle | order | add | remove."""
    payload = request.get_json(silent=True) if request.is_json else None
    if payload is not None:
        keys = [str(key) for key in payload.get("keys") or []] if isinstance(payload, dict) else []
        service.set_section_order(current_user.id, id, keys)
        return Response(json.dumps({"ok": True}), mimetype="application/json")
    op = request.values.get("op", "")
    key = request.values.get("key", "")
    current = request.values.get("section") or key
    try:
        if op == "move":
            service.move_section(current_user.id, id, key, request.values.get("dir", ""))
        elif op == "toggle":
            service.toggle_section(current_user.id, id, key)
        elif op == "add":
            _resume, current = service.add_custom_section(current_user.id, id, request.form.get("title", ""))
            flash("Bölüm eklendi.", "success")
        elif op == "remove":
            service.remove_custom_section(current_user.id, id, key)
            current = sections.BASICS_KEY
            flash("Bölüm silindi.", "success")
        else:
            service.get_resume(current_user.id, id)
            raise DomainError("Bu işlem tanınmıyor.", code="cv_op_unknown")
    except DomainError as exc:
        if exc.status_code == 404:
            abort(404)
        return _fail(exc, _edit_url(id, current if op != "add" else None))
    return redirect(_edit_url(id, current))


@bp.post("/<int:id>/settings")
def settings(id: int) -> BaseResponse:
    resume = service.get_resume(current_user.id, id)
    form = SettingsForm()
    if not form.validate_on_submit():
        flash(form.first_error() or "Ayarlar kaydedilemedi.", "danger")
        return redirect(url_for("cv.preview", id=resume.id))
    try:
        service.update_settings(
            current_user.id,
            resume.id,
            name=form.name.data,
            language=form.language.data,
            template_key=form.template_key.data,
            accent=form.accent.data,
            font=form.font.data,
        )
    except DomainError as exc:
        return _fail(exc, url_for("cv.preview", id=resume.id))
    flash("Görünüm ayarları kaydedildi.", "success")
    return redirect(url_for("cv.preview", id=resume.id))


# --- Önizleme, fark, dışa aktarım -----------------------------------------------------------------


@bp.get("/<int:id>/preview")
def preview(id: int) -> str:
    resume = service.get_resume(current_user.id, id)
    model = service.model_of(resume)
    data = service.data_of(resume)
    try:
        pages = pdf.render_preview_pages(data)
    except DomainError:
        pages = []  # sayfa görüntüsü üretilemezse şablon metin önizlemesine düşer
    form = SettingsForm(
        name=resume.name,
        language=str(resume.language),
        template_key=resume.template_key,
        accent=model.meta.accent or pdf.DEFAULT_ACCENT,
        font=model.meta.font or pdf.DEFAULT_FONT,
    )
    return render_template(
        "cv/preview.html",
        resume=resume,
        document=pdf.document_for(data),
        pages=pages,
        delete_counts=service.delete_counts(current_user.id, resume),
        form=form,
        version_form=VersionForm(),
        versions=service.recent_versions(current_user.id, resume.id),
        template=pdf.template_for(resume.template_key),
        templates=pdf.TEMPLATES,
        hints=service.hints_for(resume),
    )


@bp.get("/<int:id>/diff")
def diff(id: int) -> str | BaseResponse:
    try:
        parent, resume, result = service.diff_with_parent(current_user.id, id)
    except DomainError as exc:
        return _fail(exc, _edit_url(id))
    return render_template("cv/diff.html", resume=resume, parent=parent, diff=result)


@bp.get("/<int:id>/export/<string:fmt>")
def export(id: int, fmt: str) -> Response:
    if fmt not in EXPORT_FORMATS:
        abort(404)
    if fmt == "docx":
        data, name = service.export_docx(current_user.id, id)
        return _attachment(data, name, _DOCX_MIME)
    if fmt == "txt":
        text, name = service.export_text(current_user.id, id)
        return _attachment(text.encode("utf-8"), name, "text/plain; charset=utf-8")
    payload, name = service.export_json(current_user.id, id)
    body = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
    return _attachment(body, name, "application/json")


# --- Kopyalar ve silme ----------------------------------------------------------------------------


@bp.post("/<int:id>/duplicate")
def duplicate(id: int) -> BaseResponse:
    clone = service.duplicate_resume(current_user.id, id)
    flash("CV'nin bir kopyası oluşturuldu.", "success")
    return redirect(_edit_url(clone.id))


@bp.route("/<int:id>/tailor", methods=["GET", "POST"])
def tailor(id: int) -> BaseResponse | tuple[str, int] | str:
    resume = service.get_resume(current_user.id, id)
    form = TailorForm()
    form.job_choice.choices = [("", "İlanı elle yazacağım"), *service.saved_job_choices(current_user.id)]
    if request.method == "GET":
        form.job_id.data = request.args.get("job_id", "")
    # İlan sayfasından gelen gizli kimlik önceliklidir; yoksa listeden seçilen kayıtlı ilan kullanılır.
    chosen = next(
        (str(value) for value in (form.job_id.data, form.job_choice.data) if str(value or "").isdigit()), ""
    )
    job_id = int(chosen) if chosen else None
    job = get_visible_or_404(JobPosting, job_id) if job_id else None
    if form.validate_on_submit():
        try:
            clone = service.create_tailored(
                current_user.id,
                resume.id,
                job_id=job_id,
                job_title=form.job_title.data or "",
                company=form.company.data or "",
                name=form.name.data or None,
            )
        except DomainError as exc:
            return _fail(exc, url_for("cv.tailor", id=resume.id))
        flash("Uyarlanmış kopya oluşturuldu. Temel CV'niz değişmedi.", "success")
        return redirect(_edit_url(clone.id))
    status = 400 if form.is_submitted() else 200
    # Listeden seçilen ilan gönderimde çözülür; sayfada yalnız adresle gelen ilan sabit gösterilir.
    fixed_job = job if str(form.job_id.data or "").isdigit() else None
    return render_template("cv/tailor.html", resume=resume, form=form, job=fixed_job), status


@bp.post("/<int:id>/base")
def make_base(id: int) -> BaseResponse:
    resume = service.make_base(current_user.id, id)
    flash(f"«{resume.name}» artık temel CV'niz.", "success")
    return redirect(url_for("cv.index"))


@bp.post("/<int:id>/delete")
def delete(id: int) -> BaseResponse:
    resume = service.get_resume(current_user.id, id)
    try:
        service.delete_resume(current_user.id, resume.id)
    except DomainError as exc:
        return _fail(exc, _edit_url(resume.id))
    flash("CV silindi.", "success")
    return redirect(url_for("cv.index"))


# --- Sürümler -------------------------------------------------------------------------------------


def _start_render(version: ResumeVersion) -> TaskRun:
    return start_task(
        current_user.id,
        "cv.render_pdf",
        "CV PDF'i oluşturma",
        tasks.render_version_pdf,
        version_id=version.id,
    )


@bp.post("/<int:id>/versions")
def version_create(id: int) -> BaseResponse:
    """CV'nin şu anki halini değişmez bir sürüm olarak dondurur ve PDF üretimini başlatır."""
    resume = service.get_resume(current_user.id, id)
    form = VersionForm()
    if not form.validate_on_submit():
        flash(form.first_error() or "Sürüm oluşturulamadı.", "danger")
        return redirect(url_for("cv.preview", id=resume.id))
    version = service.create_version(current_user.id, resume.id, form.label.data)
    run = _start_render(version)
    return redirect(url_for("cv.version_detail", id=version.id, run=run.id))


@bp.get("/versions")
def versions() -> str:
    q = request.args.get("q", "").strip()
    resume_id = request.args.get("resume_id", type=int)
    resume = service.get_resume(current_user.id, resume_id) if resume_id else None
    page = paginate(
        service.versions_query(current_user.id, q, resume.id if resume else None), default_per_page=25
    )
    return render_template("cv/versions.html", page=page, q=q, resume=resume)


@bp.get("/versions/<int:id>")
def version_detail(id: int) -> str:
    version = service.get_version(current_user.id, id)
    return render_template(
        "cv/version.html",
        version=version,
        resume=version.resume,
        document=pdf.document_for(dict(version.data or {})),
        has_pdf=service.version_pdf_path(current_user.id, version) is not None,
        run=_run(request.args.get("run", type=int)),
        usage=service.version_usage(current_user.id, version.id),
    )


@bp.get("/versions/<int:id>/pdf")
def version_pdf(id: int) -> BaseResponse:
    version = service.get_version(current_user.id, id)
    path = service.version_pdf_path(current_user.id, version)
    if path is None:
        abort(404)
    name = service.download_name(dict(version.data or {}), version.resume.name, "pdf")
    return send_file(
        path,
        mimetype="application/pdf",
        download_name=name,
        as_attachment=request.args.get("inline") != "1",
        max_age=0,
    )


@bp.post("/versions/<int:id>/render")
def version_render(id: int) -> BaseResponse:
    version = service.get_version(current_user.id, id)
    run = _start_render(version)
    return redirect(url_for("cv.version_detail", id=version.id, run=run.id))


@bp.post("/versions/<int:id>/delete")
def version_delete(id: int) -> BaseResponse:
    version = service.get_version(current_user.id, id)
    try:
        service.delete_version(current_user.id, version.id)
    except DomainError as exc:
        return _fail(exc, url_for("cv.version_detail", id=version.id))
    flash("Sürüm silindi.", "success")
    return redirect(url_for("cv.versions"))


# --- Dosya içe aktarımı ---------------------------------------------------------------------------


@bp.get("/uploads")
def uploads() -> str:
    q = request.args.get("q", "").strip()
    page = paginate(imports.uploads_query(current_user.id, q), default_per_page=25)
    return render_template("cv/uploads.html", page=page, q=q, form=UploadForm())


@bp.post("/uploads")
def upload_create() -> BaseResponse:
    form = UploadForm()
    if not form.validate_on_submit():
        flash(form.first_error() or "Dosya yüklenemedi.", "danger")
        return redirect(url_for("cv.uploads"))
    try:
        record = imports.save_upload(current_user.id, form.file.data)
    except DomainError as exc:
        return _fail(exc, url_for("cv.uploads"))
    run = start_task(
        current_user.id, "cv.parse_upload", "CV dosyasını okuma", tasks.process_upload, upload_id=record.id
    )
    return redirect(url_for("cv.upload_detail", id=record.id, run=run.id))


def _upload_context(record: ResumeUpload) -> dict[str, Any]:
    data = imports.parsed_data(record)
    parsed = record.parsed if isinstance(record.parsed, dict) else {}
    language = sections.normalize_language(parsed.get("language"))
    return {
        "upload": record,
        "processed": imports.is_processed(record),
        "facts": imports.parsed_file(record),
        "warnings": imports.warnings_of(record),
        "document": pdf.document_for(data) if data else None,
        "usable": imports.has_usable_text(record),
        "llm_enabled": llm.is_enabled(current_user.id),
        "llm_used": bool(parsed.get("llm")),
        "language": language,
    }


@bp.get("/uploads/<int:id>")
def upload_detail(id: int) -> str:
    record = imports.get_upload(current_user.id, id)
    context = _upload_context(record)
    default_name = record.filename.rsplit(".", 1)[0][:120] or "İçe aktarılan CV"
    form = ImportForm(name=default_name, language=context["language"])
    return render_template(
        "cv/upload.html", form=form, run=_run(request.args.get("run", type=int)), **context
    )


@bp.get("/uploads/<int:id>/file")
def upload_file(id: int) -> BaseResponse:
    record = imports.get_upload(current_user.id, id)
    path = files.resolve(current_user.id, imports.UPLOAD_AREA, record.stored_name)
    return send_file(path, download_name=record.filename, as_attachment=True, max_age=0)


@bp.post("/uploads/<int:id>/create")
def upload_to_resume(id: int) -> BaseResponse:
    record = imports.get_upload(current_user.id, id)
    form = ImportForm()
    target = url_for("cv.upload_detail", id=record.id)
    if not form.validate_on_submit():
        flash(form.first_error() or "CV oluşturulamadı.", "danger")
        return redirect(target)
    try:
        resume = imports.create_from_upload(
            current_user.id,
            record.id,
            name=form.name.data,
            language=form.language.data,
            template_key=form.template_key.data,
        )
    except DomainError as exc:
        return _fail(exc, target)
    flash("CV oluşturuldu. Ayrıştırılan bilgileri bölüm bölüm gözden geçirin.", "success")
    return redirect(_edit_url(resume.id))


@bp.post("/uploads/<int:id>/llm")
def upload_llm(id: int) -> BaseResponse:
    record = imports.get_upload(current_user.id, id)
    target = url_for("cv.upload_detail", id=record.id)
    if not llm.is_enabled(current_user.id):
        flash("Yapay zekâ desteği kapalı. Ayarlar bölümünden açabilirsiniz.", "warning")
        return redirect(target)
    run = start_task(
        current_user.id,
        "cv.structure_upload",
        "CV metnini yapay zekâ ile ayrıştırma",
        tasks.structure_upload,
        upload_id=record.id,
    )
    return redirect(url_for("cv.upload_detail", id=record.id, run=run.id))


@bp.post("/uploads/<int:id>/delete")
def upload_delete(id: int) -> BaseResponse:
    imports.delete_upload(current_user.id, id)
    flash("Dosya silindi.", "success")
    return redirect(url_for("cv.uploads"))

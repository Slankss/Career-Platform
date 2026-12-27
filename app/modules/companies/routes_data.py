"""Şirketler veri uçları: içe/dışa aktarma, adres doğrulama, yinelenenler ve birleştirme."""

from __future__ import annotations

import re
from collections.abc import Mapping
from pathlib import Path

from flask import flash, redirect, render_template, request, url_for
from flask_login import current_user
from werkzeug.wrappers import Response

from app.core import files
from app.core.errors import DomainError
from app.core.tasks import start_task
from app.core.tenancy import to_id, to_ids
from app.core.timeutil import local_today
from app.modules.companies import bp, exporter, importer, merge, queries, service, tasks, verification
from app.modules.companies.forms import ApiKeyForm, ImportUploadForm
from app.modules.companies.routes import View, already_running, flash_domain_errors, form_ids
from app.web import form_error

_TOKEN_RE = re.compile(r"^[0-9a-f]{32}\.(xlsx|csv)$")
_EXPORT_TYPES = {
    "csv": "text/csv; charset=utf-8",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
}


# --- İçe aktarma -----------------------------------------------------------------------------------


def _import_path(token: str) -> Path:
    """Yüklenen dosyanın yolu. Dosyalar kullanıcının kendi klasöründe arandığı için başkasınınki 404 olur."""
    if not _TOKEN_RE.match(token):
        raise files.FileError("Dosya bulunamadı.", code="file_not_found", status_code=404)
    return files.resolve(current_user.id, tasks.IMPORT_AREA, token)


def _header_choice(source: Mapping[str, str]) -> bool | None:
    return {"1": True, "0": False}.get(source.get("header", ""))


@bp.route("/import", methods=["GET", "POST"])
def import_index() -> View:
    form = ImportUploadForm()
    if form.validate_on_submit():
        try:
            token = _store_upload(form)
        except DomainError as exc:
            form_error(form, exc, "file")
        else:
            return redirect(url_for("companies.import_map", token=token))
    if request.method == "GET" and service.active_task(current_user.id, tasks.IMPORT_KIND) is None:
        importer.purge_stale_uploads(current_user.id)
    status = 400 if form.is_submitted() else 200
    return render_template("companies/import_index.html", form=form, max_rows=importer.MAX_ROWS), status


def _store_upload(form: ImportUploadForm) -> str:
    """Dosyayı saklar ve okunabildiğini denetler; okunamayan dosya geride bırakılmaz."""
    stored = files.save_upload(current_user.id, tasks.IMPORT_AREA, form.file.data)
    try:
        importer.read_table(stored.path)
    except DomainError:
        files.delete(current_user.id, tasks.IMPORT_AREA, stored.stored_name)
        raise
    return stored.stored_name


@bp.get("/import/<string:token>")
def import_map(token: str) -> str:
    path = _import_path(token)
    table = importer.read_table(
        path, sheet=request.args.get("sheet"), has_header=_header_choice(request.args)
    )
    # Sayfa değiştiyse önceki sayfanın sütun seçimleri geçersizdir; yeni sayfa için yeniden tahmin edilir.
    same_sheet = request.args.get("mapped_sheet", table.sheet) == table.sheet
    mapping = importer.mapping_from_args(request.args if same_sheet else {}, table)
    plan, error = None, None
    try:
        plan = importer.build_plan(current_user.id, table, mapping)
    except DomainError as exc:
        error = exc.message
    return render_template(
        "companies/import_map.html",
        token=token,
        table=table,
        mapping=mapping,
        plan=plan,
        error=error,
        fields=importer.FIELDS,
    )


@bp.post("/import/<string:token>/start")
@flash_domain_errors
def import_start(token: str) -> View:
    path = _import_path(token)
    table = importer.read_table(
        path, sheet=request.form.get("sheet"), has_header=_header_choice(request.form)
    )
    mapping = importer.mapping_from_args(request.form, table)
    plan = importer.build_plan(current_user.id, table, mapping)
    if plan.is_empty:
        flash("Bu dosyada eklenecek yeni şirket ya da adres yok.", "info")
        return redirect(url_for("companies.import_map", token=token))
    running = already_running(tasks.IMPORT_KIND, "Bir içe aktarma zaten çalışıyor")
    if running is not None:
        return running
    run = start_task(
        current_user.id,
        tasks.IMPORT_KIND,
        "Şirket içe aktarma",
        tasks.import_companies,
        stored_name=token,
        mapping=mapping,
        sheet=table.sheet,
        has_header=table.has_header,
    )
    return redirect(url_for("system.task_detail", run_id=run.id))


@bp.post("/import/<string:token>/cancel")
def import_cancel(token: str) -> Response:
    _import_path(token)
    running = already_running(tasks.IMPORT_KIND, "Bir içe aktarma çalışırken dosya silinemez")
    if running is not None:
        return running
    files.delete(current_user.id, tasks.IMPORT_AREA, token)
    flash("İçe aktarma iptal edildi; yüklenen dosya silindi.", "info")
    return redirect(url_for("companies.import_index"))


# --- Dışa aktarma ----------------------------------------------------------------------------------


@bp.get("/export")
def export() -> Response:
    kind = request.args.get("format", "csv")
    if kind not in _EXPORT_TYPES:
        kind = "csv"
    params = queries.parse_params(request.args)
    rows = exporter.export_rows(current_user.id, params)
    data = exporter.to_xlsx(rows) if kind == "xlsx" else exporter.to_csv(rows)
    filename = f"sirketler-{local_today(current_user.timezone):%Y%m%d}.{kind}"
    return Response(
        data,
        mimetype=_EXPORT_TYPES[kind],
        headers={"Content-Disposition": f'attachment; filename="{filename}"', "Cache-Control": "no-store"},
    )


# --- Adres doğrulama -------------------------------------------------------------------------------


@bp.get("/verify")
def verify() -> str:
    user_id = current_user.id
    counts = service.verify_counts(user_id)
    return render_template(
        "companies/verify.html",
        form=ApiKeyForm(),
        has_key=verification.has_api_key(user_id),
        counts=counts,
        pending=len(verification.target_ids(user_id)),
        total=sum(counts.values()),
        max_batch=verification.MAX_BATCH,
    )


@bp.post("/verify/key")
def verify_key() -> Response:
    form = ApiKeyForm()
    if request.form.get("action") == "delete":
        verification.delete_api_key(current_user.id)
        flash("API anahtarı silindi.", "success")
    elif not form.validate_on_submit():
        flash(form.first_error() or "API anahtarı kaydedilemedi.", "danger")
    else:
        try:
            verification.set_api_key(current_user.id, form.api_key.data)
        except DomainError as exc:
            flash(exc.message, "danger")
        else:
            flash("API anahtarı kaydedildi.", "success")
    return redirect(url_for("companies.verify"))


@bp.post("/verify/start")
def verify_start() -> Response:
    user_id = current_user.id
    recheck = request.form.get("recheck") == "1"
    if not verification.has_api_key(user_id):
        flash("Önce doğrulama servisinin API anahtarını kaydedin.", "warning")
        return redirect(url_for("companies.verify"))
    if not verification.target_ids(user_id, recheck=recheck):
        flash("Denetlenecek adres yok.", "info")
        return redirect(url_for("companies.verify"))
    running = already_running(tasks.VERIFY_KIND, "Bir adres doğrulama işi zaten çalışıyor")
    if running is not None:
        return running
    run = start_task(user_id, tasks.VERIFY_KIND, "Adres doğrulama", tasks.verify_contacts, recheck=recheck)
    return redirect(url_for("system.task_detail", run_id=run.id))


@bp.post("/verify/delete-invalid")
def verify_delete_invalid() -> Response:
    count = service.delete_invalid_contacts(current_user.id)
    flash(f"{count} geçersiz adres silindi." if count else "Silinecek geçersiz adres yok.", "success")
    return redirect(url_for("companies.verify"))


# --- Yinelenenler ve birleştirme -------------------------------------------------------------------


@bp.get("/duplicates")
def duplicates() -> str:
    groups = merge.duplicate_groups(current_user.id)
    return render_template("companies/duplicates.html", groups=groups, max_groups=merge.MAX_GROUPS)


def _query_ids() -> list[int]:
    return to_ids(request.args.get("ids", "").split(","))[:50]


@bp.route("/merge", methods=["GET", "POST"], endpoint="merge")
@flash_domain_errors
def merge_view() -> View:
    user_id = current_user.id
    if request.method == "POST":
        target_id = to_id(request.form.get("target_id"))
        if target_id is None:
            raise DomainError("Korunacak şirketi seçin.", code="merge_no_target")
        result = merge.merge_companies(user_id, target_id, form_ids())
        flash(
            f"{result.merged} şirket “{result.company.name}” ile birleştirildi; "
            f"{result.contacts_moved} adres taşındı.",
            "success",
        )
        return redirect(url_for("companies.detail", id=result.company.id))
    companies = merge.merge_candidates(user_id, _query_ids())
    info = service.row_info(user_id, [company.id for company in companies])
    return render_template("companies/merge.html", companies=companies, info=info)

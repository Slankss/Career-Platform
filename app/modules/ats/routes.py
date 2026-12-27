"""ATS denetimi uçları: rapor listesi, yeni denetim, rapor, karşılaştırma ve rapordan uyarlanmış kopya."""

from __future__ import annotations

from typing import Any

from flask import abort, flash, redirect, render_template, request, url_for
from flask_login import current_user
from werkzeug.wrappers import Response as BaseResponse

from app.core.errors import DomainError
from app.core.pagination import paginate
from app.core.tasks import start_task
from app.core.tenancy import owned, to_id
from app.extensions import db
from app.integrations.llm import service as llm
from app.models.cv import AtsReport
from app.models.system import TaskRun
from app.modules.ats import bp, service, tasks
from app.modules.ats.forms import PASTE_CHOICE, CheckForm
from app.modules.cv import service as cv_service
from app.web import endpoint_exists


def _run(run_id: object) -> TaskRun | None:
    """Sayfada günlüğü gösterilecek görev; geçersiz ya da sığmayan kimlik sorguya girmez."""
    task_id = to_id(run_id)
    if task_id is None:
        return None
    return db.session.scalars(owned(TaskRun).where(TaskRun.id == task_id)).first()


def _rows(reports: list[AtsReport]) -> list[dict[str, Any]]:
    return [{"report": report, "view": service.view(report)} for report in reports]


def _source_url(report: AtsReport) -> str | None:
    """Raporun CV'sine bağlantı; CV silinmişse yok."""
    ref = service.source_ref(report)
    if ref is None:
        return None
    kind, source_id = ref
    endpoint = {
        service.KIND_RESUME: "cv.edit",
        service.KIND_VERSION: "cv.version_detail",
        service.KIND_UPLOAD: "cv.upload_detail",
    }[kind]
    return url_for(endpoint, id=source_id)


def _with_fixes(findings: list[dict[str, Any]], report: AtsReport) -> list[dict[str, Any]]:
    """Düzenleyicideki bir CV'nin bulgularına «Bölümü aç» düğmesi ekler."""
    if not report.resume_id or report.upload_id:
        return findings
    result = []
    for finding in findings:
        item = dict(finding)
        if item.get("section") and item.get("level") != "ok":
            item["fix"] = {
                "label": "Bölümü aç",
                "href": url_for("cv.edit", id=report.resume_id, section=item["section"]),
            }
        result.append(item)
    return result


def _coverage_groups(shown: dict[str, Any]) -> list[dict[str, Any]]:
    titles = {
        "must": "Zorunlu gereksinimler",
        "nice": "Tercih sebebi gereksinimler",
        "other": "Gereksinimler" if not shown["zones_detected"] else "Önceliği belirtilmemiş gereksinimler",
    }
    statements = {entry["priority"]: entry["text"] for entry in shown["statements"]}
    groups = []
    for priority in ("must", "nice", "other"):
        items = [item for item in shown["items"] if item.get("priority") == priority]
        if not items:
            continue
        rows = []
        for item in items:
            name = str(item.get("name", ""))
            if item.get("source") == "keyword":
                name += " (anahtar sözcük)"
            rows.append({"kind": item.get("status"), "text": name, "detail": item.get("evidence") or ""})
        groups.append({"title": titles[priority], "statement": statements.get(priority, ""), "rows": rows})
    return groups


@bp.get("/")
def index() -> str:
    q = request.args.get("q", "").strip()
    page = paginate(service.list_query(current_user.id, q), default_per_page=25)
    return render_template(
        "ats/index.html",
        page=page,
        q=q,
        rows=_rows(page.items),
        recent=_rows(service.recent(current_user.id)) if page.total > 1 else [],
    )


@bp.route("/new", methods=["GET", "POST"])
def new() -> BaseResponse | tuple[str, int] | str:
    form = CheckForm()
    form.source.choices = service.source_choices(current_user.id)
    form.job_choice.choices = [PASTE_CHOICE, *service.job_choices(current_user.id)]
    if request.method == "GET":
        requested = next(
            (
                f"{kind}:{request.args.get(arg, type=int)}"
                for kind, arg in (
                    (service.KIND_RESUME, "resume_id"),
                    (service.KIND_VERSION, "version_id"),
                    (service.KIND_UPLOAD, "upload_id"),
                )
                if request.args.get(arg, type=int)
            ),
            None,
        )
        if requested:
            # Adres çubuğundan gelen kimlik başkasına aitse 404; henüz okunmamış dosya seçilmez.
            kind, source_id = requested.split(":")
            try:
                service.resolve_source(current_user.id, kind, int(source_id))
            except DomainError as exc:
                flash(exc.message, "warning")
                requested = None
        form.source.data = requested or service.default_source(current_user.id)
        form.job_id.data = str(request.args.get("job_id", type=int) or "")
    elif not cv_service.id_in_range(request.form.get("source", "").partition(":")[2]):
        # Seçim listesi "geçersiz seçim" (400) demeden önce: var olamayacak kimlik her yerde 404'tür.
        abort(404)
    job_id = int(form.job_id.data) if str(form.job_id.data or "").isdigit() else None
    job = service.get_job(current_user.id, job_id) if job_id else None

    status = 200
    if form.validate_on_submit():
        parsed = service.parse_source(form.source.data)
        chosen = str(form.job_choice.data or "")
        target_job = job_id or (int(chosen) if chosen.isdigit() else None)
        try:
            if parsed is None:
                raise DomainError("Denetlenecek CV'yi seçin.")
            report = service.run_check(
                current_user.id,
                kind=parsed[0],
                source_id=parsed[1],
                job_id=target_job,
                job_text=form.job_text.data or "",
            )
        except DomainError as exc:
            flash(exc.message, "danger")
            status = 400
        else:
            return redirect(url_for("ats.detail", id=report.id))
    elif request.method == "POST":
        status = 400
    return (
        render_template("ats/new.html", form=form, job=job, has_sources=bool(form.source.choices)),
        status,
    )


@bp.get("/<int:id>")
def detail(id: int) -> str:
    report = service.get_report(current_user.id, id)
    shown = service.view(report)
    job = service.job_of(current_user.id, report)
    return render_template(
        "ats/detail.html",
        report=report,
        view=shown,
        lint=_with_fixes(shown["lint"], report),
        content=_with_fixes(shown["content"], report),
        groups=_coverage_groups(shown),
        history=_rows(service.history(current_user.id, report)),
        applications=service.applications_for(current_user.id, report.job_id),
        job=job,
        job_url=url_for("jobs.detail", id=job.id)
        if job is not None and endpoint_exists("jobs.detail")
        else None,
        source_url=_source_url(report),
        can_tailor=bool(report.resume_id) and not report.upload_id,
        llm_enabled=llm.is_enabled(current_user.id),
        run=_run(request.args.get("run", type=int)),
        disclaimer=service.DISCLAIMER,
    )


@bp.get("/compare")
def compare() -> BaseResponse | str:
    first, second = request.args.get("a", type=int), request.args.get("b", type=int)
    if not first or not second:
        flash("Karşılaştırmak için iki rapor seçin.", "warning")
        return redirect(url_for("ats.index"))
    try:
        comparison = service.compare_reports(current_user.id, first, second)
    except DomainError as exc:
        flash(exc.message, "warning")
        return redirect(url_for("ats.index"))
    return render_template(
        "ats/compare.html",
        comparison=comparison,
        before=service.view(comparison.before),
        after=service.view(comparison.after),
    )


@bp.post("/<int:id>/rerun")
def rerun(id: int) -> BaseResponse:
    report = service.get_report(current_user.id, id)
    try:
        fresh = service.rerun(current_user.id, report.id)
    except DomainError as exc:
        flash(exc.message, "danger")
        return redirect(url_for("ats.detail", id=report.id))
    flash(
        "CV'nin güncel haliyle yeni rapor oluşturuldu. Aşağıda önceki raporla farkı görüyorsunuz.", "success"
    )
    return redirect(url_for("ats.compare", a=report.id, b=fresh.id))


@bp.post("/<int:id>/tailor")
def tailor(id: int) -> BaseResponse:
    report = service.get_report(current_user.id, id)
    try:
        resume = service.tailor_from_report(current_user.id, report.id)
    except DomainError as exc:
        flash(exc.message, "danger")
        return redirect(url_for("ats.detail", id=report.id))
    flash(
        f"«{resume.name}» oluşturuldu. Temel CV'niz değişmedi; bu kopyayı ilana göre düzenleyin.", "success"
    )
    return redirect(url_for("cv.edit", id=resume.id))


@bp.post("/<int:id>/analyze")
def analyze(id: int) -> BaseResponse:
    report = service.get_report(current_user.id, id)
    if not llm.is_enabled(current_user.id):
        flash("Yapay zekâ desteği kapalı. Ayarlar bölümünden açabilirsiniz.", "warning")
        return redirect(url_for("ats.detail", id=report.id))
    run = start_task(
        current_user.id,
        "ats.analyze",
        "ATS raporu için yapay zekâ yorumu",
        tasks.analyze_report,
        report_id=report.id,
    )
    return redirect(url_for("ats.detail", id=report.id, run=run.id))


@bp.post("/<int:id>/delete")
def delete(id: int) -> BaseResponse:
    service.delete_report(current_user.id, id)
    flash("Rapor silindi.", "success")
    return redirect(url_for("ats.index"))

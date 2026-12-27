"""Başvurular uçları: pano, liste, kayıt formu, ayrıntı, mülakatlar, arşiv, analiz ve kurallar."""

from __future__ import annotations

import io
from datetime import date, datetime, time
from typing import Any

from flask import flash, jsonify, redirect, render_template, request, send_file, url_for
from flask_login import current_user
from werkzeug.wrappers import Response

from app.core import files
from app.core.enums import APPLICATION_PIPELINE, ApplicationChannel, ApplicationStage, status_meta
from app.core.errors import DomainError
from app.core.pagination import paginate
from app.core.tenancy import get_owned_or_404, get_visible_or_404, to_id
from app.core.text import normalize_ws
from app.core.timeutil import from_user_tz, local_today, parse_day, to_user_tz, utcnow
from app.models.application import Application
from app.models.company import Company
from app.models.job import JobPosting
from app.modules.applications import analytics, bp, exports, links, listing, service, timeline
from app.modules.applications.forms import (
    ApplicationForm,
    InterviewForm,
    NoteForm,
    QuickAddForm,
    RulesForm,
    SaveFilterForm,
)
from app.modules.reminders import service as reminders_service
from app.web import flashes_domain_errors, form_error, safe_next_url, wants_json

_NEXT_ACTION_TIME = time(9, 0)
#: Servisin kural hatası kodu -> iletinin altında gösterileceği form alanı (yoksa formun genel hatası).
_ERROR_FIELDS: dict[str, str] = {
    "url": "source_url",
    "title_empty": "title",
    "company_name_empty": "company_name",
}


# --- Yardımcılar ----------------------------------------------------------------------------------


def _tz() -> str:
    return current_user.timezone


def _day_to_utc(day: date | None) -> datetime | None:
    """Formdaki takvim gününü kullanıcının o günkü sabahına (UTC) çevirir."""
    if day is None:
        return None
    return from_user_tz(datetime.combine(day, _NEXT_ACTION_TIME), _tz())


def _local_day(moment: datetime | None) -> date | None:
    return to_user_tz(moment, _tz()).date() if moment is not None else None


def _filters() -> listing.Filters:
    return listing.parse_filters(request.args.get("q"), request.args)


def _filter_args() -> dict[str, str]:
    """Adres çubuğundaki süzgeç parametreleri (bağlantılarda ve kayıtlı süzgeçte aynen taşınır)."""
    return {key: request.args[key] for key in listing.FILTER_PARAMS if request.args.get(key)}


def _back(application_id: int | None = None) -> Response:
    default = (
        url_for("applications.detail", id=application_id)
        if application_id is not None
        else url_for("applications.index")
    )
    return redirect(safe_next_url(request.form.get("next"), default))


def _document_choices(form: ApplicationForm, application: Application | None = None) -> None:
    versions, letters = service.document_choices(current_user.id, application)
    form.resume_version_id.choices = [("", "Seçilmedi")] + [
        (str(v.id), f"{v.resume.name} · {v.label or f'sürüm {v.id}'}") for v in versions
    ]
    form.cover_letter_id.choices = [("", "Seçilmedi")] + [(str(c.id), c.title) for c in letters]


def _company_fields(name: str | None) -> dict[str, Any]:
    """Şirket adını kayıtlı şirkete bağlar; şirket bulunamaz ve oluşturulamazsa ad düz metin saklanır."""
    company = service.resolve_company(current_user.id, name)
    if company is not None:
        return {"company_id": company.id, "company_name": company.name}
    return {"company_id": None, "company_name": name or ""}


def _company_change(application: Application, name: str | None) -> dict[str, Any]:
    """Düzenlemede şirket adı değişmediyse bağ olduğu gibi kalır.

    Aksi halde silinmiş bir şirketin adı formda durduğu için kayıt her kaydedişte yeniden oluşturulurdu.
    """
    if normalize_ws(name) == application.company_label:
        return {}
    return _company_fields(name)


def _form_fields(form: ApplicationForm) -> dict[str, Any]:
    fields: dict[str, Any] = {
        "source_url": form.source_url.data,
        "location": form.location.data,
        "salary_note": form.salary_note.data,
        "referrer": form.referrer.data,
        "next_action": form.next_action.data,
        "next_action_at": _day_to_utc(form.next_action_on.data),
        "resume_version_id": form.resume_version_id.data,
        "cover_letter_id": form.cover_letter_id.data,
        "notes": form.notes.data or "",
    }
    if form.applied_on.data is not None:
        fields["applied_at"] = _day_to_utc(form.applied_on.data)
    return fields


def _move_targets(application: Application) -> list[tuple[str, str]]:
    return [
        (stage.value, status_meta("application_stage", stage).label)
        for stage in service.allowed_targets(application.stage)
    ]


def _pipeline_outcome(application: Application) -> tuple[str, str | None]:
    """`ui.pipeline` için (gösterilecek aşama, sonuç): yan durumlar son ulaşılan ana hat adımına işlenir."""
    stage = application.stage
    if stage in APPLICATION_PIPELINE:
        return stage.value, None
    reached = ApplicationStage.APPLIED if application.applied_at else ApplicationStage.SAVED
    for event in service.timeline_events(current_user.id, application.id):
        old = (event.data or {}).get("old")
        if event.kind == service.EventKind.STAGE_CHANGED and old in {s.value for s in APPLICATION_PIPELINE}:
            reached = ApplicationStage(old)
            break
    outcome = "stalled" if stage == ApplicationStage.NO_RESPONSE else "failed"
    return reached.value, outcome


# --- Pano ve liste --------------------------------------------------------------------------------


@bp.get("/")
def index() -> str:
    filters = _filters()
    columns = listing.board(current_user.id, filters, _tz())
    selected = request.args.get("column", "")
    return render_template(
        "applications/index.html",
        columns=columns,
        total=sum(column.total for column in columns),
        selected=selected if selected in set(ApplicationStage) else "",
        q=request.args.get("q", ""),
        filters=filters,
        finished_count=service.count_finished_on_board(current_user.id),
        quick_form=QuickAddForm(),
        company_names=service.company_names(current_user.id),
        targets=service.allowed_targets,
        board_url=request.full_path.rstrip("?"),
        now=utcnow(),
    )


@bp.get("/list")
def list_view() -> str:
    filters = _filters()
    page = paginate(listing.list_query(current_user.id, filters, _tz()), default_per_page=25)
    args = _filter_args()
    return render_template(
        "applications/list.html",
        page=page,
        filters=filters,
        args=args,
        q=request.args.get("q", ""),
        saved_filters=listing.saved_filters(current_user.id),
        company_names=service.company_names(current_user.id),
        save_form=SaveFilterForm(query=listing.clean_filter_query(request.query_string.decode())),
        pipeline=APPLICATION_PIPELINE,
        now=utcnow(),
    )


@bp.get("/export.csv")
def export_csv() -> Response:
    data = listing.export_csv(current_user.id, _filters(), _tz())
    name = f"basvurular-{local_today(_tz()).isoformat()}.csv"
    return send_file(io.BytesIO(data), mimetype="text/csv", as_attachment=True, download_name=name)


@bp.post("/filters")
@flashes_domain_errors("applications.list_view")
def filter_save() -> Response:
    form = SaveFilterForm()
    if form.validate_on_submit():
        listing.save_filter(current_user.id, form.name.data, form.query.data or "")
        flash("Süzgeç kaydedildi.", "success")
    else:
        flash(form.first_error() or "Süzgeç kaydedilemedi.", "danger")
    target = url_for("applications.list_view")
    query = listing.clean_filter_query(form.query.data)
    return redirect(f"{target}?{query}" if query else target)


@bp.post("/filters/<int:index>/delete")
def filter_delete(index: int) -> Response:
    listing.delete_filter(current_user.id, index)
    flash("Kayıtlı süzgeç silindi.", "success")
    return redirect(url_for("applications.list_view"))


# --- Oluşturma ve düzenleme -----------------------------------------------------------------------


def _prefill_new(form: ApplicationForm) -> None:
    """`?job_id=&company_id=` ile gelen kayıtlardan formu doldurur (başkasının kaydı 404)."""
    job_id = request.args.get("job_id", type=int)
    company_id = request.args.get("company_id", type=int)
    if job_id:
        job = get_visible_or_404(JobPosting, job_id)
        form.job_id.data = str(job.id)
        form.title.data = job.title
        form.company_name.data = job.company_name
        form.source_url.data = job.apply_url or job.url
        form.location.data = job.location_raw
        form.channel.data = ApplicationChannel.JOB_POSTING.value
    if company_id:
        form.company_name.data = get_owned_or_404(Company, company_id).name


def _render_form(form: ApplicationForm, application: Application | None) -> str:
    return render_template(
        "applications/form.html",
        form=form,
        application=application,
        company_names=service.company_names(current_user.id),
    )


@bp.route("/new", methods=["GET", "POST"])
def new() -> Response | tuple[str, int] | str:
    form = ApplicationForm()
    _document_choices(form)
    if request.method == "GET":
        _prefill_new(form)
    status = 400 if form.is_submitted() else 200
    if form.validate_on_submit():
        try:
            application = service.create_application(
                current_user.id,
                title=form.title.data,
                job_id=to_id(form.job_id.data),
                channel=form.channel.data,
                stage=form.stage.data,
                **{**_form_fields(form), **_company_fields(form.company_name.data)},
            )
        except DomainError as error:
            # Yazılanlar kaybolmasın: hata ilgili alanın altında gösterilir, form yeniden çizilir.
            status = form_error(form, error, _ERROR_FIELDS.get(error.code))
        else:
            flash("Başvuru eklendi.", "success")
            return redirect(url_for("applications.detail", id=application.id))
    return _render_form(form, None), status


@bp.post("/quick-add")
@flashes_domain_errors("applications.index")
def quick_add() -> Response:
    form = QuickAddForm()
    if not form.validate_on_submit():
        flash(form.first_error() or "Başvuru eklenemedi.", "danger")
        return redirect(url_for("applications.index"))
    application = service.create_application(
        current_user.id, title=form.title.data, **_company_fields(form.company_name.data)
    )
    flash(f"«{application.title}» kaydedildi.", "success")
    return redirect(url_for("applications.index"))


@bp.route("/<int:id>/edit", methods=["GET", "POST"])
def edit(id: int) -> Response | tuple[str, int] | str:
    application = service.get_application(current_user.id, id)
    form = ApplicationForm(obj=application)
    _document_choices(form, application)
    if request.method == "GET":
        form.company_name.data = application.company_label
        form.channel.data = application.channel.value
        form.applied_on.data = _local_day(application.applied_at)
        form.next_action_on.data = _local_day(application.next_action_at)
    status = 400 if form.is_submitted() else 200
    if form.validate_on_submit():
        fields = _form_fields(form)
        # Formda yalnız gün görünür: gün değişmediyse kayıtlı an (saatiyle) korunur, sabaha çekilmez.
        if form.applied_on.data is None or form.applied_on.data == _local_day(application.applied_at):
            fields.pop("applied_at", None)
        if form.next_action_on.data == _local_day(application.next_action_at):
            fields.pop("next_action_at", None)
        try:
            service.update_application(
                current_user.id,
                application.id,
                title=form.title.data,
                channel=form.channel.data,
                **{**fields, **_company_change(application, form.company_name.data)},
            )
        except DomainError as error:
            status = form_error(form, error, _ERROR_FIELDS.get(error.code))
        else:
            flash("Başvuru güncellendi.", "success")
            return redirect(url_for("applications.detail", id=id))
    return _render_form(form, application), status


# --- Ayrıntı ve eylemler --------------------------------------------------------------------------


@bp.get("/<int:id>")
def detail(id: int) -> str:
    application = service.get_application(current_user.id, id)
    events = service.timeline_events(current_user.id, application.id)
    version, letter = service.linked_documents(current_user.id, application)
    job = service.visible_job(current_user.id, application)
    pipeline_stage, outcome = _pipeline_outcome(application)
    interviews = service.application_interviews(current_user.id, application.id)
    day_urls = links.interview_day_urls(interviews)
    return render_template(
        "applications/detail.html",
        application=application,
        job=job,
        events=timeline.present(events, _tz(), day_urls),
        interviews=interviews,
        day_urls=day_urls,
        reminders=reminders_service.for_application(current_user.id, application.id),
        snapshots=service.application_snapshots(current_user.id, application.id),
        delete_counts=service.delete_counts(current_user.id, application.id),
        resume_version=version,
        cover_letter=letter,
        links=links.detail_links(
            application, version, letter, service.tailor_resume_id(current_user.id, version), job=job
        ),
        pipeline=APPLICATION_PIPELINE,
        pipeline_stage=pipeline_stage,
        pipeline_outcome=outcome,
        move_targets=_move_targets(application),
        note_form=NoteForm(),
        suggest_no_response=service.has_pending_no_response_suggestion(current_user.id, application),
        now=utcnow(),
    )


@bp.get("/<int:id>/card")
def card(id: int) -> str:
    """Pano kartı parçası: sürükleyip bırakmadan sonra kartın menüsü yeni aşamaya göre yenilenir.

    `?board=` panonun o anki (süzgeçli) adresidir; menüdeki eylemler kullanıcıyı aynı süzgeçli panoya
    döndürür. Yalnız yerel yol kabul edilir.
    """
    application = service.get_application(current_user.id, id)
    return render_template(
        "applications/_card.html",
        application=application,
        targets=service.allowed_targets,
        now=utcnow(),
        board_url=safe_next_url(request.args.get("board"), url_for("applications.index")),
    )


@bp.post("/<int:id>/move")
@flashes_domain_errors("applications.index")
def move(id: int) -> Response:
    payload = request.get_json(silent=True) if request.is_json else request.form
    payload = payload or {}
    application = service.change_stage(
        current_user.id, id, str(payload.get("stage") or ""), note=str(payload.get("note") or "") or None
    )
    label = status_meta("application_stage", application.stage).label
    if wants_json():
        return jsonify(
            {
                "ok": True,
                "stage": application.stage.value,
                "label": label,
                "counts": service.stage_counts(current_user.id),
            }
        )
    flash(f"Aşama «{label}» olarak güncellendi.", "success")
    return _back(application.id)


@bp.post("/<int:id>/note")
def note(id: int) -> Response:
    form = NoteForm()
    if form.validate_on_submit():
        service.add_note(current_user.id, id, form.text.data)
        flash("Not eklendi.", "success")
    else:
        service.get_application(current_user.id, id)
        flash(form.first_error() or "Not eklenemedi.", "danger")
    return redirect(url_for("applications.detail", id=id) + "#zaman-cizelgesi")


@bp.post("/<int:id>/archive")
def archive_one(id: int) -> Response:
    service.archive_application(current_user.id, id)
    flash("Başvuru arşive taşındı.", "success")
    return _back(id)


@bp.post("/<int:id>/unarchive")
def unarchive(id: int) -> Response:
    service.unarchive_application(current_user.id, id)
    flash("Başvuru arşivden çıkarıldı.", "success")
    return _back(id)


@bp.post("/archive-finished")
def archive_finished() -> Response:
    count = service.archive_finished(current_user.id)
    flash(f"{count} sonuçlanmış başvuru arşive taşındı." if count else "Arşivlenecek başvuru yok.", "success")
    return redirect(url_for("applications.index"))


@bp.post("/<int:id>/delete")
def delete(id: int) -> Response:
    service.delete_application(current_user.id, id)
    flash("Başvuru silindi.", "success")
    return redirect(url_for("applications.index"))


@bp.post("/<int:id>/snapshot")
def snapshot_create(id: int) -> Response:
    snapshot = service.create_snapshot(current_user.id, id)
    flash("Başvurunun şu anki hali arşivlendi.", "success")
    return redirect(url_for("applications.snapshot_detail", snapshot_id=snapshot.id))


@bp.get("/<int:id>/export.zip")
def export_bundle(id: int) -> Response:
    name, data = exports.build_bundle(current_user.id, id, _tz())
    return send_file(io.BytesIO(data), mimetype="application/zip", as_attachment=True, download_name=name)


# --- Mülakatlar -----------------------------------------------------------------------------------


def _interview_values(form: InterviewForm) -> dict[str, Any]:
    return {
        "scheduled_at": from_user_tz(form.scheduled_at.data, _tz()),
        "duration_minutes": form.duration_minutes.data,
        "kind": form.kind.data,
        "location": form.location.data or "",
        "notes": form.notes.data or "",
        "outcome": form.outcome.data,
    }


@bp.route("/<int:id>/interviews/new", methods=["GET", "POST"])
def interview_new(id: int) -> Response | tuple[str, int] | str:
    application = service.get_application(current_user.id, id)
    form = InterviewForm()
    can_move = ApplicationStage.INTERVIEW in service.allowed_targets(application.stage)
    if form.validate_on_submit():
        interview = service.schedule_interview(current_user.id, application.id, **_interview_values(form))
        if can_move and form.move_stage.data:
            service.change_stage(current_user.id, application.id, ApplicationStage.INTERVIEW)
        upcoming = interview.scheduled_at > utcnow()
        flash("Mülakat eklendi; hatırlatması da kuruldu." if upcoming else "Mülakat eklendi.", "success")
        return redirect(url_for("applications.detail", id=application.id) + "#mulakatlar")
    status = 400 if form.is_submitted() else 200
    return render_template(
        "applications/interview_form.html",
        form=form,
        application=application,
        interview=None,
        can_move=can_move,
    ), status


@bp.route("/interviews/<int:interview_id>/edit", methods=["GET", "POST"])
def interview_edit(interview_id: int) -> Response | tuple[str, int] | str:
    interview = service.get_interview(current_user.id, interview_id)
    form = InterviewForm(obj=interview)
    if request.method == "GET":
        form.scheduled_at.data = reminders_service.local_naive(interview.scheduled_at, _tz())
        form.kind.data = interview.kind.value
        form.outcome.data = interview.outcome.value
    if form.validate_on_submit():
        service.update_interview(current_user.id, interview.id, **_interview_values(form))
        flash("Mülakat güncellendi.", "success")
        return redirect(url_for("applications.detail", id=interview.application_id) + "#mulakatlar")
    status = 400 if form.is_submitted() else 200
    return render_template(
        "applications/interview_form.html",
        form=form,
        application=interview.application,
        interview=interview,
        can_move=False,
    ), status


@bp.post("/interviews/<int:interview_id>/delete")
def interview_delete(interview_id: int) -> Response:
    application_id = service.delete_interview(current_user.id, interview_id)
    flash("Mülakat silindi.", "success")
    return redirect(url_for("applications.detail", id=application_id) + "#mulakatlar")


# --- Başvuru arşivi -------------------------------------------------------------------------------


@bp.get("/archive")
def archive() -> str:
    q = request.args.get("q", "").strip()
    page = paginate(service.snapshots_query(current_user.id, q), default_per_page=25)
    return render_template("applications/archive.html", page=page, q=q)


@bp.get("/archive/<int:snapshot_id>")
def snapshot_detail(snapshot_id: int) -> str:
    snapshot = service.get_snapshot(current_user.id, snapshot_id)
    return render_template(
        "applications/snapshot.html",
        snapshot=snapshot,
        resume_text=service.resume_text(dict(snapshot.resume_data or {})) if snapshot.resume_data else "",
    )


@bp.get("/archive/<int:snapshot_id>/cv.pdf")
def snapshot_pdf(snapshot_id: int) -> Response:
    snapshot = service.get_snapshot(current_user.id, snapshot_id)
    if not snapshot.resume_pdf:
        raise files.FileError("Bu arşiv kaydında CV dosyası yok.", code="file_not_found", status_code=404)
    path = files.resolve(current_user.id, "snapshots", snapshot.resume_pdf)
    return send_file(path, mimetype="application/pdf", as_attachment=True, download_name="cv.pdf")


# --- Analiz ve kurallar ---------------------------------------------------------------------------


def _parse_day(name: str, default: date) -> date:
    return parse_day(request.args.get(name)) or default


@bp.get("/analytics", endpoint="analytics")
def analytics_view() -> str:
    default_from, default_to = analytics.default_range(_tz())
    date_from, date_to = _parse_day("date_from", default_from), _parse_day("date_to", default_to)
    raw_channel = request.args.get("channel", "")
    channel = ApplicationChannel(raw_channel) if raw_channel in set(ApplicationChannel) else None
    report = analytics.build_report(current_user.id, date_from, date_to, channel, _tz())
    return render_template(
        "applications/analytics.html", report=report, channel=raw_channel if channel else ""
    )


@bp.route("/settings", methods=["GET", "POST"])
def settings() -> Response | tuple[str, int] | str:
    rules = service.get_rules(current_user.id)
    form = RulesForm(obj=rules)
    if form.validate_on_submit():
        service.set_rules(
            current_user.id,
            service.Rules(
                follow_up_enabled=form.follow_up_enabled.data,
                follow_up_days=form.follow_up_days.data,
                no_response_days=form.no_response_days.data,
                no_response_auto=form.no_response_auto.data,
                reply_moves_to_screening=form.reply_moves_to_screening.data,
            ),
        )
        flash("Kurallar kaydedildi.", "success")
        return redirect(url_for("applications.settings"))
    status = 400 if form.is_submitted() else 200
    return render_template("applications/settings.html", form=form), status

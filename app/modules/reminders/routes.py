"""Hatırlatmalar uçları."""

from __future__ import annotations

from datetime import timedelta

from flask import Response, abort, flash, redirect, render_template, request, url_for
from flask_login import current_user
from werkzeug.wrappers import Response as BaseResponse

from app.core.enums import ReminderKind
from app.core.pagination import paginate
from app.core.tenancy import get_owned_or_404, to_id
from app.core.timeutil import format_dt, from_user_tz, utcnow
from app.models.application import Application
from app.models.company import Company
from app.models.reminder import Reminder
from app.modules.applications import service as applications_service
from app.modules.reminders import bp, service
from app.modules.reminders.forms import ReminderForm
from app.web import flashes_domain_errors, public, safe_next_url

BUCKET_LABELS: dict[str, str] = {
    service.Bucket.OVERDUE: "Gecikmiş",
    service.Bucket.TODAY: "Bugün",
    service.Bucket.WEEK: "Bu hafta",
    service.Bucket.LATER: "Sonra",
    service.Bucket.DONE: "Tamamlandı",
}
SNOOZE_LABELS: tuple[tuple[str, str], ...] = (
    ("tomorrow", "Yarın"),
    ("3d", "3 gün sonra"),
    ("1w", "1 hafta sonra"),
)


def _back(default_endpoint: str = "reminders.index") -> BaseResponse:
    return redirect(safe_next_url(request.form.get("next"), url_for(default_endpoint)))


def _query_id(name: str) -> int | None:
    return to_id(request.args.get(name))


def _application_choices(form: ReminderForm, keep_id: int | None) -> None:
    choices = [("", "Başvuru seçilmedi")]
    for application in service.application_choices(current_user.id, keep_id):
        label = application.title
        if application.company_label:
            label = f"{label} · {application.company_label}"
        choices.append((str(application.id), label))
    form.application_id.choices = choices


def _company_id(form: ReminderForm) -> tuple[int | None, bool]:
    """Formdaki şirket adını kayıtlı şirkete çevirir; ad yazılmış ama şirket yoksa alana hata ekler."""
    if not form.company_name.data:
        return None, True
    company = service.find_company(current_user.id, form.company_name.data)
    if company is None:
        form.company_name.errors = [*form.company_name.errors, "Bu adla kayıtlı bir şirket yok."]
        return None, False
    return company.id, True


def _render_form(form: ReminderForm, reminder: Reminder | None) -> str:
    return render_template(
        "reminders/form.html",
        form=form,
        reminder=reminder,
        company_names=applications_service.company_names(current_user.id),
    )


@bp.get("/")
def index() -> str:
    q = request.args.get("q", "").strip()
    kind = request.args.get("kind", "")
    page = paginate(service.open_query(current_user.id, q, kind), default_per_page=50)
    groups = service.group(page.items, current_user.timezone)
    show_done = not q and not kind and page.page == 1
    return render_template(
        "reminders/index.html",
        page=page,
        groups=groups,
        recent_done=service.recent_done(current_user.id) if show_done else [],
        q=q,
        kind=kind if kind in set(ReminderKind) else "",
        bucket_labels=BUCKET_LABELS,
        snooze_labels=SNOOZE_LABELS,
        now=utcnow(),
    )


@bp.get("/done")
def done() -> str:
    q = request.args.get("q", "").strip()
    page = paginate(service.done_query(current_user.id, q), default_per_page=25)
    return render_template("reminders/done.html", page=page, q=q)


@bp.route("/new", methods=["GET", "POST"])
def new() -> BaseResponse | tuple[str, int] | str:
    form = ReminderForm()
    application_id, company_id = _query_id("application_id"), _query_id("company_id")
    if request.method == "GET":
        _prefill_new(form, application_id, company_id)
    _application_choices(form, form.application_id.data)
    if form.validate_on_submit():
        resolved_company, ok = _company_id(form)
        if ok:
            service.create_reminder(
                current_user.id,
                title=form.title.data,
                due_at=from_user_tz(form.due_at.data, current_user.timezone),
                note=form.note.data or "",
                application_id=form.application_id.data,
                company_id=resolved_company,
            )
            flash("Hatırlatma eklendi.", "success")
            return redirect(safe_next_url(request.args.get("next"), url_for("reminders.index")))
    status = 400 if form.is_submitted() else 200
    return _render_form(form, None), status


def _prefill_new(form: ReminderForm, application_id: int | None, company_id: int | None) -> None:
    """`?application_id=&company_id=` ile gelen bağlantıları forma yazar (başkasının kaydı 404)."""
    form.due_at.data = service.local_naive(utcnow() + timedelta(days=1), current_user.timezone).replace(
        hour=9, minute=0
    )
    if application_id is not None:
        application = get_owned_or_404(Application, application_id)
        form.application_id.data = application.id
        form.company_name.data = application.company.name if application.company else ""
    if company_id is not None:
        form.company_name.data = get_owned_or_404(Company, company_id).name


@bp.route("/<int:reminder_id>/edit", methods=["GET", "POST"])
def edit(reminder_id: int) -> BaseResponse | tuple[str, int] | str:
    reminder = get_owned_or_404(Reminder, reminder_id)
    form = ReminderForm(obj=reminder)
    if request.method == "GET":
        form.due_at.data = service.local_naive(reminder.due_at, current_user.timezone)
        form.company_name.data = reminder.company.name if reminder.company else ""
    _application_choices(form, reminder.application_id)
    if form.validate_on_submit():
        resolved_company, ok = _company_id(form)
        if ok:
            service.update_reminder(
                current_user.id,
                reminder.id,
                title=form.title.data,
                due_at=from_user_tz(form.due_at.data, current_user.timezone),
                note=form.note.data or "",
                application_id=form.application_id.data,
                company_id=resolved_company,
            )
            flash("Hatırlatma güncellendi.", "success")
            return redirect(url_for("reminders.index"))
    status = 400 if form.is_submitted() else 200
    return _render_form(form, reminder), status


@bp.post("/<int:reminder_id>/complete")
def complete(reminder_id: int) -> BaseResponse:
    service.complete(current_user.id, reminder_id)
    flash("Hatırlatma tamamlandı.", "success")
    return _back()


@bp.post("/<int:reminder_id>/reopen")
def reopen(reminder_id: int) -> BaseResponse:
    service.reopen(current_user.id, reminder_id)
    flash("Hatırlatma yeniden açıldı.", "info")
    return _back()


@bp.post("/<int:reminder_id>/snooze")
@flashes_domain_errors("reminders.index")
def snooze(reminder_id: int) -> BaseResponse:
    reminder = service.snooze(
        current_user.id, reminder_id, request.form.get("preset", ""), current_user.timezone
    )
    flash(f"Hatırlatma ertelendi: {format_dt(reminder.due_at, current_user.timezone)}.", "success")
    return _back()


@bp.post("/<int:reminder_id>/delete")
def delete(reminder_id: int) -> BaseResponse:
    service.delete_reminder(current_user.id, reminder_id)
    flash("Hatırlatma silindi.", "success")
    return _back()


@bp.get("/calendar")
def calendar() -> str:
    feed_url = url_for("reminders.feed", token=current_user.ics_token, _external=True)
    return render_template("reminders/calendar.html", feed_url=feed_url)


@bp.post("/calendar/regenerate")
def calendar_regenerate() -> BaseResponse:
    service.regenerate_token(current_user.id)
    flash("Takvim bağlantısı yenilendi. Eski bağlantı artık çalışmaz.", "success")
    return redirect(url_for("reminders.calendar"))


@bp.get("/feed/<token>.ics")
@public
def feed(token: str) -> Response:
    """Takvim uygulamalarının oturumsuz okuduğu besleme; tek yetki tahmin edilemeyen belirteçtir."""
    user = service.user_for_token(token)
    if user is None:
        abort(404)
    response = Response(service.build_calendar(user, request.host), mimetype="text/calendar")
    response.headers["Content-Disposition"] = 'inline; filename="hatirlatmalar.ics"'
    response.headers["Cache-Control"] = "private, max-age=300"
    response.headers["X-Robots-Tag"] = "noindex"
    return response

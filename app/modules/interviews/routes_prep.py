"""Mülakat uçları: STAR hikâyeleri, şirket araştırması ve görüşme günü."""

from __future__ import annotations

from typing import Any

from flask import flash, redirect, render_template, request, url_for
from flask_login import current_user
from werkzeug.wrappers import Response

from app.core.errors import DomainError
from app.core.pagination import paginate
from app.core.tasks import start_task
from app.core.timeutil import parse_iso
from app.integrations.llm import service as llm
from app.models.interview import StarStory
from app.modules.interviews import bp, bridge, checklist, day, research, service, stories, tasks
from app.modules.interviews.forms import DebriefForm, StoryForm
from app.modules.interviews.routes import back, context_links, query_id, task_run
from app.web import flashes_domain_errors, form_error

# --- STAR hikâyeleri -------------------------------------------------------------------------------


def _story_values(form: StoryForm) -> dict[str, Any]:
    return {
        "title": form.title.data,
        "tags": form.tags.data,
        "situation": form.situation.data,
        "task": form.task.data,
        "action": form.action.data,
        "result": form.result.data,
    }


def _render_story_form(form: StoryForm, story: StarStory | None) -> str:
    return render_template(
        "interviews/story_form.html",
        form=form,
        story=story,
        parts=stories.PARTS,
        suggested_tags=stories.suggested_tags(),
        linked=stories.linked_question_count(current_user.id, story.id) if story else 0,
    )


@bp.get("/stories", endpoint="stories")
def stories_index() -> str:
    q = request.args.get("q", "").strip()
    tag = request.args.get("tag", "").strip()
    page = paginate(stories.stories_query(current_user.id, q, tag), default_per_page=20)
    return render_template(
        "interviews/stories.html",
        page=page,
        q=q,
        tag=tag,
        tag_counts=stories.tag_counts(current_user.id),
        coverage=stories.coverage(current_user.id),
        filled=stories.filled_parts,
    )


@bp.route("/stories/new", methods=["GET", "POST"])
def new_story() -> Response | tuple[str, int] | str:
    form = StoryForm()
    if request.method == "GET" and request.args.get("tag"):
        form.tags.data = request.args["tag"].strip()[: stories.MAX_TAG_LENGTH]
    if form.validate_on_submit():
        stories.create_story(current_user.id, **_story_values(form))
        flash("Hikâye eklendi.", "success")
        return redirect(url_for("interviews.stories"))
    return _render_story_form(form, None), (400 if form.is_submitted() else 200)


@bp.route("/stories/<int:id>/edit", methods=["GET", "POST"])
def edit_story(id: int) -> Response | tuple[str, int] | str:
    story = stories.get_story(current_user.id, id)
    form = StoryForm(obj=story)
    if request.method == "GET":
        form.tags.data = ", ".join(str(tag) for tag in story.tags or [])
    if form.validate_on_submit():
        stories.update_story(current_user.id, story.id, **_story_values(form))
        flash("Hikâye güncellendi.", "success")
        return redirect(url_for("interviews.stories"))
    return _render_story_form(form, story), (400 if form.is_submitted() else 200)


@bp.post("/stories/<int:id>/delete")
def delete_story(id: int) -> Response:
    unlinked = stories.delete_story(current_user.id, id)
    message = "Hikâye silindi."
    if unlinked:
        message += f" {unlinked} sorunun hikâye bağlantısı kaldırıldı."
    flash(message, "success")
    return redirect(url_for("interviews.stories"))


# --- Şirket araştırması ----------------------------------------------------------------------------


@bp.get("/sets/<int:id>/brief")
def brief(id: int) -> str:
    question_set = service.get_set(current_user.id, id)
    gathered = research.gather(current_user.id, question_set, current_user.timezone)
    return render_template(
        "interviews/brief.html",
        question_set=question_set,
        brief=gathered,
        links=context_links(question_set),
        checklist_groups=checklist.grouped(list(question_set.checklist or [])),
        checklist_progress=checklist.progress(list(question_set.checklist or [])),
        llm_enabled=llm.is_enabled(current_user.id),
        run=task_run(query_id("run")),
        company_url=bridge.safe_url("companies.detail", id=gathered.company.id) if gathered.company else None,
        job_url=lambda job: bridge.safe_url("jobs.detail", id=job.id),
        # Not ve kaynak adresleri kullanıcı girdisidir: yalnız düz http(s) adresi bağlantı olur.
        http_url=day.meeting_url,
        fetched_at=parse_iso((gathered.source or {}).get("fetched_at")),
    )


@bp.post("/sets/<int:id>/checklist")
@flashes_domain_errors("interviews.index")
def update_checklist(id: int) -> Response:
    question_set = research.update_checklist(
        current_user.id,
        id,
        request.form.get("op", ""),
        item_id=request.form.get("item_id"),
        group=request.form.get("group"),
        text=request.form.get("text"),
    )
    return back(url_for("interviews.brief", id=question_set.id) + "#hazirlik")


@bp.post("/sets/<int:id>/fetch-about")
def fetch_about(id: int) -> Response:
    question_set = service.get_set(current_user.id, id)
    run = start_task(
        current_user.id,
        "interviews.fetch_about",
        "Şirket sitesinden tanıtım metni",
        tasks.fetch_about,
        set_id=question_set.id,
    )
    return redirect(url_for("interviews.brief", id=question_set.id, run=run.id))


@bp.post("/sets/<int:id>/summarize")
@flashes_domain_errors("interviews.index")
def summarize(id: int) -> Response:
    question_set = service.get_set(current_user.id, id)
    if not llm.is_enabled(current_user.id):
        raise DomainError("Yapay zekâ desteği kapalı. Ayarlardan açabilirsiniz.", code="llm_disabled")
    run = start_task(
        current_user.id,
        "interviews.summarize",
        "Şirket özeti",
        tasks.summarize_company,
        set_id=question_set.id,
    )
    return redirect(url_for("interviews.brief", id=question_set.id, run=run.id))


@bp.post("/sets/<int:id>/research/clear")
@flashes_domain_errors("interviews.index")
def clear_research(id: int) -> Response:
    question_set = research.clear_research(current_user.id, id, request.form.get("part", ""))
    flash("Kaldırıldı.", "success")
    return redirect(url_for("interviews.brief", id=question_set.id))


# --- Görüşme günü ----------------------------------------------------------------------------------


def _render_day(interview_id: int, form: DebriefForm) -> str:
    current = day.view(current_user.id, interview_id)
    question_set = current.question_set
    application = current.interview.application
    items = list(question_set.checklist or []) if question_set is not None else []
    return render_template(
        "interviews/day.html",
        view=current,
        interview=current.interview,
        application=application,
        question_set=question_set,
        form=form,
        checklist_groups=checklist.grouped(items),
        checklist_progress=checklist.progress(items),
        set_stats=service.set_stats(current_user.id, [question_set.id], current_user.timezone)[
            question_set.id
        ]
        if question_set is not None
        else None,
        application_url=bridge.safe_url("applications.detail", id=application.id),
        new_set_url=url_for("interviews.new_set", application_id=application.id),
    )


@bp.get("/day/<int:interview_id>", endpoint="day")
def day_view(interview_id: int) -> str:
    return _render_day(interview_id, DebriefForm())


@bp.post("/day/<int:interview_id>/debrief")
def debrief(interview_id: int) -> Response | tuple[str, int]:
    day.get_interview(current_user.id, interview_id)
    form = DebriefForm()
    if not form.validate_on_submit():
        return _render_day(interview_id, form), 400
    try:
        result = day.save_debrief(
            current_user.id,
            interview_id,
            feeling=form.feeling.data or "",
            went_well=form.went_well.data or "",
            to_improve=form.to_improve.data or "",
            asked_questions=form.asked_questions.data or "",
            next_steps=form.next_steps.data or "",
            add_to_set=bool(form.add_to_set.data),
        )
    except DomainError as error:
        # Boş değerlendirme gibi kural hataları formun üstünde gösterilir; yazılanlar kaybolmaz.
        status = form_error(form, error)
        return _render_day(interview_id, form), status
    message = "Değerlendirme başvurunun zaman çizelgesine kaydedildi."
    if result["added"]:
        message += f" Sorulan {result['added']} soru soru setine eklendi."
    flash(message, "success")
    return redirect(url_for("interviews.day", interview_id=interview_id))

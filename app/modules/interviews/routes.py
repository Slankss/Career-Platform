"""Mülakat uçları: soru setleri, sorular, soru bankası ve tekrar. Diğerleri `routes_prep.py` içindedir."""

from __future__ import annotations

from typing import Any

from flask import flash, jsonify, redirect, render_template, request, url_for
from flask_login import current_user
from werkzeug.wrappers import Response

from app.core import skills as skill_dictionary
from app.core.enums import QuestionCategory
from app.core.errors import DomainError
from app.core.pagination import Page, page_args, paginate
from app.core.tasks import start_task
from app.core.tenancy import owned, to_id
from app.core.text import fold
from app.extensions import db
from app.models.interview import Question, QuestionSet
from app.models.system import TaskRun
from app.modules.interviews import bank, bp, bridge, generation, practice, service, stories, tasks
from app.modules.interviews.forms import NewSetForm, QuestionForm, SetForm
from app.web import flashes_domain_errors, safe_next_url

TASK_PREFIX = "interviews."
BANK_PER_PAGE = 30
QUESTIONS_PER_PAGE = 100


def query_id(name: str) -> int | None:
    """Sorgu dizesindeki kayıt kimliği; sayı olmayan ya da aralık dışı (veritabanına sığmayan) değer None."""
    return to_id(request.args.get(name))


def back(default: str) -> Response:
    return redirect(safe_next_url(request.form.get("next"), default))


def task_run(run_id: int | None) -> TaskRun | None:
    """Sayfada günlüğü gösterilecek iş: yalnız kullanıcının kendi mülakat işleri."""
    if not run_id:
        return None
    stmt = owned(TaskRun, current_user.id).where(TaskRun.id == run_id, TaskRun.kind.startswith(TASK_PREFIX))
    return db.session.scalars(stmt).first()


def context_links(question_set: QuestionSet) -> list[dict[str, Any]]:
    """Setin bağlı olduğu kayıtlara bağlantılar; karşı modülün ucu yoksa bağlantı gizlenir."""
    context = service.context_of(current_user.id, question_set)
    rows = (
        (context.application, "applications.detail", "Başvuru", "kanban", "title"),
        (context.job, "jobs.detail", "İlan", "briefcase", "title"),
        (context.company, "companies.detail", "Şirket", "building-2", "name"),
    )
    links = []
    for record, endpoint, label, icon, attr in rows:
        if record is not None:
            url = bridge.safe_url(endpoint, id=record.id)
            links.append({"label": label, "value": getattr(record, attr), "href": url, "icon": icon})
    return links


def _domain_choices() -> list[tuple[str, str]]:
    return [(key, skill_dictionary.domain_label(key)) for key in bank.pool_domains()]


# --- Setler ----------------------------------------------------------------------------------------


@bp.get("/")
def index() -> str:
    q = request.args.get("q", "").strip()
    page = paginate(service.sets_query(current_user.id, q), default_per_page=20)
    upcoming, recent = service.interviews_window(current_user.id)
    return render_template(
        "interviews/index.html",
        page=page,
        q=q,
        set_stats=service.set_stats(current_user.id, [row.id for row in page.items], current_user.timezone),
        stats=practice.stats(current_user.id, current_user.timezone),
        upcoming=upcoming,
        recent=recent,
    )


@bp.route("/sets/new", methods=["GET", "POST"])
def new_set() -> Response | tuple[str, int] | str:
    form = NewSetForm()
    form.domains.choices = _domain_choices()
    if request.method == "GET":
        ids = (query_id("application_id"), query_id("job_id"), query_id("company_id"))
    else:
        ids = (form.application_id.data, form.job_id.data, form.company_id.data)
    context = service.resolve_context(current_user.id, *ids)
    if request.method == "GET":
        form.application_id.data, form.job_id.data, form.company_id.data = ids
        form.title.data = service.suggest_title(context)
        form.domains.data = service.suggest_domains(current_user.id, context)
    if form.validate_on_submit():
        question_set = service.create_set(
            current_user.id,
            title=form.title.data,
            description=form.description.data or "",
            language=form.language.data,
            application_id=ids[0],
            job_id=ids[1],
            company_id=ids[2],
            domains=form.domains.data or [],
            size=form.size.data,
            fill=form.fill.data == "bank",
        )
        _flash_created(question_set, filled=form.fill.data == "bank", domains=form.domains.data or [])
        return redirect(url_for("interviews.set_detail", id=question_set.id))
    template = render_template("interviews/set_form.html", form=form, question_set=None, context=context)
    return template, (400 if form.is_submitted() else 200)


def _flash_created(question_set: QuestionSet, *, filled: bool, domains: list[str]) -> None:
    count = len(question_set.questions)
    if not filled:
        flash("Set oluşturuldu. Şimdi sorularınızı ekleyin.", "success")
    elif domains:
        flash(f"Set oluşturuldu: soru bankasından {count} soru eklendi.", "success")
    else:
        flash(
            f"Set oluşturuldu: {count} genel soru eklendi. Alan bilgisi soruları için bir alan seçip "
            "«Bankadan soru ekle» düğmesini kullanın.",
            "info",
        )


@bp.get("/sets/<int:id>")
def set_detail(id: int) -> str:
    question_set = service.get_visible_set(current_user.id, id)
    is_owner = question_set.user_id == current_user.id
    category = request.args.get("category", "")
    if category not in set(QuestionCategory):
        category = ""
    page = paginate(service.questions_query(question_set, category), default_per_page=QUESTIONS_PER_PAGE)
    return render_template(
        "interviews/set_detail.html",
        question_set=question_set,
        is_owner=is_owner,
        page=page,
        category=category,
        counts=service.category_counts(question_set),
        stats=service.set_stats(current_user.id, [question_set.id], current_user.timezone)[question_set.id]
        if is_owner
        else None,
        links=context_links(question_set) if is_owner else [],
        llm_enabled=is_owner and generation.is_available(current_user.id),
        run=task_run(query_id("run")) if is_owner else None,
    )


@bp.route("/sets/<int:id>/edit", methods=["GET", "POST"])
def edit_set(id: int) -> Response | tuple[str, int] | str:
    question_set = service.get_set(current_user.id, id)
    form = SetForm(obj=question_set)
    if form.validate_on_submit():
        service.update_set(
            current_user.id,
            question_set.id,
            title=form.title.data,
            description=form.description.data or "",
            language=form.language.data,
        )
        flash("Set güncellendi.", "success")
        return redirect(url_for("interviews.set_detail", id=question_set.id))
    template = render_template("interviews/set_form.html", form=form, question_set=question_set, context=None)
    return template, (400 if form.is_submitted() else 200)


@bp.post("/sets/<int:id>/delete")
def delete_set(id: int) -> Response:
    count = service.delete_set(current_user.id, id)
    flash(f"Set ve içindeki {count} soru silindi.", "success")
    return redirect(url_for("interviews.index"))


@bp.post("/sets/<int:id>/generate")
@flashes_domain_errors("interviews.index")
def generate(id: int) -> Response:
    """Sete yeni sorular ekler: `source=bank` soru bankasından, `source=llm` arka planda üretimle."""
    question_set = service.get_set(current_user.id, id)
    target = url_for("interviews.set_detail", id=question_set.id)
    if request.values.get("source") == "llm":
        if not generation.is_available(current_user.id):
            raise DomainError("Yapay zekâ desteği kapalı. Ayarlardan açabilirsiniz.", code="llm_disabled")
        run = start_task(
            current_user.id,
            "interviews.generate",
            "İlana özel soru üretimi",
            tasks.generate_questions,
            set_id=question_set.id,
            count=generation.DEFAULT_COUNT,
        )
        return redirect(url_for("interviews.set_detail", id=question_set.id, run=run.id))
    added = service.fill_from_bank(current_user.id, question_set.id, request.form.getlist("domains"))
    if added:
        flash(f"Soru bankasından {added} soru eklendi.", "success")
    else:
        flash("Bankada bu sete eklenecek yeni soru kalmadı. Bankayı gezerek kendiniz seçebilirsiniz.", "info")
    return redirect(target)


# --- Soru bankası ----------------------------------------------------------------------------------


@bp.route("/sets/<int:id>/bank", methods=["GET", "POST"], endpoint="bank")
@flashes_domain_errors("interviews.index")
def bank_browser(id: int) -> Response | str:
    question_set = service.get_set(current_user.id, id)
    if request.method == "POST":
        added = service.add_from_bank(current_user.id, question_set.id, request.form.getlist("ids"))
        tone = "success" if added else "info"
        flash(f"{added} soru sete eklendi." if added else "Seçilen sorular sette zaten var.", tone)
        return back(url_for("interviews.bank", id=question_set.id))
    filters = {key: request.args.get(key, "").strip() for key in ("domain", "section", "category", "q")}
    found = bank.search(filters["domain"], filters["section"], filters["category"], filters["q"])
    page_no, per_page = page_args(default_per_page=BANK_PER_PAGE)
    start = (page_no - 1) * per_page
    args = {key: value for key, value in filters.items() if value}
    existing = service.existing_texts(question_set.id)
    rows = [_bank_row(item, question_set.language, existing) for item in found[start : start + per_page]]
    page = Page(rows, page_no, per_page, len(found), args)
    return render_template(
        "interviews/bank.html",
        question_set=question_set,
        page=page,
        filters=filters,
        domain_choices=[(bank.GENERAL, "Genel (her meslek)"), *_domain_choices()],
        section_choices=[(row.uid, row.label) for row in bank.sections(filters["domain"] or None)],
    )


def _bank_row(item: bank.BankQuestion, language: str, existing: set[str]) -> dict[str, Any]:
    text = item.text(language)
    return {
        "uid": item.uid,
        "text": text,
        "hint": item.hint,
        "section_label": item.section_label,
        "category": item.category,
        "in_set": fold(text) in existing,
    }


# --- Sorular ---------------------------------------------------------------------------------------


def _story_choices(form: QuestionForm, topic: str | None) -> None:
    choices = [("", "Hikâye bağlı değil")]
    choices += [(str(story.id), story.title) for story in stories.story_choices(current_user.id, topic)]
    form.story_id.choices = choices


def _question_values(form: QuestionForm) -> dict[str, Any]:
    return {
        "text": form.text.data,
        "category": form.category.data,
        "topic": form.topic.data or "",
        "hint": form.hint.data or "",
        "answer_notes": form.answer_notes.data or "",
        "story_id": form.story_id.data,
    }


def _render_question_form(form: QuestionForm, question_set: QuestionSet, question: Question | None) -> str:
    return render_template(
        "interviews/question_form.html",
        form=form,
        question_set=question_set,
        question=question,
        back_url=safe_next_url(
            request.values.get("next"), url_for("interviews.set_detail", id=question_set.id)
        ),
    )


@bp.route("/sets/<int:id>/questions/new", methods=["GET", "POST"])
def new_question(id: int) -> Response | tuple[str, int] | str:
    question_set = service.get_set(current_user.id, id)
    form = QuestionForm()
    _story_choices(form, None)
    if form.validate_on_submit():
        service.add_question(current_user.id, question_set.id, **_question_values(form))
        flash("Soru eklendi.", "success")
        if request.form.get("again"):
            return redirect(url_for("interviews.new_question", id=question_set.id))
        return redirect(url_for("interviews.set_detail", id=question_set.id))
    return _render_question_form(form, question_set, None), (400 if form.is_submitted() else 200)


@bp.route("/questions/<int:id>/edit", methods=["GET", "POST"])
def edit_question(id: int) -> Response | tuple[str, int] | str:
    question = service.get_question(current_user.id, id)
    form = QuestionForm(obj=question)
    _story_choices(form, question.topic)
    if request.method == "GET":
        form.category.data = str(question.category)
    if form.validate_on_submit():
        service.update_question(current_user.id, question.id, **_question_values(form))
        flash("Soru güncellendi.", "success")
        return back(url_for("interviews.set_detail", id=question.set_id))
    template = _render_question_form(form, question.question_set, question)
    return template, (400 if form.is_submitted() else 200)


@bp.post("/questions/<int:id>/delete")
def delete_question(id: int) -> Response:
    set_id = service.delete_question(current_user.id, id)
    flash("Soru silindi.", "success")
    return back(url_for("interviews.set_detail", id=set_id))


@bp.post("/questions/<int:id>/move")
@flashes_domain_errors("interviews.index")
def move_question(id: int) -> Response:
    question = service.move_question(current_user.id, id, request.values.get("direction", ""))
    # Uzun sette soru taşındığı sayfada kalsın (konum taşımadan sonra 1'den başlayarak yeniden numaralanır).
    page = (max(question.position, 1) - 1) // QUESTIONS_PER_PAGE + 1
    target = url_for("interviews.set_detail", id=question.set_id, page=page if page > 1 else None)
    return back(f"{target}#soru-{question.id}")


@bp.post("/sets/<int:id>/reorder")
def reorder(id: int) -> Response:
    payload = request.get_json(silent=True) or {}
    ids = payload.get("ids")
    if not isinstance(ids, list):
        raise DomainError("Sıralama listesi eksik.", code="reorder_missing")
    return jsonify(ok=True, count=service.reorder(current_user.id, id, ids))


# --- Tekrar ----------------------------------------------------------------------------------------


def _practice_page(question_set: QuestionSet | None, mode: str) -> str:
    """Tek soruluk çalışma ekranı; `question_set` yoksa setler arası bugünkü kuyruk."""
    skip = practice.parse_skip(request.args.get("skip"))
    set_id = question_set.id if question_set is not None else None
    question, remaining = practice.next_question(
        current_user.id, current_user.timezone, set_id=set_id, mode=mode, skip=skip
    )

    def here(**extra: Any) -> str:
        values = {"mode": mode if mode != "due" else None, **extra}
        if question_set is not None:
            return url_for("interviews.practice", id=question_set.id, **values)
        return url_for("interviews.review", **values)

    return render_template(
        "interviews/practice.html",
        question_set=question_set,
        question=question,
        set_is_empty=question_set is not None and not service.category_counts(question_set),
        remaining=remaining,
        skipped=len(skip),
        mode=mode,
        here=here(skip=",".join(map(str, skip)) or None),
        skip_url=here(skip=",".join(map(str, [*skip, question.id]))) if question is not None else None,
        restart_url=here(),
        mode_urls={key: here(mode=key if key != "due" else None) for key in practice.MODES},
        stats=practice.stats(current_user.id, current_user.timezone),
        activity=practice.activity(current_user.id, current_user.timezone),
        grade_labels=practice.GRADE_LABELS,
        intervals=practice.INTERVAL_DAYS,
    )


@bp.get("/review")
def review() -> str:
    return _practice_page(None, "due")


@bp.get("/sets/<int:id>/practice", endpoint="practice")
def practice_set(id: int) -> str:
    question_set = service.get_set(current_user.id, id)
    return _practice_page(question_set, practice.clean_mode(request.args.get("mode"), scoped=True))


@bp.post("/questions/<int:id>/grade")
@flashes_domain_errors("interviews.review")
def grade(id: int) -> Response:
    question = practice.grade_question(current_user.id, id, request.form.get("grade"), current_user.timezone)
    return back(url_for("interviews.practice", id=question.set_id))

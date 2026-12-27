"""Şirketler uçları: liste, toplu işlemler, şirket, kişi, not, etiket ve önek ayarı."""

from __future__ import annotations

from typing import Any

from flask import flash, redirect, render_template, request, url_for
from flask_login import current_user
from werkzeug.wrappers import Response

from app.core.errors import DomainError
from app.core.pagination import paginate
from app.core.tasks import start_task
from app.core.tenancy import get_owned_or_404, get_visible_or_404, is_owner, owned_ids, to_id, to_ids
from app.models import Company, CompanyNote, Contact, Tag
from app.modules.community import service as community_service
from app.modules.companies import bp, queries, service, tasks, verification
from app.modules.companies.forms import CompanyForm, ContactForm, NoteForm, PrefixForm, TagForm
from app.web import endpoint_exists, flashes_domain_errors, form_error, safe_next_url

View = Response | str | tuple[str, int]
TABS = ("overview", "contacts", "outreach", "applications", "notes")
FILTER_ARGS = ("q", "tag", "city", "enabled", "priority", "contacts", "verify", "replied", "ats")


# --- Yardımcılar -----------------------------------------------------------------------------------


def form_ids(name: str = "ids") -> list[int]:
    return to_ids(request.form.getlist(name))


def back(default: str) -> str:
    return safe_next_url(request.form.get("next") or request.args.get("next"), default=default)


#: Form dışı POST uçlarında kural hatası bildirim olur ve gelinen sayfaya dönülür (403/404 olduğu gibi kalır).
flash_domain_errors = flashes_domain_errors("companies.index")


def already_running(kind: str, message: str) -> Response | None:
    """Aynı türde iş sürüyorsa yenisi başlatılmaz; kullanıcı süren işin günlüğüne yönlendirilir."""
    run = service.active_task(current_user.id, kind)
    if run is None:
        return None
    flash(f"{message}; bitince yeniden başlatabilirsiniz.", "warning")
    return redirect(url_for("system.task_detail", run_id=run.id))


def _detail_url(company_id: int, tab: str | None = None) -> str:
    return url_for("companies.detail", id=company_id, tab=tab)


def _filter_args() -> dict[str, str]:
    """Bağlantılarda korunacak süzgeç parametreleri (yalnız bilinen adlar `url_for`'a verilir)."""
    return {key: request.args[key] for key in FILTER_ARGS if request.args.get(key)}


def _sort_links(params: queries.ListParams) -> dict[str, dict[str, str | None]]:
    """Sıralanabilir sütunların bağlantıları; süzgeç parametreleri korunur."""
    kept = _filter_args()
    return {
        column: {
            "sort_href": url_for(
                "companies.index", **kept, sort=column, dir=queries.next_direction(params, column)
            ),
            "sort_dir": params.direction if params.sort == column else None,
        }
        for column in queries.SORTS
    }


def _company_form(company: Company | None = None) -> CompanyForm:
    form = CompanyForm(obj=company) if company is not None and request.method == "GET" else CompanyForm()
    form.tag_ids.choices = [(tag.id, tag.name) for tag in service.list_tags(current_user.id)]
    if company is not None and request.method == "GET":
        form.tech_stack.data = ", ".join(str(item) for item in company.tech_stack or [])
        form.tag_ids.data = [tag.id for tag in company.tags]
    return form


def _tag_form(tag: Tag | None = None) -> TagForm:
    form = TagForm(obj=tag) if tag is not None and request.method == "GET" else TagForm()
    templates = service.template_choices(current_user.id)
    form.template_id.choices = [("", "Şablon yok"), *((item.id, item.name) for item in templates)]
    return form


# --- Liste ve toplu işlemler -----------------------------------------------------------------------


@bp.get("/")
def index() -> str:
    user_id = current_user.id
    params = queries.parse_params(request.args)
    page = paginate(queries.list_query(user_id, params), default_per_page=25)
    return render_template(
        "companies/index.html",
        page=page,
        params=params,
        info=service.row_info(user_id, [company.id for company in page.items]),
        sort_links=_sort_links(params),
        filter_args=_filter_args(),
        tags=service.list_tags(user_id),
        cities=service.list_cities(user_id),
        ats_types=service.list_ats_types(user_id),
        has_any=params.is_filtered or page.total > 0 or service.total_companies(user_id) > 0,
        priority_labels=service.PRIORITY_LABELS,
        syntax_hint=queries.SYNTAX_HINT,
    )


def _bulk_tag(user_id: int, ids: list[int], action: str) -> str:
    tag_id = to_id(request.form.get("tag_id"))
    if tag_id is None:
        raise DomainError("Önce bir etiket seçin.", code="tag_missing")
    change = service.add_tag_to_companies if action == "tag_add" else service.remove_tag_from_companies
    count = change(user_id, ids, tag_id)
    verb = "eklendi" if action == "tag_add" else "kaldırıldı"
    return f"Etiket {count} şirkette {verb}."


def _bulk_publish(user_id: int, ids: list[int], action: str) -> str:
    change = community_service.publish if action == "publish" else community_service.unpublish
    for company_id in ids:
        change(user_id, "company", company_id)
    verb = "yayınlandı" if action == "publish" else "yayından kaldırıldı"
    return f"{len(ids)} şirket {verb}."


def _bulk_simple(user_id: int, ids: list[int], action: str) -> str:
    if action == "enable":
        return f"{service.set_companies_enabled(user_id, ids, True)} şirket gönderime açıldı."
    if action == "disable":
        return f"{service.set_companies_enabled(user_id, ids, False)} şirket gönderime kapatıldı."
    if action == "priority":
        count = service.set_companies_priority(user_id, ids, request.form.get("priority"))
        return f"{count} şirketin önceliği güncellendi."
    if action == "delete":
        return f"{service.delete_companies(user_id, ids)} şirket silindi."
    raise DomainError("Bilinmeyen işlem.", code="bulk_unknown")


def _start_verification(
    *, company_ids: list[int] | None = None, contact_ids: list[int] | None = None
) -> Response:
    user_id = current_user.id
    if not verification.has_api_key(user_id):
        flash("Adres doğrulamak için önce doğrulama servisinin API anahtarını kaydedin.", "warning")
        return redirect(url_for("companies.verify"))
    running = already_running(tasks.VERIFY_KIND, "Bir adres doğrulama işi zaten çalışıyor")
    if running is not None:
        return running
    run = start_task(
        user_id,
        tasks.VERIFY_KIND,
        "Adres doğrulama",
        tasks.verify_contacts,
        company_ids=company_ids,
        contact_ids=contact_ids,
        recheck=request.form.get("recheck") == "1",
    )
    return redirect(url_for("system.task_detail", run_id=run.id))


@bp.post("/bulk")
@flash_domain_errors
def bulk() -> View:
    user_id = current_user.id
    target = back(url_for("companies.index"))
    ids = owned_ids(Company, form_ids(), user_id)
    action = request.form.get("action", "")
    if not ids:
        flash("Önce en az bir şirket seçin.", "warning")
        return redirect(target)
    if action == "verify":
        return _start_verification(company_ids=ids)
    if action == "merge":
        return redirect(url_for("companies.merge", ids=",".join(map(str, ids))))
    if action == "outreach":
        if not endpoint_exists("outreach.new_campaign"):
            raise DomainError("Kampanya oluşturma henüz kullanılamıyor.", code="outreach_missing")
        return redirect(url_for("outreach.new_campaign", company_ids=",".join(map(str, ids))))
    if action in ("tag_add", "tag_remove"):
        message = _bulk_tag(user_id, ids, action)
    elif action in ("publish", "unpublish"):
        message = _bulk_publish(user_id, ids, action)
    else:
        message = _bulk_simple(user_id, ids, action)
    flash(message, "success")
    return redirect(target)


# --- Şirket ----------------------------------------------------------------------------------------


@bp.route("/new", methods=["GET", "POST"])
def new() -> View:
    user_id = current_user.id
    form = _company_form()
    prefixes = service.get_prefixes(user_id)
    chosen = request.form.getlist("prefixes") if request.method == "POST" else []
    if request.method == "GET" and request.args.get("name"):
        form.name.data = request.args.get("name", "")[:200]
    if form.validate_on_submit():
        try:
            result = service.create_company(user_id, form.to_input(), [p for p in chosen if p in prefixes])
        except DomainError as exc:
            form_error(form, exc, "name")
        else:
            flash(_created_message(result), "success")
            return redirect(_detail_url(result.company.id, "contacts" if result.added else None))
    status = 400 if form.is_submitted() else 200
    return render_template(
        "companies/form.html", form=form, company=None, prefixes=prefixes, chosen=chosen
    ), status


@bp.get("/address-preview")
def address_preview() -> str:
    """Şirket ekleme formu için HTMX parçası: seçilen öneklerle oluşturulacak adresler."""
    rows, error = [], None
    try:
        rows = service.preview_new_addresses(
            current_user.id, request.args.get("website"), request.args.getlist("prefixes")
        )
    except DomainError as exc:
        error = exc.message
    return render_template("companies/_address_preview.html", rows=rows, error=error)


def _created_message(result: service.CreateResult) -> str:
    message = "Şirket eklendi."
    if result.added:
        message += f" {len(result.added)} adres oluşturuldu."
    if result.skipped:
        message += f" {len(result.skipped)} adres zaten kayıtlı olduğu için atlandı."
    return message


def _tab_context(company: Company, tab: str) -> dict[str, Any]:
    user_id = current_user.id
    if tab == "contacts":
        return {
            "page": paginate(service.contacts_query(user_id, company_id=company.id), default_per_page=50),
            "contact_form": ContactForm(),
            "address_preview": service.address_preview(user_id, company),
        }
    if tab == "outreach":
        return {"page": paginate(service.messages_query(user_id, company.id), default_per_page=25)}
    if tab == "applications":
        return {
            "applications": service.applications_for(user_id, company.id),
            "jobs": service.open_jobs_for(user_id, company),
        }
    if tab == "notes":
        return {"notes": service.notes_for(user_id, company.id), "note_form": NoteForm()}
    return {"sources": service.CONTACT_SOURCES}


@bp.get("/<int:id>")
def detail(id: int) -> str:
    company = get_visible_or_404(Company, id)
    if not is_owner(company):
        return render_template(
            "companies/public.html",
            company=company,
            contacts=service.published_contacts(company),
            notes=service.published_notes(company),
        )
    tab = request.args.get("tab") if request.args.get("tab") in TABS else "overview"
    return render_template(
        "companies/detail.html",
        company=company,
        tab=tab,
        counts=service.company_counts(current_user.id, company),
        priority_labels=service.PRIORITY_LABELS,
        # Yayınlama onayı ve "yayında" bildirimi neyin paylaşıldığını sayıyla söyler.
        shared_addresses=len(service.published_contacts(company)),
        private_notes=len(service.note_ids_by_visibility(current_user.id, company.id, published=False)),
        **_tab_context(company, tab),
    )


@bp.route("/<int:id>/edit", methods=["GET", "POST"])
def edit(id: int) -> View:
    company = get_owned_or_404(Company, id)
    form = _company_form(company)
    if form.validate_on_submit():
        try:
            service.update_company(current_user.id, company.id, form.to_input())
        except DomainError as exc:
            form_error(form, exc, "name")
        else:
            flash("Şirket güncellendi.", "success")
            return redirect(_detail_url(company.id))
    status = 400 if form.is_submitted() else 200
    return render_template("companies/form.html", form=form, company=company, prefixes=[], chosen=[]), status


@bp.post("/<int:id>/delete")
def delete(id: int) -> Response:
    company = get_owned_or_404(Company, id)
    service.delete_companies(current_user.id, [company.id])
    flash("Şirket silindi.", "success")
    return redirect(url_for("companies.index"))


@bp.post("/<int:id>/toggle")
def toggle(id: int) -> Response:
    company = get_owned_or_404(Company, id)
    enabled = not company.is_enabled
    service.set_companies_enabled(current_user.id, [company.id], enabled)
    flash("Şirket gönderime açıldı." if enabled else "Şirket gönderime kapatıldı.", "success")
    return redirect(back(_detail_url(company.id)))


# --- Kişiler ---------------------------------------------------------------------------------------


@bp.get("/contacts")
def contacts() -> str:
    user_id = current_user.id
    q = request.args.get("q", "")
    verify = request.args.get("verify", "")
    enabled = {"1": True, "0": False}.get(request.args.get("enabled", ""))
    stmt = service.contacts_query(user_id, q=q, verify=verify, enabled=enabled)
    return render_template(
        "companies/contacts.html",
        page=paginate(stmt, default_per_page=50),
        q=q,
        verify=verify,
        enabled=request.args.get("enabled", ""),
        is_filtered=bool(q or verify or enabled is not None),
        sources=service.CONTACT_SOURCES,
    )


@bp.post("/contacts/bulk")
@flash_domain_errors
def contacts_bulk() -> View:
    user_id = current_user.id
    ids = owned_ids(Contact, form_ids(), user_id)
    action = request.form.get("action", "")
    target = back(url_for("companies.contacts"))
    if not ids:
        flash("Önce en az bir kişi seçin.", "warning")
        return redirect(target)
    if action == "verify":
        return _start_verification(contact_ids=ids)
    if action == "enable":
        message = f"{service.set_contacts_enabled(user_id, ids, True)} adres gönderime açıldı."
    elif action == "disable":
        message = f"{service.set_contacts_enabled(user_id, ids, False)} adres gönderime kapatıldı."
    elif action == "delete":
        message = f"{service.delete_contacts(user_id, ids)} adres silindi."
    else:
        raise DomainError("Bilinmeyen işlem.", code="bulk_unknown")
    flash(message, "success")
    return redirect(target)


@bp.post("/<int:id>/contacts")
def contact_create(id: int) -> View:
    company = get_owned_or_404(Company, id)
    form = ContactForm()
    target = _detail_url(company.id, "contacts")
    if not form.validate_on_submit():
        flash(form.first_error() or "Adres eklenemedi.", "danger")
        return redirect(target)
    try:
        service.add_contact(
            current_user.id, company.id, form.email.data, name=form.name.data or "", role=form.role.data or ""
        )
    except DomainError as exc:
        flash(exc.message, "danger")
    else:
        flash("Adres eklendi.", "success")
    return redirect(target)


@bp.post("/<int:id>/contacts/generate")
def contact_generate(id: int) -> Response:
    company = get_owned_or_404(Company, id)
    allowed = service.get_prefixes(current_user.id)
    chosen = [prefix for prefix in request.form.getlist("prefixes") if prefix in allowed]
    try:
        result = service.add_generated_contacts(current_user.id, company.id, chosen)
    except DomainError as exc:
        flash(exc.message, "danger")
    else:
        flash(
            f"{len(result.added)} adres oluşturuldu, {len(result.skipped)} adres zaten kayıtlıydı.", "success"
        )
    return redirect(_detail_url(company.id, "contacts"))


@bp.route("/contacts/<int:id>/edit", methods=["GET", "POST"])
def contact_edit(id: int) -> View:
    contact = get_owned_or_404(Contact, id)
    form = ContactForm(obj=contact) if request.method == "GET" else ContactForm()
    if form.validate_on_submit():
        try:
            service.update_contact(
                current_user.id,
                contact.id,
                email=form.email.data,
                name=form.name.data or "",
                role=form.role.data or "",
                is_enabled=bool(form.is_enabled.data),
            )
        except DomainError as exc:
            form_error(form, exc, "email")
        else:
            flash("Kişi güncellendi.", "success")
            return redirect(_detail_url(contact.company_id, "contacts"))
    status = 400 if form.is_submitted() else 200
    return render_template("companies/contact_form.html", form=form, contact=contact), status


@bp.post("/contacts/<int:id>/delete")
def contact_delete(id: int) -> Response:
    contact = get_owned_or_404(Contact, id)
    company_id = contact.company_id
    service.delete_contacts(current_user.id, [contact.id])
    flash("Adres silindi.", "success")
    return redirect(back(_detail_url(company_id, "contacts")))


@bp.post("/contacts/<int:id>/toggle")
def contact_toggle(id: int) -> Response:
    contact = get_owned_or_404(Contact, id)
    enabled = not contact.is_enabled
    service.set_contacts_enabled(current_user.id, [contact.id], enabled)
    flash("Adres gönderime açıldı." if enabled else "Adres gönderime kapatıldı.", "success")
    return redirect(back(_detail_url(contact.company_id, "contacts")))


# --- Notlar ----------------------------------------------------------------------------------------


@bp.post("/<int:id>/notes")
def note_create(id: int) -> Response:
    company = get_owned_or_404(Company, id)
    form = NoteForm()
    if not form.validate_on_submit():
        flash(form.first_error() or "Not kaydedilemedi.", "danger")
    else:
        try:
            service.create_note(
                current_user.id, company.id, form.title.data, form.body.data or "", form.source_url.data
            )
        except DomainError as exc:
            flash(exc.message, "danger")
        else:
            flash("Not eklendi.", "success")
    return redirect(_detail_url(company.id, "notes"))


@bp.post("/<int:id>/notes/publish")
@flash_domain_errors
def notes_publish(id: int) -> Response:
    """Şirketin notlarını topluca yayınlar ya da yayından kaldırır (`action`: publish | unpublish)."""
    user_id = current_user.id
    company = get_owned_or_404(Company, id)
    publishing = request.form.get("action", "publish") != "unpublish"
    note_ids = service.note_ids_by_visibility(user_id, company.id, published=not publishing)
    change = community_service.publish if publishing else community_service.unpublish
    for note_id in note_ids:
        change(user_id, "company_note", note_id)
    if not note_ids:
        flash("Yayınlanacak not yok." if publishing else "Yayında not yok.", "info")
    elif publishing:
        flash(f"{len(note_ids)} not yayınlandı; tüm kullanıcılar salt-okunur görebilir.", "success")
    else:
        flash(f"{len(note_ids)} not yayından kaldırıldı.", "success")
    return redirect(back(_detail_url(company.id, "notes")))


@bp.get("/notes/<int:id>")
def note_detail(id: int) -> str:
    note = get_visible_or_404(CompanyNote, id)
    return render_template("companies/note_detail.html", note=note, is_owner=is_owner(note))


@bp.route("/notes/<int:id>/edit", methods=["GET", "POST"])
def note_edit(id: int) -> View:
    note = get_owned_or_404(CompanyNote, id)
    form = NoteForm(obj=note) if request.method == "GET" else NoteForm()
    if form.validate_on_submit():
        try:
            service.update_note(
                current_user.id, note.id, form.title.data, form.body.data or "", form.source_url.data
            )
        except DomainError as exc:
            form_error(form, exc, "source_url" if exc.code == "url_invalid" else "title")
        else:
            flash("Not güncellendi.", "success")
            return redirect(_detail_url(note.company_id, "notes"))
    status = 400 if form.is_submitted() else 200
    return render_template("companies/note_form.html", form=form, note=note), status


@bp.post("/notes/<int:id>/delete")
def note_delete(id: int) -> Response:
    company_id = service.delete_note(current_user.id, id)
    flash("Not silindi.", "success")
    return redirect(_detail_url(company_id, "notes"))


# --- Etiketler ve adres önekleri -------------------------------------------------------------------


def _save_tag(form: TagForm, tag: Tag | None) -> bool:
    try:
        if tag is None:
            service.create_tag(current_user.id, form.name.data, form.color.data, form.template_id.data)
        else:
            service.update_tag(
                current_user.id, tag.id, form.name.data, form.color.data, form.template_id.data
            )
    except DomainError as exc:
        form_error(form, exc, "name")
        return False
    return True


@bp.route("/tags", methods=["GET", "POST"])
def tags() -> View:
    form = _tag_form()
    if form.validate_on_submit() and _save_tag(form, None):
        flash("Etiket eklendi.", "success")
        return redirect(url_for("companies.tags"))
    status = 400 if form.is_submitted() else 200
    rows = service.tags_with_counts(current_user.id)
    return render_template("companies/tags.html", form=form, rows=rows, colors=service.TAG_COLORS), status


@bp.route("/tags/<int:id>/edit", methods=["GET", "POST"])
def tag_edit(id: int) -> View:
    tag = get_owned_or_404(Tag, id)
    form = _tag_form(tag)
    if form.validate_on_submit() and _save_tag(form, tag):
        flash("Etiket güncellendi.", "success")
        return redirect(url_for("companies.tags"))
    status = 400 if form.is_submitted() else 200
    return render_template("companies/tag_form.html", form=form, tag=tag), status


@bp.post("/tags/<int:id>/delete")
def tag_delete(id: int) -> Response:
    service.delete_tag(current_user.id, id)
    flash("Etiket silindi.", "success")
    return redirect(url_for("companies.tags"))


@bp.route("/prefixes", methods=["GET", "POST"])
def prefixes() -> View:
    user_id = current_user.id
    form = PrefixForm()
    if request.method == "GET":
        form.prefixes.data = "\n".join(service.get_prefixes(user_id))
    if form.validate_on_submit():
        try:
            service.set_prefixes(user_id, service.parse_list(form.prefixes.data))
        except DomainError as exc:
            form_error(form, exc, "prefixes")
        else:
            flash("Adres önekleri kaydedildi.", "success")
            return redirect(url_for("companies.prefixes"))
    status = 400 if form.is_submitted() else 200
    return render_template("companies/prefixes.html", form=form, defaults=service.DEFAULT_PREFIXES), status

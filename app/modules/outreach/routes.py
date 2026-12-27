"""Outreach uçları: kampanyalar, alıcılar (kuyruk, geçmiş), yanıtlar, şablonlar, hesaplar, engel listesi."""

from __future__ import annotations

import json
from collections.abc import Iterable
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from flask import flash, redirect, render_template, request, send_file, url_for
from flask_login import current_user
from werkzeug.wrappers import Response

from app.core import files
from app.core.enums import CampaignStatus
from app.core.errors import DomainError
from app.core.pagination import paginate
from app.core.tasks import start_task
from app.core.tenancy import get_owned_or_404, owned, to_id, to_ids
from app.core.timeutil import from_user_tz, to_user_tz, utcnow
from app.extensions import db
from app.models.company import Company, Tag
from app.models.system import TaskRun
from app.modules.outreach import bp, campaigns, rendering, replies, service, tasks, template_service
from app.modules.outreach.forms import (
    AccountForm,
    CampaignForm,
    NewAccountForm,
    SuppressionForm,
    TemplateForm,
)
from app.web import endpoint_exists, form_error, safe_next_url

Page = Response | tuple[str, int] | str

OPENING_KIND = "outreach.opening"

REPLY_VIEWS: dict[str, str] = {
    "replied": "Yanıtlar",
    "auto_reply": "Otomatik yanıtlar",
    "bounce": "Geri dönenler",
}


# --- Yardımcılar ----------------------------------------------------------------------------------


def _ints(values: Iterable[str]) -> tuple[int, ...]:
    """`1,2,3` ya da yinelenen parametrelerden kimlik listesi (bozuk değerler atlanır, yinelenen teke iner).

    Ayrıştırma `core.tenancy.to_ids` iledir: "²" gibi Unicode rakamlar ve veritabanı tamsayısına sığmayan
    sayılar 500 üretmek yerine yok sayılır.
    """
    pieces = [piece for value in values for piece in str(value).replace(";", ",").split(",")]
    return tuple(to_ids(pieces))


def _id_arg(source: Any, name: str) -> int | None:
    """İstekten tek kimlik (`?campaign_id=7`); geçersiz ya da sığmayan değer None."""
    return to_id(source.get(name))


def _named(values: Iterable[str]) -> bool:
    """Parametre boş olmayan bir değerle gönderilmiş mi?"""
    return any(str(value).strip(" ,;") for value in values)


def _selection(source: Any) -> campaigns.Selection:
    """İstekten alıcı seçimi. Seçim kapalı başarısız olur: şirket ya da etiket verilmiş ama içinden
    geçerli tek kimlik çıkmamışsa (bozuk değer, `0`, sığmayan sayı) "tüm şirketler"e dönülmez, kimse
    seçilmez. Sihirbazın "seçim bulunamadı" durumunu taşıyan `company_ids=0` alanı da buna dayanır.
    """
    raw_companies, raw_tags = source.getlist("company_ids"), source.getlist("tag_ids")
    company_ids, tag_ids = _ints(raw_companies), _ints(raw_tags)
    unusable = (_named(raw_companies) and not company_ids) or (_named(raw_tags) and not tag_ids)
    return campaigns.clean_selection(
        current_user.id,
        campaigns.Selection(
            company_ids=company_ids,
            tag_ids=tag_ids,
            q=source.get("q", ""),
            city=source.get("city", ""),
            allow_recontact=source.get("allow_recontact") in ("1", "y", "on", "true"),
            unmatched=unusable,
        ),
    )


def _task_run(name: str = "run") -> TaskRun | None:
    """`?run=<id>`: kullanıcının kendi arka plan işi (sayfada günlüğünü göstermek için)."""
    run_id = _id_arg(request.args, name)
    if not run_id:
        return None
    return db.session.scalar(owned(TaskRun, current_user.id).where(TaskRun.id == run_id))


def _back(default: str) -> Response:
    return redirect(safe_next_url(request.form.get("next"), default))


def _with_run(target: str, run_id: int) -> str:
    """Adrese `run=<id>` ekler; önceki işten kalan `run` değeri atılır (yoksa eski günlük gösterilirdi)."""
    parts = urlsplit(target)
    query = [(key, value) for key, value in parse_qsl(parts.query, keep_blank_values=True) if key != "run"]
    query.append(("run", str(run_id)))
    return urlunsplit(("", "", parts.path, urlencode(query), parts.fragment))


def _campaign_choices(form: CampaignForm) -> None:
    accounts = service.list_accounts(current_user.id)
    form.mail_account_id.choices = [
        (account.id, f"{account.label or account.email} · {account.email}") for account in accounts
    ]
    default = template_service.default_template(current_user.id)
    default_label = f"Varsayılan şablon ({default.name})" if default else "Varsayılan şablon"
    form.template_id.choices = [("", default_label)] + [
        (template.id, template.name) for template in template_service.list_templates(current_user.id)
    ]


def _campaign_input(form: CampaignForm) -> campaigns.CampaignInput:
    start_at = form.start_at.data
    return campaigns.CampaignInput(
        name=form.name.data or "",
        mail_account_id=form.mail_account_id.data,
        template_id=form.template_id.data,
        interval_minutes=form.interval_minutes.data or 0,
        batch_size=form.batch_size.data or 0,
        start_at=from_user_tz(start_at, current_user.timezone) if start_at else None,
    )


def _quota_for(campaign: Any) -> service.Quota | None:
    account = campaign.mail_account
    if account is None:
        return None
    return service.Quota(account, service.sent_today(current_user.id, account.id, current_user.timezone))


# --- Kampanyalar ----------------------------------------------------------------------------------


@bp.get("/")
def index() -> str:
    q = request.args.get("q", "").strip()
    status = request.args.get("status", "")
    page = paginate(campaigns.campaigns_query(current_user.id, q, status), default_per_page=20)
    return render_template(
        "outreach/index.html",
        page=page,
        q=q,
        status=status if status in set(CampaignStatus) else "",
        stats=campaigns.campaign_stats(current_user.id, [item.id for item in page.items]),
        summary=service.summary(current_user.id),
        quotas=service.quotas(current_user.id),
        has_template=template_service.default_template(current_user.id) is not None,
        has_company=db.session.scalar(owned(Company, current_user.id).limit(1)) is not None,
    )


@bp.route("/campaigns/new", methods=["GET", "POST"])
def new_campaign() -> Page:
    source = request.form if request.method == "POST" else request.args
    selection = _selection(source)
    form = CampaignForm()
    _campaign_choices(form)
    if form.validate_on_submit():
        try:
            campaign = campaigns.create_campaign(current_user.id, _campaign_input(form), selection)
        except DomainError as exc:
            flash(exc.message, "danger")
        else:
            flash("Kampanya taslak olarak oluşturuldu. Kuyruğu gözden geçirip başlatın.", "success")
            return redirect(url_for("outreach.campaign", id=campaign.id))
    elif request.method == "GET" and not form.name.data:
        form.name.data = f"Kampanya {to_user_tz(utcnow(), current_user.timezone):%d.%m.%Y}"
    plan = campaigns.plan_recipients(current_user.id, selection)
    sample = plan.recipients[:15]
    return render_template(
        "outreach/campaign_new.html",
        form=form,
        selection=selection,
        plan=plan,
        sample=sample,
        tags=list(db.session.scalars(owned(Tag, current_user.id).order_by(Tag.name))),
        has_account=bool(form.mail_account_id.choices),
        has_template=template_service.default_template(current_user.id) is not None,
    ), (400 if form.is_submitted() else 200)


@bp.get("/campaigns/<int:id>")
def campaign(id: int) -> str:
    item = campaigns.get_campaign(current_user.id, id)
    state = request.args.get("state", "")
    q = request.args.get("q", "").strip()
    stats = campaigns.stats_for(current_user.id, item.id)
    quota = _quota_for(item)
    page = paginate(
        campaigns.messages_query(current_user.id, campaign_id=item.id, state=state, q=q), default_per_page=25
    )
    return render_template(
        "outreach/campaign.html",
        campaign=item,
        stats=stats,
        quota=quota,
        page=page,
        state=state,
        q=q,
        counts=campaigns.message_filter_counts(current_user.id, item.id),
        filters=campaigns.MESSAGE_FILTERS,
        problems=campaigns.preflight_problems(current_user.id, item) if stats.queued else [],
        eta_minutes=campaigns.estimate_minutes(item, stats.queued, quota.remaining, quota.limit)
        if quota
        else None,
        run=_task_run(),
    )


@bp.get("/campaigns/<int:id>/activity")
def campaign_activity(id: int) -> str:
    """Etkinlik günlüğü parçası (çalışan kampanyada HTMX ile yenilenir)."""
    return render_template("outreach/_activity.html", campaign=campaigns.get_campaign(current_user.id, id))


@bp.route("/campaigns/<int:id>/edit", methods=["GET", "POST"])
def campaign_edit(id: int) -> Page:
    item = campaigns.get_campaign(current_user.id, id)
    form = CampaignForm(obj=item)
    _campaign_choices(form)
    if request.method == "GET" and item.start_at:
        form.start_at.data = to_user_tz(item.start_at, current_user.timezone).replace(tzinfo=None)
    if form.validate_on_submit():
        try:
            campaigns.update_campaign(current_user.id, item.id, _campaign_input(form))
        except DomainError as exc:
            flash(exc.message, "danger")
        else:
            flash("Kampanya ayarları kaydedildi.", "success")
            return redirect(url_for("outreach.campaign", id=item.id))
    return render_template(
        "outreach/campaign_edit.html",
        form=form,
        campaign=item,
        editable=item.status in campaigns.EDITABLE_STATUSES,
    ), (400 if form.is_submitted() else 200)


@bp.post("/campaigns/<int:id>/start")
def campaign_start(id: int) -> Response:
    item = campaigns.start_campaign(current_user.id, id)
    if item.status == CampaignStatus.SCHEDULED:
        flash("Kampanya zamanlandı; başlangıç saatinde kendiliğinden başlayacak.", "success")
    else:
        flash("Kampanya başlatıldı. İlk tur bir dakika içinde gönderilir.", "success")
    return redirect(url_for("outreach.campaign", id=id))


@bp.post("/campaigns/<int:id>/pause")
def campaign_pause(id: int) -> Response:
    campaigns.pause_campaign(current_user.id, id)
    flash("Kampanya duraklatıldı. Bekleyen iletiler sırada kalıyor.", "info")
    return redirect(url_for("outreach.campaign", id=id))


@bp.post("/campaigns/<int:id>/resume")
def campaign_resume(id: int) -> Response:
    campaigns.resume_campaign(current_user.id, id)
    flash("Kampanya sürdürülüyor.", "success")
    return redirect(url_for("outreach.campaign", id=id))


@bp.post("/campaigns/<int:id>/stop")
def campaign_stop(id: int) -> Response:
    cancelled = campaigns.stop_campaign(current_user.id, id)
    flash(f"Kampanya durduruldu; bekleyen {cancelled} ileti iptal edildi.", "info")
    return redirect(url_for("outreach.campaign", id=id))


@bp.post("/campaigns/<int:id>/send-now")
def campaign_send_now(id: int) -> Response:
    item = campaigns.get_campaign(current_user.id, id)
    run = start_task(
        current_user.id,
        "outreach.send_now",
        f"Şimdi gönder: {item.name}",
        tasks.send_now_task,
        campaign_id=item.id,
    )
    return redirect(url_for("outreach.campaign", id=item.id, run=run.id))


@bp.post("/campaigns/<int:id>/delete")
def campaign_delete(id: int) -> Response:
    campaigns.delete_campaign(current_user.id, id)
    flash("Kampanya silindi. Gönderim geçmişi “Alıcılar” sayfasında duruyor.", "info")
    return redirect(url_for("outreach.index"))


# --- Alıcılar: kuyruk ve geçmiş -------------------------------------------------------------------


@bp.get("/recipients")
def recipients() -> str:
    state = request.args.get("state", "")
    q = request.args.get("q", "").strip()
    campaign_id = _id_arg(request.args, "campaign_id")
    selected = campaigns.get_campaign(current_user.id, campaign_id) if campaign_id else None
    page = paginate(
        campaigns.messages_query(current_user.id, campaign_id=campaign_id, state=state, q=q),
        default_per_page=50,
    )
    return render_template(
        "outreach/recipients.html",
        page=page,
        state=state,
        q=q,
        campaign=selected,
        counts=campaigns.message_filter_counts(current_user.id, campaign_id),
        filters=campaigns.MESSAGE_FILTERS,
        run=_task_run(),
    )


@bp.post("/messages/bulk")
def messages_bulk() -> Response:
    """Seçili iletilerde toplu işlem. Yabancı kimlikler servis katmanında ayıklanır."""
    ids = list(_ints(request.form.getlist("ids")))
    action = request.form.get("action", "")
    fallback = url_for("outreach.recipients")
    if not ids:
        flash("Önce en az bir ileti seçin.", "warning")
        return _back(fallback)
    if action == "send":
        run = start_task(
            current_user.id,
            "outreach.send_selected",
            "Seçilenleri şimdi gönder",
            tasks.send_selected_task,
            message_ids=ids,
        )
        return redirect(_with_run(safe_next_url(request.form.get("next"), fallback), run.id))
    handlers = {
        "requeue": (campaigns.requeue_messages, "{n} ileti yeniden sıraya alındı."),
        "cancel": (campaigns.cancel_messages, "{n} ileti iptal edildi."),
        "mark_sent": (campaigns.mark_messages_sent, "{n} ileti gönderildi olarak işaretlendi."),
        "suppress": (campaigns.suppress_message_addresses, "{n} adres gönderilmeyecekler listesine eklendi."),
        "mark_replied": (replies.mark_many_replied, "{n} ileti “yanıt geldi” olarak işaretlendi."),
        "delete_mailbox": (campaigns.delete_mailbox_records, "{n} eski yazışma kaydı silindi."),
    }
    if action not in handlers:
        raise DomainError("Bilinmeyen işlem.", code="bulk_action")
    handler, message = handlers[action]
    changed = handler(current_user.id, ids)
    if changed:
        flash(message.format(n=changed), "success")
    else:
        flash("Seçilen iletilerin hiçbiri bu işleme uygun değil.", "warning")
    return _back(fallback)


@bp.post("/messages/<int:id>/replied")
def message_replied(id: int) -> Response:
    replies.mark_replied(current_user.id, id)
    flash("İleti “yanıt geldi” olarak işaretlendi.", "success")
    return _back(url_for("outreach.replies"))


@bp.post("/messages/<int:id>/unreplied")
def message_unreplied(id: int) -> Response:
    replies.unmark_replied(current_user.id, id)
    flash("Yanıt işareti kaldırıldı.", "info")
    return _back(url_for("outreach.replies"))


# --- Yanıtlar -------------------------------------------------------------------------------------


@bp.get("/replies", endpoint="replies")
def replies_view() -> str:
    view = request.args.get("view", "replied")
    if view not in REPLY_VIEWS:
        view = "replied"
    q = request.args.get("q", "").strip()
    page = paginate(campaigns.messages_query(current_user.id, state=view, q=q), default_per_page=25)
    counts = campaigns.message_filter_counts(current_user.id)
    counts["auto_reply"] = service.count(
        campaigns.messages_query(current_user.id, state="auto_reply").order_by(None)
    )
    return render_template(
        "outreach/replies.html",
        page=page,
        view=view,
        views=REPLY_VIEWS,
        q=q,
        counts=counts,
        accounts=service.list_accounts(current_user.id),
        run=_task_run(),
    )


@bp.post("/replies/check")
def check_replies() -> Response:
    run = start_task(
        current_user.id, "outreach.check_replies", "Yanıtları kontrol et", tasks.check_replies_task
    )
    return redirect(url_for("outreach.replies", run=run.id))


@bp.post("/replies/scan-sent")
def scan_sent() -> Response:
    account = service.get_account(current_user.id, _id_arg(request.form, "account_id") or 0)
    days = min(max(request.form.get("days", type=int) or 365, 1), 3650)
    run = start_task(
        current_user.id,
        "outreach.scan_sent",
        f"Daha önce yazdıklarım: {account.email}",
        tasks.scan_sent_task,
        account_id=account.id,
        days=days,
    )
    return redirect(url_for("outreach.replies", run=run.id))


# --- Şablonlar ve ekler ---------------------------------------------------------------------------


def _attachment_ids() -> tuple[int, ...]:
    return _ints(request.form.getlist("attachment_ids"))


def _template_input(form: TemplateForm) -> template_service.TemplateInput:
    return template_service.TemplateInput(
        name=form.name.data or "",
        subject=form.subject.data or "",
        body=form.body.data or "",
        language=form.language.data,
        is_default=bool(form.is_default.data),
        attachment_ids=_attachment_ids(),
    )


def _template_form_page(form: TemplateForm, template: Any, selected: set[int]) -> Page:
    return render_template(
        "outreach/template_form.html",
        form=form,
        template=template,
        attachments=template_service.list_attachments(current_user.id),
        selected=selected,
        variables=rendering.VARIABLES,
        companies=template_service.preview_companies(current_user.id),
        unknown=rendering.unknown_variables(form.subject.data or "", form.body.data or ""),
    ), (400 if form.is_submitted() else 200)


@bp.get("/templates")
def templates() -> str:
    q = request.args.get("q", "").strip()
    page = paginate(template_service.templates_query(current_user.id, q), default_per_page=25)
    attachments = template_service.list_attachments(current_user.id)
    return render_template(
        "outreach/templates.html",
        page=page,
        q=q,
        attachments=attachments,
        missing={item.id for item in attachments if not template_service.attachment_exists(item)},
    )


@bp.route("/templates/new", methods=["GET", "POST"])
def template_new() -> Page:
    form = TemplateForm()
    if form.validate_on_submit():
        try:
            template = template_service.create_template(current_user.id, _template_input(form))
        except DomainError as exc:
            flash(exc.message, "danger")
        else:
            flash("Şablon kaydedildi.", "success")
            return redirect(url_for("outreach.template_detail", id=template.id))
    return _template_form_page(form, None, set(_attachment_ids()))


@bp.get("/templates/<int:id>")
def template_detail(id: int) -> str:
    """Şablon sayfası. Yayınlanmış şablonu başkası da salt-okunur görür (ekler ve kullanım bilgisi hariç)."""
    template = template_service.get_visible_template(current_user.id, id)
    is_owner = template.user_id == current_user.id
    company_id = _id_arg(request.args, "company_id")
    return render_template(
        "outreach/template_detail.html",
        template=template,
        is_owner=is_owner,
        preview=template_service.preview(
            current_user.id,
            template.subject,
            template.body,
            company_id=company_id,
            language=template.language,
        ),
        companies=template_service.preview_companies(current_user.id),
        company_id=company_id,
        usage=template_service.template_usage(current_user.id, template.id) if is_owner else None,
        missing=template_service.missing_attachments(template) if is_owner else [],
        unknown=rendering.unknown_variables(template.subject, template.body),
        opening_run=_opening_run(company_id) if is_owner else None,
        can_suggest_opening=is_owner and endpoint_exists("cover_letters.new"),
    )


def _opening_run(company_id: int | None) -> TaskRun | None:
    """`?run=`: bu şirket için istenmiş giriş cümlesi önerisi (başka türde ya da başka şirketin işi değil)."""
    run = _task_run()
    if run is None or run.kind != OPENING_KIND:
        return None
    if not run.is_active and (run.result or {}).get("company_id") != company_id:
        return None
    return run


@bp.post("/templates/<int:id>/opening")
def template_opening(id: int) -> Response:
    """Seçilen şirket için giriş cümlesi önerisi ister. Öneri görevde hazırlanır ve yalnız gösterilir."""
    template = template_service.get_template(current_user.id, id)
    company = get_owned_or_404(Company, _id_arg(request.form, "company_id") or 0)
    run = start_task(
        current_user.id,
        OPENING_KIND,
        f"Giriş cümlesi önerisi: {company.name}",
        tasks.suggest_opening_task,
        company_id=company.id,
        language=str(template.language),
    )
    return redirect(url_for("outreach.template_detail", id=template.id, company_id=company.id, run=run.id))


@bp.route("/templates/<int:id>/edit", methods=["GET", "POST"])
def template_edit(id: int) -> Page:
    template = template_service.get_template(current_user.id, id)
    form = TemplateForm(obj=template)
    if request.method == "GET":
        form.language.data = str(template.language)
    if form.validate_on_submit():
        try:
            template_service.update_template(current_user.id, template.id, _template_input(form))
        except DomainError as exc:
            flash(exc.message, "danger")
        else:
            flash("Şablon kaydedildi.", "success")
            return redirect(url_for("outreach.template_detail", id=template.id))
    selected = set(_attachment_ids()) if form.is_submitted() else {item.id for item in template.attachments}
    return _template_form_page(form, template, selected)


@bp.post("/templates/preview")
def template_preview() -> str:
    """Canlı önizleme parçası: kaydedilmemiş konu ve metni seçilen şirkete göre çevirir (yazma yapmaz)."""
    preview = template_service.preview(
        current_user.id,
        request.form.get("subject", "")[:300],
        request.form.get("body", "")[:20000],
        company_id=_id_arg(request.form, "preview_company_id"),
        language=request.form.get("language", "tr"),
    )
    return render_template("outreach/_preview.html", preview=preview)


@bp.post("/templates/<int:id>/duplicate")
def template_duplicate(id: int) -> Response:
    copy = template_service.duplicate_template(current_user.id, id)
    flash("Şablonun bir kopyası oluşturuldu.", "success")
    return redirect(url_for("outreach.template_edit", id=copy.id))


@bp.post("/templates/<int:id>/default")
def template_default(id: int) -> Response:
    template_service.set_default(current_user.id, id)
    flash("Varsayılan şablon değişti.", "success")
    return _back(url_for("outreach.templates"))


@bp.post("/templates/<int:id>/delete")
def template_delete(id: int) -> Response:
    template_service.delete_template(current_user.id, id)
    flash("Şablon silindi.", "info")
    return redirect(url_for("outreach.templates"))


@bp.post("/attachments")
def attachment_upload() -> Response:
    attachment = template_service.upload_attachment(current_user.id, request.files.get("file"))
    flash(f"“{attachment.filename}” yüklendi. Şablonu düzenleyerek ekleyebilirsiniz.", "success")
    return _back(url_for("outreach.templates"))


@bp.get("/attachments/<int:id>/download")
def attachment_download(id: int) -> Response:
    attachment = template_service.get_attachment(current_user.id, id)
    path = files.resolve(current_user.id, template_service.ATTACHMENT_AREA, attachment.stored_name)
    return send_file(path, download_name=attachment.filename, as_attachment=True, mimetype=attachment.mime)


@bp.post("/attachments/<int:id>/delete")
def attachment_delete(id: int) -> Response:
    used_by = template_service.delete_attachment(current_user.id, id)
    if used_by:
        flash(f"Ek silindi ve {used_by} şablondan çıkarıldı.", "info")
    else:
        flash("Ek silindi.", "info")
    return _back(url_for("outreach.templates"))


# --- Posta hesapları ------------------------------------------------------------------------------


@bp.get("/accounts")
def accounts() -> str:
    quotas = service.quotas(current_user.id)
    return render_template(
        "outreach/accounts.html",
        quotas=quotas,
        unusable={item.account.id for item in quotas if not service.password_usable(item.account)},
        usage=service.active_campaign_counts(current_user.id),
        run=_task_run(),
    )


@bp.route("/accounts/new", methods=["GET", "POST"])
def account_new() -> Page:
    form = NewAccountForm()
    if form.validate_on_submit():
        try:
            service.create_account(current_user.id, form.to_input())
        except DomainError as exc:
            flash(exc.message, "danger")
        else:
            flash("Posta hesabı eklendi. Bağlantıyı sınamayı unutmayın.", "success")
            return redirect(url_for("outreach.accounts"))
    return render_template(
        "outreach/account_form.html", form=form, account=None, preset_json=json.dumps(service.GMAIL_PRESET)
    ), (400 if form.is_submitted() else 200)


@bp.route("/accounts/<int:id>/edit", methods=["GET", "POST"])
def account_edit(id: int) -> Page:
    account = service.get_account(current_user.id, id)
    form = AccountForm(obj=account)
    if form.validate_on_submit():
        try:
            service.update_account(current_user.id, account.id, form.to_input())
        except DomainError as exc:
            flash(exc.message, "danger")
        else:
            flash("Posta hesabı kaydedildi.", "success")
            return redirect(url_for("outreach.accounts"))
    return render_template(
        "outreach/account_form.html", form=form, account=account, preset_json=json.dumps(service.GMAIL_PRESET)
    ), (400 if form.is_submitted() else 200)


@bp.post("/accounts/<int:id>/test")
def account_test(id: int) -> Response:
    """Bağlantı sınaması: yalnız kayıtlı parola ve kayıtlı sunucu kullanılır; istekten değer alınmaz."""
    account = service.get_account(current_user.id, id)
    run = start_task(
        current_user.id,
        "outreach.verify_connection",
        f"Bağlantıyı sına: {account.email}",
        tasks.verify_connection_task,
        account_id=account.id,
    )
    return redirect(url_for("outreach.accounts", run=run.id))


@bp.post("/accounts/<int:id>/delete")
def account_delete(id: int) -> Response:
    paused = service.delete_account(current_user.id, id)
    if paused:
        flash(f"Posta hesabı silindi; bu hesabı kullanan {paused} kampanya duraklatıldı.", "warning")
    else:
        flash("Posta hesabı silindi.", "info")
    return redirect(url_for("outreach.accounts"))


# --- Gönderilmeyecekler ---------------------------------------------------------------------------


@bp.get("/suppressions")
def suppressions() -> str:
    q = request.args.get("q", "").strip()
    page = paginate(service.suppressions_query(current_user.id, q), default_per_page=50)
    return render_template("outreach/suppressions.html", page=page, q=q, form=SuppressionForm())


@bp.post("/suppressions")
def suppression_add() -> Page:
    form = SuppressionForm()
    if form.validate_on_submit():
        try:
            service.add_suppression(current_user.id, form.target.data, form.reason.data or "")
        except DomainError as exc:
            form_error(form, exc, "target")
        else:
            flash("Listeye eklendi. Bu hedefe artık e-posta gönderilmeyecek.", "success")
            return redirect(url_for("outreach.suppressions"))
    page = paginate(service.suppressions_query(current_user.id), default_per_page=50)
    return render_template("outreach/suppressions.html", page=page, q="", form=form), 400


@bp.post("/suppressions/<int:id>/delete")
def suppression_delete(id: int) -> Response:
    service.delete_suppression(current_user.id, id)
    flash("Listeden çıkarıldı.", "info")
    return redirect(url_for("outreach.suppressions"))

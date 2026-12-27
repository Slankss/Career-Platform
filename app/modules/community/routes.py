"""Topluluk uçları. Yayınla/kaldır/kopyala her tür için ortaktır ve yalnız POST kabul eder."""

from __future__ import annotations

from typing import Any

from flask import flash, jsonify, redirect, render_template, request, url_for
from flask_login import current_user
from werkzeug.wrappers import Response

from app.core.pagination import paginate
from app.core.text import normalize_ws
from app.modules.community import bp, service
from app.modules.community.registry import PublishableKind, kinds
from app.web import endpoint_exists, is_htmx, safe_next_url, wants_json

PER_PAGE = 24
CONFIRM_MESSAGE_LENGTH = 400


def _detail_url(entry: PublishableKind, obj: Any) -> str:
    return _record_url(entry, obj.id) or url_for("community.index")


def _record_url(entry: PublishableKind, record_id: int) -> str | None:
    """Türün kendi ayrıntı sayfası; modül o ucu henüz sunmuyorsa None (bağlantı gizlenir)."""
    if entry.detail_endpoint and endpoint_exists(entry.detail_endpoint):
        return url_for(entry.detail_endpoint, **{entry.detail_arg: record_id})
    return None


def _respond(entry: PublishableKind, obj: Any, *, fragment: bool = True) -> Response | str:
    if is_htmx() and fragment:
        raw_next = (request.form.get("next") or "").strip()
        return render_template(
            "community/_publish_button.html",
            kind=entry.kind,
            obj=obj,
            # Yalnız site içi adres geri taşınır; onay metni kaçışla, sınırlı uzunlukta gösterilir.
            next_url=raw_next if raw_next and safe_next_url(raw_next, default="") == raw_next else None,
            confirm_message=normalize_ws(request.form.get("confirm_message"))[:CONFIRM_MESSAGE_LENGTH]
            or None,
        )
    if wants_json():
        return jsonify(
            {
                "ok": True,
                "kind": entry.kind,
                "id": obj.id,
                "visibility": str(obj.visibility),
                "url": _detail_url(entry, obj),
            }
        )
    return redirect(safe_next_url(request.form.get("next"), default=_detail_url(entry, obj)))


def _listing(template: str, *, owner_id: int | None) -> str:
    """Yayınlananlar ve "Yayınladıklarım" aynı listeyi kullanır; ikincisi sahibine göre süzülür."""
    counts = service.published_counts(owner_id)
    entry = service.default_kind(counts, request.args.get("kind"))
    query = service.clean_query(request.args.get("q"))
    sort = service.clean_sort(request.args.get("sort"))
    page = None
    cards: list[service.Card] = []
    if entry is not None:
        page = paginate(service.browse_query(entry, query, sort, owner_id), default_per_page=PER_PAGE)
        cards = service.build_cards(entry, page.items, current_user.id)
    return render_template(
        template,
        kinds=kinds(),
        counts=counts,
        entry=entry,
        page=page,
        cards=cards,
        q=query,
        sort=sort,
        sorts=service.SORTS,
        record_url=_record_url,
    )


@bp.get("/")
def index() -> str:
    """Yayınlananlar: tür sekmeleri, arama, sıralama ve kopyalama."""
    return _listing("community/index.html", owner_id=None)


@bp.get("/mine")
def mine() -> str:
    """Kullanıcının kendi yayınladıkları; buradan yayından kaldırılır."""
    return _listing("community/mine.html", owner_id=current_user.id)


@bp.get("/<kind>/<int:id>")
def preview(kind: str, id: int) -> str:
    """Salt-okunur önizleme: yalnız türün başlığı ve özeti gösterilir."""
    card = service.get_card(current_user.id, kind, id)
    return render_template(
        "community/preview.html",
        card=card,
        detail_url=_record_url(card.kind, card.id),
        copy_url=_record_url(card.kind, card.my_copy_id) if card.my_copy_id else None,
    )


@bp.post("/<kind>/<int:id>/publish")
def publish(kind: str, id: int) -> Response | str:
    entry = service.require_kind(kind)
    return _respond(entry, service.publish(current_user.id, kind, id))


@bp.post("/<kind>/<int:id>/unpublish")
def unpublish(kind: str, id: int) -> Response | str:
    entry = service.require_kind(kind)
    return _respond(entry, service.unpublish(current_user.id, kind, id))


@bp.post("/<kind>/<int:id>/clone")
def clone(kind: str, id: int) -> Response | str:
    entry = service.require_kind(kind)
    copy = service.clone(current_user.id, kind, id, force=request.form.get("force") == "1")
    if is_htmx():
        # Kopya başka bir sayfadadır; parça yerine oraya yönlendir.
        response = Response(status=204)
        response.headers["HX-Redirect"] = _detail_url(entry, copy)
        return response
    if not wants_json():
        flash(f"“{entry.title_of(copy)}” çalışma alanınızda.", "success")
    return _respond(entry, copy, fragment=False)

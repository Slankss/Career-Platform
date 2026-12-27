"""Yayınlanabilir tür kaydı.

Modül `init_app` içinde türünü kaydeder:

    register_publishable(kind="company", model=Company, label="Şirket", icon="building-2",
                         title_attr="name", summary_fn=company_summary,
                         detail_endpoint="companies.detail", clone_fn=clone_company)

`clone_fn(obj, user_id) -> yeni kayıt`: kopyayı oluşturup oturuma ekler, commit ETMEZ; köken alanlarını
(`origin_id`, `origin_user_id`, `visibility`) `community.service.clone` doldurur.

İsteğe bağlı `preview_fn(obj) -> [(etiket, düz metin), ...]`: Topluluk önizleme sayfasında kopyalamadan
önce gösterilecek, paylaşılması güvenli alanlar. Değerler düz metindir ve kaçışla gösterilir.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

from app.db import PublishableMixin

CloneFn = Callable[[Any, int], Any]
SummaryFn = Callable[[Any], str]
PreviewFn = Callable[[Any], Iterable[tuple[str, Any]]]


@dataclass(frozen=True, slots=True)
class PublishableKind:
    kind: str
    model: type[Any]
    label: str
    icon: str = "file"
    #: Liste ve bildirimlerde başlık olarak gösterilecek nitelik.
    title_attr: str = "name"
    #: Topluluk listesinde başlığın altında görünen kısa özet (sır ve kişisel not içermemeli).
    summary_fn: SummaryFn | None = None
    #: Salt-okunur ayrıntı sayfası; `url_for(detail_endpoint, **{detail_arg: obj.id})`.
    detail_endpoint: str | None = None
    detail_arg: str = "id"
    clone_fn: CloneFn | None = None
    label_plural: str = ""
    #: İsteğe bağlı: Topluluk önizlemesinde gösterilecek (etiket, düz metin) alanları. Yalnız paylaşılması
    #: güvenli alanlar verilir; özel not, gönderim geçmişi ve kişisel veri verilmez.
    preview_fn: PreviewFn | None = None

    def title_of(self, obj: Any) -> str:
        return str(getattr(obj, self.title_attr, "") or f"{self.label} #{obj.id}")

    def summary_of(self, obj: Any) -> str:
        return self.summary_fn(obj) if self.summary_fn else ""

    def preview_of(self, obj: Any) -> list[tuple[str, str]]:
        """Önizleme alanları; boş değerler atılır. Tür `preview_fn` vermediyse boş liste."""
        if self.preview_fn is None:
            return []
        return [(str(label), str(value)) for label, value in self.preview_fn(obj) if value]


_kinds: dict[str, PublishableKind] = {}


def register_publishable(
    *,
    kind: str,
    model: type[Any],
    label: str,
    icon: str = "file",
    title_attr: str = "name",
    summary_fn: SummaryFn | None = None,
    detail_endpoint: str | None = None,
    detail_arg: str = "id",
    clone_fn: CloneFn | None = None,
    label_plural: str = "",
    preview_fn: PreviewFn | None = None,
) -> PublishableKind:
    """Türü kaydeder (aynı `kind` yeniden kaydedilirse üzerine yazılır)."""
    if not (isinstance(model, type) and issubclass(model, PublishableMixin)):
        raise TypeError(f"{model!r} PublishableMixin kullanmıyor; yayınlanamaz.")
    if not hasattr(model, title_attr):
        raise ValueError(f"{model.__name__} modelinde {title_attr!r} alanı yok.")
    entry = PublishableKind(
        kind=kind,
        model=model,
        label=label,
        icon=icon,
        title_attr=title_attr,
        summary_fn=summary_fn,
        detail_endpoint=detail_endpoint,
        detail_arg=detail_arg,
        clone_fn=clone_fn,
        label_plural=label_plural or label,
        preview_fn=preview_fn,
    )
    _kinds[kind] = entry
    return entry


def get_kind(kind: str) -> PublishableKind | None:
    return _kinds.get(kind)


def kinds() -> list[PublishableKind]:
    return list(_kinds.values())


def kind_of(obj: Any) -> PublishableKind | None:
    """Nesnenin kayıtlı türü (yoksa None)."""
    for entry in _kinds.values():
        if isinstance(obj, entry.model):
            return entry
    return None


def unregister(kind: str) -> None:
    _kinds.pop(kind, None)


def reset() -> None:
    """Tüm kayıtları siler (yalnız testler için)."""
    _kinds.clear()

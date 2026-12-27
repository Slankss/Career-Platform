"""Düzenleyici ekranının görünüm modeli: bölüm listesi ve seçili bölümün form alanları."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from app.models.cv import Resume
from app.modules.cv import sections, service
from app.modules.cv.schema import ResumeData
from app.modules.cv.sections import FieldSpec


@dataclass(frozen=True, slots=True)
class NavItem:
    key: str
    label: str
    icon: str
    count: int | None = None
    hidden: bool = False
    custom: bool = False
    #: Kişisel bilgiler her zaman en üsttedir; taşınmaz ve gizlenmez.
    fixed: bool = False


@dataclass(frozen=True, slots=True)
class ItemView:
    index: int
    title: str
    values: dict[str, str]


@dataclass(slots=True)
class PanelView:
    key: str
    label: str
    kind: str  # basics | summary | list | custom
    icon: str
    hint: str = ""
    item_label: str = "Kayıt"
    fields: tuple[FieldSpec, ...] = ()
    items: list[ItemView] = field(default_factory=list)
    values: dict[str, str] = field(default_factory=dict)
    profiles: list[ItemView] = field(default_factory=list)
    hidden: bool = False


def _text(value: Any, spec: FieldSpec) -> str:
    if isinstance(value, list):
        return ("\n" if spec.kind == "lines" else ", ").join(str(item) for item in value)
    return "" if value is None else str(value)


def _values(item: Any, fields: tuple[FieldSpec, ...]) -> dict[str, str]:
    return {spec.name: _text(getattr(item, spec.name, ""), spec) for spec in fields}


def _items(rows: list[Any], fields: tuple[FieldSpec, ...], title_fields: tuple[str, ...]) -> list[ItemView]:
    views = []
    for index, row in enumerate(rows):
        values = _values(row, fields)
        title = " · ".join(values[name] for name in title_fields if values.get(name))
        views.append(ItemView(index, title, values))
    return views


def nav_items(resume: Resume, model: ResumeData) -> list[NavItem]:
    items = [NavItem(sections.BASICS_KEY, sections.UI_LABELS[sections.BASICS_KEY], "id-card", fixed=True)]
    for key in model.ordered_sections(service.template_order(resume)):
        hidden = model.is_hidden(key)
        if sections.is_custom(key):
            custom = model.custom_section(sections.custom_id(key))
            if custom is not None:
                label = custom.title or "Adsız bölüm"
                items.append(
                    NavItem(key, label, sections.CUSTOM_ICON, len(custom.items), hidden, custom=True)
                )
        elif key == sections.SUMMARY_KEY:
            items.append(NavItem(key, sections.UI_LABELS[key], sections.UI_ICONS[key], None, hidden))
        else:
            items.append(
                NavItem(
                    key, sections.UI_LABELS[key], sections.UI_ICONS[key], len(getattr(model, key)), hidden
                )
            )
    return items


def panel_for(model: ResumeData, key: str) -> PanelView | None:
    """Seçili bölümün formu; bilinmeyen anahtar için None."""
    if key == sections.BASICS_KEY:
        basics = model.basics
        values = {
            **_values(basics, sections.BASICS_FIELDS),
            **_values(basics.location, sections.LOCATION_FIELDS),
        }
        return PanelView(
            key,
            sections.UI_LABELS[key],
            "basics",
            sections.UI_ICONS[key],
            values=values,
            profiles=_items(list(basics.profiles), sections.PROFILE_FIELDS, ("network", "username")),
        )
    if key == sections.SUMMARY_KEY:
        return PanelView(
            key,
            sections.UI_LABELS[key],
            "summary",
            sections.UI_ICONS[key],
            hint="İki üç cümle: alanınız, deneyim süreniz ve en güçlü yanlarınız.",
            values={"summary": model.basics.summary},
            hidden=model.is_hidden(key),
        )
    if key in sections.SECTIONS:
        spec = sections.SECTIONS[key]
        return PanelView(
            key,
            spec.label,
            "list",
            spec.icon,
            hint=spec.hint,
            item_label=spec.item_label,
            fields=spec.fields,
            items=_items(list(getattr(model, key)), spec.fields, spec.title_fields),
            hidden=model.is_hidden(key),
        )
    if sections.is_custom(key):
        custom = model.custom_section(sections.custom_id(key))
        if custom is None:
            return None
        return PanelView(
            key,
            custom.title or "Adsız bölüm",
            "custom",
            sections.CUSTOM_ICON,
            hint="Standart bölümlere sığmayan içerik için: kurslar, hobiler, üyelikler gibi.",
            fields=sections.CUSTOM_FIELDS,
            items=_items(list(custom.items), sections.CUSTOM_FIELDS, ("title", "subtitle")),
            values={"title": custom.title},
            hidden=model.is_hidden(key),
        )
    return None

"""Gezinme, komut paleti, palet arama sağlayıcıları ve durum çubuğu kayıtları.

Modüller `__init__.py` içinde `NAV` ve `COMMANDS` tanımlar; yükleyici bunları buraya kaydeder.
Arama ve durum sağlayıcıları modülün `init_app` işlevinde kaydedilir. Kayıtlar anahtarla tekildir.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from app.core.text import tr_sort_key

#: Etkinlik çubuğu kümeleri (docs/DESIGN.md bölüm 2.1), gösterim sırasıyla.
NAV_GROUPS: tuple[tuple[str, str], ...] = (
    ("general", "Genel"),
    ("discover", "Keşif"),
    ("apply", "Başvuru"),
    ("outreach", "İletişim ve hazırlık"),
    ("bottom", "Hesap"),
)
_GROUP_KEYS = tuple(key for key, _ in NAV_GROUPS)

#: Komut paleti kümeleri.
COMMAND_GROUPS: tuple[str, ...] = ("Git", "Oluştur", "Outreach", "Görünüm", "Hesap")


@dataclass(frozen=True, slots=True)
class NavLink:
    """Bağlam kenar çubuğu bağlantısı."""

    label: str
    endpoint: str
    icon: str | None = None
    kwargs: Mapping[str, Any] = field(default_factory=dict)
    #: Aktiflik eşleşmesi için uç adları; boşsa yalnız `endpoint`.
    match: tuple[str, ...] = ()
    admin_only: bool = False


@dataclass(frozen=True, slots=True)
class NavEntry:
    """Bir modülün gezinme girdisi.

    `in_activity_bar=False` olan modül (ör. ATS) etkinlik çubuğunda görünmez; `parent` verdiği
    modülün kenar çubuğunu kullanır ve o modül aktif sayılır.
    """

    key: str
    label: str
    icon: str
    endpoint: str
    group: str = "general"
    order: int = 100
    links: tuple[NavLink, ...] = ()
    admin_only: bool = False
    in_activity_bar: bool = True
    parent: str | None = None
    #: Mobil alt sekme çubuğundaki sıra (1-4); None ise "Daha fazla" sayfasında listelenir.
    mobile_tab: int | None = None
    #: "g p" biçiminde klavye kısayolu.
    shortcut: str | None = None

    def __post_init__(self) -> None:
        if self.group not in _GROUP_KEYS:
            raise ValueError(f"Bilinmeyen gezinme kümesi: {self.group!r}")


@dataclass(frozen=True, slots=True)
class Command:
    """Komut paleti satırı. `endpoint` bir sayfaya götürür; `method="POST"` ise CSRF'li form gönderilir.

    `action` sunucuya gitmeyen arayüz eylemidir (ör. "theme:light"); `static/js/app.js` yorumlar.
    `confirm` doluysa palet ikinci bir onay satırı gösterir.
    """

    id: str
    label: str
    endpoint: str | None = None
    kwargs: Mapping[str, Any] = field(default_factory=dict)
    group: str = "Git"
    icon: str | None = None
    shortcut: str | None = None
    keywords: tuple[str, ...] = ()
    method: str = "GET"
    confirm: str | None = None
    action: str | None = None
    admin_only: bool = False


@dataclass(frozen=True, slots=True)
class SearchResult:
    """Palet varlık araması sonucu."""

    label: str
    url: str
    kind: str
    icon: str | None = None
    detail: str | None = None


@dataclass(frozen=True, slots=True)
class SearchProvider:
    key: str
    label: str
    fn: Callable[[int, str, int], Iterable[SearchResult]]
    #: Palet önek kipi: "@" şirket, "#" başvuru/ilan; None ise yalnız öneksiz aramada çalışır.
    prefix: str | None = None
    icon: str | None = None


@dataclass(frozen=True, slots=True)
class StatusItem:
    """Durum çubuğu öğesi. `tone` bir renk tokenıdır (ör. "syn-green")."""

    key: str
    label: str
    value: str | None = None
    icon: str | None = None
    tone: str = "syn-gray"
    url: str | None = None
    title: str | None = None


@dataclass(frozen=True, slots=True)
class StatusProvider:
    key: str
    fn: Callable[[int], StatusItem | Iterable[StatusItem] | None]
    order: int = 100


_nav: dict[str, NavEntry] = {}
_commands: dict[str, Command] = {}
_search_providers: dict[str, SearchProvider] = {}
_status_providers: dict[str, StatusProvider] = {}


def register_nav(entry: NavEntry) -> None:
    _nav[entry.key] = entry


def register_command(command: Command) -> None:
    _commands[command.id] = command


def register_commands(commands: Iterable[Command]) -> None:
    for command in commands:
        register_command(command)


def register_search_provider(
    key: str,
    fn: Callable[[int, str, int], Iterable[SearchResult]],
    *,
    label: str,
    prefix: str | None = None,
    icon: str | None = None,
) -> None:
    """`fn(user_id, query, limit) -> Iterable[SearchResult]`; yalnız kullanıcının görebildiği kayıtlar."""
    _search_providers[key] = SearchProvider(key=key, label=label, fn=fn, prefix=prefix, icon=icon)


def register_status_provider(
    key: str, fn: Callable[[int], StatusItem | Iterable[StatusItem] | None], *, order: int = 100
) -> None:
    """`fn(user_id) -> StatusItem | liste | None`; her istekte çağrılır, ucuz olmalıdır."""
    _status_providers[key] = StatusProvider(key=key, fn=fn, order=order)


def _allowed(item: Any, is_admin: bool) -> bool:
    return is_admin or not getattr(item, "admin_only", False)


def nav_entries(is_admin: bool = False) -> list[NavEntry]:
    """Kayıtlı tüm girdiler (etkinlik çubuğunda görünmeyenler dahil), küme ve sıra düzeninde."""
    entries = [e for e in _nav.values() if _allowed(e, is_admin)]
    return sorted(entries, key=lambda e: (_GROUP_KEYS.index(e.group), e.order, e.label))


def nav_groups(is_admin: bool = False) -> list[tuple[str, str, list[NavEntry]]]:
    """Etkinlik çubuğu: `(küme anahtarı, Türkçe etiket, girdiler)` listesi; boş kümeler atlanır."""
    groups: list[tuple[str, str, list[NavEntry]]] = []
    for key, label in NAV_GROUPS:
        entries = [e for e in nav_entries(is_admin) if e.group == key and e.in_activity_bar]
        if entries:
            groups.append((key, label, entries))
    return groups


def mobile_tabs(is_admin: bool = False) -> list[NavEntry]:
    """Mobil alt sekme çubuğunun ilk dört öğesi (beşincisi "Daha fazla" düğmesidir)."""
    tabs = [e for e in nav_entries(is_admin) if e.mobile_tab is not None and e.in_activity_bar]
    return sorted(tabs, key=lambda e: e.mobile_tab or 0)


def mobile_more(is_admin: bool = False) -> list[NavEntry]:
    """ "Daha fazla" sayfasında listelenen modüller."""
    return [e for e in nav_entries(is_admin) if e.mobile_tab is None and e.in_activity_bar]


def get_nav(key: str | None) -> NavEntry | None:
    return _nav.get(key) if key else None


def active_entry(module_key: str | None) -> NavEntry | None:
    """Verilen modül için etkinlik çubuğunda aktif sayılacak girdi (ATS -> CV)."""
    entry = get_nav(module_key)
    if entry is not None and entry.parent:
        return get_nav(entry.parent) or entry
    return entry


def sidebar_links(module_key: str | None, is_admin: bool = False) -> list[NavLink]:
    """Modülün bağlam kenar çubuğu; alt modül (ATS) üst modülün bağlantılarını kullanır."""
    entry = active_entry(module_key)
    if entry is None:
        return []
    return [link for link in entry.links if _allowed(link, is_admin)]


def commands(is_admin: bool = False) -> list[Command]:
    def sort_key(command: Command) -> tuple[int, Any]:
        group = (
            COMMAND_GROUPS.index(command.group) if command.group in COMMAND_GROUPS else len(COMMAND_GROUPS)
        )
        return group, tr_sort_key(command.label)

    return sorted((c for c in _commands.values() if _allowed(c, is_admin)), key=sort_key)


def search_providers(prefix: str | None = None) -> list[SearchProvider]:
    """Öneke göre sağlayıcılar; önek yoksa hepsi."""
    providers = list(_search_providers.values())
    if prefix:
        providers = [p for p in providers if p.prefix == prefix]
    return providers


def search_prefixes() -> set[str]:
    return {p.prefix for p in _search_providers.values() if p.prefix}


def status_providers() -> list[StatusProvider]:
    return sorted(_status_providers.values(), key=lambda p: (p.order, p.key))


def reset() -> None:
    """Tüm kayıtları siler (yalnız testler için)."""
    _nav.clear()
    _commands.clear()
    _search_providers.clear()
    _status_providers.clear()

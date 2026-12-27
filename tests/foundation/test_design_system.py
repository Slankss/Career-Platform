"""Tasarım sistemi: gömülü varlıklar, ikon sprite'ı, stil kuralları, bileşen kılavuzu ve belge eşleşmesi."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from app.core import nav
from app.core.enums import STATUS_META

REPO_ROOT = Path(__file__).resolve().parents[2]
APP_ROOT = REPO_ROOT / "app"
STATIC = APP_ROOT / "static"
UI_MACROS = APP_ROOT / "templates" / "components" / "ui.html"
STYLEGUIDE_TABS = ("foundations", "components", "data", "workbench", "charts")
TURKISH_SAMPLE = "İIıi ĞğÜüŞşÖöÇç"


def _sprite_ids() -> set[str]:
    return set(re.findall(r'<symbol id="([a-z0-9-]+)"', (STATIC / "icons" / "sprite.svg").read_text("utf-8")))


def _templates() -> list[Path]:
    return sorted(APP_ROOT.rglob("templates/**/*.html"))


def _public_macros() -> list[str]:
    names = re.findall(r"{%-?\s*macro\s+([a-z_]+)\(", UI_MACROS.read_text("utf-8"))
    return [name for name in names if not name.startswith("_")]


class TestVendoredAssets:
    @pytest.mark.parametrize(
        "relative",
        [
            "vendor/bootstrap/bootstrap.min.css",
            "vendor/bootstrap/bootstrap.bundle.min.js",
            "vendor/htmx/htmx.min.js",
            "vendor/sortable/Sortable.min.js",
            "fonts/inter-latin-wght-normal.woff2",
            "fonts/inter-latin-ext-wght-normal.woff2",
            "fonts/jetbrains-mono-latin-wght-normal.woff2",
            "fonts/jetbrains-mono-latin-ext-wght-normal.woff2",
            "icons/sprite.svg",
        ],
    )
    def test_asset_is_in_the_repository(self, relative):
        path = STATIC / relative
        assert path.is_file(), relative
        assert path.stat().st_size > 1000, relative

    def test_versions_file_lists_every_package_with_licence(self):
        text = (STATIC / "vendor" / "VERSIONS.md").read_text("utf-8")
        for name in ("Bootstrap", "htmx", "SortableJS", "inter", "jetbrains-mono", "lucide-static"):
            assert name in text, name
        for licence in ("MIT", "0BSD", "SIL OFL 1.1", "ISC"):
            assert licence in text, licence
        assert re.search(r"htmx\s*\|\s*2\.", text), "htmx 2.x olmalı"

    def test_pages_load_no_external_resources(self, client, user, login):
        login(client, user)
        html = client.get("/system/styleguide").get_data(as_text=True)
        loaded = re.findall(r'<(?:script|link)[^>]+(?:src|href)="([^"]+)"', html)
        assert loaded
        assert all(url.startswith("/static/") for url in loaded), loaded


class TestFonts:
    def test_font_faces_cover_turkish_with_swap(self):
        css = (STATIC / "css" / "tokens.css").read_text("utf-8")
        faces = re.findall(r"@font-face\s*{([^}]*)}", css)
        assert len(faces) == 4
        for face in faces:
            assert "font-display: swap" in face
            assert "unicode-range" in face
            assert re.search(r"url\([\"']?\.\./fonts/[a-z-]+\.woff2", face)
        # ğ ş İ Latin Extended-A'dadır (U+0100-02BA); ı (U+0131) latin dosyasının aralığındadır.
        assert sum("U+0100-02BA" in face for face in faces) == 2
        assert sum("U+0131" in face for face in faces) == 2

    def test_styleguide_shows_the_turkish_test_string(self, client, user, login):
        login(client, user)
        html = client.get("/system/styleguide?tab=foundations").get_data(as_text=True)
        assert html.count(TURKISH_SAMPLE) >= 4
        assert '<html lang="tr"' in html


class TestIconSprite:
    def test_status_and_navigation_icons_exist(self, app):
        ids = _sprite_ids()
        wanted = {meta.icon for meta in STATUS_META.values()}
        for entry in nav.nav_entries(True):
            wanted.add(entry.icon)
            wanted.update(link.icon for link in entry.links if link.icon)
        wanted.update(command.icon for command in nav.commands(True) if command.icon)
        assert not sorted(wanted - ids)

    def test_icons_named_in_templates_and_scripts_exist(self):
        ids = _sprite_ids()
        patterns = (
            r"\b_?icon\(\"([a-z0-9-]+)\"",
            r"\b(?:action_)?icon(?:_end)?=\"([a-z0-9-]+)\"",
            r"\"icon\": \"([a-z0-9-]+)\"",
            r"iconName: \"([a-z0-9-]+)\"",
        )
        used: set[str] = set()
        sources = [*_templates(), *sorted((STATIC / "js").rglob("*.js"))]
        for path in sources:
            text = path.read_text("utf-8")
            for pattern in patterns:
                used.update(re.findall(pattern, text))
            # {"info": "info", "success": "circle-check", ...} biçimindeki ikon eşlemeleri
            for mapping in re.findall(r"\b(?:icons|ICONS) = {([^}]*)}", text):
                used.update(re.findall(r":\s*\"([a-z0-9-]+)\"", mapping))
        assert len(used) > 40
        assert not sorted(used - ids)

    def test_sprite_matches_icon_listing(self):
        listing = (STATIC / "icons" / "icons.txt").read_text("utf-8").splitlines()
        names = {line.strip() for line in listing if line.strip() and not line.startswith("#")}
        assert names == _sprite_ids()
        assert len(names) >= 150

    def test_icon_macro_references_the_sprite(self, app):
        with app.test_request_context("/"):
            html = app.jinja_env.get_template("components/ui.html").module.icon("send", label="Gönder")
        assert '<use href="/static/icons/sprite.svg#send">' in html
        assert 'role="img"' in html
        assert 'aria-label="Gönder"' in html


class TestStylesheets:
    def _component_css(self) -> list[Path]:
        return [STATIC / "css" / "app.css", *sorted((STATIC / "css" / "modules").glob("*.css"))]

    def test_no_colour_or_size_literals_outside_tokens(self):
        colour = re.compile(r"#[0-9a-fA-F]{3,8}\b|\brgba?\(|\bhsla?\(")
        size = re.compile(r"(?<![\w-])\d*\.?\d+(?:px|rem)\b")
        for path in self._component_css():
            for number, line in enumerate(path.read_text("utf-8").splitlines(), start=1):
                stripped = line.strip()
                # Kırılma noktasında değişken kullanılamaz; yorum ölçü anabilir; env() yedeği birimlidir.
                if stripped.startswith(("@media", "/*", "*")) or "env(safe-area" in stripped:
                    continue
                code = re.sub(r"/\*.*?\*/", "", stripped)
                if stripped.endswith("*/") and "/*" not in stripped:
                    continue
                assert not colour.search(code), f"{path.name}:{number}: {stripped}"
                assert not size.search(code), f"{path.name}:{number}: {stripped}"

    def test_required_behaviours_are_styled(self):
        css = (STATIC / "css" / "app.css").read_text("utf-8")
        for needle in (
            ":focus-visible",
            "prefers-reduced-motion: reduce",
            "@media print",
            ".table-cards",
            "attr(data-label)",
            ".mobile-tabs",
            ".activity-bar",
            ".context-sidebar",
            ".status-bar",
            ".htmx-indicator",
        ):
            assert needle in css, needle

    def test_tokens_define_both_themes_and_density(self):
        css = (STATIC / "css" / "tokens.css").read_text("utf-8")
        assert '[data-bs-theme="dark"]' in css
        assert '[data-bs-theme="light"]' in css
        assert '[data-density="compact"]' in css
        for token in (
            "--bg-0",
            "--bg-4",
            "--text-primary",
            "--accent",
            "--syn-purple",
            "--sp-64",
            "--radius-lg",
            "--tap",
        ):
            assert f"{token}:" in css, token


class TestScripts:
    def test_app_module_exports_the_documented_helpers(self):
        source = (STATIC / "js" / "app.js").read_text("utf-8")
        exported = re.search(r"export {([^}]*)}", source)
        assert exported
        names = {name.strip() for name in exported.group(1).split(",") if name.strip()}
        assert {
            "api",
            "toast",
            "confirmDialog",
            "announce",
            "setPreference",
            "onContent",
            "el",
            "icon",
        } <= names

    def test_modules_import_only_local_files(self):
        for path in sorted((STATIC / "js").rglob("*.js")):
            code = "\n".join(
                line for line in path.read_text("utf-8").splitlines() if not line.lstrip().startswith("//")
            )
            for target in re.findall(r"from \"([^\"]+)\"", code):
                assert target.startswith("."), f"{path.name}: {target}"
                assert (path.parent / target).resolve().is_file(), f"{path.name}: {target}"


class TestStyleguide:
    def test_requires_login(self, client):
        response = client.get("/system/styleguide")
        assert response.status_code == 302
        assert "/auth/login" in response.headers["Location"]

    @pytest.mark.parametrize("tab", STYLEGUIDE_TABS)
    def test_every_tab_renders(self, client, user, login, tab):
        login(client, user)
        response = client.get(f"/system/styleguide?tab={tab}")
        assert response.status_code == 200
        html = response.get_data(as_text=True)
        assert "<title>Bileşen kılavuzu · Kariyer Workbench</title>" in html
        assert 'class="tab-strip"' in html
        assert f'href="/system/styleguide?tab={tab}" aria-current="page"' in html
        assert 'id="context-sidebar"' in html
        # Çağrı örnekleri <pre>/<code> içinde düz metindir; onların dışında işlenmemiş ifade kalmamalı.
        visible = re.sub(r"<pre.*?</pre>|<code.*?</code>", "", html, flags=re.S)
        assert "{{ " not in visible

    def test_unknown_tab_falls_back_to_first(self, client, user, login):
        login(client, user)
        html = client.get("/system/styleguide?tab=nope").get_data(as_text=True)
        assert 'href="/system/styleguide?tab=foundations" aria-current="page"' in html

    def test_every_macro_is_demonstrated(self, client, user, login):
        login(client, user)
        pages = "".join(
            client.get(f"/system/styleguide?tab={tab}").get_data(as_text=True) for tab in STYLEGUIDE_TABS
        )
        markers = {
            "icon": 'class="icon',
            "button": 'class="btn btn-primary',
            "copy_button": "data-copy-target=",
            "status_chip": 'data-status="interview"',
            "chip": "chip-syn-green",
            "tag": "chip-tag",
            "skill_chip": "skill-missing",
            "chip_group": 'class="chip-group"',
            "csrf": 'name="csrf_token"',
            "field": 'class="field-label"',
            "form_actions": 'class="form-actions"',
            "spacer": 'class="spacer"',
            "page_header": 'class="page-head"',
            "breadcrumb": 'class="crumbs"',
            "card": 'class="card',
            "stat": 'class="stat',
            "empty_state": 'class="empty-state"',
            "alert": "callout-warning",
            "avatar": 'class="avatar avatar-lg"',
            "time": "data-reltime",
            "kbd": 'class="kbd-seq"',
            "skeleton": 'class="skeleton"',
            "tabs": 'class="tabs"',
            "data_table": 'class="data-table table-cards"',
            "row_select": "data-select-item",
            "pagination": 'class="pagination-nav"',
            "filter_bar": 'class="filter-bar"',
            "bulk_bar": "data-bulk-bar",
            "dropdown": 'data-bs-toggle="dropdown"',
            "modal": 'id="sg-modal-lg"',
            "drawer": 'class="dialog drawer"',
            "sheet": 'id="sg-sheet"',
            "confirm": 'data-confirm-title="Kişileri sil"',
            "toast": "toast-item toast-warning",
            "toast_region": 'id="toast-region"',
            "task_log": "data-task-log",
            "diff_list": 'class="diff-list"',
            "lint_list": 'class="lint-list"',
            "pipeline": "pipeline-compact",
            "timeline": 'class="timeline"',
            "progress": 'class="meter meter-green"',
            "key_value": 'class="kv"',
            "meta_list": "meta-list-inline",
            "code_block": "data-code-edit",
            "heatmap": 'class="heatmap"',
            "bar_list": 'class="bar-list"',
            "funnel": 'class="funnel"',
            "publish_button": 'class="publish-control"',
        }
        assert set(markers) == set(_public_macros())
        for macro, marker in markers.items():
            assert marker in pages, macro

    def test_table_demo_paginates(self, client, user, login):
        login(client, user)
        first = client.get("/system/styleguide?tab=data").get_data(as_text=True)
        assert 'href="/system/styleguide?tab=data&amp;page=2"' in first
        second = client.get("/system/styleguide?tab=data&page=2").get_data(as_text=True)
        assert '<span aria-current="page">2</span>' in second


class TestShellPreferences:
    def test_shortcuts_preference_roundtrip(self, client, user, login):
        login(client, user)
        assert 'data-shortcuts="on"' in client.get("/").get_data(as_text=True)
        response = client.post("/system/prefs", json={"key": "shortcuts", "value": "off"})
        assert response.get_json() == {"ok": True, "key": "shortcuts", "value": "off"}
        html = client.get("/").get_data(as_text=True)
        assert 'data-shortcuts="off"' in html
        assert (
            "data-shortcuts-toggle>" in html.replace(" checked", " CHECKED")
            or "data-shortcuts-toggle " in html
        )
        assert client.post("/system/prefs", json={"key": "shortcuts", "value": "maybe"}).status_code == 400

    def test_sidebar_state_comes_from_cookie(self, client, user, login):
        login(client, user)
        assert 'data-sidebar="open"' in client.get("/").get_data(as_text=True)
        client.set_cookie("kw_sidebar", "collapsed")
        html = client.get("/").get_data(as_text=True)
        assert 'data-sidebar="collapsed"' in html
        assert 'data-sidebar-toggle aria-controls="context-sidebar" aria-expanded="false"' in html

    def test_login_page_theme_follows_cookie(self, client):
        assert 'data-bs-theme="dark"' in client.get("/auth/login").get_data(as_text=True)
        client.set_cookie("kw_theme", "light")
        assert 'data-bs-theme="light"' in client.get("/auth/login").get_data(as_text=True)

    def test_page_without_sidebar_links_has_no_sidebar(self, client, user, login):
        login(client, user)
        html = client.get("/system/tasks").get_data(as_text=True)
        assert "shell-no-sidebar" in html
        assert 'id="context-sidebar"' not in html


class TestDocumentation:
    def test_every_macro_is_documented(self):
        docs = (REPO_ROOT / "docs" / "DEVELOPING.md").read_text("utf-8")
        missing = [name for name in _public_macros() if f"`ui.{name}(" not in docs]
        assert not missing

    def test_icon_names_are_listed(self):
        docs = (REPO_ROOT / "docs" / "DEVELOPING.md").read_text("utf-8")
        missing = [name for name in sorted(_sprite_ids()) if f"`{name}`" not in docs]
        assert not missing

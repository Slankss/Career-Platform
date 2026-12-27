"""Tarayıcıda görülen yerleşim kusurlarının geri gelmemesi için: açılır menü kırpılması, CV düzenleyici
sütunları, fark listesinde sözcük bölünmesi ve dar ekranda katlanan süzgeçler.

Geometri burada ölçülmez (test ortamında tarayıcı yok); kusura yol açan kurallar ve makro çıktısı sabitlenir.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from flask import render_template_string

from app.modules.applications import service as application_service
from tests import factories

REPO_ROOT = Path(__file__).resolve().parents[2]
APP_ROOT = REPO_ROOT / "app"
CSS = APP_ROOT / "static" / "css"
IMPORT = '{% import "components/ui.html" as ui %}'
FIXED = """data-bs-popper-config='{"strategy": "fixed\""""


def _css(name: str) -> str:
    return re.sub(r"/\*.*?\*/", "", (CSS / name).read_text("utf-8"), flags=re.S)


def _rule(css: str, selector: str) -> str:
    """`selector { ... }` kuralının gövdesi (ilk eşleşme; ortam sorgusu dışındaki temel kural)."""
    match = re.search(r"(?:^|\})\s*" + re.escape(selector) + r"\s*\{([^}]*)\}", css)
    assert match, selector
    return match.group(1)


def _media(css: str, query: str) -> str:
    """`@media (query) { ... }` bloğunun gövdesi."""
    start = css.index(f"@media ({query})")
    depth, index = 0, css.index("{", start)
    for position in range(index, len(css)):
        if css[position] == "{":
            depth += 1
        elif css[position] == "}":
            depth -= 1
            if depth == 0:
                return css[index + 1 : position]
    raise AssertionError(query)


def _render(app, source: str, path: str = "/", **context) -> str:
    with app.test_request_context(path):
        return render_template_string(IMPORT + source, **context)


# --- 1. Açılır menü kaydırılan kapta kırpılmaz ---------------------------------------------------


class TestDropdownEscapesScrollContainers:
    def test_macro_positions_the_menu_fixed(self, app):
        html = _render(
            app,
            '{{ ui.dropdown("Eylemler", [{"label": "Düzenle", "href": "/x"}], icon="ellipsis", icon_only=True) }}',  # noqa: E501
        )
        assert 'data-bs-toggle="dropdown"' in html
        assert FIXED in html

    def test_macro_popper_config_is_valid_and_keeps_the_menu_in_the_viewport(self, app):
        html = _render(app, '{{ ui.dropdown("Eylemler", [{"label": "Düzenle", "href": "/x"}]) }}')
        config = json.loads(re.search(r"data-bs-popper-config='([^']+)'", html).group(1))
        assert config["strategy"] == "fixed"
        modifiers = {item["name"]: item["options"] for item in config["modifiers"]}
        # İki yöne de sığmayan uzun menü (pano kartı, 11 öğe) görünüm alanının içine kaydırılır.
        assert modifiers["preventOverflow"]["altAxis"] is True
        # Bootstrap `popperConfig`i sığ birleştirir: `modifiers` verilince varsayılan aralık da yazılmalıdır.
        assert modifiers["offset"]["offset"] == [0, 2]

    def test_every_dropdown_toggle_in_templates_is_fixed(self):
        # Makro dışında elle yazılmış menü de aynı kusuru taşır: her tetikleyici "fixed" stratejisini ister.
        for path in sorted(APP_ROOT.rglob("templates/**/*.html")):
            for tag in re.findall(r"<[a-z]+[^<]*data-bs-toggle=\"dropdown\"[^<]*>", path.read_text("utf-8")):
                assert FIXED in tag, f"{path.relative_to(REPO_ROOT)}: {tag[:120]}"

    def test_board_card_menu_is_fixed_and_lists_every_move_target(self, client, user, login):
        application_service.create_application(user.id, title="Bordro uzmanı", company_name="Kuzey Sigorta")
        login(client, user)
        html = client.get("/applications/").get_data(as_text=True)
        card = html[html.index('class="board-card"') :]
        menu = card[: card.index("</ul>")]
        assert FIXED in menu
        assert menu.count('name="stage"') >= 3, "kartın taşıma hedefleri menüde olmalı"

    def test_long_menu_scrolls_inside_the_viewport(self):
        rule = _rule(_css("app.css"), ".dropdown-menu")
        assert "max-height: calc(100dvh" in rule
        assert "overflow-y: auto" in rule

    def test_no_ancestor_traps_fixed_menus(self):
        # `container-type`, `contain` ve kalıcı `filter` sabit konumlu menüyü yeniden kaba hapseder.
        for path in [CSS / "app.css", *sorted((CSS / "modules").glob("*.css"))]:
            css = _css(path.name if path.parent == CSS else f"modules/{path.name}")
            for needle in ("container-type", "contain:", "backdrop-filter", "will-change"):
                assert needle not in css, f"{path.name}: {needle}"

    def test_scrolling_board_and_table_wrappers_do_not_transform(self):
        for name, selector in (("modules/applications.css", ".board"), ("app.css", ".table-wrap")):
            assert "transform" not in _rule(_css(name), selector)


# --- 2. CV düzenleyici: form en geniş sütun --------------------------------------------------------


class TestCvEditorGrid:
    def test_three_columns_only_on_very_wide_screens(self):
        css = _css("modules/cv.css")
        widths = [int(value) for value in re.findall(r"@media \(min-width: (\d+)px\)", css)]
        editor_three = [width for width in widths if "grid-column: 3" in _media(css, f"min-width: {width}px")]
        assert editor_three, "üç sütunlu düzen tanımlı olmalı"
        assert min(editor_three) >= 1600

    def test_tips_column_is_not_drawer_wide(self):
        css = _css("modules/cv.css")
        for width in re.findall(r"@media \(min-width: (\d+)px\)", css):
            block = _media(css, f"min-width: {width}px")
            if ".cv-editor " in block or ".cv-editor{" in block:
                assert "var(--drawer-w)" not in _rule(block, ".cv-editor"), width

    def test_between_992_and_wide_the_tips_sit_under_the_form(self):
        block = _media(_css("modules/cv.css"), "min-width: 992px")
        assert "grid-template-columns: var(--sidebar-w) minmax(0, 1fr)" in _rule(block, ".cv-editor")
        side = _rule(block, ".cv-editor-side")
        assert "grid-column: 2" in side
        assert "grid-row: 2" in side

    def test_field_rows_collapse_instead_of_truncating(self):
        rule = _rule(_css("modules/cv.css"), ".cv-fields")
        assert "auto-fit" in rule
        assert "var(--sidebar-w)" in rule, "iki alanlı satırda sütunun alt sınırı olmalı"

    def test_card_heading_is_not_squeezed_by_the_save_status(self):
        css = _css("modules/cv.css")
        assert "flex-wrap: wrap" in _rule(css, ".cv-editor-main .card-header")
        assert "flex: 1 0 auto" in _rule(css, ".cv-editor-main .card-heading")


# --- 3. Fark listesi: etiket sözcük ortasından bölünmez --------------------------------------------


class TestDiffListLabels:
    def test_label_and_detail_share_a_wrapping_body(self, app):
        html = _render(
            app,
            '{{ ui.diff_list([{"kind": "match", "text": "Unvan", "detail": "Hedef unvanınızla eşleşiyor"},'
            ' {"kind": "missing", "text": "ISO 27001"}]) }}',
        )
        assert re.search(
            r'<span class="diff-body"><span class="diff-text">Unvan</span> <span class="diff-detail">Hedef',
            html,
        )
        assert '<span class="diff-body"><span class="diff-text">ISO 27001</span></span>' in html

    def test_label_never_breaks_inside_a_word(self):
        css = _css("app.css")
        text = _rule(css, ".diff-text")
        assert "overflow-wrap: anywhere" not in text, "anywhere: en dar genişlik tek harfe iner (Unva/n)"
        assert "word-break" not in text
        assert "overflow-wrap: break-word" in text
        body = _rule(css, ".diff-body")
        assert "flex-wrap: wrap" in body
        assert "min-width: 0" in _rule(css, ".diff-detail")

    def test_job_detail_side_column_is_wider_than_a_third(self):
        rule = _rule(_css("modules/jobs.css"), ".jb-detail")
        assert "minmax(0, 5fr) minmax(0, 3fr)" in rule


# --- 4. Dar ekranda süzgeçler "Filtreler" arkasına katlanır ----------------------------------------

SELECT = (
    "{% call ui.filter_bar(q=q) %}"
    '<input type="hidden" name="tab" value="data">'
    '<select name="city" class="form-select" aria-label="Şehir" data-autosubmit>'
    '<option value="">Tümü</option></select>'
    '<select name="sort" class="form-select" aria-label="Sıralama">'
    '<option value="date">Tarih</option></select>'
    "{% endcall %}"
)


class TestFilterDisclosure:
    def test_search_only_bar_has_no_disclosure(self, app):
        html = _render(app, "{% call ui.filter_bar(q=q) %}{% endcall %}")
        assert "filter-more" not in html
        assert "has-more" not in html

    def test_hidden_inputs_alone_do_not_make_a_disclosure(self, app):
        html = _render(
            app,
            '{% call ui.filter_bar() %}<input type="hidden" name="state" value="sent">{% endcall %}',
            "/?state=sent",
        )
        assert "filter-more" not in html
        assert '<input type="hidden" name="state" value="sent">' in html

    def test_controls_collapse_behind_a_button(self, app):
        html = _render(app, SELECT)
        assert 'class="filter-row has-more"' in html
        toggle = re.search(r"<button[^>]*filter-more-toggle[^>]*>.*?</button>", html, re.S).group(0)
        assert 'type="button"' in toggle
        assert 'data-toggle-target="#filter-q-more"' in toggle
        assert 'aria-controls="filter-q-more"' in toggle
        assert 'aria-expanded="false"' in toggle
        assert "Filtreler" in toggle
        assert "filter-more-count" not in toggle
        assert '<div class="filter-more" id="filter-q-more" hidden>' in html
        # Denetimler bölümün içinde, arama kutusu dışında kalır.
        panel = html[html.index('id="filter-q-more"') :]
        assert 'name="city"' in panel
        assert html.index('name="q"') < html.index("filter-more-toggle")
        assert html.index("filter-more-toggle") < html.index('type="submit"')

    def test_active_filter_keeps_it_open_and_counts(self, app):
        html = _render(app, SELECT, "/?city=İzmir&sort=date&tab=data&q=bordro")
        # `sort` sıralamadır, `tab` gizli alandır, `q` arama kutusudur: yalnız `city` sayılır.
        assert '<span class="filter-more-count">1<span class="visually-hidden"> etkin</span></span>' in html
        assert 'aria-expanded="true"' in html
        assert '<div class="filter-more" id="filter-q-more">' in html

    def test_blank_values_are_not_active(self, app):
        html = _render(app, SELECT, "/?city=+&sort=")
        assert "filter-more-count" not in html
        assert '<div class="filter-more" id="filter-q-more" hidden>' in html

    def test_explicit_count_wins(self, app):
        source = SELECT.replace("ui.filter_bar(q=q)", "ui.filter_bar(q=q, active=count)")
        opened = _render(app, source, count=3)
        assert '<span class="filter-more-count">3<' in opened
        assert 'id="filter-q-more">' in opened
        closed = _render(app, source, "/?city=Ankara", count=0)
        assert "filter-more-count" not in closed
        assert 'id="filter-q-more" hidden>' in closed

    def test_custom_id_keeps_target_unique(self, app):
        html = _render(app, SELECT.replace("ui.filter_bar(q=q)", 'ui.filter_bar(q=q, id="ara")'))
        assert 'data-toggle-target="#ara-more"' in html
        assert 'id="ara-more"' in html

    def test_no_inline_script_or_handler(self, app):
        html = _render(app, SELECT, "/?city=İzmir")
        assert "<script" not in html
        assert not re.search(r"\son[a-z]+=", html)

    def test_wide_screens_always_show_the_controls(self):
        css = _css("app.css")
        base = css[: css.index("@media (max-width: 767.98px)")]
        assert re.search(
            r"\.filter-more,\s*\.filter-more\[hidden\]\s*\{\s*display: contents !important;", base
        )
        assert "display: none" in _rule(base, ".filter-row .filter-more-toggle")

    def test_narrow_screens_collapse_and_keep_search_on_its_own_row(self):
        css = _css("app.css")
        narrow = "".join(
            css[match.start() :][: len(_media(css[match.start() :], "max-width: 767.98px")) + 40]
            for match in re.finditer(r"@media \(max-width: 767\.98px\)", css)
        )
        assert re.search(r"\.filter-more\[hidden\]\s*\{\s*display: none !important;", narrow)
        assert re.search(r"\.filter-more\s*\{\s*display: flex !important;", narrow)
        assert re.search(r"\.filter-row \.filter-more-toggle\s*\{\s*display: inline-flex;", narrow)
        assert re.search(r"\.filter-row\.has-more \.filter-search\s*\{\s*flex-basis: 100%;", narrow)
        # Açık kuralı gizli kuralından önce gelmeli; yoksa `hidden` dar ekranda etkisiz kalır.
        assert narrow.index(".filter-more {") < narrow.index(".filter-more[hidden]")

    def test_toggle_behaviour_exists_in_shared_script(self):
        script = (APP_ROOT / "static" / "js" / "core" / "ui.js").read_text("utf-8")
        assert "data-toggle-target" in script
        assert "aria-expanded" in script


class TestListPagesUseTheDisclosure:
    @pytest.fixture(autouse=True)
    def _rows(self, user):
        # Boş listeler süzgeç çubuğu yerine boş durum gösterir.
        company = factories.make_company(user, name="Kuzey Sigorta")
        factories.make_contact(company)
        factories.make_application(user)

    @pytest.mark.parametrize(
        ("path", "control"),
        [
            ("/jobs/", "workplace"),
            ("/companies/", "enabled"),
            ("/companies/contacts", "verify"),
            ("/applications/list", "stage"),
        ],
    )
    def test_filters_are_collapsed_by_default(self, client, user, login, path, control):
        login(client, user)
        response = client.get(path)
        assert response.status_code == 200
        html = response.get_data(as_text=True)
        assert 'id="filter-q-more" hidden>' in html
        assert f'name="{control}"' in html[html.index('id="filter-q-more"') :]
        assert "filter-more-count" not in html

    @pytest.mark.parametrize(
        ("path", "count"),
        [
            ("/jobs/?workplace=remote&sort=date", 1),
            ("/jobs/?workplace=remote&salary=1", 2),
            ("/companies/?enabled=aktif&contacts=var&sort=name&dir=asc", 2),
            ("/companies/contacts?enabled=1", 1),
            ("/applications/list?stage=applied&archived=all&sort=title", 2),
        ],
    )
    def test_active_filters_open_it_with_a_count(self, client, user, login, path, count):
        login(client, user)
        html = client.get(path).get_data(as_text=True)
        assert f'<span class="filter-more-count">{count}<' in html
        assert 'id="filter-q-more">' in html

    def test_invalid_filter_value_is_not_counted_on_jobs(self, client, user, login):
        login(client, user)
        html = client.get("/jobs/?workplace=yok-boyle-bir-sey").get_data(as_text=True)
        assert "filter-more-count" not in html

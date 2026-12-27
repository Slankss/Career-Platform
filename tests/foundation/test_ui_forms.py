"""Arayüz makroları (`components/ui.html`) ve form tabanı (`core.forms`): modüllerin sözleşmesi."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from flask import render_template_string
from wtforms import BooleanField, SelectField, StringField, TextAreaField
from wtforms.validators import DataRequired, Length, Optional

from app.core.forms import BaseForm, EmailAddress, collapse_ws, none_if_empty, strip
from app.core.pagination import Page
from app.core.text import tr_sort_key
from tests import factories

IMPORT = '{% import "components/ui.html" as ui %}'


class CompanyForm(BaseForm):
    name = StringField("Şirket adı", validators=[DataRequired(), Length(max=20)], filters=[collapse_ws])
    email = StringField(
        "E-posta",
        validators=[Optional(), EmailAddress()],
        filters=[strip],
        description="İlk iletişim adresi.",
    )
    city = StringField("Şehir", filters=[strip, none_if_empty])
    stage = SelectField("Aşama", choices=[("saved", "Kaydedildi"), ("applied", "Başvuruldu")])
    notes = TextAreaField("Notlar")
    remote = BooleanField("Uzaktan çalışma")


@pytest.fixture
def render(app):
    def _render(source: str, **context):
        with app.test_request_context("/companies/?q=acme"):
            return render_template_string(IMPORT + source, **context)

    return _render


class TestForms:
    def test_filters(self):
        assert strip("  a  ") == "a"
        assert strip(None) is None
        assert collapse_ws("  Acme \n  Lojistik ") == "Acme Lojistik"
        assert none_if_empty("   ") is None
        assert none_if_empty(" x ") == " x "

    def test_validation_messages_are_turkish(self, app):
        with app.test_request_context(method="POST", data={"name": "", "email": "gecersiz"}):
            form = CompanyForm()
            assert form.validate() is False
            assert form.name.errors == ["Bu alan zorunludur."]
            assert form.email.errors == ["Geçerli bir e-posta adresi girin."]
            assert form.first_error() == "Bu alan zorunludur."

    def test_length_message_is_turkish(self, app):
        with app.test_request_context(method="POST", data={"name": "x" * 30}):
            form = CompanyForm()
            assert form.validate() is False
            assert "karakter" in form.name.errors[0]

    def test_filters_run_before_validation(self, app):
        with app.test_request_context(
            method="POST",
            data={
                "name": "  Işık   Lojistik ",
                "email": " ik@isik.example ",
                "city": "  ",
                "stage": "applied",
            },
        ):
            form = CompanyForm()
            assert form.validate() is True
            assert form.name.data == "Işık Lojistik"
            assert form.email.data == "ik@isik.example"
            assert form.city.data is None
            assert form.first_error() is None

    def test_csrf_is_enforced_when_enabled(self, app_factory):
        app = app_factory(WTF_CSRF_ENABLED=True)
        with app.test_request_context(method="POST", data={"name": "Acme"}):
            form = CompanyForm()
            assert form.validate() is False
            assert "csrf_token" in form.errors


class TestFieldMacro:
    def test_label_control_and_help_are_linked(self, app, render):
        with app.test_request_context():
            form = CompanyForm()
        html = render("{{ ui.field(form.email) }}", form=form)
        assert '<label class="field-label" for="email">E-posta</label>' in html
        assert 'id="email"' in html
        assert 'id="email-help"' in html
        assert 'aria-describedby="email-help"' in html
        assert "İlk iletişim adresi." in html

    def test_errors_are_announced_and_bound(self, app):
        with app.test_request_context(method="POST", data={"name": "", "email": "<b>x"}):
            form = CompanyForm()
            form.validate()
            html = render_template_string(
                IMPORT + "{{ ui.field(form.name) }}{{ ui.field(form.email) }}", form=form
            )
        assert 'aria-invalid="true"' in html
        assert 'id="name-error"' in html
        assert "Bu alan zorunludur." in html
        assert 'aria-describedby="email-help email-error"' in html
        assert "<b>x" not in html
        assert "&lt;b&gt;x" in html

    def test_required_fields_are_marked(self, app, render):
        with app.test_request_context():
            form = CompanyForm()
        html = render("{{ ui.field(form.name) }}", form=form)
        assert "required" in html

    def test_other_field_types_and_overrides(self, app, render):
        with app.test_request_context():
            form = CompanyForm()
        html = render(
            "{{ ui.field(form.stage) }}"
            '{{ ui.field(form.notes, help="Yalnız siz görürsünüz.", attrs={"rows": 6}) }}'
            '{{ ui.field(form.remote, label="Uzaktan") }}',
            form=form,
        )
        assert "<select" in html
        assert "Başvuruldu" in html
        assert 'rows="6"' in html
        assert "Yalnız siz görürsünüz." in html
        assert 'type="checkbox"' in html
        assert "Uzaktan" in html


class TestMacros:
    def test_icon(self, render):
        hidden = render('{{ ui.icon("send") }}')
        assert 'aria-hidden="true"' in hidden
        assert "/static/icons/sprite.svg#send" in hidden
        labelled = render('{{ ui.icon("send", label="Gönder") }}')
        assert 'role="img"' in labelled
        assert 'aria-label="Gönder"' in labelled

    def test_button_variants(self, render):
        link = render('{{ ui.button("Yeni şirket", href="/companies/new", variant="primary", icon="plus") }}')
        assert link.startswith("<a ")
        assert 'class="btn btn-primary"' in link
        assert 'href="/companies/new"' in link
        button = render('{{ ui.button("Kaydet", type="submit", attrs={"data-x": "1"}) }}')
        assert button.startswith("<button ")
        assert 'type="submit"' in button
        assert 'data-x="1"' in button
        disabled = render('{{ ui.button("Git", href="/x", disabled=True) }}')
        assert disabled.startswith("<button ")
        assert "disabled" in disabled

    def test_status_chip_shows_text_not_only_colour(self, render):
        html = render('{{ ui.status_chip("application_stage", "rejected") }}')
        assert "Reddedildi" in html
        assert "chip-syn-red" in html
        assert 'data-status="rejected"' in html
        assert "<svg" in html
        assert "Özel etiket" in render('{{ ui.status_chip("task", "done", label="Özel etiket") }}')
        assert "bilinmeyen" in render('{{ ui.status_chip("task", "bilinmeyen") }}')

    def test_card_and_stat(self, render):
        card = render(
            '{% call ui.card("Son başvurular", subtitle="Bu hafta", id="son") %}<p>içerik</p>{% endcall %}'
        )
        assert 'id="son"' in card
        assert "Son başvurular" in card
        assert "Bu hafta" in card
        assert "<p>içerik</p>" in card
        stat = render('{{ ui.stat("Yanıt oranı", "%42", hint="Son 30 gün", href="/outreach/") }}')
        assert "Yanıt oranı" in stat
        assert "%42" in stat
        assert 'href="/outreach/"' in stat

    def test_empty_state(self, render):
        html = render(
            '{{ ui.empty_state("Henüz şirket yok", "İlk şirketinizi ekleyin.", icon="building-2", '
            'action_label="Şirket ekle", action_href="/companies/new") }}'
        )
        assert "Henüz şirket yok" in html
        assert "İlk şirketinizi ekleyin." in html
        assert 'href="/companies/new"' in html
        assert "Şirket ekle" in html

    def test_data_table(self, render):
        html = render(
            '{% call ui.data_table(["Ad", {"label": "Tutar", "numeric": True}], caption="Şirketler") %}'
            "<tr><td>Acme</td><td>5</td></tr>{% endcall %}"
        )
        assert "<table" in html
        assert "<caption" in html
        assert html.count('scope="col"') == 2
        assert "<tr><td>Acme</td><td>5</td></tr>" in html

    def test_pagination(self, render):
        single = render("{{ ui.pagination(page) }}", page=Page(items=[1], page=1, per_page=25, total=1))
        assert "<a " not in single
        many = render(
            "{{ ui.pagination(page) }}",
            page=Page(items=[1] * 10, page=2, per_page=10, total=95, args={"q": "acme"}),
        )
        assert 'aria-current="page"' in many
        assert "q=acme" in many
        assert 'rel="prev"' in many
        assert 'rel="next"' in many
        assert "11–20 / 95" in many

    def test_tabs(self, render):
        html = render(
            "{{ ui.tabs(items, active='contacts') }}",
            items=[
                {"key": "overview", "label": "Genel", "href": "/c/1"},
                {"key": "contacts", "label": "Kişiler", "href": "/c/1/contacts", "count": 3},
            ],
        )
        assert html.count("<a ") == 2
        assert 'aria-current="page"' in html
        assert "Kişiler" in html
        assert "3" in html

    def test_modal_is_a_dialog(self, render):
        html = render('{% call ui.modal("yeni-kayit", "Yeni kayıt") %}<p>form</p>{% endcall %}')
        assert html.startswith("<dialog ")
        assert 'id="yeni-kayit"' in html
        assert 'aria-labelledby="yeni-kayit-title"' in html
        assert "Yeni kayıt" in html
        assert "<p>form</p>" in html

    def test_confirm_produces_escaped_attributes(self, render):
        html = render("<button {{ ui.confirm('3 kayıt \"kalıcı\" silinecek.') }}>Sil</button>")
        assert "data-confirm=" in html
        assert '"kalıcı"' not in html.split(">Sil")[0].split("data-confirm=", 1)[1][1:-1] or "&#34;" in html
        assert "onclick" not in html

    def test_toast_tones(self, render):
        html = render('{{ ui.toast("Kaydedildi.", tone="success") }}')
        assert 'role="status"' in html or 'role="alert"' in html
        assert "Kaydedildi." in html
        assert "success" in html

    def test_task_log_without_polling(self, render, user):
        run = factories.make_task_run(user, status="running", title="İçe aktarma")
        html = render("{{ ui.task_log(run, poll=False) }}", run=run)
        assert "hx-trigger" not in html
        assert "Henüz günlük satırı yok." in html
        assert "İçe aktarma" in html

    def test_diff_and_lint_lists_carry_text_markers(self, render):
        diff = render(
            "{{ ui.diff_list(items) }}",
            items=[
                {"kind": "add", "text": "SIEM kuralı yazımı", "detail": "ilan anahtar sözcüğü"},
                {"kind": "remove", "text": "Eski madde"},
                {"kind": "same", "text": "Değişmedi"},
            ],
        )
        assert "diff-add" in diff
        assert "Eklendi:" in diff
        assert "Çıkarıldı:" in diff
        assert "ilan anahtar sözcüğü" in diff
        lint = render(
            "{{ ui.lint_list(items) }}",
            items=[
                {
                    "level": "error",
                    "message": "Telefon numarası yok",
                    "detail": "İletişim bölümü",
                    "ref": "basics.phone",
                },
                {"level": "ok", "message": "Tarih biçimi tutarlı"},
            ],
        )
        assert "Telefon numarası yok" in lint
        assert "lint-error" in lint
        assert "Hata" in lint
        assert "basics.phone" in lint

    def test_pipeline(self, render):
        html = render(
            '{{ ui.pipeline(["saved", "applied", "interview", "offer"], current="interview", '
            'counts={"applied": 4}) }}'
        )
        assert html.count("<li") == 4
        assert "Mülakat" in html
        assert 'aria-current="step"' in html
        assert "4" in html

    def test_timeline(self, render, user, login, client):
        html = render(
            "{{ ui.timeline(items) }}",
            items=[
                {
                    "at": datetime(2026, 1, 14, 9, 0, tzinfo=UTC),
                    "title": "Başvuru gönderildi",
                    "body": "Kariyer sayfası",
                },
                {"at": None, "title": "Not", "url": "/applications/1"},
            ],
        )
        assert "Başvuru gönderildi" in html
        assert "Kariyer sayfası" in html
        assert "<time" in html
        assert 'href="/applications/1"' in html

    def test_filter_bar_is_a_get_form_without_csrf(self, render):
        html = render(
            '{% call ui.filter_bar(q="acme", placeholder="Şirket ara") %}'
            '<select name="city"></select>{% endcall %}'
        )
        assert 'method="get"' in html
        assert 'role="search"' in html
        assert 'value="acme"' in html
        assert 'placeholder="Şirket ara"' in html
        assert '<select name="city">' in html
        assert "csrf_token" not in html

    def test_kbd(self, render):
        assert render('{{ ui.kbd("g p") }}').count("<kbd>") == 2

    def test_macros_escape_untrusted_text(self, render):
        payload = '<img src=x onerror="alert(1)">'
        html = render(
            "{{ ui.button(t) }}{{ ui.empty_state(t, t) }}{{ ui.toast(t) }}{{ ui.stat(t, t) }}"
            "{{ ui.diff_list([{'kind': 'add', 'text': t}]) }}"
            "{{ ui.timeline([{'at': None, 'title': t, 'body': t}]) }}"
            "{% call ui.card(t) %}{% endcall %}{{ ui.tabs([{'key': 'a', 'label': t, 'href': '/'}]) }}",
            t=payload,
        )
        assert "<img" not in html
        assert "&lt;img" in html


class TestTurkishSort:
    def test_alphabet_order(self):
        names = [
            "Zonguldak",
            "Şişli",
            "İzmir",
            "Çankaya",
            "Isparta",
            "Ankara",
            "Ödemiş",
            "Cizre",
            "Ordu",
            "Sivas",
        ]
        assert sorted(names, key=tr_sort_key) == [
            "Ankara",
            "Cizre",
            "Çankaya",
            "Isparta",
            "İzmir",
            "Ordu",
            "Ödemiş",
            "Sivas",
            "Şişli",
            "Zonguldak",
        ]

    def test_case_and_other_characters(self):
        assert sorted(["şirket", "Sirket", "3M", "Şirket"], key=tr_sort_key)[0] == "3M"
        assert tr_sort_key("IŞIK") == tr_sort_key("ışık")
        assert tr_sort_key(None) == ()
        assert sorted(["Xerox", "Wolt", "Veri"], key=tr_sort_key) == ["Veri", "Wolt", "Xerox"]

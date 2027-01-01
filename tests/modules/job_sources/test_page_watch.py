"""Sayfa okuyucu: HTML'e gömülü ilan verisi (JSON-LD, __NEXT_DATA__, durum blokları) ve pano ipucu.

Ağ kullanılmaz: `page_watch.snapshot_from` ham gövdeyle çağrılır. Örnek sayfalar elle yazılmıştır.
"""

from __future__ import annotations

import json
import time

import pytest
import responses

from app.integrations.job_sources import detect, page_watch, url_import

PAGE = "https://kariyer.ornekbanka.example/acik-pozisyonlar"
SITE = "https://kariyer.ornekbanka.example"
NAV = (
    '<nav><a href="/">Ana sayfa</a><a href="/hakkimizda">Hakkımızda</a><a href="/iletisim">İletişim</a></nav>'
)
NAV_TITLES = {"Ana sayfa", "Hakkımızda", "İletişim"}
#: Gömülü veri ne kadar düşmanca olursa olsun tek sayfa bu süreyi aşmamalı (olağan süre milisaniyelerdir).
TIME_LIMIT = 5.0


NUXT_OPEN = '<script type="application/json" id="__NUXT_DATA__">'


def page(*scripts: str, body: str = NAV) -> str:
    head = "<html><head><title>Kariyer</title></head>"
    return f'{head}<body>{body}<div id="app"></div>{"".join(scripts)}</body></html>'


def json_script(data: object, attrs: str = 'type="application/json"') -> str:
    return f"<script {attrs}>{json.dumps(data, ensure_ascii=False)}</script>"


def titles(snapshot: page_watch.PageSnapshot) -> set[str]:
    return {item.title for item in snapshot.items}


def by_title(snapshot: page_watch.PageSnapshot) -> dict[str, page_watch.PageItem]:
    return {item.title: item for item in snapshot.items}


def timed(body: str) -> page_watch.PageSnapshot:
    started = time.perf_counter()
    snapshot = page_watch.snapshot_from(body, PAGE)
    assert time.perf_counter() - started < TIME_LIMIT
    return snapshot


def posting(number: int, title: str, **extra: object) -> dict[str, object]:
    return {"id": number, "title": title, "slug": f"ilan-{number}", "location": "İstanbul", **extra}


NEXT_DATA = {
    "props": {
        "pageProps": {
            "menu": [
                {"title": "Ana sayfa", "url": "/"},
                {"title": "Hakkımızda", "url": "/hakkimizda"},
                {"title": "Basın odası", "url": "/basin"},
            ],
            "jobs": [
                posting(1, "Kredi Analisti", url="/pozisyon/1?utm_source=site"),
                posting(2, "Şube Yetkilisi", url="/pozisyon/2"),
                posting(3, "Siber Güvenlik Uzmanı", url="https://kariyer.ornekbanka.example/pozisyon/3"),
            ],
        }
    },
    "page": "/acik-pozisyonlar",
    "buildId": "abc123",
}
JSON_LD_ITEM_LIST = {
    "@context": "https://schema.org",
    "@graph": [
        {
            "@type": "BreadcrumbList",
            "itemListElement": [{"@type": "ListItem", "position": 1, "name": "Kırıntı", "item": SITE + "/"}],
        },
        {
            "@type": "ItemList",
            "itemListElement": [
                {"@type": "ListItem", "position": 1, "url": "/ilan/hazine-uzmani-41"},
                {"@type": "ListItem", "position": 2, "name": "İç Denetçi", "url": SITE + "/ilan/42"},
                {
                    "@type": "ListItem",
                    "position": 3,
                    "item": {"@type": "JobPosting", "title": "Veri Analisti", "url": "/ilan/43"},
                },
            ],
        },
    ],
}


class TestJsonLd:
    def test_every_job_posting_is_read_including_graph_and_lists(self):
        first = {"@type": "JobPosting", "title": "Kredi Analisti", "url": "/ilan/1"}
        graph = {
            "@context": "https://schema.org",
            "@graph": [
                {"@type": "Organization", "name": "Örnek Banka", "url": SITE},
                {"@type": ["JobPosting", "Thing"], "name": "Şube Yetkilisi", "url": SITE + "/ilan/2"},
                {"@type": "JobPosting", "title": "Adressiz İlan", "identifier": {"value": "REF-9"}},
            ],
        }
        body = page(
            json_script([first], 'type="application/ld+json"'), json_script(graph, "type=application/ld+json")
        )
        snapshot = page_watch.snapshot_from(body, PAGE)

        assert snapshot.kind == "embedded"
        assert snapshot.embedded_count == 3
        found = by_title(snapshot)
        assert found["Kredi Analisti"].url == SITE + "/ilan/1"
        assert found["Şube Yetkilisi"].url == SITE + "/ilan/2"
        assert found["Adressiz İlan"].url == ""
        assert "Örnek Banka" not in found  # kurum nesnesi ilan değildir
        assert set(found) >= NAV_TITLES  # olağan bağlantılar da kalır

    def test_item_list_elements_become_items(self):
        snapshot = page_watch.snapshot_from(
            page(json_script(JSON_LD_ITEM_LIST, 'type="application/ld+json"')), PAGE
        )
        found = by_title(snapshot)

        assert snapshot.kind == "embedded"
        assert found["hazine uzmani 41"].url == SITE + "/ilan/hazine-uzmani-41"  # adı yoksa adresten
        assert found["İç Denetçi"].url == SITE + "/ilan/42"
        assert found["Veri Analisti"].url == SITE + "/ilan/43"
        assert "Kırıntı" not in found  # gezinti kırıntısı (BreadcrumbList) ilan listesi değildir
        assert snapshot.embedded_count == 3

    def test_single_posting_page_is_one_item(self):
        html = (
            '<script type="application/ld+json">{"@context":"https://schema.org","@type":"JobPosting",'
            '"title":"Hazine Uzman&#305;","url":"https://kariyer.ornekbanka.example/ilan/7"}</script>'
        )
        snapshot = page_watch.snapshot_from(html, PAGE)
        assert [(item.title, item.url) for item in snapshot.items] == [("Hazine Uzmanı", SITE + "/ilan/7")]

    def test_url_import_fixture_posting_is_found(self):
        from tests.modules.job_sources.helpers import read

        snapshot = page_watch.snapshot_from(read("page_jobposting_jsonld.html"), PAGE)
        assert snapshot.kind == "embedded"
        assert snapshot.embedded_count == 1


class TestStateBlobs:
    def test_next_data_yields_the_postings_not_the_menu_blob(self):
        body = page(json_script(NEXT_DATA, 'id="__NEXT_DATA__" type="application/json"'))
        snapshot = page_watch.snapshot_from(body, PAGE)
        found = by_title(snapshot)

        assert snapshot.kind == "embedded"
        assert snapshot.readable is True
        assert snapshot.embedded_count == 3
        assert found["Kredi Analisti"].url == SITE + "/pozisyon/1"  # göreli adres çözülür, izleme eki atılır
        assert found["Siber Güvenlik Uzmanı"].url == SITE + "/pozisyon/3"
        assert "Basın odası" not in found  # veri içindeki menü, ilan listesi varken alınmaz

    def test_js_shell_with_only_menu_links_yields_the_embedded_postings(self):
        shell_only = page_watch.snapshot_from(page(), PAGE)
        assert titles(shell_only) == NAV_TITLES
        assert shell_only.kind == "links"

        snapshot = page_watch.snapshot_from(
            page(json_script(NEXT_DATA, 'id="__NEXT_DATA__" type="application/json"')), PAGE
        )
        assert titles(snapshot) - NAV_TITLES == {"Kredi Analisti", "Şube Yetkilisi", "Siber Güvenlik Uzmanı"}

    def test_embedded_items_merge_with_links_without_duplicates(self):
        links = (
            '<ul><li><a href="/pozisyon/1">Kredi Analisti İstanbul Hemen başvur</a></li>'
            '<li><a href="/pozisyon/9">Denetçi</a></li></ul>'
        )
        body = page(json_script(NEXT_DATA, 'id="__NEXT_DATA__" type="application/json"'), body=NAV + links)
        snapshot = page_watch.snapshot_from(body, PAGE)
        urls = [item.url for item in snapshot.items]

        assert len(urls) == len(set(urls))
        assert urls.count(SITE + "/pozisyon/1") == 1
        found = {item.url: item for item in snapshot.items}
        # Aynı adres: anahtar bağlantınınkiyle aynıdır (bilinen kayıt yeniden "yeni" olmaz);
        # başlık veriden gelir.
        assert found[SITE + "/pozisyon/1"].key == page_watch.item_key(SITE + "/pozisyon/1")
        assert found[SITE + "/pozisyon/1"].title == "Kredi Analisti"
        assert found[SITE + "/pozisyon/9"].title == "Denetçi"
        assert snapshot.embedded_count == 3

    def test_nuxt3_payload_is_unflattened(self):
        # devalue biçimi: tek düz dizi; nesne ve liste değerleri dizideki sıra numaralarıdır.
        payload = [
            ["ShallowReactive", 1],
            {"data": 2, "state": 14},
            {"vacancies": 3},
            [4, 8, 11],
            {"title": 5, "slug": 6, "department": 7},
            "Kredi Analisti",
            "kredi-analisti",
            "Krediler",
            {"title": 9, "slug": 10, "department": 7},
            "Şube Yetkilisi",
            "sube-yetkilisi",
            {"title": 12, "path": 13, "department": 7},
            "Hazine Uzmanı",
            "/pozisyon/hazine-uzmani",
            {},
        ]
        body = page(json_script(payload, 'type="application/json" id="__NUXT_DATA__" data-ssr="true"'))
        snapshot = page_watch.snapshot_from(body, PAGE)
        found = by_title(snapshot)

        assert snapshot.kind == "embedded"
        assert set(found) - NAV_TITLES == {"Kredi Analisti", "Şube Yetkilisi", "Hazine Uzmanı"}
        assert found["Hazine Uzmanı"].url == SITE + "/pozisyon/hazine-uzmani"
        assert found["Kredi Analisti"].url == ""  # yalnız kısa ad var: adres uydurulmaz

    @pytest.mark.parametrize(
        "assignment",
        [
            "window.__INITIAL_STATE__ = {json};",
            "window.__NUXT__={json}",
            "self.__APOLLO_STATE__ = {json}; (function(){{ boot(); }})()",
            "window.__PRELOADED_STATE__ = JSON.parse({quoted});",
        ],
    )
    def test_inline_assignment_with_plain_json_is_read(self, assignment):
        state = {
            "ROOT_QUERY": {"__typename": "Query"},
            "JobPosting:1": {"__typename": "JobPosting", "id": "1", "title": "Kredi Analisti", "url": "/p/1"},
            "JobPosting:2": {"__typename": "JobPosting", "id": "2", "title": "Şube Yetkilisi", "url": "/p/2"},
            "JobPosting:3": {"__typename": "JobPosting", "id": "3", "title": "Hazine Uzmanı", "url": "/p/3"},
        }
        text = json.dumps(state, ensure_ascii=False)
        script = assignment.format(json=text, quoted=json.dumps(text))
        snapshot = page_watch.snapshot_from(page(f"<script>{script}</script>"), PAGE)

        assert snapshot.kind == "embedded"
        assert by_title(snapshot)["Hazine Uzmanı"].url == SITE + "/p/3"
        assert snapshot.embedded_count == 3

    def test_inline_assignment_that_is_code_is_never_evaluated(self):
        scripts = (
            "<script>window.__NUXT__=(function(a,b){return {jobs:[{title:a,url:b}]}}"
            "('Gizli İlan','/x'))</script>"
            "<script>window.__INITIAL_STATE__ = {jobs: [{title: 'Gizli İlan', url: '/x'}]}</script>"
            '<script>var jobs = [{"title": "Gizli İlan", "url": "/x", "location": "a"}];</script>'
        )
        snapshot = page_watch.snapshot_from(page(scripts), PAGE)
        assert snapshot.kind == "links"
        assert titles(snapshot) == NAV_TITLES

    def test_graphql_edges_and_wrapped_records_are_read(self):
        state = {
            "jobs": {
                "edges": [
                    {"node": {"id": "a1", "title": "Kredi Analisti", "path": "/p/a1"}},
                    {"node": {"id": "a2", "title": "Şube Yetkilisi", "path": "/p/a2"}},
                    {"node": {"id": "a3", "title": "Hazine Uzmanı", "path": "/p/a3"}},
                ]
            },
            "openPositions": [
                {"id": 11, "attributes": {"title": "İç Denetçi", "slug": "ic-denetci"}},
                {"id": 12, "attributes": {"title": "Veri Analisti", "slug": "veri-analisti"}},
                {"id": 13, "attributes": {"title": "Risk Uzmanı", "slug": "risk-uzmani"}},
            ],
        }
        snapshot = page_watch.snapshot_from(page(json_script(state)), PAGE)
        assert titles(snapshot) - NAV_TITLES == {
            "Kredi Analisti", "Şube Yetkilisi", "Hazine Uzmanı", "İç Denetçi", "Veri Analisti", "Risk Uzmanı"
        }  # fmt: skip

    def test_a_list_named_as_jobs_is_read_even_with_two_postings(self):
        # Eşik ada göre değil sayıya göre olsaydı sayfa 2 ilandan 3'e çıkınca okuma biçimi değişirdi.
        state = {
            "jobs": [posting(1, "Kredi Analisti"), posting(2, "Şube Yetkilisi")],
            "hero": {"title": "Kariyer", "id": 1},
        }
        snapshot = page_watch.snapshot_from(page(json_script(state)), PAGE)
        assert snapshot.kind == "embedded"
        assert {item.title for item in snapshot.items} >= {"Kredi Analisti", "Şube Yetkilisi"}
        assert "Kariyer" not in {item.title for item in snapshot.items}

    def test_menu_like_lists_are_never_postings(self):
        # Yalnız "başlık + adres" taşıyan liste (menü) ilan listesi küçülünce de ilan sayılmaz.
        state = {"navigation": [{"title": f"Menü {n}", "url": f"/m/{n}"} for n in range(5)]}
        snapshot = page_watch.snapshot_from(page(json_script(state)), PAGE)
        assert snapshot.embedded_count == 0

    def test_huge_shared_title_is_cut_before_cleaning(self):
        rows = [{"title": "A" * 300_000, "id": n, "location": "İstanbul"} for n in range(3)]
        snapshot = page_watch.snapshot_from(page(json_script({"jobs": rows})), PAGE)
        assert all(len(item.title) <= 300 for item in snapshot.items)

    def test_settings_and_filter_lists_next_to_postings_are_ignored(self):
        state = {
            "jobCategories": [{"id": i, "name": f"Kategori {i}"} for i in range(1, 6)],
            "translations": {f"k{i}": {"id": i, "name": f"Çeviri {i}"} for i in range(1, 6)},
            "results": [posting(i, f"Uzman {i}") for i in range(1, 5)],
        }
        snapshot = page_watch.snapshot_from(page(json_script(state)), PAGE)
        assert titles(snapshot) - NAV_TITLES == {"Uzman 1", "Uzman 2", "Uzman 3", "Uzman 4"}

    def test_external_and_non_json_scripts_are_skipped(self):
        body = page(
            '<script src="/main.js" type="application/json">' + json.dumps(NEXT_DATA) + "</script>",
            '<script type="text/template">' + json.dumps(NEXT_DATA) + "</script>",
            "<script>var a = '<a href=\\'/x\\'>gizli</a>';</script>",
        )
        snapshot = page_watch.snapshot_from(body, PAGE)
        assert snapshot.kind == "links"
        assert titles(snapshot) == NAV_TITLES

    def test_page_with_neither_links_nor_data_stays_unreadable(self):
        shell = (
            '<html><body><app-root></app-root><script src="main.js"></script>'
            "<script>window.__X__ = 1</script></body></html>"
        )
        snapshot = page_watch.snapshot_from(shell, PAGE)
        assert snapshot.items == []
        assert snapshot.readable is False
        assert snapshot.board_hint is None

    def test_plain_link_page_is_unchanged(self):
        links = (
            '<ul><li><a href="/pozisyon/1">Kredi Analisti</a></li>'
            '<li><a href="/pozisyon/2?utm_source=x">Şube Yetkilisi</a></li></ul>'
        )
        body = page("<script>window.dataLayer = window.dataLayer || [];</script>", body=NAV + links)
        snapshot = page_watch.snapshot_from(body, PAGE)

        assert snapshot.kind == "links"
        assert snapshot.embedded_count == 0
        assert snapshot.board_hint is None
        assert [(item.title, item.url) for item in snapshot.items] == [
            ("Ana sayfa", SITE + "/"),
            ("Hakkımızda", SITE + "/hakkimizda"),
            ("İletişim", SITE + "/iletisim"),
            ("Kredi Analisti", SITE + "/pozisyon/1"),
            ("Şube Yetkilisi", SITE + "/pozisyon/2"),
        ]
        assert all(item.key == page_watch.item_key(item.url) for item in snapshot.items)

    def test_visible_text_hash_ignores_embedded_data(self):
        first = page_watch.snapshot_from(page(json_script(NEXT_DATA)), PAGE)
        changed = {**NEXT_DATA, "buildId": "zzz999"}
        second = page_watch.snapshot_from(page(json_script(changed)), PAGE)
        assert first.text_hash == second.text_hash


class TestBoardHint:
    def test_embedded_greenhouse_board_is_exposed_but_never_fetched(self):
        from tests.modules.job_sources.helpers import read

        with responses.RequestsMock() as mock:  # kayıtlı uç yok: herhangi bir istek hata verir
            snapshot = page_watch.snapshot_from(read("page_careers_greenhouse.html"), PAGE)
            assert len(mock.calls) == 0
        assert snapshot.board_hint == (
            "greenhouse",
            "ornekmobilya",
        )  # çekilebilen tür, tanınan türe üstün gelir

    def test_embedded_lever_board_on_a_js_shell(self):
        shell = '<html><body><div id="jobs"></div><script src="https://jobs.lever.co/ornekbanka/embed.js"></script></body></html>'
        snapshot = page_watch.snapshot_from(shell, PAGE)
        assert snapshot.board_hint == ("lever", "ornekbanka")
        assert snapshot.readable is False  # ipucu sayfayı okunur yapmaz; pano buradan çekilmez

    def test_watched_address_that_is_a_board_itself(self):
        snapshot = page_watch.snapshot_from(page(), "https://jobs.lever.co/ornekbanka")
        assert snapshot.board_hint == ("lever", "ornekbanka")

    def test_hint_and_embedded_postings_can_coexist(self):
        body = page(
            json_script(NEXT_DATA, 'id="__NEXT_DATA__" type="application/json"'),
            '<a href="https://boards.greenhouse.io/ornekbanka/jobs/1">Başvur</a>',
        )
        snapshot = page_watch.snapshot_from(body, PAGE)
        assert snapshot.kind == "embedded"
        assert snapshot.board_hint == ("greenhouse", "ornekbanka")

    def test_detection_failure_does_not_break_the_snapshot(self, monkeypatch):
        def broken(text):
            raise RuntimeError("bozuk desen")

        monkeypatch.setattr(detect, "detect_in_text", broken)
        snapshot = page_watch.snapshot_from(page(), PAGE)
        assert snapshot.board_hint is None
        assert titles(snapshot) == NAV_TITLES


class TestHostileData:
    """Gömülü veri saldırgan denetimindedir: her durumda hızlı, sınırlı ve hatasız kalınmalı."""

    @pytest.mark.parametrize(
        "script",
        [
            '<script type="application/json">' + "[" * 200_000 + "</script>",
            '<script type="application/json">' + "[" * 200_000,  # kapanmayan etiket
            '<script type="application/ld+json">' + '{"@graph":' * 100_000 + "</script>",
            '<script type="application/json">' + '{"a":' * 900 + "1" + "}" * 900 + "</script>",
            '<script type="application/ld+json">' * 50_000,
            "<script>" + "window.__NUXT__ = {" * 40_000 + "</script>",
            "<script>" + "__INITIAL_STATE__=" * 100_000 + "</script>",
            '<script type="application/json">{"jobs": [{"title": "Yarım',
            '<script type="application/json">{"jobs": "değil", "title": 5, "url": [1, {"x": null}]}</script>',
            '<script type="application/ld+json">[1, "a", null, {"@type": "JobPosting"}, '
            '{"@type": "ItemList", "itemListElement": 7}, '
            '{"@type": "ItemList", "itemListElement": [5, null, {"item": 9}]}]</script>',
            NUXT_OPEN + '[[1, 1, 99, -1, "x", null], [0, 1, 0]]</script>',
            NUXT_OPEN + '[{"a": 0, "b": 1}, ["Ref", 0], 5]</script>',
        ],
    )
    def test_malformed_or_deep_data_is_ignored_quickly(self, script):
        snapshot = timed(page(script))
        assert titles(snapshot) == NAV_TITLES
        assert snapshot.kind == "links"

    def test_deeply_nested_postings_beyond_the_depth_limit_are_not_followed(self):
        deep: object = {"jobs": [posting(i, f"Derin {i}") for i in range(1, 4)]}
        for _ in range(page_watch.EMBED_MAX_DEPTH + 5):
            deep = {"inner": deep}
        snapshot = timed(page(json_script(deep)))
        assert snapshot.kind == "links"

    def test_huge_list_is_capped(self):
        state = {"jobs": [posting(i, f"Uzman {i}", url=f"/p/{i}") for i in range(20_000)]}
        snapshot = timed(page(json_script(state)))
        assert snapshot.kind == "embedded"
        assert len(snapshot.items) <= page_watch.MAX_ITEMS
        assert snapshot.embedded_count <= page_watch.MAX_ITEMS

    def test_block_over_the_size_limit_is_not_parsed(self, monkeypatch):
        monkeypatch.setattr(page_watch, "EMBED_MAX_BLOCK_CHARS", 200)
        snapshot = page_watch.snapshot_from(page(json_script(NEXT_DATA)), PAGE)
        assert snapshot.kind == "links"

    def test_total_parse_budget_is_respected(self, monkeypatch):
        block = json_script(NEXT_DATA)
        monkeypatch.setattr(page_watch, "EMBED_MAX_TOTAL_CHARS", len(block))
        parsed: list[int] = []
        real = page_watch.json.loads

        def counting(text, **kwargs):
            parsed.append(len(text))
            return real(text, **kwargs)

        monkeypatch.setattr(page_watch.json, "loads", counting)
        page_watch.snapshot_from(page(*[block] * 30), PAGE)
        assert len(parsed) == 1

    def test_node_budget_stops_the_walk(self, monkeypatch):
        monkeypatch.setattr(page_watch, "EMBED_MAX_NODES", 50)
        # Gezinti yığını sondan başlar: önce "filler" gezilir ve bütçeyi bitirir.
        state = {"jobs": [posting(i, f"Uzman {i}") for i in range(1, 4)], "filler": [[i] for i in range(500)]}
        snapshot = timed(page(json_script(state)))
        assert snapshot.embedded_count == 0

    def test_shared_nuxt_references_do_not_multiply_the_work(self):
        # Her satır aynı dev nesneyi gösterir; açılım ve gezinti bütçeyle sınırlı kalmalı.
        big = {f"k{i}": 2 for i in range(50_000)}
        payload = [[1] * 2000, big, "x"]
        snapshot = timed(page(json_script(payload, 'type="application/json" id="__NUXT_DATA__"')))
        assert snapshot.embedded_count == 0

    def test_cyclic_nuxt_references_terminate(self):
        payload = [{"jobs": 1}, [2, 2, 2], {"title": 3, "slug": 3, "self": 0, "list": 1}, "Döngü İlanı"]
        snapshot = timed(page(json_script(payload, 'type="application/json" id="__NUXT_DATA__"')))
        assert "Döngü İlanı" in titles(snapshot)

    def test_many_script_tags_are_bounded(self):
        block = json_script({"jobs": [posting(i, f"Uzman {i}") for i in range(1, 4)]})
        snapshot = timed(page(*[block] * (url_import.MAX_SCRIPTS + 500)))
        assert snapshot.embedded_count == 3

    def test_control_characters_and_long_titles_are_cleaned(self):
        state = {
            "jobs": [posting(i, "Uzman\x00\u202e " + "çok uzun " * 80, url=f"/p/{i}") for i in range(1, 4)]
        }
        snapshot = page_watch.snapshot_from(page(json_script(state)), PAGE)
        embedded = [item for item in snapshot.items if item.title not in NAV_TITLES]
        assert len(embedded) == 3
        assert all(
            len(item.title) <= page_watch.TITLE_MAX_CHARS and "\x00" not in item.title for item in embedded
        )

    def test_unsafe_urls_in_data_are_dropped(self):
        state = {
            "jobs": [
                posting(1, "Kredi Analisti", url="javascript:alert(1)"),
                posting(2, "Şube Yetkilisi", url="data:text/html,x"),
                posting(3, "Hazine Uzmanı", url="//baska.example/p/3"),
            ]
        }
        found = by_title(page_watch.snapshot_from(page(json_script(state)), PAGE))
        assert found["Kredi Analisti"].url == ""
        assert found["Şube Yetkilisi"].url == ""
        assert found["Hazine Uzmanı"].url == "https://baska.example/p/3"


class TestIterScripts:
    def test_yields_attributes_and_content_in_order(self):
        html = '<script id="a" type="application/json">{"x": 1}</script><p>metin</p><SCRIPT>var b;</SCRIPT>'
        assert list(url_import.iter_scripts(html)) == [
            (' id="a" type="application/json"', '{"x": 1}'),
            ("", "var b;"),
        ]

    def test_oversized_and_unclosed_scripts_are_skipped(self):
        html = "<script>" + "x" * 50 + "</script><script>kısa</script><script>kapanmıyor"
        assert [content for _attrs, content in url_import.iter_scripts(html, max_chars=10)] == ["kısa"]

    def test_existing_single_posting_lookup_is_unchanged(self):
        html = page(json_script(JSON_LD_ITEM_LIST, 'type="application/ld+json"'))
        assert url_import.find_job_posting(html) is None  # yalnız üst düzey ve @graph içindeki ilana bakar

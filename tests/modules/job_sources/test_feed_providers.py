"""Anahtarsız beslemeler: ayrıştırma, sayfalama, hata/429, boş ve bozuk yanıt, atıf ve sıklık bilgisi."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest
import responses

from app.integrations import job_sources
from app.integrations.job_sources import _common as common
from app.integrations.job_sources import (
    arbeitnow,
    hackernews,
    himalayas,
    jobicy,
    remoteok,
    remotive,
    weworkremotely,
    workingnomads,
)
from app.integrations.job_sources.base import JobQuery

from .helpers import by_id, load, queries, read


@pytest.fixture(autouse=True)
def _sources():
    job_sources.load_sources()


def provider(name: str):
    found = job_sources.get(name)
    assert found is not None, name
    return found


#: kaynak adı -> (uç adresi, boş yanıt)
FEEDS: dict[str, tuple[str, str]] = {
    "himalayas": (himalayas.LIST_URL, '{"jobs": [], "totalCount": 0}'),
    "jobicy": (jobicy.API_URL, '{"jobs": []}'),
    "arbeitnow": (arbeitnow.API_URL, '{"data": [], "links": {}}'),
    "remoteok": (remoteok.API_URL, '[{"legal": "not"}]'),
    "remotive": (remotive.API_URL, '{"jobs": []}'),
    "workingnomads": (workingnomads.API_URL, "[]"),
    "hackernews": (hackernews.SEARCH_URL, '{"hits": []}'),
    "weworkremotely": (weworkremotely.FEED_URL, "<rss><channel></channel></rss>"),
}
ALL = sorted(FEEDS)


class TestCommonBehaviour:
    @pytest.mark.parametrize("name", ALL)
    def test_metadata(self, name):
        source = provider(name)
        assert source.mode == "poll"
        assert source.needs_key is False
        assert source.kind == "feed"
        assert source.requires_target is False
        assert source.status().ready is True
        # Kaynak adı ve bağlantısı her beslemede gösterilir (kullanım koşulu).
        assert source.attribution
        assert source.attribution_url.startswith("https://")
        assert source.min_interval_minutes >= 360

    def test_audience_and_limits_are_honest(self):
        assert {name: provider(name).audience for name in ALL} == {
            "arbeitnow": "general",
            "hackernews": "tech",
            "himalayas": "general",
            "jobicy": "general",
            "remoteok": "general",
            "remotive": "general",
            "weworkremotely": "general",
            "workingnomads": "general",
        }
        # Remotive günde en çok 4 çekim ister; HN başlığı ayda bir açılır.
        assert provider("remotive").min_interval_minutes >= 360
        assert provider("hackernews").min_interval_minutes == 1440
        # Koşulları belirsiz kaynak yönetici açmadıkça çalışmaz.
        assert provider("weworkremotely").enabled_by_default is False
        assert all(provider(name).enabled_by_default for name in ALL if name != "weworkremotely")

    @pytest.mark.parametrize("name", ALL)
    @responses.activate
    def test_empty_feed(self, name):
        url, empty = FEEDS[name]
        responses.get(url, body=empty)
        assert provider(name).fetch() == []

    @pytest.mark.parametrize("name", ALL)
    @responses.activate
    def test_rate_limited(self, name):
        responses.get(FEEDS[name][0], status=429, headers={"Retry-After": "3"})
        with pytest.raises(common.RateLimited) as caught:
            provider(name).fetch()
        assert caught.value.retry_after == 3

    @pytest.mark.parametrize("name", ALL)
    @responses.activate
    def test_forbidden(self, name):
        responses.get(FEEDS[name][0], status=403)
        with pytest.raises(common.SourceError) as caught:
            provider(name).fetch()
        assert caught.value.code == "unauthorized"

    @pytest.mark.parametrize("name", ALL)
    @responses.activate
    def test_malformed_body(self, name):
        responses.get(FEEDS[name][0], body="<html>Bakımdayız")
        with pytest.raises(common.BadResponse):
            provider(name).fetch()

    @pytest.mark.parametrize("name", [n for n in ALL if n != "weworkremotely"])
    @responses.activate
    def test_unexpected_json_shape(self, name):
        responses.get(FEEDS[name][0], json="metin")
        with pytest.raises(common.BadResponse):
            provider(name).fetch()


class TestHimalayas:
    @responses.activate
    def test_parses_list(self):
        responses.get(himalayas.LIST_URL, json=load("himalayas.json"))
        jobs = provider("himalayas").fetch()

        assert queries() == [{"limit": "20"}]
        security, success, writer = jobs
        guid = "https://himalayas.app/companies/ornek-guvenlik/jobs/cloud-security-engineer"
        assert (security.source_job_id, security.url) == (guid, guid)
        assert security.apply_url == guid + "/apply"  # başvuru bağlantısı değiştirilmeden kullanılır
        assert security.company_name == "Örnek Güvenlik"
        assert (security.workplace_type, security.country, security.tr_eligible) == ("remote", "US", "no")
        assert (security.employment_type, security.seniority) == ("full_time", "senior")
        assert (security.salary_min, security.salary_max) == (89700, 162150)
        assert (security.salary_currency, security.salary_period) == ("USD", "year")
        assert security.tags == ["Developer", "Cloud Security Engineer"]
        assert security.posted_at == datetime.fromtimestamp(1798312070, tz=UTC)
        assert security.expires_at == datetime.fromtimestamp(1803496069, tz=UTC)
        assert security.attribution == "Himalayas"
        assert "SIEM" in security.skills

        # Birden çok ülkeye açık ilan: ülke atanmaz, Türkiye listedeyse başvurulabilir.
        assert success.location_raw == "Germany, Turkey, Poland +1"
        assert (success.country, success.city, success.tr_eligible) == (None, None, "yes")
        assert (success.employment_type, success.seniority) == ("contract", "mid")
        assert (success.salary_min, success.salary_max, success.salary_period) == (15, 20, "hour")

        assert (writer.location_raw, writer.tr_eligible) == ("Worldwide", "yes")
        assert (writer.employment_type, writer.salary_min, writer.salary_currency) == (
            "part_time",
            None,
            None,
        )

    @staticmethod
    def _pager(cursors: list[str | None], total: int):
        """Her istekte 20 ilan (son sayfada kalan kadar) ve sıradaki imleci döndürür."""
        state = {"sent": 0, "call": 0}

        def page(_request):
            count = min(20, total - state["sent"])
            jobs = [
                {
                    "guid": f"https://himalayas.app/j/{state['sent'] + i}",
                    "title": f"Hemşire {state['sent'] + i}",
                }
                for i in range(count)
            ]
            body: dict = {"jobs": jobs, "totalCount": total}
            cursor = cursors[state["call"]] if state["call"] < len(cursors) else None
            if cursor:
                body["nextCursor"] = cursor
            state["sent"] += count
            state["call"] += 1
            return 200, {}, json.dumps(body)

        return page

    @responses.activate
    def test_list_follows_the_cursor(self):
        responses.add_callback(responses.GET, himalayas.LIST_URL, callback=self._pager(["abc", "def"], 45))
        jobs = provider("himalayas").fetch()

        assert len(jobs) == 45
        assert queries() == [
            {"limit": "20"},
            {"limit": "20", "cursor": "abc"},
            {"limit": "20", "cursor": "def"},
        ]

    @responses.activate
    def test_list_falls_back_to_offset_without_a_cursor(self):
        responses.add_callback(responses.GET, himalayas.LIST_URL, callback=self._pager([], 30))
        assert len(provider("himalayas").fetch()) == 30
        assert queries() == [{"limit": "20"}, {"limit": "20", "offset": "20"}]

    @responses.activate
    def test_page_budget_is_bounded(self):
        responses.add_callback(responses.GET, himalayas.LIST_URL, callback=self._pager(["c"] * 100, 5000))
        assert len(provider("himalayas").fetch(target={"max_pages": 2})) == 40
        assert len(responses.calls) == 2
        assert himalayas._pages({"max_pages": 10_000}) == himalayas.MAX_PAGES
        assert himalayas._pages({"max_pages": "x"}) == himalayas.DEFAULT_PAGES

    @responses.activate
    def test_country_and_keywords_use_the_search_endpoint(self):
        responses.get(himalayas.SEARCH_URL, json=load("himalayas.json"))
        query = JobQuery(keywords=["muhasebe", "finans"], since=datetime(2026, 12, 26, 12, tzinfo=UTC))
        jobs = provider("himalayas").fetch(target={"country": "Türkiye"}, query=query)

        assert queries() == [{"page": "1", "country": "TR", "q": "muhasebe finans"}]
        assert [job.title for job in jobs] == ["Cloud Security Engineer (Senior)"]  # `since` uygulanır

    @responses.activate
    def test_optional_key_is_sent_and_dropped_when_rejected(self):
        responses.get(himalayas.LIST_URL, status=401, match=[_has_header("Authorization", "Bearer anahtar")])
        responses.get(himalayas.LIST_URL, json={"jobs": [], "totalCount": 0})
        assert provider("himalayas").fetch(credentials={"api_key": "anahtar"}) == []

        sent = [call.request.headers.get("Authorization") for call in responses.calls]
        assert sent == ["Bearer anahtar", None]
        assert provider("himalayas").status().ready is True  # anahtar isteğe bağlıdır


def _has_header(name: str, value: str):
    def match(request):
        return request.headers.get(name) == value, f"{name} başlığı eşleşmedi"

    return match


class TestJobicy:
    @responses.activate
    def test_parses_jobs(self):
        responses.get(jobicy.API_URL, json=load("jobicy.json"))
        jobs = by_id(provider("jobicy").fetch())

        assert queries() == [{"count": "50"}]
        assert sorted(jobs) == ["171844", "171845"]
        analyst = jobs["171844"]
        assert analyst.company_name == "Hesap & Ortakları"
        assert analyst.tags == ["Accounting & Finance"]
        assert (analyst.country, analyst.workplace_type, analyst.tr_eligible) == ("TR", "remote", "yes")
        assert (analyst.employment_type, analyst.seniority) == ("full_time", None)
        assert (analyst.salary_min, analyst.salary_max) == (3000, 4500)
        assert (analyst.salary_currency, analyst.salary_period) == ("EUR", "month")
        assert analyst.expires_at == datetime(2027, 1, 25, 23, 59, 59, tzinfo=UTC)
        assert analyst.attribution == "Jobicy"

        writer = jobs["171845"]
        assert (writer.seniority, writer.employment_type, writer.tr_eligible) == ("junior", "part_time", "no")
        assert (writer.salary_min, writer.salary_max, writer.salary_period) == (40000, 55000, "year")
        # Tam açıklama yoksa özet metin kullanılır.
        assert writer.description_text == "Write short ad copy."
        assert writer.description_html == "<p>Write short ad copy.</p>"

    @responses.activate
    def test_filters_are_validated(self):
        responses.get(jobicy.API_URL, json={"jobs": []})
        source = provider("jobicy")
        source.fetch(target={"geo": "Turkiye", "industry": "../../etc"}, query=JobQuery(keywords=["hemşire"]))

        assert queries() == [{"count": "50", "geo": "turkiye", "tag": "hemşire"}]


class TestArbeitnow:
    @responses.activate
    def test_parses_and_pages(self):
        def page(request):
            first = "page=1" in request.url
            body = load("arbeitnow.json") if first else {"data": [], "links": {"next": None}}
            return 200, {}, json.dumps(body)

        responses.add_callback(responses.GET, arbeitnow.API_URL, callback=page)
        jobs = by_id(provider("arbeitnow").fetch())

        assert queries() == [{"page": "1"}, {"page": "2"}]
        nurse = jobs["pflegefachkraft-berlin-900001"]
        assert (nurse.country, nurse.city, nurse.workplace_type) == ("DE", "Berlin", "unknown")
        assert (nurse.employment_type, nurse.salary_min) == ("full_time", None)
        assert nurse.tags == ["Healthcare", "Nursing"]
        assert nurse.posted_at == datetime.fromtimestamp(1798304440, tz=UTC)
        tax = jobs["remote-tax-advisor-900002"]
        assert (tax.workplace_type, tax.employment_type, tax.tr_eligible) == ("remote", "freelance", "no")

    @responses.activate
    def test_page_budget(self):
        responses.get(arbeitnow.API_URL, json=load("arbeitnow.json"))
        provider("arbeitnow").fetch(target={"max_pages": 1})
        assert len(responses.calls) == 1

        responses.calls.reset()
        provider("arbeitnow").fetch()
        assert len(responses.calls) == arbeitnow.DEFAULT_PAGES

    @responses.activate
    def test_stops_when_a_page_is_older_than_since(self):
        responses.get(arbeitnow.API_URL, json=load("arbeitnow.json"))
        since = datetime.fromtimestamp(1798300000, tz=UTC)
        jobs = provider("arbeitnow").fetch(query=JobQuery(since=since))

        assert len(responses.calls) == 1
        assert [job.source_job_id for job in jobs] == ["pflegefachkraft-berlin-900001"]


class TestRemoteOK:
    @responses.activate
    def test_parses_and_keeps_the_followable_link(self):
        responses.get(remoteok.API_URL, json=load("remoteok.json"))
        source = provider("remoteok")
        jobs = by_id(source.fetch())

        assert sorted(jobs) == ["1139529", "1139530"]  # ilk öğe kullanım koşulu notudur
        manager = jobs["1139529"]
        # Koşul: ilan Remote OK'e takip edilebilir bağlantıyla ve kaynak adıyla gösterilir.
        assert manager.url == "https://remoteOK.com/remote-jobs/remote-program-manager-ornek-1139529"
        assert manager.attribution == "Remote OK"
        assert source.attribution_url == "https://remoteok.com"
        assert (manager.country, manager.tr_eligible, manager.salary_min) == ("CA", "no", None)
        assert manager.posted_at == datetime(2026, 12, 25, 15, 0, 22, tzinfo=UTC)

        artist = jobs["1139530"]
        assert (artist.tr_eligible, artist.workplace_type) == ("yes", "remote")
        assert (artist.salary_min, artist.salary_max) == (40000, 60000)
        assert (artist.salary_currency, artist.salary_period) == ("USD", "year")
        assert artist.posted_at == datetime.fromtimestamp(1798124422, tz=UTC)  # `date` yoksa `epoch`


class TestRemotive:
    @responses.activate
    def test_parses_jobs(self):
        responses.get(remotive.API_URL, json=load("remotive.json"))
        jobs = by_id(provider("remotive").fetch(query=JobQuery(keywords=["finance"])))

        assert queries() == [{"search": "finance"}]
        payments = jobs["2091138"]
        assert (payments.country, payments.tr_eligible, payments.employment_type) == ("US", "no", "full_time")
        assert (payments.salary_min, payments.salary_max, payments.salary_currency) == (75000, 95000, "USD")
        assert payments.tags == ["Finance / Legal", "reporting", "fintech"]
        assert payments.posted_at == datetime(2026, 12, 18, 17, 17, 18, tzinfo=UTC)
        assert payments.attribution == "Remotive"
        people = jobs["2091139"]
        assert (people.tr_eligible, people.employment_type, people.salary_min) == ("yes", "contract", None)

    @responses.activate
    def test_is_not_retried(self):
        """Kaynak dakikada ikiden fazla isteği engeller; 429'da yeniden denenmez."""
        responses.get(remotive.API_URL, status=429)
        with pytest.raises(common.RateLimited):
            provider("remotive").fetch()
        assert len(responses.calls) == 1


class TestWorkingNomads:
    @responses.activate
    def test_parses_jobs(self):
        responses.get(workingnomads.API_URL, json=load("workingnomads.json"))
        jobs = by_id(provider("workingnomads").fetch())

        assert sorted(jobs) == ["2101234", "2101235"]  # adresi olmayan kayıt atlanır
        analyst = jobs["2101234"]
        assert (analyst.seniority, analyst.workplace_type, analyst.tr_eligible) == ("senior", "remote", "yes")
        assert analyst.tags == ["Management", "analytics", "sql", "reporting"]
        assert analyst.posted_at == datetime(2026, 12, 21, 9, 16, 56, tzinfo=UTC)
        assert "SQL" in analyst.skills
        assert jobs["2101235"].tr_eligible == "no"


class TestHackerNews:
    @responses.activate
    def test_finds_the_thread_and_parses_top_level_comments(self):
        responses.get(
            hackernews.SEARCH_URL,
            json=load("hackernews_story.json"),
            match=[
                responses.matchers.query_param_matcher(
                    {"tags": "story,author_whoishiring"}, strict_match=False
                )
            ],
        )
        responses.get(
            hackernews.SEARCH_URL,
            json=load("hackernews_comments.json"),
            match=[
                responses.matchers.query_param_matcher(
                    {"tags": "comment,story_50716606", "hitsPerPage": "100", "page": "0"}
                )
            ],
        )
        jobs = by_id(provider("hackernews").fetch())

        assert len(responses.calls) == 2
        assert sorted(jobs) == ["50916734", "50922007"]  # yanıt yorumu ve düzensiz yorum atlanır
        first = jobs["50922007"]
        assert (first.company_name, first.title) == ("Exponent", "Senior Software Engineer")
        assert first.url == "https://news.ycombinator.com/item?id=50922007"
        assert first.apply_url == "https://exponent.example/careers"
        assert first.location_raw == "New York City (Flatiron), HYBRID"
        assert (first.country, first.workplace_type, first.employment_type) == ("US", "hybrid", "full_time")
        assert (first.salary_min, first.salary_max, first.salary_currency) == (175000, 190000, "USD")
        assert first.seniority == "senior"
        assert first.posted_at == datetime(2026, 12, 16, 18, 20, tzinfo=UTC)
        assert "PostgreSQL" in first.skills
        assert first.attribution == "Hacker News"

        second = jobs["50916734"]
        assert second.title == "Software Engineer – AI Projects"
        assert (second.workplace_type, second.country, second.tr_eligible) == ("remote", "US", "no")
        assert second.employment_type == "contract"

    @responses.activate
    def test_given_story_skips_the_lookup_and_pages(self):
        def page(request):
            number = int(request.url.rsplit("page=", 1)[1].split("&")[0])
            hit = {
                "objectID": str(900 + number),
                "parent_id": 123456,
                "comment_text": f"Şirket {number} | Data Engineer | Berlin, Germany | ONSITE",
            }
            return 200, {}, json.dumps({"hits": [hit], "nbPages": 2})

        responses.add_callback(responses.GET, hackernews.SEARCH_URL, callback=page)
        jobs = provider("hackernews").fetch(target={"story_id": "123456"})

        assert [q["page"] for q in queries()] == ["0", "1"]
        assert all(q["tags"] == "comment,story_123456" for q in queries())
        assert [(job.country, job.city, job.workplace_type) for job in jobs] == [
            ("DE", "Berlin", "onsite")
        ] * 2

    @responses.activate
    def test_no_thread_means_no_jobs(self):
        hits = [{"objectID": "1", "title": "Ask HN: Freelancer? Seeking freelancer? (December 2026)"}]
        responses.get(hackernews.SEARCH_URL, json={"hits": hits})
        assert provider("hackernews").fetch() == []
        assert len(responses.calls) == 1

    @pytest.mark.parametrize(
        ("comment", "expected"),
        [
            ("Acme | Designer | Remote (EU) | Part-time", ("Acme", "Designer", "Remote (EU)", "Part-time")),
            (
                "Acme | https://acme.example/jobs | QA Analyst | İstanbul",
                ("Acme", "QA Analyst", "İstanbul", ""),
            ),
            ("Acme | Paris | €60k-80k | Nurse Educator", ("Acme", "Nurse Educator", "Paris", "")),
        ],
    )
    def test_parse_header(self, comment, expected):
        header = hackernews.parse_header(comment)
        assert (header["company"], header["title"], header["location"], header["employment"]) == expected

    @pytest.mark.parametrize("comment", ["", "Sadece düz bir yorum", "Acme | Remote | $100k", "<p>|</p>"])
    def test_parse_header_rejects_free_text(self, comment):
        assert hackernews.parse_header(comment) is None


class TestWeWorkRemotely:
    @responses.activate
    def test_parses_feed(self):
        responses.get(weworkremotely.FEED_URL, body=read("weworkremotely.rss"))
        jobs = provider("weworkremotely").fetch()

        designer, lead = jobs
        guid = "https://weworkremotely.com/remote-jobs/ornek-tasarim-motion-designer"
        assert (designer.company_name, designer.title) == ("Örnek Tasarım", "Motion Designer")
        assert (designer.source_job_id, designer.url) == (guid, guid)  # izleme parametreleri atılır
        # Ülke listesi bağlayıcıdır: "Anywhere in the World" yazsa da Türkiye listede yok.
        assert (designer.workplace_type, designer.tr_eligible) == ("remote", "no")
        assert designer.employment_type == "contract"
        assert designer.tags == ["Design", "After Effects", "Illustration", "Storyboarding"]
        assert "<img" not in designer.description_html
        assert designer.description_text == "Animate short product films."
        assert designer.posted_at == datetime(2026, 12, 22, 18, 58, 7, tzinfo=UTC)
        assert designer.expires_at == datetime(2027, 1, 21, 18, 58, 7, tzinfo=UTC)

        assert (lead.title, lead.seniority, lead.employment_type) == (
            "Customer Support Lead",
            "lead",
            "full_time",
        )
        assert lead.tr_eligible == "yes"

"""Hacker News "Who is hiring?" aylık başlığı (Algolia arama ucu, anahtarsız; yalnız teknoloji ilanları).

Yorumlar serbest metindir. Yalnız `Şirket | Unvan | Konum | ...` düzenindeki (ilk satırı dikey çizgiyle
ayrılmış) üst düzey yorumlar ilan sayılır; düzene uymayanlar atlanır.
Hedef (isteğe bağlı): `{"story_id": "50716606", "max_pages": 6}`.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from app.integrations.job_sources import _common as common
from app.integrations.job_sources import normalize
from app.integrations.job_sources.base import JobQuery, NormalizedJob

SEARCH_URL = "https://hn.algolia.com/api/v1/search_by_date"
ITEM_URL = "https://news.ycombinator.com/item?id={item_id}"
PAGE_SIZE = 100
DEFAULT_PAGES = 6
MAX_PAGES = 10
_STORY_TITLE_RE = re.compile(r"^ask hn: who is hiring\?", re.I)
_FIRST_BREAK_RE = re.compile(r"<p>|\n")
_URL_RE = re.compile(r"https?://\S+", re.I)
_SALARY_HINT_RE = re.compile(r"[$€£₺]\s?\d|\d\s?k\b", re.I)
_PLACE_HINT_RE = re.compile(r"\b(remote|onsite|on-site|hybrid|worldwide|anywhere|visa|relocation)\b", re.I)
_TYPE_HINT_RE = re.compile(r"\b(full[- ]?time|part[- ]?time|contract|intern(ship)?|freelance)\b", re.I)


class HackerNewsHiring(common.BaseSource):
    name = "hackernews"
    label = 'Hacker News "Who is hiring?"'
    audience = "tech"
    kind = "feed"
    # Başlık ayda bir açılır, yorumlar ay boyunca eklenir; günde bir tarama yeter.
    min_interval_minutes = 1440
    attribution = "Hacker News"
    attribution_url = "https://news.ycombinator.com"
    homepage = "https://news.ycombinator.com"
    description = (
        'Aylık "Who is hiring?" başlığındaki ilanlar. Yalnız teknoloji şirketlerinin ilanlarını içerir; '
        "serbest metinden çıkarıldığı için unvan ve konum yaklaşık olabilir."
    )

    def fetch(
        self,
        *,
        query: JobQuery | None = None,
        credentials: Mapping[str, Any] | None = None,
        target: Mapping[str, Any] | None = None,
    ) -> list[NormalizedJob]:
        story_id = _story_id(target) or self._latest_story()
        if not story_id:
            return []
        comments: list[dict[str, Any]] = []
        for page in range(_pages(target)):
            data = common.expect_dict(
                common.get_json(
                    SEARCH_URL,
                    params={"tags": f"comment,story_{story_id}", "hitsPerPage": PAGE_SIZE, "page": page},
                )
            )
            comments.extend(common.as_dicts(data.get("hits")))
            pages = data.get("nbPages")
            if not isinstance(pages, int) or page + 1 >= pages:
                break
        top_level = [c for c in comments if common.as_text(c.get("parent_id")) == story_id]
        return common.apply_query(common.collect(self._job(comment) for comment in top_level), query)

    def _latest_story(self) -> str:
        data = common.expect_dict(
            common.get_json(SEARCH_URL, params={"tags": "story,author_whoishiring", "hitsPerPage": 10})
        )
        for hit in common.as_dicts(data.get("hits")):
            # Aynı hesap "Who wants to be hired?" ve "Freelancer?" başlıklarını da açar.
            if _STORY_TITLE_RE.match(common.as_text(hit.get("title"))):
                story_id = common.as_text(hit.get("objectID"))
                return story_id if story_id.isdigit() else ""
        return ""

    def _job(self, comment: dict[str, Any]) -> NormalizedJob | None:
        html = common.as_text(comment.get("comment_text"))
        comment_id = common.as_text(comment.get("objectID"))
        header = parse_header(html)
        if header is None or not comment_id.isdigit():
            return None
        return self.job(
            job_id=comment_id,
            url=ITEM_URL.format(item_id=comment_id),
            apply_url=header["link"] or None,
            title=header["title"],
            company=header["company"],
            location=header["location"],
            employment_hints=[header["employment"]],
            salary=normalize.parse_salary(header["salary"]),
            html=html,
            posted_at=normalize.parse_date(comment.get("created_at") or comment.get("created_at_i")),
        )


def parse_header(comment_html: str) -> dict[str, str] | None:
    """Yorumun ilk satırını `Şirket | Unvan | Konum | ...` parçalarına ayırır; düzen yoksa None."""
    first_line = normalize.html_to_text(_FIRST_BREAK_RE.split(comment_html.strip(), maxsplit=1)[0])
    segments = [segment.strip() for segment in first_line.split("|") if segment.strip()]
    if len(segments) < 2:
        return None
    header = {"company": segments[0][:200], "title": "", "location": "", "salary": "", "link": ""}
    header["employment"] = ""
    places: list[str] = []
    for segment in segments[1:]:
        link = _URL_RE.search(segment)
        if link and not header["link"]:
            header["link"] = link.group(0).rstrip(".,)")
        if link and len(_URL_RE.sub("", segment).strip()) < 3:
            continue
        if _SALARY_HINT_RE.search(segment) and not header["salary"]:
            header["salary"] = segment
        elif _TYPE_HINT_RE.fullmatch(segment):
            header["employment"] = segment
        elif _PLACE_HINT_RE.search(segment) or normalize.parse_location(segment).country:
            places.append(segment)
        elif not header["title"]:
            header["title"] = segment
    header["location"] = ", ".join(places)[:300]
    if not header["title"]:
        return None
    return header


def _story_id(target: Mapping[str, Any] | None) -> str:
    value = common.as_text((target or {}).get("story_id")).strip()
    return value if value.isdigit() else ""


def _pages(target: Mapping[str, Any] | None) -> int:
    value = (target or {}).get("max_pages", DEFAULT_PAGES)
    if isinstance(value, bool) or not isinstance(value, int):
        return DEFAULT_PAGES
    return max(1, min(value, MAX_PAGES))


PROVIDERS = (HackerNewsHiring(),)
